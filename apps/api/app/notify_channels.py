"""알림 채널 공통 — 슬랙 종료 시각과 Google Chat 수신 웹훅(2026-12-21, 슬랙 → Google Chat 전환).

경기 일정 알림(main)과 미디어 서버 자동 켜고 끄기 알림(media_auto_stop)이 같이 쓴다. 둘 다
경기 일정 공간(GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL)으로 보낸다. 슬랙은 NOTIFY_SLACK_UNTIL
(기본 2027-01-01 00:00 KST) 전까지만 같이 보낸다. never = 계속. 주소는 로그에 남기지 않는다.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx

logger = logging.getLogger("notify_channels")

KST = timezone(timedelta(hours=9))
NOTIFY_SLACK_UNTIL_DEFAULT = "2027-01-01T00:00:00+09:00"
CHAT_THREAD_OPTION = {"messageReplyOption": "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"}


def parse_slack_until(raw: str | None) -> datetime | None:
    value = (raw or "").strip()
    if value.lower() in {"never", "none", "off"}:
        return None
    try:
        parsed = datetime.fromisoformat(value or NOTIFY_SLACK_UNTIL_DEFAULT)
    except ValueError:
        parsed = datetime.fromisoformat(NOTIFY_SLACK_UNTIL_DEFAULT)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=KST)
    return parsed


def slack_until_from_env() -> datetime | None:
    return parse_slack_until(os.getenv("NOTIFY_SLACK_UNTIL"))


def schedule_chat_webhook_from_env() -> str:
    return os.getenv("GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL", "").strip()


def slack_open(until: datetime | None, now: datetime | None = None) -> bool:
    return until is None or (now or datetime.now(timezone.utc)) < until


def chat_thread_key_for_day(now: datetime | None = None) -> str:
    """경기 일정 알림과 같은 날짜 스레드(schedule-YYYY-MM-DD, KST)."""
    return f"schedule-{(now or datetime.now(timezone.utc)).astimezone(KST):%Y-%m-%d}"


def post_slack(webhook_url: str, message: str) -> None:
    with httpx.Client(timeout=5.0) as client:
        client.post(webhook_url, json={"text": message}).raise_for_status()


def post_google_chat(webhook_url: str, message: str, thread_key: str | None = None) -> None:
    body: dict = {"text": message}
    params: dict[str, str] = {}
    if thread_key:
        body["thread"] = {"threadKey": thread_key}
        params.update(CHAT_THREAD_OPTION)
    with httpx.Client(timeout=10.0) as client:
        client.post(webhook_url, params=params, json=body).raise_for_status()


def slack_and_chat_notifier(
    slack_webhook_url: str,
    chat_webhook_url: str,
    slack_until: datetime | None,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> Callable[[str], None] | None:
    """슬랙(종료 시각 전까지)과 Chat 에 한 줄씩. 한쪽 실패가 다른 쪽을 막지 않는다. 둘 다 실패하면 예외."""
    if not slack_webhook_url and not chat_webhook_url:
        return None

    def send(message: str) -> None:
        now = clock()
        tried = sent = 0
        if slack_webhook_url and slack_open(slack_until, now):
            tried += 1
            try:
                post_slack(slack_webhook_url, message)
                sent += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("notice to Slack failed: %s", exc)
        if chat_webhook_url:
            tried += 1
            try:
                post_google_chat(chat_webhook_url, message, chat_thread_key_for_day(now))
                sent += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("notice to Google Chat failed: %s", exc)
        if tried and not sent:
            raise RuntimeError("all notice channels failed")

    return send
