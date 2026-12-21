"""미디어 서버 12-18 추가분: 시간 상한 · 경기 일정 전후 보호 · 일정 60분 전 알림 때 자동 켜기.

test_media_auto_stop 과 같은 가짜 제어 Lambda·고정 시각을 쓴다(상속하면 그쪽 시험이 또 돌아서 도우미만 빌린다).
"""
import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_match_write_access as fixture
import test_media_auto_stop as base
from test_media_auto_stop import T0
from app import main
from app import media_auto_stop as mas
from app.db import SessionLocal
from app.models import AuditLog, Match, ScheduleEntry

KST = main.KST
HELPERS = ("gateway", "recordings", "tick", "archive_all", "add_match", "state", "audits")


def schedule(db, *, kst: datetime, league="KBL", home="홈", away="원정"):
    row = ScheduleEntry(league=league, round_label="", match_date=kst.strftime("%Y-%m-%d"),
                        kickoff_time=kst.strftime("%H:%M"), home_team=home, away_team=away)
    db.add(row)
    db.commit()
    return row


class _Base(unittest.TestCase):
    setUpClass = classmethod(fixture.MatchWriteAccess.setUpClass.__func__)
    tearDown = fixture.MatchWriteAccess.tearDown
    setUp = base.MediaAutoStopTests.setUp


for _name in HELPERS:
    setattr(_Base, _name, getattr(base.MediaAutoStopTests, _name))


class IdleCapTests(_Base):
    def setUp(self):
        super().setUp()
        self.settings = mas.Settings(enabled=True, grace_minutes=10, min_on_minutes=15, unknown_minutes=30,
                                     idle_cap_minutes=180)
        self.archive_all()
        self.add_match(-300)  # 경기 전에 만들고 보관을 잊은 경기

    def decisions(self, minutes):
        return {minute: self.tick(minute).decision for minute in minutes}

    def test_open_match_without_stream_stops_after_cap(self):
        decisions = self.decisions(range(0, 200))
        self.assertTrue(all(decisions[m] == "matches_open" for m in range(0, 180)))
        self.assertEqual(decisions[180], "warned")
        self.assertEqual(decisions[189], "warning")
        self.assertEqual(decisions[190], "stopped")
        self.assertEqual(self.fake.count("stop"), 1)
        self.assertIn("3시간 동안 스트림·녹화가 없어", self.notices[0])
        self.assertIn("보관 안 된 경기 1개는 그대로", self.notices[1])
        with SessionLocal() as db:
            audit = db.query(AuditLog).filter(AuditLog.action == "MEDIA_EC2_AUTO_STOP").one()
            self.assertEqual(audit.details["reason"], mas.STOP_REASON_IDLE)
        self.assertIsNotNone(self.state().idle_stop_at)

    def test_warning_line_shows_minutes_left(self):
        self.decisions(range(0, 182))
        line = mas.status_line(self.state(), T0 + timedelta(minutes=181), self.settings)
        self.assertIn("스트림·녹화 3시간 없음", line)
        self.assertIn("9분 뒤 끔", line)

    def test_stream_resets_clock(self):
        self.decisions(range(0, 100))
        self.gateway_lines = ["m1 RUNNING pid=1"]
        self.assertEqual(self.tick(100).decision, "matches_open")
        self.gateway_lines = ["no running matches"]
        decisions = self.decisions(range(101, 300))
        self.assertTrue(all(decisions[m] == "matches_open" for m in range(101, 281)))
        self.assertEqual(decisions[281], "warned")

    def test_recording_resets_clock(self):
        self.decisions(range(0, 50))
        self.recording_active = 1
        self.tick(50)
        self.recording_active = 0
        self.assertEqual(self.decisions(range(51, 231))[230], "matches_open")

    def test_new_match_resets_clock_and_cancels_warning(self):
        self.decisions(range(0, 181))
        self.assertIsNotNone(self.state().warned_at)
        self.add_match(183)
        self.assertEqual(self.tick(183).decision, "warn_cancelled")
        decisions = self.decisions(range(184, 380))
        self.assertTrue(all(decisions[m] == "matches_open" for m in range(184, 363)))
        self.assertEqual(decisions[363], "warned")
        self.assertEqual(decisions[373], "stopped")  # 예고 전에 만든 경기는 재확인에서 취소 사유가 아니다

    def test_match_made_while_idle_still_stops_once(self):
        # 12-18 검증 결함: 쉬는 중에 만든 경기가 재확인 때마다 취소를 일으켜 끝없이 예고만 반복.
        self.add_match(10)
        decisions = self.decisions(range(0, 400))
        self.assertEqual(decisions[190], "warned")
        self.assertEqual(decisions[200], "stopped")
        self.assertEqual(self.fake.count("stop"), 1)
        self.assertEqual(len(self.notices), 2)

    def test_match_made_during_grace_cancels(self):
        decisions = self.decisions(range(0, 185))
        self.assertEqual(decisions[180], "warned")
        self.add_match(185)
        self.assertEqual(self.tick(185).decision, "warn_cancelled")
        self.assertEqual(self.fake.count("stop"), 0)

    def test_legacy_recording_container_keeps_server_on(self):
        def legacy():
            raise mas.LegacyRecordingHealth("녹화 컨테이너가 옛 버전(active 없음) — 다시 빌드 필요")
        self.recordings = legacy
        self.archive_all()
        decisions = self.decisions(range(0, 300))
        self.assertTrue(all(decisions[m] == "recording_legacy" for m in range(0, 300)), set(decisions.values()))
        self.assertEqual(self.fake.count("stop"), 0)
        self.assertIsNone(self.state().idle_since)
        self.assertIn("옛 버전", mas.status_line(self.state(), T0, self.settings))

    def test_unknown_stream_does_not_start_clock(self):
        self.gateway_fail = True
        decisions = self.decisions(range(0, 200))
        self.assertTrue(all(value == "matches_open" for value in decisions.values()))
        self.assertIsNone(self.state().idle_since)

    def test_cap_zero_keeps_old_rule(self):
        self.settings = mas.Settings(enabled=True, idle_cap_minutes=0)
        self.assertTrue(all(v == "matches_open" for v in self.decisions(range(0, 400, 10)).values()))

    def test_after_cap_stop_old_match_does_not_restart_but_new_one_does(self):
        self.decisions(range(0, 191))
        self.fake.state = "stopped"
        for minute in range(191, 230):
            self.assertEqual(self.tick(minute).decision, "not_running")
        self.assertEqual(self.fake.count("start"), 0)
        self.add_match(230)
        result = self.tick(231)
        self.assertEqual(result.decision, "started")
        self.assertEqual(self.fake.count("start"), 1)
        # 다시 켜져 돌기 시작하면 상한 기록은 지운다.
        self.fake.state = "running"
        self.tick(240)
        self.assertIsNone(self.state().idle_stop_at)

    def test_stale_running_right_after_cap_stop_does_not_restart(self):
        self.decisions(range(0, 191))  # 190분에 끔
        self.fake.state = "running"  # 끈 직후 상태가 잠깐 running 으로 보임
        self.tick(191)
        self.assertIsNotNone(self.state().idle_stop_at)
        self.fake.state = "stopping"
        self.assertEqual(self.tick(192).decision, "not_running")
        self.fake.state = "stopped"
        for minute in range(193, 240):
            self.tick(minute)
        self.assertEqual(self.fake.count("start"), 0)

    def test_manual_start_clears_cap_stop(self):
        self.decisions(range(0, 191))
        with SessionLocal() as db:
            mas.note_manual_start(db, T0 + timedelta(minutes=200))
            db.commit()
        self.assertIsNone(self.state().idle_stop_at)

    def test_hold_blocks_cap_stop(self):
        with SessionLocal() as db:
            mas.set_hold(db, T0, minutes=None, until_midnight=True, reason="연습", actor="admin")
            db.commit()
        decisions = self.decisions(range(0, 200))
        self.assertEqual(decisions[199], "held")
        self.assertEqual(self.fake.count("stop"), 0)


class ScheduleWindowTests(_Base):
    def setUp(self):
        super().setUp()
        self.archive_all()

    def test_upcoming_schedule_keeps_server_on_until_30_minutes_after_kickoff(self):
        with SessionLocal() as db:
            schedule(db, kst=T0 + main_kst_offset() + timedelta(minutes=30))  # 14:30 KST
        decisions = {m: self.tick(m).decision for m in range(0, 75)}
        self.assertTrue(all(decisions[m] == "schedule_window" for m in range(0, 60)))
        self.assertEqual(decisions[60], "warned")
        self.assertEqual(decisions[70], "stopped")

    def test_schedule_window_cancels_existing_warning(self):
        decisions = {m: self.tick(m).decision for m in range(0, 17)}
        self.assertEqual(decisions[15], "warned")
        with SessionLocal() as db:
            schedule(db, kst=T0 + main_kst_offset() + timedelta(minutes=70))  # 15:10 → 14:10 부터 보호
        self.assertEqual(self.tick(17).decision, "schedule_window")
        self.assertIsNone(self.state().warned_at)
        self.assertEqual(mas.status_line(self.state(), T0 + timedelta(minutes=17), mas.Settings(enabled=True)),
                         "경기 일정 전후 — 켜 둠")

    def test_schedule_far_away_does_not_hold(self):
        with SessionLocal() as db:
            schedule(db, kst=T0 + main_kst_offset() + timedelta(minutes=120))
        self.assertEqual({m: self.tick(m).decision for m in range(0, 16)}[15], "warned")

    def test_league_filter(self):
        with SessionLocal() as db:
            schedule(db, kst=T0 + main_kst_offset() + timedelta(minutes=30), league="K3")
        with patch.dict(os.environ, {"SCHEDULE_MEDIA_SERVER_LEAGUES": "KBL"}):
            self.assertEqual({m: self.tick(m).decision for m in range(0, 16)}[15], "warned")

    def test_window_crosses_midnight(self):
        # 23:50 KST 경기 → 다음 날 00:10 KST 에도 보호(어제 날짜 일정도 본다).
        kickoff_kst = datetime(2026, 12, 9, 23, 50)
        with SessionLocal() as db:
            schedule(db, kst=kickoff_kst)
        now = kickoff_kst - main_kst_offset() + timedelta(minutes=20)
        with SessionLocal() as db:
            rows = mas.schedule_rows_near(db, now, before_minutes=60, after_minutes=30)
        self.assertEqual(len(rows), 1)

    def test_bad_time_is_ignored(self):
        with SessionLocal() as db:
            db.add(ScheduleEntry(league="KBL", match_date="2026-12-09", kickoff_time="저녁", home_team="", away_team=""))
            db.commit()
            self.assertEqual(mas.schedule_rows_near(db, T0, before_minutes=60, after_minutes=30), [])


def main_kst_offset():
    return mas.KST_OFFSET


class ScheduleStartTests(_Base):
    """일정 60분 전 알림 때 꺼져 있으면 켠다(main._schedule_media_auto_start_if_due + 알림 문구)."""

    KICKOFF = datetime(2026, 12, 9, 19, 0, tzinfo=KST)

    def setUp(self):
        super().setUp()
        self.fake.state = "stopped"
        self.sent = []
        for item in (
            patch.dict(os.environ, {"MEDIA_AUTO_STOP_ENABLED": "1"}),
            patch.object(main, "SCHEDULE_SLACK_ENABLED", True),
            patch.object(main, "SCHEDULE_SLACK_WEBHOOK_URL", "https://hooks.test/x"),
            patch.object(main, "SCHEDULE_MEDIA_SERVER_LEAGUES", {"*"}),
            patch.object(main, "_send_schedule_slack", side_effect=self._fake_send),
            patch.object(main, "_schedule_media_start_failed_at", None),
        ):
            item.start()
            self.addCleanup(item.stop)
        with SessionLocal() as db:
            self.entry_id = schedule(db, kst=self.KICKOFF.replace(tzinfo=None), home="A").id

    async def _fake_send(self, message):
        self.sent.append(message)
        return True

    def cycle(self, minutes_before):
        """워커 한 바퀴(켜기 → 알림)."""
        now_kst = self.KICKOFF - timedelta(minutes=minutes_before)
        with SessionLocal() as db:
            outcomes = asyncio.run(main._schedule_media_auto_start_if_due(db, now_kst))
            asyncio.run(main._send_schedule_reminders_if_due(db, now_kst, outcomes))
        return outcomes

    def test_not_yet_at_61_minutes(self):
        self.assertEqual(self.cycle(61), {})
        self.assertEqual(self.fake.count("start"), 0)
        self.assertEqual(self.sent, [])

    def test_stopped_server_is_started_and_reminder_says_so(self):
        outcomes = self.cycle(60)
        self.assertEqual(outcomes, {str(self.entry_id): main.SCHEDULE_MEDIA_START_STARTED})
        self.assertEqual(self.fake.count("start"), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("꺼져 있어 자동으로 켰습니다", self.sent[0])
        self.assertEqual(self.audits("MEDIA_EC2_SCHEDULE_START"), 1)
        self.assertIsNotNone(self.state().last_start_requested_at)

    def test_only_once_per_entry_even_if_stopped_again(self):
        self.cycle(60)
        self.fake.state = "stopped"  # 사람이 일부러 끔
        for before in range(59, 0, -1):
            self.cycle(before)
        self.assertEqual(self.fake.count("start"), 1)
        self.assertEqual(len(self.sent), 1)

    def test_running_server_is_left_alone(self):
        self.fake.state = "running"
        self.cycle(60)
        self.assertEqual(self.fake.count("start"), 0)
        self.assertIn("미디어 서버: 켜짐", self.sent[0])
        # 그 뒤 꺼져도 이 일정 때문에 다시 켜지 않는다(이미 판단함).
        self.fake.state = "stopped"
        self.cycle(30)
        self.assertEqual(self.fake.count("start"), 0)

    def test_two_entries_same_time_start_once(self):
        with SessionLocal() as db:
            schedule(db, kst=self.KICKOFF.replace(tzinfo=None), home="B")
        outcomes = self.cycle(60)
        self.assertEqual(self.fake.count("start"), 1)
        self.assertEqual(set(outcomes.values()), {main.SCHEDULE_MEDIA_START_STARTED})
        self.assertEqual(sum("자동으로 켰습니다" in m for m in self.sent), 2)

    def test_stopping_waits_then_starts(self):
        self.fake.state = "stopping"
        self.assertEqual(self.cycle(60), {})
        self.assertEqual(self.fake.count("start"), 0)
        self.fake.state = "stopped"
        self.cycle(59)
        self.assertEqual(self.fake.count("start"), 1)

    def test_failed_start_retries_and_tells_slack_once_it_works(self):
        self.fake.fail.add("start")
        self.cycle(60)
        self.assertIn("자동으로 켜려 했지만 실패했습니다", self.sent[0])
        self.fake.fail.clear()
        self.cycle(59)  # 5분 안에는 다시 부르지 않는다
        self.assertEqual(self.fake.count("start"), 1)
        self.cycle(55)
        self.assertEqual(self.fake.count("start"), 2)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("다시 시도해 켰습니다", self.sent[1])
        self.cycle(54)
        self.assertEqual(self.fake.count("start"), 2)

    def test_failed_start_calls_once_for_many_entries(self):
        with SessionLocal() as db:
            schedule(db, kst=self.KICKOFF.replace(tzinfo=None), home="B")
            schedule(db, kst=self.KICKOFF.replace(tzinfo=None), home="C")
        self.fake.fail.add("start")
        outcomes = self.cycle(60)
        self.assertEqual(self.fake.count("start"), 1)
        self.assertEqual(set(outcomes.values()), {main.SCHEDULE_MEDIA_START_FAILED})

    def test_disabled_feature_does_nothing(self):
        with patch.dict(os.environ, {"MEDIA_AUTO_STOP_ENABLED": "0"}):
            self.cycle(60)
        self.assertEqual(self.fake.count("start"), 0)
        self.assertIn("꺼짐 ⚠️", self.sent[0])

    def test_schedule_start_switch(self):
        with patch.dict(os.environ, {"MEDIA_SCHEDULE_START_ENABLED": "0"}):
            self.cycle(60)
        self.assertEqual(self.fake.count("start"), 0)

    def test_starts_without_slack(self):
        with patch.object(main, "SCHEDULE_SLACK_WEBHOOK_URL", ""):
            now_kst = self.KICKOFF - timedelta(minutes=60)
            with SessionLocal() as db:
                asyncio.run(main._schedule_media_auto_start_if_due(db, now_kst))
        self.assertEqual(self.fake.count("start"), 1)

    def test_league_not_needing_media_is_skipped(self):
        with patch.object(main, "SCHEDULE_MEDIA_SERVER_LEAGUES", {"K3"}):
            self.assertEqual(self.cycle(60), {})
        self.assertEqual(self.fake.count("start"), 0)

    def test_daily_line_mentions_auto_start(self):
        with SessionLocal() as db:
            asyncio.run(main._send_schedule_daily_if_due(db, datetime(2026, 12, 9, 9, 1, tzinfo=KST)))
        self.assertIn("경기 60분 전에 자동으로 켭니다", self.sent[0])

    def test_started_server_is_protected_by_schedule_window(self):
        self.cycle(60)
        self.fake.state = "running"
        now = (self.KICKOFF - timedelta(minutes=40)).astimezone(main.timezone.utc).replace(tzinfo=None)
        self.archive_all()
        settings = mas.Settings(enabled=True, min_on_minutes=15)
        with SessionLocal() as db:
            result = mas.run_tick(db, now=now, settings=settings, control=main._media_control_request,
                                  gateway=self.gateway, recordings=self.recordings, notify=self.notices.append)
        self.assertEqual(result.decision, "schedule_window")


class AutoStartFailureBackoff(_Base):
    def test_failed_auto_start_retries_after_five_minutes(self):
        self.fake.state = "stopped"
        self.fake.fail.add("start")
        decisions = [self.tick(m).decision for m in range(0, 12)]
        self.assertEqual(decisions[0], "start_failed")
        self.assertEqual(decisions[1:5], ["start_pending"] * 4)
        self.assertEqual(decisions[5], "start_failed")
        self.assertEqual(self.fake.count("start"), 3)  # 0·5·10분


class LegacyHealthParsing(unittest.TestCase):
    def test_old_health_without_active_is_legacy(self):
        transport = base.httpx.MockTransport(lambda request: base.httpx.Response(200, json={"ok": True}))
        with patch.object(mas.httpx, "Client", lambda **kw: base.REAL_CLIENT(transport=transport, **kw)):
            with self.assertRaises(mas.LegacyRecordingHealth):
                mas.fetch_recording_activity("http://recording.test")

    def test_new_health_returns_active(self):
        transport = base.httpx.MockTransport(lambda request: base.httpx.Response(200, json={"ok": True, "active": 2}))
        with patch.object(mas.httpx, "Client", lambda **kw: base.REAL_CLIENT(transport=transport, **kw)):
            self.assertEqual(mas.fetch_recording_activity("http://recording.test")["active"], 2)


class ComposePassesSettings(unittest.TestCase):
    """운영 compose 는 env_file 을 쓰지 않아 여기 적힌 키만 넘어간다(12-18 검증 결함)."""

    def test_compose_lists_media_settings_and_minute_interval(self):
        compose = (Path(__file__).resolve().parents[3] / "infra/app/docker-compose.yml").read_text()
        for key in ("MEDIA_AUTO_STOP_ENABLED", "MEDIA_SCHEDULE_START_ENABLED", "MEDIA_AUTO_STOP_IDLE_CAP_MINUTES",
                    "MEDIA_AUTO_STOP_SCHEDULE_AFTER_MINUTES", "MEDIA_AUTO_STOP_RECORDING_URL"):
            self.assertIn(f"{key}: ${{{key}:-", compose)
        self.assertIn("SCHEDULE_SLACK_CHECK_SECONDS: ${SCHEDULE_SLACK_CHECK_SECONDS:-60}", compose)


class CheckIntervalDefault(unittest.TestCase):
    def test_schedule_worker_checks_every_minute_by_default(self):
        if "SCHEDULE_SLACK_CHECK_SECONDS" not in os.environ:
            self.assertEqual(main.SCHEDULE_SLACK_CHECK_SECONDS, 60)


if __name__ == "__main__":
    unittest.main()
