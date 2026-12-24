"""노트북 작업대 서버 백업·이어받기·경기 잠금(/api/courtside-agent/workbench/matches/**) — 실제 앱 라우트·토큰, 임시 SQLite·저장소.

증명하는 것
- 한 경기는 한 노트북(토큰)만: 남이 잡은 경기는 acquire 409, takeover 로만 가져오고 감사 기록이 남는다
- 백업은 잠금을 가진 노트북만, 서버의 마지막 판(baseSeq)을 알 때만 → 잠금을 잃은 노트북이 새 작업을 덮지 못한다
- 파일 내용은 sha256 이 맞아야 저장, 같은 내용은 한 번만
- 그 경기 판독 자료 경로만 받는다(../·다른 폴더 거부), 받을 때도 그 경기 manifest 에 있는 내용만
- 작업 권한이 없는 사람·축구 경기는 거부
- 오래된 백업과 안 쓰이는 내용은 지운다
"""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

ROOT = tempfile.TemporaryDirectory(prefix="fpc-courtside-sync-tests-")
STORE = Path(ROOT.name) / "store"
STORE.mkdir()
os.environ.update(DATABASE_URL="sqlite:///" + str(Path(ROOT.name) / "test.sqlite"),
                  AWS_EC2_METADATA_DISABLED="true", MPLCONFIGDIR=str(Path(ROOT.name) / "mpl"),
                  XDG_CACHE_HOME=str(Path(ROOT.name) / "cache"), HIGHLIGHT_RUNTIME_DIR=str(Path(ROOT.name) / "highlight"),
                  BROADCAST_INGEST_KEY="synthetic-broadcast-key")
sys.path.insert(0, os.getenv('FPC_API_SOURCE', str(Path(__file__).resolve().parents[1])))
NETWORK = patch.object(socket.socket, "connect", side_effect=AssertionError("No network in API regression tests"))
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from anyio.from_thread import start_blocking_portal
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app import main, auth, courtside_workbench_sync as ws
from app.auth_security import fingerprint, hash_secret
from app.db import Base, SessionLocal, engine
from app.models import AdminAccount, AuditLog, AuthSession, Match, User


@compiles(JSONB, "sqlite")
def jsonb(element, compiler, **kwargs):
    return "JSON"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class WorkbenchSyncTests(unittest.TestCase):
    def setUp(self):
        # 한 프로세스에서 다른 코트사이드 시험과 같이 돌아도 저장소·네트워크 막기가 새지 않게 시험마다 켜고 끈다.
        for guard in (NETWORK, patch.dict(os.environ, COURTSIDE_DATA_ROOT=str(STORE))):
            guard.start()
            self.addCleanup(guard.stop)
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        import shutil
        shutil.rmtree(STORE / "runtime", ignore_errors=True)
        password = hash_secret("synthetic-test-only")
        self.mid, self.football, self.owned = uuid4(), uuid4(), uuid4()
        with SessionLocal() as db:
            db.add(User(id="admin", name="관리자", role="SUPERADMIN"))
            db.add(User(id="staff", name="직원", role="STAFF"))
            db.flush()
            db.add(AdminAccount(login="admin", user_id="admin", password_hash=password, active=True))
            session = "v2_" + uuid4().hex
            db.add(AuthSession(token_hash=fingerprint(session), user_id="admin", role="SUPERADMIN",
                               credential_version=fingerprint(password), expires_at=datetime.utcnow() + timedelta(hours=1)))
            db.add(Match(id=self.mid, name="[KBL] 시험홈 vs 시험원정", sport="BASKETBALL", metadata_json={}))
            db.add(Match(id=self.football, name="[K3 | 1R] 홈FC vs 원정FC", sport="FOOTBALL", metadata_json={}))
            db.add(Match(id=self.owned, name="[KBL] 남의 경기", sport="BASKETBALL", metadata_json={}, operator_id="admin"))
            db.commit()
        cookie = TestClient(main.app)
        cookie.cookies.set(auth.COOKIE_NAME, session)
        self.web = TestClient(main.app, headers={"Origin": "http://testserver"})
        self.web.cookies.set(auth.COOKIE_NAME, session)

        def token(label, user=None):
            if user:
                return cookie.post("/api/admin/courtside-gpu-agent/tokens", json={"label": label, "user_id": user}).json()["token"]
            return cookie.post("/api/courtside-agent/tokens/self", json={"label": label}).json()["token"]

        self.a = TestClient(main.app, headers={"Authorization": "Bearer " + token("맥북-A")})
        self.b = TestClient(main.app, headers={"Authorization": "Bearer " + token("맥북-B")})
        self.staff = TestClient(main.app, headers={"Authorization": "Bearer " + token("직원노트북", "staff")})
        self.url = f"/api/courtside-agent/workbench/matches/{self.mid}"

    def lock(self, client, action, mid=None):
        return client.post(f"/api/courtside-agent/workbench/matches/{mid or self.mid}/lock", json={"action": action})

    def upload(self, client, data: bytes):
        return client.put(f"{self.url}/blobs/{sha(data)}", content=data)

    def manifest(self, base_seq, files, rows=None):
        return {"baseSeq": base_seq, "base": "/Users/a/Library/Application Support/fhl-app/courtside",
                "files": files, "library": rows or [{"id": f"fpc-{self.mid}", "fpcMatchId": str(self.mid), "caseIds": ["game67-abc"]}]}

    def test_lock_one_laptop_and_takeover_is_audited(self):
        self.assertIsNone(self.a.get(f"{self.url}/sync").json()["lock"])
        got = self.lock(self.a, "acquire").json()
        self.assertTrue(got["mine"])
        self.assertEqual(got["lock"]["person"], "관리자")
        self.assertEqual(got["lock"]["label"], "맥북-A")
        self.assertNotIn("tokenId", got["lock"])
        since = got["lock"]["since"]
        self.assertEqual(self.lock(self.a, "acquire").json()["lock"]["since"], since)  # 다시 잡아도 시작 시각 유지
        busy = self.lock(self.b, "acquire")
        self.assertEqual(busy.status_code, 409)
        self.assertEqual(busy.json()["detail"]["sync"]["lock"]["label"], "맥북-A")
        self.assertEqual(self.lock(self.b, "heartbeat").status_code, 409)
        self.assertEqual(self.lock(self.b, "release").status_code, 409)
        taken = self.lock(self.b, "takeover").json()
        self.assertTrue(taken["mine"])
        self.assertEqual(taken["history"][-1]["event"], "takeover")
        self.assertEqual(taken["history"][-1]["fromLabel"], "맥북-A")
        self.assertEqual(self.lock(self.a, "heartbeat").status_code, 409)  # 잃은 노트북은 알 수 있다
        with SessionLocal() as db:
            self.assertEqual(db.query(AuditLog).filter(AuditLog.action == "COURTSIDE_WORKBENCH_TAKEOVER").count(), 1)
        self.assertIsNone(self.lock(self.b, "release").json()["lock"])
        self.assertTrue(self.lock(self.a, "acquire").json()["mine"])

    def test_backup_needs_lock_blobs_and_latest_seq(self):
        video, flow = b"video-bytes" * 1000, b'{"events":{}}'
        files = {"outputs/kbl-cases/game67-abc/broadcast/review-7.mp4": [sha(video), len(video)],
                 "outputs/kbl-cases/game67-abc/review-flow.json": [sha(flow), len(flow)]}
        self.assertEqual(self.upload(self.a, video).status_code, 409)  # 잠금 없이 올리기 불가
        self.lock(self.a, "acquire")
        self.assertEqual(self.a.post(f"{self.url}/blobs/missing", json={"shas": [sha(video), sha(flow)]}).json()["missing"], [sha(video), sha(flow)])
        self.assertEqual(self.upload(self.a, video).json(), {"ok": True, "stored": True, "bytes": len(video)})
        self.assertFalse(self.upload(self.a, video).json()["stored"])
        bad = self.a.put(f"{self.url}/blobs/{sha(flow)}", content=b"tampered")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(0, files)).status_code, 409)  # flow 아직 없음
        self.upload(self.a, flow)
        saved = self.a.post(f"{self.url}/backup", json=self.manifest(0, files)).json()
        self.assertEqual((saved["backup"]["seq"], saved["backup"]["files"], saved["backup"]["label"]), (1, 2, "맥북-A"))
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(0, files)).status_code, 409)  # 옛 판 기준
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(1, files)).json()["backup"]["seq"], 2)
        # B 가 넘겨받아 이어서 한다: manifest·파일을 받고, A 는 더 이상 저장 못 한다
        self.lock(self.b, "takeover")
        got = self.b.get(f"{self.url}/backup").json()
        self.assertEqual((got["seq"], got["base"]), (2, "/Users/a/Library/Application Support/fhl-app/courtside"))
        self.assertEqual(self.b.get(f"{self.url}/blobs/{sha(video)}").content, video)
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(2, files)).status_code, 409)
        self.assertEqual(self.upload(self.a, b"late").status_code, 409)
        self.assertEqual(self.b.post(f"{self.url}/backup", json=self.manifest(2, files)).json()["backup"]["seq"], 3)

    def test_only_this_match_paths_and_blobs(self):
        self.lock(self.a, "acquire")
        data = b"x"
        self.upload(self.a, data)
        for rel in ("outputs/kbl-cases/../../etc/passwd", "runtime/kbl-cv/gpu.json", "outputs/kbl-library/matches.json",
                    "/outputs/kbl-cases/a/b", "outputs/kbl-cases/A B/x"):
            self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(0, {rel: [sha(data), 1]})).status_code, 400, rel)
        other = [{"id": "fpc-x", "fpcMatchId": str(uuid4())}]
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(0, {}, other)).status_code, 400)
        self.assertEqual(self.a.get(f"{self.url}/blobs/{sha(data)}").status_code, 404)  # manifest 에 없는 내용
        self.lock(self.a, "acquire", self.owned)  # 다른 경기 manifest 에 있어도 이 경기로는 못 받는다
        self.a.post(f"/api/courtside-agent/workbench/matches/{self.owned}/backup",
                    json={**self.manifest(0, {"outputs/kbl-cases/game1-x/a.json": [sha(data), 1]}),
                          "library": [{"id": "fpc-o", "fpcMatchId": str(self.owned)}]})
        self.assertEqual(self.a.get(f"/api/courtside-agent/workbench/matches/{self.owned}/blobs/{sha(data)}").content, data)
        self.assertEqual(self.a.get(f"{self.url}/blobs/{sha(data)}").status_code, 404)

    def test_folders_made_by_root_api_belong_to_the_store_owner(self):
        """운영 API 는 root, 코트사이드 작업자는 UID 1000 — 작업자가 이어받기·넘기기에서 같은 폴더에 쓴다."""
        import app.courtside_gpu_agent as agent
        import app.courtside_workbench_sync as sync_api
        root = Path(tempfile.mkdtemp()).resolve()
        given = []
        real = Path.stat

        def stat(path, **kw):   # 저장소 주인만 다른 사람(1000)인 것처럼
            info = real(path, **kw)
            return SimpleNamespace(st_uid=1000, st_gid=1000) if path == root else info

        with patch.object(agent.os, "geteuid", lambda: 0), patch.object(agent.Path, "stat", stat), \
             patch.object(agent.os, "chown", lambda p, u, g: given.append((str(Path(p).relative_to(root)), u, g))):
            sync_api._sync_root(root)
            agent.queue_dir(root, "queued")
        self.assertEqual({g[0] for g in given if g[1:] == (1000, 1000)}, {
            "runtime", "runtime/kbl-workbench-sync", *(f"runtime/kbl-workbench-sync/{n}" for n in ("blobs", "matches", "incoming")),
            "runtime/kbl-cv", "runtime/kbl-cv/agent-queue", "runtime/kbl-cv/agent-queue/queued"})

    def test_permission_and_sport(self):
        self.assertEqual(self.staff.get(f"/api/courtside-agent/workbench/matches/{self.owned}/sync").status_code, 403)
        self.assertEqual(self.lock(self.staff, "takeover", self.owned).status_code, 403)
        self.assertEqual(self.a.get(f"/api/courtside-agent/workbench/matches/{self.football}/sync").status_code, 404)
        self.assertEqual(TestClient(main.app).get(f"{self.url}/sync").status_code, 401)
        self.assertEqual(self.staff.get(f"{self.url}/sync").status_code, 200)  # 담당자 없는 경기는 직원도 작업 가능

    def test_sweep_removes_old_backups_and_orphans(self):
        self.lock(self.a, "acquire")
        keep, orphan = b"keep", b"orphan"
        self.upload(self.a, keep)
        self.upload(self.a, orphan)
        self.a.post(f"{self.url}/backup", json=self.manifest(0, {"outputs/kbl-cases/game67-abc/a.json": [sha(keep), 4]}))
        sync = STORE / ws.SYNC_REL
        old = time.time() - 2 * ws.ORPHAN_SECONDS
        for data in (keep, orphan):
            os.utime(ws._blob(sync, sha(data)), (old, old))
        ws._sweep(STORE, sync)
        self.assertTrue(ws._blob(sync, sha(keep)).is_file())
        self.assertFalse(ws._blob(sync, sha(orphan)).is_file())
        path = sync / "matches" / f"{self.mid}.manifest.json"
        manifest = json.loads(path.read_text())
        manifest["at"] = (datetime.utcnow() - timedelta(days=30)).isoformat() + "+00:00"
        path.write_text(json.dumps(manifest))
        ws._sweep(STORE, sync)
        self.assertFalse(path.exists())
        self.assertIsNone(self.a.get(f"{self.url}/sync").json()["backup"])
        ws._sweep(STORE, sync)
        self.assertFalse(ws._blob(sync, sha(keep)).is_file())
        # 방금까지 신호가 있던 잠금은 남는다.
        self.assertTrue(self.a.get(f"{self.url}/sync").json()["mine"])
        self.lock(self.a, "release")
        # 기간이 지난 경기를 다시 여는 노트북: 자기 번호(1)로 저장하면 다음 번호로 이어진다. 그 뒤의 옛 번호는 전처럼 거절.
        ws.web_write_guard(self.mid, SimpleUser())
        self.assertIsNone(self.a.get(f"{self.url}/sync").json()["lock"])
        self.lock(self.a, "acquire")
        self.upload(self.a, keep)
        files = {"outputs/kbl-cases/game67-abc/a.json": [sha(keep), 4]}
        late = self.a.post(f"{self.url}/backup", json=self.manifest(0, files))   # 더 옛 판을 가진 노트북은 최종본을 덮지 못한다
        self.assertEqual(late.status_code, 409)
        self.assertIn("관리자(맥북-A)", late.json()["detail"]["message"])
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(1, files)).json()["backup"]["seq"], 2)
        manifest = json.loads(path.read_text())
        manifest["at"] = (datetime.utcnow() - timedelta(days=30)).isoformat() + "+00:00"
        path.write_text(json.dumps(manifest))
        ws._sweep(STORE, sync)      # 작업 중(잠금)인데 기간이 지난 판이 정리돼도 잠금은 그대로
        self.assertEqual(self.lock(self.a, "heartbeat").status_code, 200)
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(2, files)).json()["backup"]["seq"], 3)
        self.assertEqual(self.a.post(f"{self.url}/backup", json=self.manifest(2, files)).status_code, 409)


class WebResumeTests(WorkbenchSyncTests):
    """웹(서버 작업대)에서 이어받기 — 코트사이드 작업자 호출(_worker)은 대역."""

    def web_url(self, rest=""):
        return f"/api/courtside/matches/{self.mid}/workbench-sync{rest}"

    def laptop_backup(self, client, data=b"laptop-work"):
        self.upload(client, data)
        seq = (client.get(f"{self.url}/sync").json()["backup"] or {}).get("seq", 0)
        return client.post(f"{self.url}/backup", json=self.manifest(seq, {"outputs/kbl-cases/game67-abc/a.json": [sha(data), len(data)]}))

    def test_untouched_match_keeps_old_web_flow(self):
        self.assertFalse(self.web.get(self.web_url()).json()["active"])
        ws.web_write_guard(self.mid, SimpleUser())  # 상태 파일이 없으면 아무것도 안 한다
        self.assertFalse((STORE / ws.SYNC_REL / "matches" / f"{self.mid}.json").exists())

    def test_laptop_to_web_to_laptop(self):
        self.lock(self.a, "acquire")
        self.assertEqual(self.laptop_backup(self.a).json()["backup"]["seq"], 1)
        view = self.web.get(self.web_url()).json()
        self.assertEqual((view["lock"]["label"], view["mine"], view["behind"], view["canEdit"]), ("맥북-A", False, True, True))
        with self.assertRaises(HTTPException) as busy:
            ws.web_write_guard(self.mid, SimpleUser())
        self.assertIn("맥북-A", busy.exception.detail)
        self.assertEqual(TestClient(main.app).post(self.web_url("/takeover")).status_code, 401)
        worker = AsyncMock(return_value={"seq": 1})
        with patch.object(ws, "_worker", worker):
            self.assertEqual(self.web.post(self.web_url("/takeover"), headers={"Origin": "http://evil"}).status_code, 403)
            taken = self.web.post(self.web_url("/takeover")).json()
        worker.assert_awaited_once_with("restore", str(self.mid))
        self.assertEqual((taken["mine"], taken["lock"]["label"], taken["server"]["seq"], taken["behind"]), (True, "웹", 1, False))
        self.assertEqual(self.lock(self.a, "heartbeat").status_code, 409)
        ws.web_write_guard(self.mid, SimpleUser())  # 이제 웹이 고칠 수 있다
        with SessionLocal() as db:
            self.assertEqual(db.query(AuditLog).filter(AuditLog.action == "COURTSIDE_WORKBENCH_TAKEOVER").count(), 1)
        # 노트북 B 가 웹에서 넘겨받으면 웹 작업이 먼저 저장본이 된다
        web_file = b"web-edit"
        sync = STORE / ws.SYNC_REL
        ws._blob(sync, sha(web_file)).parent.mkdir(parents=True, exist_ok=True)
        ws._blob(sync, sha(web_file)).write_bytes(web_file)
        snap = {"base": "/srv/courtside-v2", "files": {"outputs/kbl-cases/game67-abc/a.json": [sha(web_file), len(web_file)]},
                "library": [{"id": f"fpc-{self.mid}", "fpcMatchId": str(self.mid), "caseIds": ["game67-abc"]}]}
        with patch.object(ws, "_worker", AsyncMock(return_value=snap)) as worker:
            got = self.lock(self.b, "takeover").json()
        worker.assert_awaited_once_with("snapshot", str(self.mid))
        self.assertEqual((got["mine"], got["backup"]["seq"], got["backup"]["label"], got["server"]["seq"]), (True, 2, "웹", 2))
        manifest = self.b.get(f"{self.url}/backup").json()
        self.assertEqual((manifest["base"], manifest["label"]), ("/srv/courtside-v2", "웹"))
        with self.assertRaises(HTTPException):
            ws.web_write_guard(self.mid, SimpleUser())
        self.assertEqual(self.web.post(self.web_url("/handover")).status_code, 409)

    def test_slow_takeover_answers_at_once_and_shows_progress(self):
        """12-24 112경기: 받는 데 57초인데 바깥 연결이 30초에 끊겨 실패로 보였다."""
        import asyncio

        self.lock(self.a, "acquire")
        self.laptop_backup(self.a)
        self.lock(self.a, "release")
        key, calls = str(self.mid), []
        sync = STORE / ws.SYNC_REL

        async def slow(action, _key):
            calls.append(action)
            (sync / "server").mkdir(parents=True, exist_ok=True)
            (sync / "server" / f"{key}.progress.json").write_text(json.dumps({"done": 30, "total": 100}))
            await asyncio.sleep(1.0)
            return {"seq": 1}

        with patch.object(ws, "_worker", slow), patch.object(ws, "WEB_JOB_WAIT", 0.05), \
                start_blocking_portal(**self.web.async_backend) as portal:
            live = self.web   # 요청마다 새 이벤트 루프를 만들지 않게(뒤에서 도는 일이 살아 있게) 하나를 같이 쓴다
            live.portal = portal
            self.addCleanup(setattr, live, "portal", None)
            first = live.post(self.web_url("/takeover")).json()
            self.assertEqual((first["mine"], first["behind"], first["job"]["kind"]), (True, True, "restore"))
            self.assertEqual((first["job"]["done"], first["job"]["total"]), (30, 100))
            self.assertEqual(live.post(self.web_url("/takeover")).json()["job"]["kind"], "restore")
            self.assertEqual(live.post(self.web_url("/handover")).status_code, 409)
            with self.assertRaises(HTTPException) as busy:
                ws.web_write_guard(self.mid, SimpleUser())
            self.assertIn("받아오는 중", busy.exception.detail)
            for _ in range(60):
                state = live.get(self.web_url()).json()
                if not state["job"]:
                    break
                time.sleep(0.05)
        self.assertEqual(calls, ["restore"])
        self.assertEqual((state["job"], state["jobError"], state["behind"]), (None, None, False))

    def test_failed_takeover_is_told_and_can_be_pressed_again(self):
        self.lock(self.a, "acquire")
        self.laptop_backup(self.a)
        with patch.object(ws, "_worker", AsyncMock(side_effect=HTTPException(503, "작업 서버에 연결할 수 없습니다."))):
            self.assertEqual(self.web.post(self.web_url("/takeover")).status_code, 503)
        self.assertEqual(self.web.get(self.web_url()).json()["jobError"], "작업 서버에 연결할 수 없습니다.")
        with patch.object(ws, "_worker", AsyncMock(return_value={"seq": 1})):
            again = self.web.post(self.web_url("/takeover")).json()
        self.assertEqual((again["behind"], again["jobError"]), (False, None))

    def test_web_handover_and_first_write_takes_lock(self):
        self.lock(self.a, "acquire")
        self.laptop_backup(self.a)
        self.lock(self.a, "release")
        with self.assertRaises(HTTPException) as behind:  # 비어 있어도 노트북 저장본이 더 새로우면 먼저 이어받기
            ws.web_write_guard(self.mid, SimpleUser())
        self.assertIn("이어받기", behind.exception.detail)
        with patch.object(ws, "_worker", AsyncMock(return_value={"seq": 1})):
            self.web.post(self.web_url("/takeover"))
        snap = {"base": "/srv", "files": {}, "library": [{"id": f"fpc-{self.mid}", "fpcMatchId": str(self.mid)}]}
        with patch.object(ws, "_worker", AsyncMock(return_value=snap)):
            done = self.web.post(self.web_url("/handover")).json()
        self.assertEqual((done["lock"], done["backup"]["seq"], done["server"]["seq"]), (None, 2, 2))
        ws.web_write_guard(self.mid, SimpleUser())  # 비어 있고 최신 → 웹이 맡는다
        self.assertEqual(self.web.get(self.web_url()).json()["lock"]["label"], "웹")
        self.assertEqual(self.lock(self.a, "acquire").status_code, 409)


class SimpleUser:
    id = "admin"
    name = "관리자"


if __name__ == "__main__":
    unittest.main()
