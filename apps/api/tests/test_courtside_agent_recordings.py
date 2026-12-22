"""노트북 광각 받기 API — 실제 앱 라우트·토큰, 임시 SQLite. S3 는 대역(네트워크 없음).

증명하는 것
- 목록은 조각 이름·시각·크기만 준다(스트림 키·S3 경로 없음), 작업 권한이 있는 농구 경기만
- 받기 주소는 그 경기 녹화에 실제로 있는 조각 하나에만, 짧은 시간만, 남이 작업 중이면 주지 않는다
- 웹 로그인 쿠키로는 열리지 않는다(노트북 토큰 전용)
"""
import json
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parents[1])]
import test_courtside_workbench_sync as sync_tests  # noqa: E402 — 같은 임시 앱·토큰 준비를 쓴다
from app import courtside_agent_recordings as rec  # noqa: E402

NAME = "take-00012-part-000140.mp4"


class FakeS3:
    size = 7_000_000

    def head_object(self, Bucket, Key):
        self.head = (Bucket, Key)
        if self.size is None:
            raise RuntimeError(f"secret path {Bucket}/{Key}")
        return {"ContentLength": self.size}

    def generate_presigned_url(self, name, Params, ExpiresIn):
        self.signed = (name, Params, ExpiresIn)
        return "https://s3.example/signed"


class AgentRecordingTests(unittest.TestCase):
    lock = sync_tests.WorkbenchSyncTests.lock

    def setUp(self):
        sync_tests.WorkbenchSyncTests.setUp(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sid = str(uuid4())
        folder = Path(tmp.name) / self.sid
        folder.mkdir()
        (folder / "state.json").write_text(json.dumps({
            "id": self.sid, "match_id": str(self.mid), "created_at": "2026-12-18T09:25:04+00:00", "stopped_at": "2026-12-18T12:01:00+00:00",
            "status": "saved", "interruptions": 1, "stream_key": "PRIVATE-STREAM-KEY",
            "parts": [{"name": NAME, "key": f"prelaunch/recordings/{self.mid}/{self.sid}/{NAME}", "bytes": 7_000_000,
                       "duration": 30.03, "saved_at": "2026-12-18T10:37:20+00:00"}]}))
        env = patch.dict(os.environ, {"COURTSIDE_ALLOW_RECORDING_RELAY": "1", "COURTSIDE_RECORDING_ROOT": tmp.name, "HIGHLIGHT_S3_BUCKET": "bucket"})
        env.start()
        self.addCleanup(env.stop)
        self.s3 = FakeS3()
        fake = patch.object(rec, "_s3", lambda: self.s3)
        fake.start()
        self.addCleanup(fake.stop)

    def link(self, client, name=NAME, sid=None, mid=None):
        return client.post(f"/api/courtside-agent/workbench/matches/{mid or self.mid}/recording-sessions/{sid or self.sid}/parts/{name}/link")

    def test_list_has_times_but_no_secrets(self):
        reply = self.a.get(f"{self.url}/recording-parts")
        self.assertEqual(reply.status_code, 200)
        row = reply.json()["recordings"][0]
        self.assertEqual((row["id"], row["interruptions"], row["stopped_at"]), (self.sid, 1, "2026-12-18T12:01:00+00:00"))
        self.assertEqual(row["parts"], [{"number": 1, "duration": 30.03, "sourcePartName": NAME, "first_frame_received_at": None,
                                         "saved_at": "2026-12-18T10:37:20+00:00", "bytes": 7_000_000}])
        self.assertNotIn("PRIVATE", reply.text)
        self.assertNotIn("prelaunch", reply.text)

    def test_link_is_one_short_lived_part(self):
        reply = self.link(self.a)
        self.assertEqual(reply.json(), {"sessionId": self.sid, "partName": NAME, "bytes": 7_000_000, "url": "https://s3.example/signed", "expiresInSeconds": 600})
        self.assertEqual(self.s3.signed, ("get_object", {"Bucket": "bucket", "Key": f"prelaunch/recordings/{self.mid}/{self.sid}/{NAME}"}, 600))
        self.assertEqual(self.link(self.a, "take-00012-part-000141.mp4").status_code, 404)  # 녹화에 없는 조각
        self.assertEqual(self.link(self.a, "state.json").status_code, 400)
        self.assertEqual(self.link(self.a, sid=uuid4()).status_code, 404)

    def test_refused_while_someone_else_is_working(self):
        self.lock(self.b, "acquire")
        busy = self.link(self.a)
        self.assertEqual((busy.status_code, busy.json()["detail"]["sync"]["lock"]["label"]), (409, "맥북-B"))
        self.assertEqual(self.link(self.b).status_code, 200)

    def test_permission_sport_and_login(self):
        for mid, client, code in ((self.owned, self.staff, 403), (self.football, self.a, 404), (uuid4(), self.a, 404)):
            self.assertEqual(self.link(client, mid=mid).status_code, code)
            self.assertEqual(client.get(f"/api/courtside-agent/workbench/matches/{mid}/recording-parts").status_code, code)
        self.assertEqual(self.link(self.web).status_code, 401)
        self.assertEqual(self.web.get(f"{self.url}/recording-parts").status_code, 401)

    def test_not_configured_and_storage_error_hide_details(self):
        self.s3.size = None
        failed = self.link(self.a)
        self.assertEqual(failed.status_code, 503)
        self.assertNotIn("bucket", failed.text)
        with patch.dict(os.environ, {"COURTSIDE_ALLOW_RECORDING_RELAY": "0"}):
            self.assertEqual(self.a.get(f"{self.url}/recording-parts").status_code, 503)
            self.assertEqual(self.link(self.a).status_code, 503)

    def test_real_signer_uses_the_bucket_region(self):
        with patch.dict(os.environ, {"HIGHLIGHT_S3_REGION": "ap-northeast-2", "AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "y"}):
            fresh = importlib.util.spec_from_file_location("app.rec_real", rec.__file__)
            module = importlib.util.module_from_spec(fresh)
            fresh.loader.exec_module(module)
            url = module._s3().generate_presigned_url("get_object", Params={"Bucket": "test-bucket", "Key": "k"}, ExpiresIn=600)
        self.assertTrue(url.startswith("https://test-bucket.s3.ap-northeast-2.amazonaws.com/k?"), url.split("?")[0])
        self.assertIn("X-Amz-Expires=600", url)


if __name__ == "__main__":
    unittest.main()
