"""노트북 GPU 작업자 API(/api/courtside-agent) — 실제 앱 라우트·인증, 임시 SQLite·저장소, 네트워크 차단.

증명하는 것
- 토큰 경계: 없음·위조·폐기·만료 401, 세션 쿠키로 작업자 경로 무효, 관리자만 발급
- 가져가기는 원자적: 한 작업은 한 노트북만, 코트사이드가 회수(T4)한 작업의 하트비트·결과는 409
- 노트북이 받는 파일은 작업 항목에 적힌 것뿐, 결과 tar 는 허용 목록·작업 ID·원본·작업 코드가 맞을 때만
- 코트 기준점 대리 호출: 키는 서버에서만, 작업당 횟수 제한
- 살아 있는 노트북 수(gpu_auto_stop 용)
"""
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import socket
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = tempfile.TemporaryDirectory(prefix="fpc-courtside-agent-tests-")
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
from app import main, auth, courtside_gpu_agent as agent
from app.auth_security import fingerprint, hash_secret
from app.db import Base, SessionLocal, engine
from app.models import AdminAccount, AuditLog, AuthSession, User


@compiles(JSONB, "sqlite")
def jsonb(element, compiler, **kwargs):
    return "JSON"


JOB = "a" * 24
Q = STORE / agent.QUEUE_REL


def result_tar(job=JOB, sha="f" * 64, code="c" * 64, extra=None, state="complete"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        files = {"gpu-result.json": json.dumps({"jobId": job, "inputSha256": sha, "workerCodeSha256": code, "state": state}).encode(),
                 **(extra or {})}
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class CourtsideGpuAgentTests(unittest.TestCase):
    def setUp(self):
        # 한 프로세스에서 다른 코트사이드 시험과 같이 돌아도 저장소·네트워크 막기가 새지 않게 시험마다 켜고 끈다.
        for guard in (NETWORK, patch.dict(os.environ, COURTSIDE_DATA_ROOT=str(STORE))):
            guard.start()
            self.addCleanup(guard.stop)
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        import shutil
        shutil.rmtree(STORE / "runtime", ignore_errors=True)
        shutil.rmtree(STORE / "outputs", ignore_errors=True)
        password = hash_secret("synthetic-test-only")
        self.sessions = {}
        with SessionLocal() as db:
            for name, role in (("admin", "SUPERADMIN"), ("op", "OPERATOR")):
                db.add(User(id=name, name={"admin": "관리자", "op": "김현장"}[name], role=role))
                db.flush()
                if role == "SUPERADMIN":
                    db.add(AdminAccount(login=name, user_id=name, password_hash=password, active=True))
                token = "v2_" + uuid4().hex
                db.add(AuthSession(token_hash=fingerprint(token), user_id=name, role=role,
                                   credential_version=fingerprint(password) if role == "SUPERADMIN" else "test",
                                   expires_at=datetime.utcnow() + timedelta(hours=1)))
                self.sessions[name] = token
            db.add(User(id="staff-1", name="박당직", role="STAFF"))
            db.commit()
        self.admin = TestClient(main.app)
        self.admin.cookies.set(auth.COOKIE_NAME, self.sessions["admin"])
        self.anon = TestClient(main.app)
        self.token = self.admin.post("/api/courtside-agent/tokens/self", json={"label": "맥북-1"}).json()["token"]
        out = STORE / "outputs/kbl-pose-frames" / JOB
        out.mkdir(parents=True)
        (out / "agent-request.json").write_text(json.dumps({"jobId": JOB}))
        (STORE / "outputs/media.mp4").write_bytes(b"video-bytes")
        (STORE / "runtime/kbl-cv/worker-code").mkdir(parents=True)
        (STORE / "runtime/kbl-cv/worker-code/c.tar.gz").write_bytes(b"code")
        self.publish(JOB)

    def tearDown(self):
        self.admin.close()
        self.anon.close()

    def publish(self, job):
        (Q / "queued").mkdir(parents=True, exist_ok=True)
        (Q / "queued" / f"{job}.json").write_text(json.dumps({
            "schema": "kbl-agent-job/v1", "jobId": job, "operation": "pose", "inputSha256": "f" * 64,
            "workerCodeSha256": "c" * 64, "output": f"outputs/kbl-pose-frames/{JOB}",
            "files": {"request": f"outputs/kbl-pose-frames/{JOB}/agent-request.json", "media": "outputs/media.mp4",
                      "code": "runtime/kbl-cv/worker-code/c.tar.gz"}}))

    def h(self, token=None):
        return {"Authorization": "Bearer " + (token or self.token)}

    def claim(self, token=None, **body):
        r = self.anon.post("/api/courtside-agent/poll", headers=self.h(token), json={"host": "mac", "device": "coreml", **body})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["job"]

    def test_token_boundary(self):
        self.assertEqual(self.anon.post("/api/courtside-agent/poll", json={}).status_code, 401)
        self.assertEqual(self.anon.post("/api/courtside-agent/poll", headers=self.h("fpccsg_forged"), json={}).status_code, 401)
        # 세션 쿠키만으로는 작업자 경로가 열리지 않는다
        self.assertEqual(self.admin.post("/api/courtside-agent/poll", json={}).status_code, 401)
        # 운영자 세션은 발급 못 함
        op = TestClient(main.app)
        op.cookies.set(auth.COOKIE_NAME, self.sessions["op"])
        self.assertIn(op.post("/api/courtside-agent/tokens/self", json={"label": "x"}).status_code, (401, 403))
        # 다른 에이전트 경로(FLA)에서 이 토큰은 무효
        self.assertEqual(self.anon.get("/api/agent/fla/me", headers=self.h()).status_code, 401)
        # 같은 노트북 이름으로 다시 로그인 → 이전 토큰 폐기
        again = self.admin.post("/api/courtside-agent/tokens/self", json={"label": "맥북-1"}).json()["token"]
        self.assertEqual(self.anon.get("/api/courtside-agent/me", headers=self.h()).status_code, 401)
        self.assertEqual(self.anon.get("/api/courtside-agent/me", headers=self.h(again)).json()["name"], "관리자")
        # 관리자가 직원에게 발급·폐기
        issued = self.admin.post("/api/admin/courtside-gpu-agent/tokens", json={"user_id": "staff-1", "label": "윈도우"}).json()
        self.assertEqual(self.anon.get("/api/courtside-agent/me", headers=self.h(issued["token"])).json()["name"], "박당직")
        self.admin.post(f"/api/admin/courtside-gpu-agent/tokens/{issued['id']}/revoke")
        self.assertEqual(self.anon.get("/api/courtside-agent/me", headers=self.h(issued["token"])).status_code, 401)
        with SessionLocal() as db:
            actions = {a.action for a in db.query(AuditLog).all()}
        self.assertIn("COURTSIDE_GPU_AGENT_TOKEN_ISSUED", actions)
        self.assertIn("COURTSIDE_GPU_AGENT_TOKEN_REVOKED", actions)

    def test_expired_token(self):
        with SessionLocal() as db:
            row = db.query(agent.CourtsideGpuAgentToken).first()
            row.expires_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        self.assertEqual(self.anon.post("/api/courtside-agent/poll", headers=self.h(), json={}).status_code, 401)

    def test_paused_laptop_does_not_claim_but_is_recorded(self):
        self.assertIsNone(self.claim(accepting=False))
        self.assertTrue((Q / "queued" / f"{JOB}.json").exists())
        self.assertEqual(agent.alive_agents(STORE), 0)
        self.assertIsNone(self.claim(operations=["tracking"]))  # 못 하는 작업은 안 가져감
        self.assertEqual(agent.alive_agents(STORE), 1)

    def test_one_job_one_laptop_and_files_from_entry_only(self):
        other = self.admin.post("/api/admin/courtside-gpu-agent/tokens", json={"user_id": "staff-1", "label": "윈도우"}).json()["token"]
        job = self.claim()
        self.assertEqual((job["jobId"], job["operation"]), (JOB, "pose"))
        self.assertIsNone(self.claim(other))
        self.assertTrue((Q / "claimed" / f"{JOB}.json").exists())
        claim = job["claimId"]
        media = self.anon.get(f"/api/courtside-agent/jobs/{JOB}/files/media", params={"claim": claim}, headers=self.h())
        self.assertEqual(media.content, b"video-bytes")
        self.assertEqual(self.anon.get(f"/api/courtside-agent/jobs/{JOB}/files/media", params={"claim": "0" * 32},
                                       headers=self.h()).status_code, 409)
        self.assertEqual(self.anon.get(f"/api/courtside-agent/jobs/{JOB}/files/..%2Fsecret", params={"claim": claim},
                                       headers=self.h()).status_code, 404)
        r = self.anon.post(f"/api/courtside-agent/jobs/{JOB}/heartbeat", headers=self.h(),
                           json={"claim_id": claim, "progress": {"phase": "관절 추정", "completed": 3, "total": 9, "unit": "명"}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(json.loads((Q / "meta" / f"{JOB}.beat.json").read_text())["progress"]["completed"], 3)

    def test_two_laptops_polling_at_once_keep_the_winners_claim(self):
        other = self.admin.post("/api/admin/courtside-gpu-agent/tokens", json={"user_id": "staff-1", "label": "윈도우"}).json()["token"]
        real, late = agent._read_json, []

        def read(path):   # 진 쪽이 대기 작업을 읽은 직후, 이긴 쪽이 먼저 가져간다
            value = real(path)
            if path.parent.name == "queued" and not late:
                late.append(None)
                late[0] = self.claim()
            return value

        with patch.object(agent, "_read_json", read):
            self.assertIsNone(self.claim(other))
        self.assertEqual(self.anon.post(f"/api/courtside-agent/jobs/{JOB}/heartbeat", headers=self.h(),
                                        json={"claim_id": late[0]["claimId"]}).status_code, 200)

    def test_heartbeat_keeps_busy_laptop_alive(self):
        """작업 중엔 poll 을 쉬므로 하트비트가 '살아 있음'을 갱신해야 다음 작업이 T4 로 새지 않는다(12-14 로컬 시험)."""
        claim = self.claim()["claimId"]
        rows = list((Q / "agents").glob("*.json"))
        self.assertEqual(len(rows), 1)
        row = json.loads(rows[0].read_text())
        row["lastSeenAt"] = "2000-01-01T00:00:00+00:00"
        rows[0].write_text(json.dumps(row))
        self.assertEqual(agent.alive_agents(STORE), 0)
        r = self.anon.post(f"/api/courtside-agent/jobs/{JOB}/heartbeat", headers=self.h(), json={"claim_id": claim})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(agent.alive_agents(STORE), 1)
        self.assertEqual(json.loads(rows[0].read_text())["busyJob"], JOB)

    def test_result_is_checked_and_finishes_job(self):
        claim = self.claim()["claimId"]
        url = f"/api/courtside-agent/jobs/{JOB}/result"
        bad = result_tar(extra={"../evil": b"x"})
        self.assertEqual(self.anon.post(url, params={"claim": claim}, headers=self.h(), content=bad).status_code, 422)
        self.assertEqual(self.anon.post(url, params={"claim": claim}, headers=self.h(), content=result_tar(sha="0" * 64)).status_code, 422)
        self.assertEqual(self.anon.post(url, params={"claim": claim}, headers=self.h(), content=result_tar(code="0" * 64)).status_code, 422)
        ok = self.anon.post(url, params={"claim": claim}, headers=self.h(),
                            content=result_tar(extra={"result.json": b"{}", "fitted.json": b"{}"}))
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertTrue((Q / "done" / f"{JOB}.json").exists())
        meta = json.loads((Q / "meta" / f"{JOB}.result.json").read_text())
        self.assertTrue((STORE / meta["resultFile"]).is_file())
        self.assertEqual(meta["resultFile"].rsplit("/", 1)[0], f"outputs/kbl-pose-frames/{JOB}")
        # 끝난 작업에 또 올리면 409
        self.assertEqual(self.anon.post(url, params={"claim": claim}, headers=self.h(), content=result_tar()).status_code, 409)

    def test_withdrawn_or_abandoned_job_rejects_late_laptop(self):
        claim = self.claim()["claimId"]
        os.rename(Q / "claimed" / f"{JOB}.json", Q / "abandoned" / f"{JOB}.json" if (Q / "abandoned").exists()
                  else (Q / "abandoned").mkdir() or Q / "abandoned" / f"{JOB}.json")
        r = self.anon.post(f"/api/courtside-agent/jobs/{JOB}/heartbeat", headers=self.h(), json={"claim_id": claim})
        self.assertEqual(r.status_code, 409)
        r = self.anon.post(f"/api/courtside-agent/jobs/{JOB}/result", params={"claim": claim}, headers=self.h(), content=result_tar())
        self.assertEqual(r.status_code, 409)
        self.assertFalse(any((STORE / "outputs/kbl-pose-frames" / JOB).glob("agent-result-*")))

    def test_release_hands_back_immediately(self):
        claim = self.claim()["claimId"]
        r = self.anon.post(f"/api/courtside-agent/jobs/{JOB}/release", headers=self.h(), json={"claim_id": claim, "progress": {"reason": "앱 종료"}})
        self.assertEqual(r.status_code, 200)
        self.assertTrue((Q / "abandoned" / f"{JOB}.json").exists())

    def test_court_proxy_keeps_key_on_server_and_is_limited(self):
        claim = self.claim()["claimId"]
        url = f"/api/courtside-agent/jobs/{JOB}/court"
        self.assertEqual(self.anon.post(url, params={"claim": claim}, headers=self.h(), content=b"\xff\xd8jpeg").status_code, 503)
        (STORE / "runtime/kbl-cv/roboflow.env").write_text("ROBOFLOW_API_KEY=server-only-key\n")
        seen = {}

        def fake(key, image, confidence):
            seen.update(key=key, confidence=confidence)
            return {"predictions": []}

        agent._COURT_CALLS.clear()
        with patch.object(agent, "call_roboflow", side_effect=fake):
            r = self.anon.post(url, params={"claim": claim, "confidence": 40}, headers=self.h(), content=b"\xff\xd8jpeg")
            self.assertEqual(r.json(), {"predictions": []})
            self.assertNotIn("server-only-key", r.text)
            self.assertEqual(seen, {"key": "server-only-key", "confidence": 40})
            self.assertEqual(self.anon.post(url, params={"claim": claim}, headers=self.h(), content=b"not-jpeg").status_code, 422)
            for _ in range(agent.COURT_CALLS_PER_JOB):
                last = self.anon.post(url, params={"claim": claim}, headers=self.h(), content=b"\xff\xd8jpeg")
            self.assertEqual(last.status_code, 429)

    def test_runtime_manifest_lists_only_allowed_models_with_hashes(self):
        (STORE / "runtime/kbl-pose").mkdir(parents=True)
        (STORE / "runtime/kbl-pose/rtmw3d-x.onnx").write_bytes(b"pose-model")
        (STORE / "runtime/kbl-cv/roboflow.env").write_text("ROBOFLOW_API_KEY=secret\n")
        rows = self.anon.get("/api/courtside-agent/runtime", headers=self.h()).json()["files"]
        self.assertEqual([r["name"] for r in rows], ["pose"])
        import hashlib
        self.assertEqual(rows[0]["sha256"], hashlib.sha256(b"pose-model").hexdigest())
        self.assertEqual(self.anon.get("/api/courtside-agent/runtime/files/pose", headers=self.h()).content, b"pose-model")
        self.assertEqual(self.anon.get("/api/courtside-agent/runtime/files/roboflow", headers=self.h()).status_code, 404)

    def test_alive_agents_counts_recent_accepting_only(self):
        self.claim(accepting=True)
        self.assertEqual(agent.alive_agents(STORE), 1)
        self.assertEqual(agent.alive_agents(STORE, datetime.utcnow() + timedelta(seconds=120)), 0)


if __name__ == "__main__":
    unittest.main()
