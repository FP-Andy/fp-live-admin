"""일정 알림의 미디어 서버 상태 줄 + CSV 교체 범위.

KBL 처럼 미디어 서버가 있어야 하는 리그 일정에만 알림에 미디어 서버 상태를 붙인다.
CSV '교체'는 올린 CSV 에 있는 리그의 일정만 지운다(축구·농구가 같은 일정표를 쓴다).
"""
import asyncio
import io
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi import UploadFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_match_write_access as fixture  # noqa: F401  임시 SQLite·네트워크 차단 설정
from app import main
from app.db import Base, SessionLocal, engine
from app.models import ScheduleEntry

KST = main.KST
CSV_HEADER = "리그,라운드,날짜,시간,홈팀,어웨이팀,FLA담당자,FPA(홈),FPA(어웨이)\n"


def entry(league, date="2026-12-03", time="19:00", home="홈", away="원정"):
    return ScheduleEntry(league=league, round_label="", match_date=date, kickoff_time=time, home_team=home, away_team=away)


class MediaServerLine(unittest.TestCase):
    def test_states(self):
        self.assertEqual(main._schedule_media_server_line({"state": "running"}), "미디어 서버: 켜짐")
        self.assertEqual(main._schedule_media_server_line({"state": "pending"}), "미디어 서버: 켜는 중")
        for state in ("stopped", "stopping"):
            self.assertIn("꺼짐 ⚠️", main._schedule_media_server_line({"state": state}))
        self.assertIn("확인 안 됨", main._schedule_media_server_line({"state": "unknown"}))
        self.assertIn("확인 안 됨", main._schedule_media_server_line(None))

    def test_default_all_leagues(self):
        for league in ("KBL", "K3", "WK", ""):
            self.assertTrue(main._schedule_entry_needs_media_server(entry(league)))

    def test_default_adds_line_to_football_reminder(self):
        now = datetime(2026, 12, 3, 13, 10, tzinfo=KST)
        kickoff = datetime(2026, 12, 3, 14, 0, tzinfo=KST)
        message = main._build_schedule_reminder_message(entry("K3"), kickoff, now, {"state": "stopped"})
        self.assertIn("- 미디어 서버: 꺼짐 ⚠️", message)

    def test_only_media_leagues(self):
        with patch.object(main, "SCHEDULE_MEDIA_SERVER_LEAGUES", {"KBL"}):
            self.assertTrue(main._schedule_entry_needs_media_server(entry("KBL")))
            self.assertTrue(main._schedule_entry_needs_media_server(entry(" kbl ")))
            self.assertFalse(main._schedule_entry_needs_media_server(entry("K3")))
            self.assertFalse(main._schedule_entry_needs_media_server(entry("")))

    def test_reminder_message(self):
        leagues = patch.object(main, "SCHEDULE_MEDIA_SERVER_LEAGUES", {"KBL"}); leagues.start(); self.addCleanup(leagues.stop)
        now = datetime(2026, 12, 3, 18, 10, tzinfo=KST)
        kickoff = datetime(2026, 12, 3, 19, 0, tzinfo=KST)
        kbl = main._build_schedule_reminder_message(entry("KBL"), kickoff, now, {"state": "stopped"})
        self.assertIn("- 미디어 서버: 꺼짐 ⚠️ 경기 전에 System Control에서 켜 주세요", kbl)
        football = main._build_schedule_reminder_message(entry("K3"), kickoff, now, {"state": "stopped"})
        self.assertNotIn("미디어 서버", football)

    def test_daily_message(self):
        leagues = patch.object(main, "SCHEDULE_MEDIA_SERVER_LEAGUES", {"KBL"}); leagues.start(); self.addCleanup(leagues.stop)
        now = datetime(2026, 12, 3, 9, 0, tzinfo=KST)
        mixed = main._build_schedule_daily_message("2026-12-03", [entry("K3"), entry("KBL")], now, {"state": "running"})
        self.assertEqual(mixed.count("미디어 서버: 켜짐"), 1)
        football = main._build_schedule_daily_message("2026-12-03", [entry("K3")], now, None)
        self.assertNotIn("미디어 서버", football)


class SchedulerFlow(unittest.TestCase):
    def setUp(self):
        for item in (
            patch.object(main, "SCHEDULE_MEDIA_SERVER_LEAGUES", {"KBL"}),
            patch.object(main, "SCHEDULE_SLACK_WEBHOOK_URL", "https://hooks.test/x"),
            patch.object(main, "GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL", ""),
        ):
            item.start()
            self.addCleanup(item.stop)
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        self.sent = []

    async def _fake_send(self, message):
        self.sent.append(message)
        return True

    def test_reminders_fetch_status_once_and_skip_for_football(self):
        with SessionLocal() as db:
            db.add_all([entry("KBL", time="19:00", home="A"), entry("KBL", time="19:00", home="B"), entry("K3", time="19:00", home="C")])
            db.commit()
            now = datetime(2026, 12, 3, 18, 10, tzinfo=KST)
            with patch.object(main, "_media_control_status", return_value={"state": "stopped"}) as status, \
                    patch.object(main, "_send_schedule_slack", side_effect=self._fake_send):
                sent = asyncio.run(main._send_schedule_reminders_if_due(db, now))
        self.assertEqual(sent, 3)
        self.assertEqual(status.call_count, 1)
        self.assertEqual(sum("미디어 서버: 꺼짐" in m for m in self.sent), 2)

    def test_football_only_day_does_not_call_media_control(self):
        with SessionLocal() as db:
            db.add(entry("K3", time="19:00"))
            db.commit()
            now = datetime(2026, 12, 3, 18, 10, tzinfo=KST)
            with patch.object(main, "_media_control_status") as status, \
                    patch.object(main, "_send_schedule_slack", side_effect=self._fake_send):
                asyncio.run(main._send_schedule_reminders_if_due(db, now))
                asyncio.run(main._send_schedule_daily_if_due(db, datetime(2026, 12, 3, 9, 5, tzinfo=KST)))
        status.assert_not_called()
        self.assertEqual(len(self.sent), 2)

    def test_daily_includes_media_line_for_kbl_day(self):
        with SessionLocal() as db:
            db.add(entry("KBL", time="19:00"))
            db.commit()
            with patch.object(main, "_media_control_status", return_value={"state": "stopped"}), \
                    patch.object(main, "_send_schedule_slack", side_effect=self._fake_send):
                asyncio.run(main._send_schedule_daily_if_due(db, datetime(2026, 12, 3, 9, 5, tzinfo=KST)))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("미디어 서버: 꺼짐 ⚠️", self.sent[0])


class GoogleChatParallel(unittest.TestCase):
    """경기 일정 알림을 슬랙과 Google Chat 에 함께 보내고, NOTIFY_SLACK_UNTIL 뒤엔 Chat 에만(2026-12-21)."""

    def setUp(self):
        self.slack, self.chat = [], []
        self.chat_fail = False
        for item in (
            patch.object(main, "SCHEDULE_MEDIA_SERVER_LEAGUES", {"KBL"}),
            patch.object(main, "SCHEDULE_SLACK_WEBHOOK_URL", "https://hooks.test/slack"),
            patch.object(main, "GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL", "https://chat.test/hook"),
            patch.object(main, "NOTIFY_SLACK_UNTIL", datetime(2027, 1, 1, 0, 0, tzinfo=KST)),
            patch.object(main, "_send_schedule_slack", side_effect=self._slack),
            patch.object(main, "_send_schedule_google_chat", side_effect=self._chat),
            patch.object(main, "_media_control_status", return_value={"state": "running"}),
        ):
            item.start()
            self.addCleanup(item.stop)
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)

    async def _slack(self, message):
        self.slack.append(message)
        return True

    async def _chat(self, message, thread_key=None):
        if self.chat_fail:
            raise RuntimeError("chat down")
        self.chat.append((message, thread_key))
        return True

    def _reminders(self, now):
        with SessionLocal() as db:
            return asyncio.run(main._send_schedule_reminders_if_due(db, now))

    def _seed(self, day="2026-12-31"):
        with SessionLocal() as db:
            db.add(entry("K3", date=day, time="19:00"))
            db.commit()

    def test_before_cutoff_sends_both_once(self):
        self._seed()
        now = datetime(2026, 12, 31, 18, 10, tzinfo=KST)
        self.assertEqual(self._reminders(now), 1)
        self.assertEqual(self._reminders(now + timedelta(minutes=1)), 0)
        self.assertEqual(len(self.slack), 1)
        self.assertEqual(len(self.chat), 1)
        self.assertEqual(self.chat[0][1], "schedule-2026-12-31")

    def test_after_cutoff_chat_only(self):
        self._seed("2027-01-01")
        self._reminders(datetime(2027, 1, 1, 18, 10, tzinfo=KST))
        self.assertEqual(self.slack, [])
        self.assertEqual(len(self.chat), 1)

    def test_chat_failure_does_not_block_slack_and_retries_chat_only(self):
        self._seed()
        now = datetime(2026, 12, 31, 18, 10, tzinfo=KST)
        self.chat_fail = True
        self._reminders(now)
        self.assertEqual((len(self.slack), len(self.chat)), (1, 0))
        self.chat_fail = False
        self._reminders(now + timedelta(minutes=1))
        self.assertEqual((len(self.slack), len(self.chat)), (1, 1))

    def test_slack_sent_before_deploy_is_not_resent(self):
        self._seed()
        with SessionLocal() as db:
            row = db.query(main.ScheduleEntry).first()
            key = f"schedule-reminder:{row.id}:{row.match_date}:{row.kickoff_time}:{main.SCHEDULE_SLACK_REMINDER_MINUTES}"
            main._record_schedule_notification(db, kind="REMINDER", dedupe_key=key, target_date=row.match_date,
                                               schedule_entry_id=str(row.id), message="old")
        self._reminders(datetime(2026, 12, 31, 18, 10, tzinfo=KST))
        self.assertEqual((len(self.slack), len(self.chat)), (0, 1))

    def test_daily_shares_thread_with_reminders(self):
        self._seed()
        with SessionLocal() as db:
            asyncio.run(main._send_schedule_daily_if_due(db, datetime(2026, 12, 31, 9, 1, tzinfo=KST)))
        self.assertEqual(self.chat[0][1], "schedule-2026-12-31")
        self.assertEqual(len(self.slack), 1)

    def test_chat_text_drops_slack_mentions(self):
        text = main._schedule_chat_text("- 19:00 | K3 | A vs B / 홍길동 / <@U123ABC>\n담당자 멘션: <@U123ABC> <@W9>\n<!here> 확인")
        self.assertNotIn("<@", text)
        self.assertNotIn("담당자 멘션", text)
        self.assertIn("- 19:00 | K3 | A vs B / 홍길동\n", text)
        self.assertIn("<users/all> 확인", text)

    def test_parse_cutoff(self):
        self.assertIsNone(main._parse_notify_slack_until("never"))
        self.assertEqual(main._parse_notify_slack_until(""), datetime(2027, 1, 1, tzinfo=KST))
        self.assertEqual(main._parse_notify_slack_until("2027-01-15T00:00"), datetime(2027, 1, 15, tzinfo=KST))
        self.assertEqual(main._parse_notify_slack_until("garbage"), datetime(2027, 1, 1, tzinfo=KST))


class CsvReplaceScope(unittest.TestCase):
    def setUp(self):
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)

    def _upload(self, body, replace):
        upload = UploadFile(file=io.BytesIO((CSV_HEADER + body).encode("utf-8")), filename="schedule.csv")
        with SessionLocal() as db:
            return asyncio.run(main.import_schedule_entries_csv(file=upload, replace_existing=replace, db=db, _user=None))

    def _leagues(self):
        with SessionLocal() as db:
            return sorted((row.league, row.home_team) for row in db.query(ScheduleEntry).all())

    def test_replace_keeps_other_leagues(self):
        with SessionLocal() as db:
            db.add_all([entry("K3", home="축구홈"), entry("KBL", home="옛농구")])
            db.commit()
        result = self._upload("KBL,,2026-12-04,19:00,새농구,원정,,,\n", replace=True)
        self.assertTrue(result["replaced"])
        self.assertEqual(self._leagues(), [("K3", "축구홈"), ("KBL", "새농구")])

    def test_replace_same_key_in_csv_updates(self):
        with SessionLocal() as db:
            db.add(entry("K3", home="축구홈"))
            db.commit()
        result = self._upload("KBL,,2026-12-03,19:00,농구홈,원정,,,\nKBL,,2026-12-03,19:00,농구홈,원정,분석관,,\n", replace=True)
        self.assertEqual((result["created"], result["updated"]), (1, 1))
        self.assertEqual(self._leagues(), [("K3", "축구홈"), ("KBL", "농구홈")])

    def test_merge_mode_unchanged(self):
        with SessionLocal() as db:
            db.add(entry("KBL", home="옛농구"))
            db.commit()
        self._upload("KBL,,2026-12-04,19:00,새농구,원정,,,\n", replace=False)
        self.assertEqual(self._leagues(), [("KBL", "새농구"), ("KBL", "옛농구")])


if __name__ == "__main__":
    unittest.main()
