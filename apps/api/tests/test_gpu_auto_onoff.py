"""GPU 자동 켜고 끄기 1단계(+화면 안내·슬랙 DM): 가짜 제어 Lambda + 가짜 슬랙 + 고정 시각.

test_gpu_auto_stop 과 같은 방식(실제 main._highlight_worker_control_request 경유, 네트워크 차단).
코트사이드 작업 파일은 임시 폴더에 운영과 같은 모양(transport.json)으로 만든다.
"""
import hashlib
import hmac
import json
import multiprocessing
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_match_write_access as fixture
from test_gpu_auto_stop import FakeLambda, REAL_CLIENT
from app import gpu_auto_stop as gas
from app import gpu_slack
from app import main
from app.models import AuditLog, BroadcastOverlayProject, CourtsideEditor, CourtsidePresence, HighlightJob, Match, User

T0 = datetime(2026, 12, 3, 5, 0)  # 14:00 KST (낮)


def iso(at: datetime) -> str:
    return at.replace(tzinfo=timezone.utc).isoformat()


class FakeSlack:
    def __init__(self):
        self.posts = []
        self.replies = []

    def handler(self, request):
        url = str(request.url)
        body = json.loads(request.content or b"{}")
        if url.startswith(gpu_slack.SLACK_API):
            assert request.headers.get("authorization") == "Bearer xoxb-fake"
            self.posts.append(body)
            return httpx.Response(200, json={"ok": True, "ts": "1.2"})
        self.replies.append((url, body))
        return httpx.Response(200, text="ok")


class Base(unittest.TestCase):
    setUpClass = classmethod(fixture.MatchWriteAccess.setUpClass.__func__)
    tearDown = fixture.MatchWriteAccess.tearDown

    def setUp(self):
        fixture.MatchWriteAccess.setUp(self)
        self.tmp = tempfile.TemporaryDirectory(prefix="fpc-courtside-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "outputs").mkdir()
        self.fake = FakeLambda()
        self.notices = []
        self.dms = []
        self.settings = gas.Settings(enabled=True, idle_minutes=30, check_seconds=60, stale_hours=12,
                                     observation_gap_minutes=20, slack_webhook_url="", grace_minutes=5,
                                     courtside_root=str(self.root))
        for item in (
            patch.object(main, "HIGHLIGHT_WORKER_CONTROL_URL", "https://fake-lambda.test/"),
            patch.object(main, "HIGHLIGHT_WORKER_CONTROL_TOKEN", "fake-token"),
            patch.object(main.httpx, "Client",
                         lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(self.fake.handler), **kw)),
        ):
            item.start()
            self.addCleanup(item.stop)

    # ── 도우미 ──
    def at(self, minute):
        return T0 + timedelta(minutes=minute)

    def tick(self, minute, direct=None):
        with fixture.SessionLocal() as db:
            return gas.run_tick(db, now=self.at(minute), settings=self.settings,
                                control=main._highlight_worker_control_request,
                                fpa_queue=lambda: None, notify=self.notices.append, direct=direct)

    def every(self, start, end, step=1, direct=None):
        return [self.tick(m, direct) for m in range(start, end + 1, step)]

    def transport(self, name, state, minute, folder="kbl-pose-frames"):
        path = self.root / "outputs" / folder / name
        path.mkdir(parents=True, exist_ok=True)
        stamp = iso(self.at(minute))
        (path / "transport.json").write_text(json.dumps({
            "schema": "kbl-gpu-transport/v2", "state": state, "jobId": name,
            "createdAt": stamp, "dispatchedAt": stamp, "lastSeenAt": stamp,
            "wakeRequestedAt": stamp if state == "preparing" else None}))
        return path

    def screen(self, minute, surface="courtside", path="/kbl-grayzone/fpc-match.html", user="owner", match=None):
        with fixture.SessionLocal() as db:
            gas.record_screen_activity(db, self.at(minute), self.settings, user, surface=surface, path=path,
                                       match_id=match, last_input_ms=self.at(minute).replace(tzinfo=timezone.utc).timestamp() * 1000)
            db.commit()

    def presence(self, minute, user="owner", match=None):
        with fixture.SessionLocal() as db:
            db.merge(CourtsidePresence(match_id=match or self.mid, user_id=user, stage="frame", event_id=None,
                                       updated_at=self.at(minute)))
            db.commit()

    def state(self):
        with fixture.SessionLocal() as db:
            return db.get(gas.GpuAutoStopState, gas.STATE_ID)

    def audits(self, action):
        with fixture.SessionLocal() as db:
            return db.query(AuditLog).filter_by(action=action).count()


class CourtsideWorkTests(Base):
    def test_courtside_transport_running_keeps_gpu_on(self):
        # T4 작업이 40분 동안 폴링 중(lastSeenAt 갱신) — 사람 조작 없어도 안 끈다.
        for minute in range(0, 41):
            self.transport("job1", "running", minute)
            result = self.tick(minute)
        self.assertEqual(result.decision, "busy")
        self.assertEqual(self.fake.count("stop"), 0)
        # 작업이 끝나면 그때부터 30분을 센다.
        self.transport("job1", "complete", 40)
        self.every(41, 69)
        self.assertEqual(self.fake.count("stop"), 0)
        self.assertEqual(self.tick(70).decision, "warned")
        self.assertTrue(self.tick(75).stopped)

    def test_interrupted_and_abandoned_transports_do_not_keep_gpu_on(self):
        self.transport("cut", "interrupted", 0)
        self.transport("old", "running", -11)       # lastSeenAt 11분 멈춤 → 버려짐
        self.transport("prep", "preparing", -31, folder="kbl-cases/case1/gpu-jobs")  # 업로드 30분 넘게 멈춤
        result = self.tick(0)
        self.assertEqual(result.decision, "idle_waiting")
        self.assertEqual(result.work["courtside_abandoned"], 2)
        self.every(1, 29)
        self.assertEqual(self.tick(30).decision, "warned")
        self.assertTrue(self.tick(35).stopped)

    def test_preparing_upload_counts_for_30_minutes(self):
        self.transport("prep", "preparing", 0, folder="kbl-cases/case1/gpu-jobs")
        self.assertEqual(self.tick(29).decision, "busy")

    def test_held_transport_lock_keeps_gpu_on(self):
        folder = self.transport("locked", "complete", -600)
        lock = folder / "transport.lock"
        lock.touch()
        ready, release = multiprocessing.Event(), multiprocessing.Event()
        holder = multiprocessing.Process(target=_hold_lock, args=(str(lock), ready, release))
        holder.start()
        self.addCleanup(holder.join, 5)
        self.addCleanup(release.set)
        self.assertTrue(ready.wait(5))
        work = gas.collect_courtside_work(str(self.root), self.at(0), self.settings)
        if sys.platform.startswith("linux"):
            self.assertEqual(work.locked, 1)
            self.assertTrue(work.busy)
        release.set()
        holder.join(5)
        self.assertEqual(gas.collect_courtside_work(str(self.root), self.at(0), self.settings).locked, 0)


def _hold_lock(path, ready, release):
    import fcntl
    with open(path, "a") as handle:
        fcntl.lockf(handle, fcntl.LOCK_EX)
        ready.set()
        release.wait(10)


class ScreenTests(Base):
    """화면 조작으로 켜 두는 옛 방식(GPU_SCREEN_KEEPS_ON=1). 기본은 꺼짐 — 아래 HoldAndWorkOnlyTests."""

    def setUp(self):
        super().setUp()
        self.settings = gas.Settings(**{**self.settings.__dict__, "screen_keeps_on": True})

    def test_courtside_screen_activity_alone_keeps_gpu_on(self):
        self.tick(0)
        for minute in range(0, 60, 10):
            self.screen(minute)
            self.every(minute + 1, minute + 10)
        self.assertEqual(self.fake.count("stop"), 0)
        self.assertEqual(self.tick(79).decision, "idle_waiting")  # 마지막 조작 50분 + 30 = 80
        self.assertEqual(self.tick(80).decision, "warned")

    def test_console_activity_counts_only_on_gpu_pages(self):
        self.screen(20, surface="console", path="/admin/futsal/match/abc")
        self.every(0, 29)
        self.assertEqual(self.tick(30).decision, "warned")
        self.screen(31, surface="console", path="/admin/highlight/process")
        self.assertEqual(self.tick(32).decision, "warn_cancelled")

    def test_hidden_tab_old_value_does_not_overwrite_newer(self):
        self.screen(20)
        with fixture.SessionLocal() as db:
            gas.record_screen_activity(db, self.at(25), self.settings, "owner", surface="courtside", path="/x",
                                       match_id=None, last_input_ms=self.at(5).replace(tzinfo=timezone.utc).timestamp() * 1000)
            db.commit()
            row = db.get(gas.GpuScreenActivity, ("owner", "courtside"))
            self.assertEqual(row.last_input_at, self.at(20))


class WarnStopTests(Base):
    def test_warning_then_activity_cancels_then_stop_once_with_two_notices(self):
        self.settings = gas.Settings(**{**self.settings.__dict__, "screen_keeps_on": True})
        self.every(0, 29)
        self.assertEqual(self.tick(30).decision, "warned")
        self.assertEqual(self.tick(32).decision, "warning")
        self.screen(33)  # 예고 중 화면 조작
        self.assertEqual(self.tick(34).decision, "warn_cancelled")
        self.assertIsNone(self.state().warned_at)
        self.every(35, 62)
        self.assertEqual(self.tick(63).decision, "warned")
        self.every(64, 67)
        self.assertEqual(self.fake.count("stop"), 0)
        self.assertTrue(self.tick(68).stopped)
        self.every(69, 75)
        self.assertEqual(self.fake.count("stop"), 1)
        self.assertEqual(len(self.notices), 3)  # 예고, 예고, 꺼짐 — 꺼진 뒤 반복 없음
        self.assertIn("5분 뒤 끕니다", self.notices[1])
        self.assertIn("GPU를 껐습니다", self.notices[2])

    def test_warning_and_clock_survive_api_restart(self):
        self.every(0, 30)
        # API 재시작: 프로세스 메모리 없음, 같은 DB 로 2분 공백 뒤 다시 시작.
        with fixture.SessionLocal() as db:
            payload = gas.notice_payload(db, self.at(32), self.settings)
        self.assertEqual(payload["phase"], "warning")
        self.assertEqual(payload["stopInSeconds"], 180)
        self.assertEqual(self.tick(32).decision, "warning")
        self.assertTrue(self.tick(35).stopped)
        self.assertEqual(self.fake.count("stop"), 1)

    def test_progress_fields_for_stopping_and_starting(self):
        self.every(0, 30)
        self.assertTrue(self.tick(35).stopped)
        with fixture.SessionLocal() as db:
            payload = gas.notice_payload(db, self.at(37), self.settings)
        self.assertEqual(payload["phase"], "stopping")
        self.assertEqual(payload["expectedSeconds"], gas.STOP_EXPECTED_SECONDS)
        self.assertEqual(payload["phaseStartedAt"], self.at(35).isoformat() + "Z")
        self.assertEqual(payload["serverNow"], self.at(37).isoformat() + "Z")
        with fixture.SessionLocal() as db:
            gas.note_manual_start(db, self.at(50))
            state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
            state.last_state = "pending"
            db.commit()
            payload = gas.notice_payload(db, self.at(50), self.settings)
        self.assertEqual(payload["phase"], "starting")
        self.assertEqual(payload["expectedSeconds"], gas.START_EXPECTED_SECONDS)
        self.assertEqual(payload["phaseStartedAt"], self.at(50).isoformat() + "Z")
        with fixture.SessionLocal() as db:
            state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
            state.last_state = "running"
            db.commit()
            payload = gas.notice_payload(db, self.at(52), self.settings)
        self.assertIsNone(payload["expectedSeconds"])  # 평소엔 막대 없음

    def test_min_on_after_start(self):
        self.settings = gas.Settings(**{**self.settings.__dict__, "idle_minutes": 10})
        self.fake.state = "stopped"
        self.transport("pose", "preparing", 0)
        self.assertTrue(self.tick(0).started)
        self.transport("pose", "complete", 0)
        self.fake.state = "running"
        self.every(1, 14)
        self.assertEqual(self.tick(14).decision, "min_on_hold")
        self.assertEqual(self.tick(15).decision, "warned")

    def test_keep_using_api_cancels_warning_for_any_logged_in_user(self):
        self.every(0, 30)
        operator = self.clients["owner"]
        status = operator.get("/api/gpu-notice/status")
        self.assertEqual(status.status_code, 200, status.text)
        body = status.json()
        self.assertNotIn("instance_id", json.dumps(body))
        self.assertEqual(self.clients["anonymous"].get("/api/gpu-notice/status").status_code, 401)
        self.assertEqual(self.clients["anonymous"].post("/api/gpu-notice/keep-using").status_code, 401)
        response = operator.post("/api/gpu-notice/keep-using")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(self.state().warned_at)
        self.assertEqual(self.audits("GPU_AUTO_STOP_KEEP_USING"), 1)

    def test_activity_api_validates_input(self):
        client = self.clients["owner"]
        now_ms = time.time() * 1000
        self.assertEqual(client.post("/api/gpu-notice/activity", json={"surface": "x", "lastInputAt": now_ms}).status_code, 400)
        self.assertEqual(client.post("/api/gpu-notice/activity", json={"surface": "console", "lastInputAt": "1"}).status_code, 400)
        self.assertEqual(self.clients["anonymous"].post("/api/gpu-notice/activity",
                                                        json={"surface": "console", "lastInputAt": now_ms}).status_code, 401)
        ok = client.post("/api/gpu-notice/activity", json={"surface": "courtside", "path": "/kbl-grayzone/fpc-match.html",
                                                          "matchId": str(self.mid), "lastInputAt": now_ms + 60_000})
        self.assertEqual(ok.status_code, 200, ok.text)
        with fixture.SessionLocal() as db:
            row = db.get(gas.GpuScreenActivity, ("owner", "courtside"))
            self.assertTrue(row.counts)
            self.assertLessEqual(row.last_input_at, datetime.utcnow())  # 미래 시각은 지금으로 자른다
            self.assertEqual(row.match_id, str(self.mid))


class AutoStartTests(Base):
    def test_screen_and_presence_while_off_do_not_start(self):
        self.fake.state = "stopped"
        self.every(0, 5)
        self.assertEqual(self.fake.count("start"), 0)
        self.presence(6)
        self.screen(6)
        self.every(6, 10)
        self.assertEqual(self.fake.count("start"), 0)
        self.assertEqual(self.audits("HIGHLIGHT_WORKER_EC2_AUTO_START"), 0)

    def test_courtside_work_and_queued_fhl_job_start(self):
        self.fake.state = "stopped"
        self.transport("pose", "preparing", 3)
        first = self.tick(3)
        self.assertTrue(first.started)
        self.assertEqual(first.reason, gas.REASON_COURTSIDE_WORK)
        self.fake.state = "stopped"
        self.transport("pose", "complete", 4)
        with fixture.SessionLocal() as db:
            db.add(HighlightJob(id=uuid4().hex, status="queued", mode="ai", created_at=self.at(20), updated_at=self.at(20)))
            db.commit()
        result = self.tick(20)
        self.assertTrue(result.started)
        self.assertEqual(result.reason, gas.REASON_GPU_WORK)

    def test_console_screen_and_old_presence_do_not_start(self):
        self.fake.state = "stopped"
        self.presence(-10)  # 3분보다 오래된 조작
        self.screen(0, surface="console", path="/admin/highlight")
        self.every(0, 5)
        self.assertEqual(self.fake.count("start"), 0)

    def test_courtside_work_during_stopping_starts_after_stop(self):
        self.every(0, 35)
        self.assertEqual(self.fake.count("stop"), 1)  # 이제 stopping
        self.transport("pose", "preparing", 36)
        self.assertEqual(self.tick(36).decision, "start_after_stop")
        self.transport("pose", "preparing", 40)
        self.assertEqual(self.tick(40).decision, "start_after_stop")
        self.assertEqual(self.fake.count("start"), 0)
        self.fake.state = "stopped"
        self.transport("pose", "preparing", 43)  # 작업자가 대기하는 동안 요청 갱신
        result = self.tick(43)
        self.assertTrue(result.started)
        self.assertEqual(self.fake.count("start"), 1)

    def test_manual_stop_holds_auto_start_for_10_minutes(self):
        response = self.clients["admin"].post("/api/admin/ec2/highlight-worker-stop")
        self.assertEqual(response.status_code, 200, response.text)
        with fixture.SessionLocal() as db:
            state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
            state.last_manual_stop_at = self.at(0)
            db.commit()
        self.fake.state = "stopped"
        for minute in range(1, 10):
            self.transport("pose", "preparing", minute)
            self.assertEqual(self.tick(minute).decision, "manual_hold")
        self.assertEqual(self.fake.count("start"), 0)
        self.transport("pose", "preparing", 10)
        self.assertTrue(self.tick(10).started)

    def test_old_presence_pending_and_interrupted_job_do_not_start(self):
        self.fake.state = "stopped"
        self.transport("pose", "interrupted", 0)
        self.tick(0)
        with fixture.SessionLocal() as db:
            state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
            state.start_pending_reason = gas.REASON_PRESENCE
            db.commit()
        self.screen(1)
        self.assertFalse(self.tick(1).started)
        self.assertIsNone(self.state().start_pending_reason)

    def test_abandoned_preparing_request_does_not_start(self):
        self.fake.state = "stopped"
        self.transport("abandoned", "preparing", -3)
        self.assertFalse(self.tick(0).started)
        self.assertEqual(self.fake.count("start"), 0)

    def test_cancelled_request_during_stopping_does_not_restart(self):
        self.fake.state = "stopping"
        self.transport("pose", "preparing", 0)
        self.assertEqual(self.tick(0).decision, "start_after_stop")
        self.transport("pose", "interrupted", 1)
        self.fake.state = "stopped"
        self.assertFalse(self.tick(1).started)
        self.assertIsNone(self.state().start_pending_reason)


class ManualStopGuardTests(Base):
    def stop(self, confirm=False):
        with patch.dict(os.environ, {"COURTSIDE_DATA_ROOT": str(self.root)}):
            return self.clients["admin"].post("/api/admin/ec2/highlight-worker-stop"
                                              + ("?confirm_live_action=true" if confirm else ""))

    def test_courtside_or_overlay_work_requires_confirmation(self):
        now = datetime.utcnow()
        path = self.root / "outputs/kbl-pose-frames/live"
        path.mkdir(parents=True)
        (path / "transport.json").write_text(json.dumps({"state": "running", "lastSeenAt": iso(now)}))
        response = self.stop()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("코트사이드 작업", response.json()["detail"])
        self.assertEqual(self.fake.count("stop"), 0)
        self.assertEqual(self.stop(confirm=True).status_code, 200)
        self.assertEqual(self.fake.count("stop"), 1)

        (path / "transport.json").write_text(json.dumps({"state": "interrupted", "lastSeenAt": iso(now)}))
        with fixture.SessionLocal() as db:
            db.add(BroadcastOverlayProject(match_id=self.mid, status="rendering", overlay_items=[], created_at=now, updated_at=now))
            db.commit()
        response = self.stop()
        self.assertEqual(response.status_code, 409)
        self.assertIn("방송 그래픽", response.json()["detail"])

    def test_no_work_stops_without_confirmation(self):
        self.transport("cut", "interrupted", 0)
        self.assertEqual(self.stop().status_code, 200)


class SchemaTests(Base):
    def test_ensure_schema_adds_new_columns_to_existing_table(self):
        from sqlalchemy import inspect, text
        engine = fixture.engine
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE gpu_auto_stop_state"))
            connection.execute(text("CREATE TABLE gpu_auto_stop_state (id VARCHAR PRIMARY KEY, last_state VARCHAR, "
                                    "last_activity_at TIMESTAMP, running_since TIMESTAMP, last_checked_at TIMESTAMP, "
                                    "last_stop_requested_at TIMESTAMP, fpa_unreachable_since TIMESTAMP, skip_date VARCHAR, "
                                    "skip_by VARCHAR, last_decision TEXT, last_error TEXT, updated_at TIMESTAMP)"))
            connection.execute(text("INSERT INTO gpu_auto_stop_state (id, last_state) VALUES ('fhl-gpu', 'stopping')"))
        added = gas.ensure_schema(engine)
        self.assertEqual(len(added), len(gas.NEW_COLUMNS))
        columns = {c["name"] for c in inspect(engine).get_columns("gpu_auto_stop_state")}
        self.assertTrue(set(gas.NEW_COLUMNS) <= columns)
        self.assertEqual(gas.ensure_schema(engine), [])  # 두 번째는 아무것도 안 함
        self.assertEqual(self.state().last_state, "stopping")


class HoldAndWorkOnlyTests(Base):
    """기본(12-02): 화면을 보고만 있으면 켜 두지 않는다. GPU 작업·[계속 사용]·자동 종료 잠시 끄기로만 이어 간다."""

    def test_screen_activity_alone_does_not_keep_gpu_on(self):
        self.tick(0)
        for minute in range(0, 25, 5):
            self.screen(minute)
            self.every(minute + 1, minute + 5)
        self.screen(27)
        self.every(26, 29)
        self.assertEqual(self.tick(30).decision, "warned")       # 화면은 계속 썼지만 GPU 작업이 없었음
        self.screen(31)
        self.assertEqual(self.tick(32).decision, "warning")      # 화면 조작으로는 예고가 풀리지 않음
        self.assertTrue(self.tick(35).stopped)

    def test_courtside_page_counts(self):
        # 12-09 승준: 코트사이드 목록·리포트 보기 화면은 켜 두기에도 세지 않는다(켜기는 #339 부터 실제 작업만).
        self.assertFalse(gas.courtside_page_counts("/kbl-grayzone/fpc-library.html"))
        self.assertFalse(gas.courtside_page_counts("/x/bridge/report-review.html?id=1"))
        for path in ("/kbl-grayzone/fpc-match.html", "/kbl-grayzone/pose-review.html", "/kbl-grayzone/fpc-intake.html",
                     "/kbl-grayzone/workflow.html", "/kbl-grayzone/reconstruction.html", "/x", None):
            self.assertTrue(gas.courtside_page_counts(path), path)

    def test_screen_activity_does_not_start_gpu_when_off(self):
        self.fake.state = "stopped"
        self.tick(0)
        self.screen(1)
        self.assertFalse(self.tick(2).started)

    def test_hold_keeps_gpu_on_then_expires_by_itself(self):
        self.tick(0)
        with fixture.SessionLocal() as db:
            gas.set_hold(db, self.at(1), minutes=60, until_midnight=False, reason="KBL 080 자세 일괄", actor="승준")
            db.commit()
        self.every(2, 60)
        self.assertEqual(self.fake.count("stop"), 0)
        self.assertEqual(self.tick(60).decision, "held")
        with fixture.SessionLocal() as db:
            payload = gas.status_payload(db, self.at(60), self.settings)
        self.assertEqual(payload["hold_reason"], "KBL 080 자세 일괄")
        self.assertEqual(payload["hold_by"], "승준")
        self.assertEqual(self.tick(61).decision, "warned")        # 61분에 풀림 → 이미 30분 넘게 놀았으니 예고
        self.assertTrue(self.tick(66).stopped)

    def test_hold_clears_warning_and_release_restarts_idle_clock(self):
        self.every(0, 30)
        self.assertIsNotNone(self.state().warned_at)
        with fixture.SessionLocal() as db:
            gas.set_hold(db, self.at(31), minutes=None, until_midnight=True, reason="밤샘 작업", actor="승준")
            db.commit()
        self.assertIsNone(self.state().warned_at)
        self.assertEqual(self.tick(32).decision, "held")
        with fixture.SessionLocal() as db:
            gas.set_hold(db, self.at(40), minutes=None, until_midnight=False, reason="", actor="승준")
            db.commit()
        self.assertIsNone(self.state().hold_until)
        self.assertIsNone(self.state().hold_reason)
        self.assertEqual(self.tick(41).decision, "idle_waiting")  # 푼 시각부터 다시 30분
        self.every(42, 69)
        self.assertEqual(self.tick(70).decision, "warned")

    def test_hold_until_chosen_time(self):
        now = datetime(2026, 12, 2, 6, 0)  # 15:00 KST
        with fixture.SessionLocal() as db:
            state = gas.set_hold(db, now, minutes=None, until_midnight=False, reason="x", actor=None,
                                 until=datetime(2026, 12, 2, 9, 30))  # 18:30 KST
            self.assertEqual(state.hold_until, datetime(2026, 12, 2, 9, 30))
            state = gas.set_hold(db, now, minutes=None, until_midnight=False, reason="x", actor=None,
                                 until=now + timedelta(hours=15))  # 오후에 다음 날 아침을 고른 경우
            self.assertEqual(state.hold_until, now + timedelta(hours=15))
            for bad in (now + timedelta(minutes=5), now + timedelta(hours=24, minutes=1)):
                with self.assertRaises(ValueError):
                    gas.set_hold(db, now, minutes=None, until_midnight=False, reason="x", actor=None, until=bad)

    def test_midnight_from_morning_is_not_cut(self):
        morning = datetime(2026, 12, 2, 0, 30)  # 09:30 KST → 자정까지 14.5시간
        with fixture.SessionLocal() as db:
            state = gas.set_hold(db, morning, minutes=None, until_midnight=True, reason="x", actor=None)
            self.assertEqual(state.hold_until, datetime(2026, 12, 2, 15, 0))

    def test_hold_length_is_capped_and_midnight_is_kst(self):
        now = datetime(2026, 12, 2, 10, 0)  # 19:00 KST
        self.assertEqual(gas.next_kst_midnight(now), datetime(2026, 12, 2, 15, 0))
        with fixture.SessionLocal() as db:
            state = gas.set_hold(db, now, minutes=99999, until_midnight=False, reason="x", actor=None)
            self.assertEqual(state.hold_until, now + timedelta(hours=12))
            state = gas.set_hold(db, now, minutes=1, until_midnight=False, reason="x", actor=None)
            self.assertEqual(state.hold_until, now + timedelta(minutes=10))


class SlackTests(Base):
    MAP = json.dumps({"owner": "<@UOWNER>", "other": "UOTHER", "admin": "<!subteam^S1>"})

    def setUp(self):
        super().setUp()
        self.slack = FakeSlack()
        for item in (
            # httpx 모듈은 main 과 같은 객체라 하나의 가짜로 주소별로 나눠 받는다.
            patch.object(gpu_slack.httpx, "Client",
                         lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(self.route), **kw)),
            patch.dict(os.environ, {"SCHEDULE_SLACK_MENTION_MAP_JSON": self.MAP, "GPU_SLACK_BOT_TOKEN": "xoxb-fake",
                                    "GPU_SLACK_SIGNING_SECRET": "sign-secret", "GPU_AUTO_STOP_QUIET_HOURS": "23-08"}),
        ):
            item.start()
            self.addCleanup(item.stop)

    def route(self, request):
        if request.url.host == "fake-lambda.test":
            return self.fake.handler(request)
        return self.slack.handler(request)

    def direct(self):
        return gpu_slack.make_direct_notifier()

    def test_mention_map_parsing(self):
        settings = gpu_slack.SlackSettings.from_env()
        self.assertEqual(settings.mention_map, {"owner": "UOWNER", "other": "UOTHER"})
        self.assertEqual(gpu_slack.slack_user_id("<@U12|홍길동>"), "U12")
        self.assertIsNone(gpu_slack.slack_user_id("@홍길동"))

    def test_targets_editor_first_then_recent_people_then_fhl_owner(self):
        with fixture.SessionLocal() as db:
            db.add(CourtsideEditor(match_id=self.mid, user_id="other"))
            db.add(HighlightJob(id=uuid4().hex, status="done", mode="ai", owner_id="admin",
                                created_at=self.at(1), updated_at=self.at(1)))
            db.commit()
        self.presence(2, user="owner", match=self.mid)          # 작업자가 지정된 경기 → 작업자(other)
        self.presence(3, user="owner", match=self.other)        # 지정 없는 경기 → 최근 활동자(owner)
        self.tick(0)
        with fixture.SessionLocal() as db:
            state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
            ids = gpu_slack.target_user_ids(db, state, self.at(40))
            slack_ids = gpu_slack.slack_targets(db, state, self.at(40), gpu_slack.SlackSettings.from_env())
        self.assertCountEqual(ids, ["other", "owner", "admin"])
        self.assertNotIn("owner", ids[:ids.index("other")] if ids.index("other") else [])  # 지정 경기는 작업자만
        self.assertCountEqual(slack_ids, ["UOTHER", "UOWNER"])  # admin 은 이름표에 DM 가능한 ID 가 없음  # admin 은 이름표에 DM 가능한 ID 가 없음

    def test_warn_and_stop_dm_once_each_with_button(self):
        self.presence(1)
        direct = self.direct()
        self.every(0, 29, direct=direct)
        self.assertEqual(self.tick(30, direct).decision, "warned")
        self.assertEqual(len(self.slack.posts), 1)
        warn = self.slack.posts[0]
        self.assertEqual(warn["channel"], "UOWNER")
        actions = warn["blocks"][1]["elements"]
        self.assertEqual(actions[0]["action_id"], gpu_slack.KEEP_ACTION)
        self.assertTrue(actions[1]["url"].endswith("/admin/system"))
        self.every(31, 34, direct=direct)
        self.assertTrue(self.tick(35, direct).stopped)
        self.every(35, 40, direct=direct)
        self.assertEqual(len(self.slack.posts), 2)
        self.assertIn("GPU를 껐습니다", self.slack.posts[1]["text"])
        self.assertEqual(self.slack.posts[1]["channel"], "UOWNER")

    def test_quiet_hours_skip_dm_but_keep_channel(self):
        night = datetime(2026, 12, 3, 15, 0)  # 00:00 KST
        settings = gpu_slack.SlackSettings.from_env()
        self.assertTrue(gpu_slack.is_quiet(night, settings))
        self.assertFalse(gpu_slack.is_quiet(T0, settings))
        self.assertTrue(gpu_slack.is_quiet(datetime(2026, 12, 2, 22, 59), settings))   # 07:59 KST
        self.assertFalse(gpu_slack.is_quiet(datetime(2026, 12, 2, 23, 0), settings))   # 08:00 KST
        with patch.object(sys.modules[__name__], "T0", night):
            self.presence(1)
            direct = self.direct()
            self.every(0, 35, direct=direct)
        self.assertEqual(self.fake.count("stop"), 1)
        self.assertEqual(self.slack.posts, [])
        self.assertEqual(len(self.notices), 2)  # 채널 예고·꺼짐은 그대로

    def test_courtside_account_aliases_and_fallback(self):
        team = json.dumps({"이상준": "<@ULEE>", "변승준": "<@UBYUN>", "백승민": "USHAWN"})
        with patch.dict(os.environ, {"SCHEDULE_SLACK_MENTION_MAP_JSON": team, "GPU_SLACK_NAME_ALIASES_JSON": ""}):
            settings = gpu_slack.SlackSettings.from_env()
            self.assertEqual(gpu_slack.resolve_slack_id(settings, "jack"), "ULEE")      # 영문 계정 → 한글 이름표
            self.assertEqual(gpu_slack.resolve_slack_id(settings, "Shawn"), "USHAWN")
            self.assertEqual(gpu_slack.resolve_slack_id(settings, "이상준"), "ULEE")      # 이름표에 바로 있는 이름
            self.assertIsNone(gpu_slack.resolve_slack_id(settings, "andy"))           # 이용근은 이름표에 없음
            self.assertEqual(settings.fallback_ids, ("UBYUN",))                       # 기본 대체 수신자 = 승준
        with patch.dict(os.environ, {"SCHEDULE_SLACK_MENTION_MAP_JSON": team,
                                     "GPU_SLACK_NAME_ALIASES_JSON": json.dumps({"jack": "백승민"}),
                                     "GPU_SLACK_FALLBACK_NAMES": "이상준, 없는사람"}):
            settings = gpu_slack.SlackSettings.from_env()
            self.assertEqual(gpu_slack.resolve_slack_id(settings, "jack"), "USHAWN")    # env 로 통째로 덮어씀
            self.assertIsNone(gpu_slack.resolve_slack_id(settings, "joseph"))
            self.assertEqual(settings.fallback_ids, ("ULEE",))

    def test_fallback_only_when_nobody_found(self):
        team = json.dumps({"변승준": "<@UBYUN>", "이상준": "<@ULEE>"})
        with fixture.SessionLocal() as db:
            db.add(User(id="jack", name="jack", role="OPERATOR"))
            db.commit()
        self.tick(0)
        with patch.dict(os.environ, {"SCHEDULE_SLACK_MENTION_MAP_JSON": team}):
            settings = gpu_slack.SlackSettings.from_env()
            with fixture.SessionLocal() as db:
                state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
                self.assertEqual(gpu_slack.slack_targets(db, state, self.at(40), settings), ["UBYUN"])  # 아무도 없음 → 승준
            self.presence(41, user="jack", match=self.other)
            with fixture.SessionLocal() as db:
                state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
                self.assertEqual(gpu_slack.slack_targets(db, state, self.at(42), settings), ["ULEE"])   # 찾으면 대체 안 감

    def test_default_sends_dm_at_night(self):
        with patch.dict(os.environ, {"GPU_AUTO_STOP_QUIET_HOURS": ""}):
            settings = gpu_slack.SlackSettings.from_env()
        self.assertFalse(gpu_slack.is_quiet(datetime(2026, 12, 3, 15, 0), settings))  # 00:00 KST 에도 보냄
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GPU_AUTO_STOP_QUIET_HOURS", None)
            self.assertIsNone(gpu_slack.SlackSettings.from_env().quiet_start)

    def test_no_token_means_channel_only(self):
        with patch.dict(os.environ, {"GPU_SLACK_BOT_TOKEN": ""}):
            self.assertIsNone(gpu_slack.make_direct_notifier())
        self.every(0, 35, direct=None)
        self.assertEqual(self.slack.posts, [])
        self.assertEqual(len(self.notices), 2)

    def signed(self, body: bytes, timestamp=None, secret="sign-secret"):
        timestamp = str(int(time.time()) if timestamp is None else timestamp)
        signature = "v0=" + hmac.new(secret.encode(), b"v0:" + timestamp.encode() + b":" + body, hashlib.sha256).hexdigest()
        return {"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": signature,
                "Content-Type": "application/x-www-form-urlencoded"}

    def interaction(self):
        payload = {"type": "block_actions", "user": {"id": "UOWNER", "name": "owner-slack"},
                   "actions": [{"action_id": gpu_slack.KEEP_ACTION, "value": "keep"}],
                   "response_url": "https://hooks.slack.com/actions/T/1/x"}
        return urlencode({"payload": json.dumps(payload)}).encode()

    def test_signature_rules(self):
        client = self.clients["anonymous"]  # 세션 없음 — 서명만으로 판단
        body = self.interaction()
        self.assertEqual(client.post("/api/slack/interactions", content=body,
                                     headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code, 401)
        self.assertEqual(client.post("/api/slack/interactions", content=body,
                                     headers=self.signed(body, secret="wrong")).status_code, 401)
        self.assertEqual(client.post("/api/slack/interactions", content=body,
                                     headers=self.signed(body, timestamp=int(time.time()) - 301)).status_code, 401)
        tampered = body.replace(b"owner-slack", b"evil")
        headers = self.signed(body)
        self.assertEqual(client.post("/api/slack/interactions", content=tampered, headers=headers).status_code, 401)
        with patch.dict(os.environ, {"GPU_SLACK_SIGNING_SECRET": ""}):
            self.assertEqual(client.post("/api/slack/interactions", content=body, headers=self.signed(body)).status_code, 401)
        self.assertEqual(self.audits("GPU_AUTO_STOP_KEEP_USING"), 0)

    def test_button_cancels_warning_and_updates_message(self):
        self.every(0, 30)
        self.assertIsNotNone(self.state().warned_at)
        body = self.interaction()
        response = self.clients["anonymous"].post("/api/slack/interactions", content=body, headers=self.signed(body))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(self.state().warned_at)
        self.assertEqual(self.audits("GPU_AUTO_STOP_KEEP_USING"), 1)
        self.assertEqual(len(self.slack.replies), 1)
        url, reply = self.slack.replies[0]
        self.assertTrue(reply["replace_original"])
        self.assertIn("계속 사용으로 바꿨습니다(owner)", reply["text"])



class LocalAgentTests(Base):
    """노트북(FHL) 작업자 — 노트북이 맡은 작업은 T4 사용이 아니다."""

    def local(self, name, state, minute):
        path = self.transport(name, state, minute)
        data = json.loads((path / "transport.json").read_text())
        (path / "transport.json").write_text(json.dumps({**data, "executor": "local-agent"}))
        (path / "transport.lock").write_text("")
        return path

    def test_laptop_job_does_not_keep_t4_on(self):
        self.local("job1", "agent-running", 0)
        work = gas.collect_courtside_work(str(self.root), self.at(0), self.settings, lock_check=lambda p: True)
        self.assertEqual((work.local_agent, work.transports, work.locked, work.busy), (1, 0, 0, False))

    def test_fallback_to_t4_starts_it_like_any_inference_request(self):
        self.fake.state = "stopped"
        path = self.local("job1", "agent-running", 3)
        self.assertFalse(self.tick(3).started)          # 노트북이 맡은 동안은 켜지 않는다
        ticket = path / "transport.json"
        data = json.loads(ticket.read_text())
        ticket.write_text(json.dumps({**data, "executor": "t4", "state": "preparing", "lastSeenAt": iso(self.at(4)),
                                      "wakeRequestedAt": iso(self.at(4))}))
        self.assertTrue(self.tick(4).started)


if __name__ == "__main__":
    unittest.main()
