"""앱 서버 사양 바꾸기 API: 가짜 Lambda(httpx MockTransport)로 안전 확인·권한·감사 로그를 고정한다.

실제 라우트(/api/admin/app-resize)·인증·DB 를 그대로 쓴다. 네트워크는 fixture 가 막아 둔다.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_match_write_access as fixture
from app import app_resize, main
from app.highlight_render_queue import HighlightRenderTask
from app.models import AuditLog, Event, Match, State
from app.scene_motion_queue import SceneMotionTask

REAL_CLIENT = httpx.Client
NORMAL, MATCHDAY = "m7i-flex.large", "c7i-flex.xlarge"


class FakeResizeLambda:
    def __init__(self, instance_type=NORMAL):
        self.type = instance_type
        self.in_progress = False
        self.calls = []

    def status(self):
        mode = "normal" if self.type == NORMAL else "matchday" if self.type == MATCHDAY else "other"
        return {"ok": True, "state": "running", "instance_id": "i-app", "instance_type": self.type, "mode": mode,
                "types": {"normal": NORMAL, "matchday": MATCHDAY}, "mode_since": None,
                "resize": {"state": "requested" if self.in_progress else "idle", "in_progress": self.in_progress}}

    def handler(self, request):
        assert request.headers.get("authorization") == "Bearer fake-token"
        body = json.loads(request.content or b"{}")
        self.calls.append(body["action"])
        if body["action"] == "status":
            return httpx.Response(200, json=self.status())
        target = MATCHDAY if body["action"] == "scale_up" else NORMAL
        if self.in_progress:
            return httpx.Response(409, json={**self.status(), "ok": False, "code": "in_progress", "detail": "이미 바꾸는 중"})
        self.in_progress = True
        data = self.status()
        data["resize"].update(target_type=target, request_id="req-1")
        return httpx.Response(202, json={**data, "accepted": True, "detail": "요청을 받았습니다."})


class AppResizeApiTests(unittest.TestCase):
    setUpClass = classmethod(fixture.MatchWriteAccess.setUpClass.__func__)
    tearDown = fixture.MatchWriteAccess.tearDown

    def setUp(self):
        fixture.MatchWriteAccess.setUp(self)
        self.fake = FakeResizeLambda()
        self.slack = []
        self.recordings = tempfile.TemporaryDirectory()
        self.addCleanup(self.recordings.cleanup)
        env = {"APP_RESIZE_CONTROL_URL": "https://fake-resize.test/", "APP_RESIZE_CONTROL_TOKEN": "fake-token",
               "APP_RESIZE_RECORDING_ROOT": self.recordings.name, "COURTSIDE_DATA_ROOT": ""}
        patches = [
            patch.dict(os.environ, env),
            patch.object(main.httpx, "Client",
                         lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(self.fake.handler), **kw)),
            patch.object(main, "_app_resize_running_streams", lambda: []),
            patch.object(main, "_app_resize_notify", self.slack.append),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.admin = self.clients["admin"]

    def post(self, action, **extra):
        return self.admin.post("/api/admin/app-resize", json={"action": action, **extra})

    def checks(self, response):
        return {item["key"]: item for item in response.json()["checks"]}

    def audits(self):
        with fixture.SessionLocal() as db:
            return db.query(AuditLog).filter_by(action="APP_RESIZE_REQUEST").all()

    def test_only_superadmin(self):
        self.assertEqual(self.clients["anonymous"].get("/api/admin/app-resize").status_code, 401)
        self.assertEqual(self.clients["owner"].get("/api/admin/app-resize").status_code, 403)
        self.assertEqual(self.clients["owner"].post("/api/admin/app-resize", json={"action": "scale_up"}).status_code, 403)
        self.assertEqual(self.fake.calls, [])

    def test_status_shows_mode_and_next_action(self):
        res = self.admin.get("/api/admin/app-resize")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual((body["app_resize"]["mode"], body["next_action"]), ("normal", "scale_up"))
        self.assertTrue(all(not item["blocked"] for item in body["checks"]), body["checks"])

    def test_not_configured_disables_without_calling(self):
        with patch.dict(os.environ, {"APP_RESIZE_CONTROL_URL": ""}):
            body = self.admin.get("/api/admin/app-resize").json()
            self.assertFalse(body["app_resize"]["configured"])
            res = self.post("scale_up")
        self.assertEqual(res.status_code, 409)
        self.assertFalse(res.json()["can_force"])
        self.assertEqual(self.fake.calls, [])

    def test_clean_scale_up_is_accepted_audited_and_notified(self):
        res = self.post("scale_up")
        self.assertEqual(res.status_code, 202, res.text)
        self.assertEqual(self.fake.calls, ["status", "scale_up"])
        [audit] = self.audits()
        self.assertEqual((audit.details["from_type"], audit.details["target_type"], audit.details["forced"]),
                         (NORMAL, MATCHDAY, False))
        self.assertEqual(len(self.slack), 1)
        history = self.admin.get("/api/admin/app-resize").json()["history"]
        self.assertEqual(history[0]["target_type"], MATCHDAY)

    def test_same_type_cannot_be_forced(self):
        res = self.post("scale_down", force=True, reason="그냥 해 보기")
        self.assertEqual(res.status_code, 409)
        self.assertFalse(res.json()["can_force"])
        self.assertTrue(self.checks(res)["server_type"]["blocked"])
        self.assertNotIn("scale_down", self.fake.calls)
        self.assertEqual(self.audits(), [])

    def test_in_progress_is_rejected(self):
        self.fake.in_progress = True
        res = self.post("scale_up", force=True, reason="두 번 누름")
        self.assertEqual(res.status_code, 409)
        self.assertIn("바꾸는 중", res.json()["detail"])
        self.assertNotIn("scale_up", self.fake.calls)

    def test_running_clock_blocks_then_force_with_reason_passes(self):
        with fixture.SessionLocal() as db:
            db.add(State(id=uuid4(), match_id=self.mid, clock_ms=60000, running=True,
                         created_at=datetime.utcnow() - timedelta(minutes=30)))
            db.commit()
        res = self.post("scale_up")
        self.assertEqual(res.status_code, 409)
        self.assertTrue(res.json()["can_force"])
        live = self.checks(res)["live_match"]
        self.assertTrue(live["blocked"])
        self.assertIn("Synthetic match", live["items"])
        self.assertNotIn("scale_up", self.fake.calls)

        self.assertEqual(self.post("scale_up", force=True).status_code, 400, "이유 없이 강행 불가")
        res = self.post("scale_up", force=True, reason="경기 직전 증설, 운영자 확인함")
        self.assertEqual(res.status_code, 202, res.text)
        [audit] = self.audits()
        self.assertTrue(audit.details["forced"])
        self.assertEqual(audit.details["reason"], "경기 직전 증설, 운영자 확인함")
        self.assertEqual([item["key"] for item in audit.details["blocked"]], ["live_match"])
        self.assertIn("그래도 진행", self.slack[0])

    def test_recent_input_blocks_but_stopped_old_clock_does_not(self):
        with fixture.SessionLocal() as db:
            db.add(State(id=uuid4(), match_id=self.mid, clock_ms=60000, running=True,
                         created_at=datetime.utcnow() - timedelta(hours=8)))  # 끄는 걸 잊은 오래된 시계
            db.commit()
        self.assertEqual(self.post("scale_up").status_code, 202)
        self.fake.in_progress = False
        self.fake.type = MATCHDAY
        with fixture.SessionLocal() as db:
            db.add(Event(id=uuid4(), match_id=self.other, type="XG", clock_ms=1000, team="HOME",
                         created_at=datetime.utcnow() - timedelta(minutes=3)))
            db.commit()
        res = self.post("scale_down")
        self.assertEqual(res.status_code, 409)
        self.assertIn("Other match", self.checks(res)["live_match"]["items"])

    def test_archived_match_is_ignored(self):
        with fixture.SessionLocal() as db:
            db.get(Match, self.mid).archived = True
            db.add(State(id=uuid4(), match_id=self.mid, clock_ms=1, running=True, created_at=datetime.utcnow()))
            db.commit()
        self.assertEqual(self.post("scale_up").status_code, 202)

    def test_basketball_running_timer_blocks(self):
        with fixture.SessionLocal() as db:
            db.add(Match(id=uuid4(), name="농구 경기", sport="BASKETBALL", metadata_json={"basketball_fla": {
                "timer": {"running": True}, "updated_at": (datetime.utcnow() - timedelta(minutes=40)).isoformat()}}))
            db.commit()
        res = self.post("scale_up")
        self.assertEqual(res.status_code, 409)
        self.assertIn("농구 경기", self.checks(res)["live_match"]["items"])

    def test_streams_recordings_renders_scenes_block(self):
        with patch.object(main, "_app_resize_running_streams", lambda: ["m-1"]):
            self.assertTrue(self.checks(self.post("scale_up"))["stream"]["blocked"])
        session = Path(self.recordings.name) / str(uuid4())
        session.mkdir()
        (session / "state.json").write_text(json.dumps({"match_id": "m-rec", "desired": True, "status": "recording"}))
        self.assertTrue(self.checks(self.post("scale_up"))["recording"]["blocked"])
        (session / "state.json").write_text(json.dumps({"match_id": "m-rec", "desired": False, "status": "saved"}))
        with fixture.SessionLocal() as db:
            db.add(HighlightRenderTask(job_id="job-1", kind="manual", status="running"))
            db.add(SceneMotionTask(fingerprint="f" * 64, bucket="b", object_key="k", scene_data={}, status="queued"))
            db.commit()
        res = self.post("scale_up")
        checks = self.checks(res)
        self.assertEqual(res.status_code, 409)
        self.assertFalse(checks["recording"]["blocked"])
        self.assertTrue(checks["highlight_render"]["blocked"])
        self.assertTrue(checks["scene_motion"]["blocked"])
        self.assertNotIn("scale_up", self.fake.calls)

    def test_unknown_recording_state_blocks_as_unknown(self):
        with patch.dict(os.environ, {"APP_RESIZE_RECORDING_ROOT": "/nonexistent-fpc-recordings"}):
            res = self.post("scale_up")
        check = self.checks(res)["recording"]
        self.assertTrue(check["blocked"] and check["unknown"])
        self.assertTrue(res.json()["can_force"])

    def test_courtside_active_job_blocks_and_old_or_finished_jobs_do_not(self):
        with tempfile.TemporaryDirectory() as root:
            jobs = Path(root) / "outputs" / "kbl-report-jobs"
            (jobs / "a").mkdir(parents=True)
            (jobs / "a" / "status.json").write_text(json.dumps({"state": "complete"}))
            (jobs / "b").mkdir()
            old = jobs / "b" / "status.json"
            old.write_text(json.dumps({"state": "running"}))
            stale = (datetime.now() - timedelta(hours=7)).timestamp()
            os.utime(old, (stale, stale))
            with patch.dict(os.environ, {"COURTSIDE_DATA_ROOT": root}):
                self.assertFalse(self.checks(self.post("scale_up"))["courtside"]["blocked"])
                self.fake.in_progress = False
                self.fake.type = MATCHDAY
                (jobs / "c").mkdir()
                (jobs / "c" / "status.json").write_text(json.dumps({"state": "running"}))
                res = self.post("scale_down")
        check = self.checks(res)["courtside"]
        self.assertTrue(check["blocked"])
        self.assertEqual(check["items"], ["kbl-report-jobs/c"])

    def test_lambda_failure_is_reported_and_not_audited(self):
        def broken(request):
            body = json.loads(request.content)
            if body["action"] == "status":
                return httpx.Response(200, json=self.fake.status())
            return httpx.Response(500, json={"ok": False, "detail": "boom"})

        with patch.object(main.httpx, "Client", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(broken), **kw)):
            res = self.post("scale_up")
        self.assertEqual(res.status_code, 502)
        self.assertEqual(self.audits(), [])

    def test_invalid_action(self):
        self.assertEqual(self.post("reboot").status_code, 400)


if __name__ == "__main__":
    unittest.main()
