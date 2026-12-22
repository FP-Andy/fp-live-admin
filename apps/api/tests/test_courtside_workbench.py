"""노트북 작업대 API(/api/courtside-agent/workbench·court·mesh) — 실제 앱 라우트·토큰, 임시 SQLite·저장소, 네트워크 차단.

증명하는 것
- 토큰 없이는 묶음·설정을 못 받는다, 세션 쿠키로도 못 받는다
- 묶음 정보는 코트사이드가 발행한 current.json 그대로, 파일은 해시 이름으로만(경로 고르기 불가)
- 노트북 GPU 설정엔 추적 계약 값만(T4 접속 정보 없음)
- 코트 대리 호출: 키는 서버에서만, 토큰당 10분 60회
- 메시 대리: 형식이 틀리면 거절, 맞으면 코트사이드 작업자 응답을 그대로 전달
- 노트북 앞단용 FPC 경기 읽기: 농구만, 토큰으로만, 팀·경기일·편집 권한, 활동 신호 기록
"""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

ROOT = tempfile.TemporaryDirectory(prefix="fpc-courtside-workbench-tests-")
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
from fastapi.testclient import TestClient
from app import main, auth, courtside_workbench as wb
from app.auth_security import fingerprint, hash_secret
from app.db import Base, SessionLocal, engine
from app.models import AdminAccount, AuthSession, CourtsidePresence, Match, User


@compiles(JSONB, "sqlite")
def jsonb(element, compiler, **kwargs):
    return "JSON"


class CourtsideWorkbenchTests(unittest.TestCase):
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
        with SessionLocal() as db:
            db.add(User(id="admin", name="관리자", role="SUPERADMIN"))
            db.flush()
            db.add(AdminAccount(login="admin", user_id="admin", password_hash=password, active=True))
            self.session = "v2_" + uuid4().hex
            db.add(AuthSession(token_hash=fingerprint(self.session), user_id="admin", role="SUPERADMIN",
                               credential_version=fingerprint(password), expires_at=datetime.utcnow() + timedelta(hours=1)))
            db.commit()
        self.cookie = TestClient(main.app)
        self.cookie.cookies.set(auth.COOKIE_NAME, self.session)
        token = self.cookie.post("/api/courtside-agent/tokens/self", json={"label": "맥북-1"}).json()["token"]
        self.agent = TestClient(main.app, headers={"Authorization": "Bearer " + token})
        wb._COURT_CALLS.clear()
        self.bundle = b"\x1f\x8b synthetic bundle"
        self.sha = "b" * 64
        folder = STORE / wb.BUNDLE_REL
        folder.mkdir(parents=True)
        (folder / f"{self.sha}.tar.gz").write_bytes(self.bundle)
        (folder / "current.json").write_text(json.dumps({
            "schema": "courtside-workbench-bundle/v1", "sha256": self.sha,
            "archiveSha256": hashlib.sha256(self.bundle).hexdigest(), "size": len(self.bundle), "files": 3,
            "publishedAt": "2026-12-14T00:00:00+00:00"}))
        (STORE / "runtime/kbl-cv/gpu.json").write_text(json.dumps({
            "host": "t4-private", "sshConfig": "/run/secrets/ssh_config", "instanceId": "i-123", "region": "ap-northeast-2",
            "workspace": "/home/ubuntu/w", "image": "repo/courtside@sha256:" + "c" * 64,
            "trackingCacheContract": {"detectorSha256": "d" * 64, "roleSha256": "e" * 64, "courtModel": "m/14", "settingsVersion": "v1"},
            "trackingCacheForNewCases": {"image": "repo/courtside@sha256:" + "c" * 64, "detectorSha256": "d" * 64, "roleSha256": "e" * 64,
                                         "courtModel": "m/14", "settingsVersion": "v1"}}))

    def test_fpc_match_reads_for_laptop_front(self):
        from uuid import UUID
        basketball, football = uuid4(), uuid4()
        with SessionLocal() as db:
            db.add(Match(id=basketball, name="[KBL] 시험홈 vs 시험원정", sport="BASKETBALL", metadata_json={"match_date": "2026-11-20"}))
            db.add(Match(id=football, name="[K3 | 1R] 홈FC vs 원정FC", sport="FOOTBALL", metadata_json={}))
            db.commit()
        self.assertEqual(TestClient(main.app).get("/api/courtside-agent/fpc/matches/page").status_code, 401)
        # 세션 쿠키로는 안 된다(노트북 토큰 전용).
        self.assertEqual(self.cookie.get("/api/courtside-agent/fpc/matches/page").status_code, 401)
        page = self.agent.get("/api/courtside-agent/fpc/matches/page", params={"sport": "FOOTBALL", "limit": 10})
        self.assertEqual(page.status_code, 200)
        self.assertEqual([row["id"] for row in page.json()["items"]], [str(basketball)])
        detail = self.agent.get(f"/api/courtside-agent/fpc/matches/{basketball}").json()
        self.assertEqual(detail["courtside"], {"canEdit": True, "role": "SUPERADMIN", "home": "시험홈", "away": "시험원정", "date": "2026-11-20"})
        self.assertEqual(self.agent.get(f"/api/courtside-agent/fpc/matches/{football}").status_code, 404)
        import time
        now = time.time() * 1000
        sent = self.agent.post(f"/api/courtside-agent/fpc/matches/{basketball}/presence",
                               content=json.dumps({"records": [{"endedAtMs": now, "attention": "active", "stage": "joints", "eventId": "review-7"}]}))
        self.assertEqual(sent.status_code, 200)
        people = self.agent.get(f"/api/courtside-agent/fpc/matches/{basketball}/presence").json()["people"]
        self.assertEqual([(p["name"], p["stage"], p["eventId"]) for p in people], [("관리자", "joints", "review-7")])
        with SessionLocal() as db:
            self.assertEqual(db.query(CourtsidePresence).filter_by(match_id=UUID(str(basketball))).count(), 1)

    def test_token_required(self):
        self.assertEqual(TestClient(main.app).get("/api/courtside-agent/workbench").status_code, 401)
        self.assertEqual(self.cookie.get("/api/courtside-agent/workbench").status_code, 401)
        self.assertEqual(self.cookie.get(f"/api/courtside-agent/workbench/bundle/{self.sha}.tar.gz").status_code, 401)

    def test_manifest_and_gpu_config_without_t4_access(self):
        res = self.agent.get("/api/courtside-agent/workbench")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["bundle"]["sha256"], self.sha)
        self.assertEqual(body["bundle"]["archiveSha256"], hashlib.sha256(self.bundle).hexdigest())
        self.assertEqual(set(body["gpu"]), {"transport", "image", "trackingCacheContract", "trackingCacheForNewCases"})
        self.assertEqual(body["gpu"]["transport"], "laptop")
        self.assertNotIn("t4-private", res.text)
        self.assertNotIn("i-123", res.text)

    def test_bundle_by_hash_only(self):
        res = self.agent.get(f"/api/courtside-agent/workbench/bundle/{self.sha}.tar.gz")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, self.bundle)
        self.assertEqual(self.agent.get(f"/api/courtside-agent/workbench/bundle/{'a' * 64}.tar.gz").status_code, 404)
        self.assertEqual(self.agent.get("/api/courtside-agent/workbench/bundle/..%2Fgpu.tar.gz").status_code, 404)

    def test_no_bundle_yet(self):
        (STORE / wb.BUNDLE_REL / "current.json").unlink()
        self.assertEqual(self.agent.get("/api/courtside-agent/workbench").status_code, 503)

    def test_court_proxy_key_stays_on_server_and_rate_limited(self):
        (STORE / "runtime/kbl-cv/roboflow.env").write_text("ROBOFLOW_API_KEY=server-only-key\n")
        seen = []

        def fake(key, image, confidence):
            seen.append(key)
            return {"predictions": []}
        with patch.object(wb, "call_roboflow", fake):
            self.assertEqual(self.agent.post("/api/courtside-agent/court", content=b"not-jpeg").status_code, 422)
            for _ in range(wb.COURT_CALLS_PER_WINDOW - 1):
                res = self.agent.post("/api/courtside-agent/court", content=b"\xff\xd8jpeg")
                self.assertEqual(res.status_code, 200)
            self.assertEqual(self.agent.post("/api/courtside-agent/court", content=b"\xff\xd8jpeg").status_code, 429)
        self.assertEqual(set(seen), {"server-only-key"})
        self.assertNotIn("server-only-key", res.text)

    def test_mesh_proxy_validates_then_forwards(self):
        bad = self.agent.post("/api/courtside-agent/mesh", json={"jobId": "x", "clipId": "c", "fitted": {}})
        self.assertEqual(bad.status_code, 400)
        extra = self.agent.post("/api/courtside-agent/mesh", json={"jobId": "a" * 24, "clipId": "case-review-1", "fitted": {}, "path": "/etc"})
        self.assertEqual(extra.status_code, 400)

        class Reply:
            status_code = 200
            def json(self):
                return {"row": {"meshSha256": "f" * 64}, "meshes": {"assets": {}}}
        calls = []

        async def post(url, content, headers):
            calls.append((url, json.loads(content), headers))
            return Reply()
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post = post
        with patch("app.courtside_bridge.config", return_value=(STORE, "http://127.0.0.1:4350")), \
                patch("app.courtside_bridge.client_options", return_value={}), \
                patch("app.courtside_bridge.check_store", AsyncMock()), \
                patch.object(wb.httpx, "AsyncClient", return_value=client):
            res = self.agent.post("/api/courtside-agent/mesh",
                                  json={"jobId": "a" * 24, "clipId": "case-review-1", "fitted": {"frames": []}})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["row"]["meshSha256"], "f" * 64)
        self.assertEqual(calls[0][0], "http://127.0.0.1:4350/api/internal/mesh-builds")
        self.assertEqual(calls[0][2]["Origin"], "http://127.0.0.1:4350")
        self.assertNotIn("Authorization", calls[0][2])


if __name__ == "__main__":
    unittest.main()
