"""알림 채널 공통(슬랙 종료 시각 + Google Chat) — 미디어 서버 자동 켜고 끄기 알림이 쓴다(2026-12-21)."""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import notify_channels as nc  # noqa: E402

UNTIL = nc.parse_slack_until("")  # 2027-01-01 00:00 KST


def at(iso):
    return lambda: datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)


class SlackAndChat(unittest.TestCase):
    def setUp(self):
        self.slack, self.chat = [], []
        self.slack_fail = self.chat_fail = False
        for item in (
            patch.object(nc, "post_slack", side_effect=self._slack),
            patch.object(nc, "post_google_chat", side_effect=self._chat),
        ):
            item.start()
            self.addCleanup(item.stop)

    def _slack(self, url, message):
        if self.slack_fail:
            raise RuntimeError("slack down")
        self.slack.append(message)

    def _chat(self, url, message, thread_key=None):
        if self.chat_fail:
            raise RuntimeError("chat down")
        self.chat.append((message, thread_key))

    def test_before_cutoff_both_with_day_thread(self):
        send = nc.slack_and_chat_notifier("s", "c", UNTIL, clock=at("2026-12-31T14:59:00"))
        send("끕니다")
        self.assertEqual(self.slack, ["끕니다"])
        self.assertEqual(self.chat, [("끕니다", "schedule-2026-12-31")])

    def test_after_cutoff_chat_only(self):
        send = nc.slack_and_chat_notifier("s", "c", UNTIL, clock=at("2026-12-31T15:00:00"))
        send("껐습니다")
        self.assertEqual(self.slack, [])
        self.assertEqual(self.chat, [("껐습니다", "schedule-2027-01-01")])

    def test_one_channel_failure_does_not_block_other(self):
        self.chat_fail = True
        nc.slack_and_chat_notifier("s", "c", UNTIL, clock=at("2026-12-22T00:00:00"))("x")
        self.assertEqual(self.slack, ["x"])

    def test_all_failed_raises(self):
        self.slack_fail = self.chat_fail = True
        with self.assertRaises(RuntimeError):
            nc.slack_and_chat_notifier("s", "c", UNTIL, clock=at("2026-12-22T00:00:00"))("x")

    def test_nothing_configured(self):
        self.assertIsNone(nc.slack_and_chat_notifier("", "", UNTIL))

    def test_slack_only_after_cutoff_sends_nothing_quietly(self):
        nc.slack_and_chat_notifier("s", "", UNTIL, clock=at("2027-02-01T00:00:00"))("x")
        self.assertEqual((self.slack, self.chat), ([], []))


if __name__ == "__main__":
    unittest.main()
