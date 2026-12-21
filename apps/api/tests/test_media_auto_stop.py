"""미디어 서버 자동 끄기·켜기: 가짜 제어 Lambda·게이트웨이·녹화 + 고정 시각.

test_gpu_auto_onoff 와 같은 방식(fixture DB, 네트워크 차단). 제어는 실제 main._media_control_request 를
가짜 Lambda 로 돌려 HTTP 실패까지 같은 길로 본다.
"""
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_match_write_access as fixture
from test_gpu_auto_stop import FakeLambda, REAL_CLIENT
from app import main
from app import media_auto_stop as mas
from app.db import SessionLocal
from app.models import AuditLog, Match

T0 = datetime(2026, 12, 9, 5, 0)  # 14:00 KST


class MediaAutoStopTests(unittest.TestCase):
    setUpClass = classmethod(fixture.MatchWriteAccess.setUpClass.__func__)
    tearDown = fixture.MatchWriteAccess.tearDown

    def setUp(self):
        fixture.MatchWriteAccess.setUp(self)
        self.fake = FakeLambda()
        self.gateway_lines = ["no running matches"]
        self.gateway_fail = False
        self.recording_active = 0
        self.recording_fail = False
        self.notices = []
        self.settings = mas.Settings(enabled=True, grace_minutes=10, min_on_minutes=15, unknown_minutes=30)
        for item in (
            patch.object(main, "MEDIA_CONTROL_URL", "https://fake-lambda.test/"),
            patch.object(main, "MEDIA_CONTROL_TOKEN", "fake-token"),
            patch.object(main.httpx, "Client",
                         lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(self.fake.handler), **kw)),
        ):
            item.start()
            self.addCleanup(item.stop)

    # ── 도우미 ──
    def gateway(self):
        if self.gateway_fail:
            raise main.HTTPException(status_code=502, detail="gateway status failed: timeout")
        return {"ok": True, "lines": list(self.gateway_lines)}

    def recordings(self):
        if self.recording_fail:
            raise httpx.ConnectError("recording down")
        return {"ok": True, "active": self.recording_active}

    def tick(self, minute, **kw):
        with SessionLocal() as db:
            return mas.run_tick(db, now=T0 + timedelta(minutes=minute), settings=kw.pop("settings", self.settings),
                                control=main._media_control_request, gateway=self.gateway,
                                recordings=self.recordings, notify=self.notices.append, **kw)

    def archive_all(self):
        with SessionLocal() as db:
            for row in db.query(Match).all():
                row.archived = True
            db.commit()

    def add_match(self, minute, *, sport="FOOTBALL", competition_class="K3", archived=False):
        with SessionLocal() as db:
            mid = uuid4()
            db.add(Match(id=mid, name=f"new {sport}", sport=sport, competition_class=competition_class,
                         archived=archived, metadata_json={}, created_at=T0 + timedelta(minutes=minute)))
            db.commit()
            return mid

    def state(self):
        with SessionLocal() as db:
            return db.get(mas.MediaAutoStopState, mas.STATE_ID)

    def audits(self, action):
        with SessionLocal() as db:
            return db.query(AuditLog).filter(AuditLog.action == action).count()

    def run_until_stop(self, start=0):
        """목록이 빈 상태에서 켠 직후 유지(15분)·예고·유예(10분)를 지나 끄는 데까지."""
        results = [self.tick(minute) for minute in range(start, start + 40)]
        return results

    # ── 끄기 ──
    def test_open_match_keeps_server_on(self):
        for minute in range(0, 120, 5):
            result = self.tick(minute)
            self.assertEqual(result.decision, "matches_open")
        self.assertEqual(self.fake.count("stop"), 0)
        self.assertIn("보관 안 된 경기 2개 — 켜 둠", mas.status_line(self.state(), T0, self.settings))

    def test_any_sport_counts_and_fpa_class_does_not(self):
        self.archive_all()
        mid = self.add_match(-60, sport="BASKETBALL", competition_class="BASKETBALL")
        self.assertEqual(self.tick(0).decision, "matches_open")
        self.assertEqual(self.state().open_detail, "농구 1")
        with SessionLocal() as db:
            db.get(Match, mid).archived = True
            db.commit()
        # FPA 수동 기록 경기는 FLA 목록에 안 보인다 → 켜 둘 이유가 아니다.
        self.add_match(-60, competition_class="FPA")
        self.assertNotEqual(self.tick(1).decision, "matches_open")

    def test_empty_list_warns_then_stops_after_grace(self):
        self.archive_all()
        results = self.run_until_stop()
        decisions = [r.decision for r in results]
        self.assertEqual(decisions[0], "min_on_hold")
        warned_at = decisions.index("warned")
        self.assertEqual(warned_at, 15)  # 켠 직후 15분은 유지
        stopped_at = decisions.index("stopped")
        self.assertEqual(stopped_at, warned_at + 10)
        self.assertEqual(self.fake.count("stop"), 1)
        self.assertEqual(self.audits("MEDIA_EC2_AUTO_STOP"), 1)
        self.assertEqual(len(self.notices), 2)  # 예고 1회 + 끔 1회
        self.assertIn("10분 뒤 끕니다", self.notices[0])
        self.assertIn("껐습니다", self.notices[1])

    def test_stream_running_keeps_on_even_if_list_empty(self):
        self.archive_all()
        self.gateway_lines = ["abc RUNNING pid=1 runner=2 output=/srv/hls/abc/stream.m3u8"]
        for minute in range(0, 60):
            self.assertEqual(self.tick(minute).decision, "streaming")
        self.assertIn("스트림 수신 중", mas.status_line(self.state(), T0, self.settings))
        # 재시도 중(입력 기다림)도 켜 둔다. STALE 은 받는 게 아니다.
        self.gateway_lines = ["abc RETRYING pid=2 output=/srv/hls/abc/stream.m3u8"]
        self.assertEqual(self.tick(60).decision, "streaming")
        self.gateway_lines = ["abc STALE pid=2"]
        self.assertEqual(self.tick(61).decision, "warned")
        self.assertEqual(self.fake.count("stop"), 0)

    def test_basketball_recording_keeps_on(self):
        self.archive_all()
        self.recording_active = 1
        for minute in range(0, 60):
            self.assertEqual(self.tick(minute).decision, "streaming")
        self.assertEqual(self.state().stream_detail, "농구 녹화 1")
        self.assertEqual(self.fake.count("stop"), 0)

    def test_stream_appearing_during_grace_cancels(self):
        self.archive_all()
        decisions = [self.tick(m).decision for m in range(0, 18)]
        self.assertIn("warned", decisions)
        self.recording_active = 1
        self.assertEqual(self.tick(18).decision, "warn_cancelled")
        self.recording_active = 0
        self.assertEqual(self.tick(19).decision, "warned")  # 다시 처음부터 10분
        self.assertEqual(self.tick(28).decision, "warning")
        self.assertEqual(self.tick(29).decision, "stopped")

    def test_new_match_during_grace_cancels(self):
        self.archive_all()
        for minute in range(0, 20):
            self.tick(minute)
        self.assertIsNotNone(self.state().warned_at)
        self.add_match(20)
        self.assertEqual(self.tick(20).decision, "warn_cancelled")
        for minute in range(21, 60):
            self.assertEqual(self.tick(minute).decision, "matches_open")
        self.assertEqual(self.fake.count("stop"), 0)

    def test_unarchive_during_grace_cancels(self):
        self.archive_all()
        for minute in range(0, 20):
            self.tick(minute)
        with SessionLocal() as db:
            db.query(Match).first().archived = False
            db.commit()
        self.assertEqual(self.tick(20).decision, "warn_cancelled")

    def test_recheck_right_before_stop(self):
        # 판단(목록 빔)과 stop 사이에 생긴 경기 — stop 직전 다시 세서 끄지 않는다.
        self.archive_all()
        for minute in range(0, 25):
            self.tick(minute)
        original = mas.collect_media_work

        def collect_then_create(db, gateway, recordings, **kw):
            work = original(db, gateway, recordings, **kw)
            self.add_match(25)
            return work

        with patch.object(mas, "collect_media_work", collect_then_create):
            self.assertEqual(self.tick(25).decision, "warn_cancelled")
        self.assertEqual(self.fake.count("stop"), 0)

    def test_unknown_stream_status_holds_then_gives_up(self):
        self.archive_all()
        self.gateway_fail = True
        decisions = [self.tick(m).decision for m in range(0, 30)]
        self.assertEqual(set(decisions), {"stream_unknown"})
        self.assertIn("스트림 확인 안 됨 — 켜 둠", mas.status_line(self.state(), T0, self.settings))
        self.assertEqual(self.tick(30).decision, "warned")
        self.assertEqual(self.tick(40).decision, "stopped")
        with SessionLocal() as db:
            audit = db.query(AuditLog).filter(AuditLog.action == "MEDIA_EC2_AUTO_STOP").one()
            self.assertIsNotNone(audit.details["stream_unknown_since"])

    def test_old_recording_service_without_active_is_unknown(self):
        with patch.object(mas.httpx, "Client",
                          lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(
                              lambda r: httpx.Response(200, json={"ok": True})), **kw)):
            with self.assertRaises(ValueError):
                mas.fetch_recording_activity("http://recording:8010")

    def test_hold_blocks_stop_and_expires(self):
        self.archive_all()
        with SessionLocal() as db:
            mas.set_hold(db, T0, minutes=60, until_midnight=False, reason="점검", actor="admin")
            db.commit()
        decisions = [self.tick(m).decision for m in range(0, 60)]
        self.assertEqual(decisions[-1], "held")
        self.assertNotIn("stopped", decisions)
        self.assertEqual(self.tick(60).decision, "warned")  # 시간이 지나면 저절로 풀림
        self.assertEqual(self.tick(70).decision, "stopped")

    def test_hold_until_midnight(self):
        with SessionLocal() as db:
            state = mas.set_hold(db, T0, minutes=None, until_midnight=True, reason="", actor="admin")
            db.commit()
            self.assertEqual(state.hold_until, datetime(2026, 12, 9, 15, 0))  # 12-10 00:00 KST

    def test_control_failure_isolated(self):
        self.archive_all()
        for minute in range(0, 25):
            self.tick(minute)
        self.fake.fail.add("stop")
        result = self.tick(25)
        self.assertEqual(result.decision, "stop_failed")
        self.assertIn("종료 요청 실패", self.state().last_error)
        self.assertEqual(self.audits("MEDIA_EC2_AUTO_STOP"), 0)
        self.fake.fail.clear()
        self.assertEqual(self.tick(26).decision, "stopped")
        self.fake.fail.add("status")
        self.assertEqual(self.tick(27).decision, "status_failed")

    def test_slack_failure_does_not_undo_stop(self):
        self.archive_all()

        def boom(_message):
            raise RuntimeError("slack down")

        for minute in range(0, 26):
            with SessionLocal() as db:
                result = mas.run_tick(db, now=T0 + timedelta(minutes=minute), settings=self.settings,
                                      control=main._media_control_request, gateway=self.gateway,
                                      recordings=self.recordings, notify=boom)
        self.assertEqual(result.decision, "stopped")
        self.assertEqual(self.audits("MEDIA_EC2_AUTO_STOP"), 1)

    # ── 켜기 ──
    def test_auto_start_when_match_created_after_auto_stop(self):
        self.archive_all()
        self.run_until_stop()
        self.fake.state = "stopped"
        self.assertEqual(self.tick(45).decision, "not_running")
        self.add_match(46)
        result = self.tick(46)
        self.assertEqual(result.decision, "started")
        self.assertEqual(self.fake.count("start"), 1)
        self.assertEqual(self.audits("MEDIA_EC2_AUTO_START"), 1)
        self.assertIn("켜지는 데 약 2분", self.notices[-1])
        self.assertEqual(self.tick(47).decision, "not_running")  # 켜는 중(pending) → 겹쳐 보내지 않음
        self.assertEqual(mas.status_line(self.state(), T0, self.settings), "켜는 중 (약 2분)")
        self.fake.state = "stopped"  # Lambda 가 아직 stopped 로 보이는 사이에도 5분은 다시 보내지 않는다
        self.assertEqual(self.tick(48).decision, "start_pending")
        self.assertEqual(self.fake.count("start"), 1)

    def test_start_after_stopping(self):
        self.archive_all()
        self.run_until_stop()
        self.assertEqual(self.fake.state, "stopping")
        self.add_match(41)
        self.assertEqual(self.tick(41).decision, "start_after_stop")
        self.fake.state = "stopped"
        self.archive_all()  # 꺼지는 사이 다시 보관해도 기억한 이유로 켠다(사람이 경기를 만들었었다)
        self.assertEqual(self.tick(48).decision, "started")

    def test_manual_stop_respected_until_new_match(self):
        # 사람이 손으로 끔(경기 2개 남아 있음) → 남은 경기로는 다시 켜지 않는다. 새 경기를 만들면 켠다.
        client = self.clients["admin"]
        with patch.object(main, "_gateway_status", lambda: {"ok": True, "lines": [], "running_match_ids": []}):
            response = client.post("/api/admin/ec2/media-stop?confirm_live_action=true")
        self.assertEqual(response.status_code, 200, response.text)
        manual_at = self.state().last_manual_stop_at
        self.fake.state = "stopped"
        for minute in range(0, 30):
            with SessionLocal() as db:
                result = mas.run_tick(db, now=manual_at + timedelta(minutes=minute), settings=self.settings,
                                      control=main._media_control_request, gateway=self.gateway,
                                      recordings=self.recordings)
            self.assertIn(result.decision, {"manual_hold", "not_running"})
        self.assertEqual(self.fake.count("start"), 0)
        with SessionLocal() as db:
            db.add(Match(id=uuid4(), name="after manual", sport="FUTSAL", competition_class="FUTSAL-QUEENCUP",
                         metadata_json={}, created_at=manual_at + timedelta(minutes=31)))
            db.commit()
        with SessionLocal() as db:
            result = mas.run_tick(db, now=manual_at + timedelta(minutes=31), settings=self.settings,
                                  control=main._media_control_request, gateway=self.gateway, recordings=self.recordings)
        self.assertEqual(result.decision, "started")
        self.assertIn("after manual", result.reason)

    def test_manual_start_resets_clock(self):
        self.archive_all()
        for minute in range(0, 20):
            self.tick(minute)
        self.assertIsNotNone(self.state().warned_at)
        with patch.object(main, "datetime") as fake_dt:
            fake_dt.utcnow.return_value = T0 + timedelta(minutes=20)
            response = self.clients["admin"].post("/api/admin/ec2/media-start")
        self.assertEqual(response.status_code, 200, response.text)
        self.fake.state = "running"
        self.assertIsNone(self.state().warned_at)
        self.assertEqual(self.tick(21).decision, "min_on_hold")
        self.assertEqual(self.tick(36).decision, "warned")

    def test_auto_start_off_never_starts(self):
        self.fake.state = "stopped"
        settings = mas.Settings(enabled=True, auto_start=False)
        self.assertEqual(self.tick(0, settings=settings).decision, "not_running")
        self.assertEqual(self.fake.count("start"), 0)

    # ── 화면·API ──
    def test_system_payload_and_hold_endpoint(self):
        self.tick(0)
        client = self.clients["admin"]
        with patch.dict("os.environ", {"MEDIA_AUTO_STOP_ENABLED": "1"}), \
             patch.object(main, "_gateway_status", lambda: {"ok": True, "lines": [], "running_match_ids": []}):
            system = client.get("/api/admin/system").json()
            self.assertIn("보관 안 된 경기 2개", system["media_auto_stop"]["line"])
            response = client.post("/api/admin/media-auto-stop/hold", json={"minutes": 60, "reason": "점검"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNotNone(response.json()["media_auto_stop"]["hold_until"])
            self.assertEqual(client.post("/api/admin/media-auto-stop/hold", json={}).json()["media_auto_stop"]["hold_until"], None)
            bad = client.post("/api/admin/media-auto-stop/hold", json={"until": "2000-01-01T00:00:00Z"})
            self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.audits("MEDIA_AUTO_STOP_HOLD"), 1)
        self.assertEqual(self.audits("MEDIA_AUTO_STOP_HOLD_CLEAR"), 1)
        self.assertEqual(self.clients["owner"].post("/api/admin/media-auto-stop/hold", json={"minutes": 60}).status_code, 403)

    def test_disabled_by_default(self):
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("MEDIA_AUTO_STOP_ENABLED", None)
            self.assertFalse(mas.Settings.from_env().enabled)
            self.assertEqual(mas.status_line(None, T0, mas.Settings.from_env()), "자동 끄기 꺼짐")


if __name__ == "__main__":
    unittest.main()
