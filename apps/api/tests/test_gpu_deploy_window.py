"""배포 때 GPU 잠깐 켜기(12-09 승준) — 꺼져 있으면 켜서 확인하고, 끝나면 원래대로 끈다."""
import unittest
from datetime import timedelta

import test_match_write_access as fixture
from test_gpu_auto_onoff import Base, T0
from app import gpu_auto_stop as gas
from app import gpu_deploy_window as gdw
from app.models import AuditLog, HighlightJob


class Ctl:
    """제어 URL 흉내 — start 뒤 n 번째 status 에 running."""
    def __init__(self, state, boot_polls=2):
        self.state, self.boot, self.calls, self.polls = state, boot_polls, [], 0

    def __call__(self, action):
        self.calls.append(action)
        if action == "start":
            self.state = "pending"
        elif action == "stop":
            self.state = "stopping"
        elif action == "status" and self.state in ("pending", "stopping"):
            self.polls += 1
            if self.polls >= self.boot:
                self.state = "running" if self.state == "pending" else "stopped"
                self.polls = 0
        return {"state": self.state}


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


class DeployWindowTests(Base):
    def run_on(self, ctl, wait=480):
        clock = Clock()
        return gdw.ensure_on(ctl, session_factory=fixture.SessionLocal, sleep=clock.sleep, clock=clock,
                             wait_seconds=wait, log=lambda m: None)

    def audits(self, action):
        with fixture.SessionLocal() as db:
            return db.query(AuditLog).filter(AuditLog.action == action).count()

    def test_already_running_is_left_alone(self):
        ctl = Ctl("running")
        self.assertTrue(self.run_on(ctl))
        self.assertNotIn("start", ctl.calls)

    def test_stopped_is_started_then_restored(self):
        ctl = Ctl("stopped")
        self.assertFalse(self.run_on(ctl))
        self.assertEqual(ctl.calls.count("start"), 1)
        self.assertEqual(ctl.state, "running")
        self.assertEqual(self.audits("GPU_DEPLOY_START"), 1)
        result = gdw.restore(ctl, session_factory=fixture.SessionLocal, clock=lambda: T0 + timedelta(minutes=5),
                             log=lambda m: None, settings=self.settings)
        self.assertEqual(result, "stopped")
        self.assertEqual(ctl.calls.count("stop"), 1)
        self.assertEqual(self.audits("GPU_DEPLOY_STOP"), 1)
        with fixture.SessionLocal() as db:
            self.assertEqual(db.get(gas.GpuAutoStopState, gas.STATE_ID).last_state, "stopping")

    def test_stopping_waits_until_stopped_then_starts(self):
        ctl = Ctl("stopping", boot_polls=3)
        self.assertFalse(self.run_on(ctl))
        self.assertEqual(ctl.calls.count("start"), 1)
        self.assertEqual(ctl.state, "running")

    def test_never_running_raises(self):
        ctl = Ctl("stopped", boot_polls=10_000)
        with self.assertRaises(RuntimeError):
            self.run_on(ctl, wait=60)

    def test_restore_keeps_gpu_when_work_arrived(self):
        ctl = Ctl("running")
        with fixture.SessionLocal() as db:
            db.add(HighlightJob(id="job-gpu", status="queued", mode="ai", created_at=T0, updated_at=T0))
            db.commit()
        result = gdw.restore(ctl, session_factory=fixture.SessionLocal, clock=lambda: T0 + timedelta(minutes=1),
                             log=lambda m: None, settings=self.settings)
        self.assertEqual(result, "kept")
        self.assertNotIn("stop", ctl.calls)
        self.assertEqual(self.audits("GPU_DEPLOY_KEEP"), 1)

    def test_restore_keeps_gpu_when_courtside_work_screen_open(self):
        ctl = Ctl("running")
        self.screen(1, path="/kbl-grayzone/fpc-match.html")
        result = gdw.restore(ctl, session_factory=fixture.SessionLocal, clock=lambda: T0 + timedelta(minutes=2),
                             log=lambda m: None, settings=self.settings)
        self.assertEqual(result, "kept")

    def test_restore_when_not_running_does_nothing(self):
        ctl = Ctl("stopped")
        self.assertEqual(gdw.restore(ctl, session_factory=fixture.SessionLocal, log=lambda m: None,
                                     settings=self.settings), "not_running")
        self.assertEqual(ctl.calls, ["status"])


if __name__ == "__main__":
    unittest.main()
