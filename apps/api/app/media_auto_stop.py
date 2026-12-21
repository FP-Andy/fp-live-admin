"""미디어 서버(live-admin-media) 자동 끄기·켜기 (2026-12-09).

규칙(승준 12-09): **FLA 목록에 보관 안 된 경기가 하나라도 있으면 켜 둔다. 모든 경기가 보관되어
목록이 비면 끈다.** 종목 상관없이(축구·풋살·농구) FLA 목록 기준.

"FLA 목록"(코드 기준) — FLA 운영 현황 화면(``/admin/dashboard``)이 부르는 ``GET /api/dashboard/matches``
의 "진행 중" 목록: ``Match.archived = false AND Match.competition_class <> 'FPA'``(종목별로 나눠 보여 줄 뿐
조건은 같다). 종목 셋을 합친 것이 아래 ``open_matches``.

녹화가 끊기면 분석 원본이 사라지므로, 목록이 비어도 아래 중 하나라도 해당하면 끄지 않는다:

1. 스트림 게이트웨이(미디어 서버 안 ``gateway-ffmpeg``, ``GET {GATEWAY_API_BASE}/matches/status``)에
   ``RUNNING``(ffmpeg 가 입력을 받아 HLS 를 만드는 중) 또는 ``RETRYING``(러너가 입력을 기다리는 중) 줄이 있다.
   보관할 때 [스트림도 정지]를 고르면 그 경기 줄은 사라진다.
2. 농구 녹화 sidecar(``app-recording``, ``recording_engine.Recorder``)에 ``desired=true`` 녹화가 있다 —
   미디어 서버 RTMP 를 직접 당겨 30초 조각으로 저장하는 중이거나 OBS 를 기다리는 중. 내부 주소
   ``{MEDIA_AUTO_STOP_RECORDING_URL}/health`` 의 ``active`` 로 본다(nginx 로 밖에 열리지 않는 경로).
3. 위 둘 중 하나라도 확인이 안 되면 ``unknown_minutes``(기본 30분) 동안 보류한다. 그만큼 계속 확인이 안 되면
   (게이트웨이·녹화 컨테이너가 죽어 있으면 받는 스트림도 없으므로) 없다고 본다.

끄기 순서(GPU 자동 끄기와 같은 틀): 목록 빔 + 스트림 없음 → 끄기 예고(슬랙 1회) → 유예(기본 10분) 동안
새 경기가 생기거나 보관을 되돌리거나 스트림이 들어오면 취소 → 그대로면 stop 직전에 목록을 한 번 더 세고 끔
(슬랙 1회·감사 로그). 켠 직후 15분은 끄지 않는다. "자동 끄기 잠시 끄기"(정한 시각까지, 저절로 풀림).

켜기(대칭): 꺼져 있을 때 보관 안 된 경기가 생기면 켠다. 단 사람이 손으로 끈 뒤에는 그 뒤에 **새로 만든**
경기가 있을 때만 켠다(손으로 끈 사람의 판단을 남아 있던 경기로 뒤집지 않는다). 녹화 sidecar 가 녹화를 걸면
이미 스스로 start 를 부른다(recording_service.start). 끄는 중(stopping)이면 꺼진 뒤 켠다.

판단 상태는 ``media_auto_stop_state`` 한 행. 새 표라 시작 때 ``create_all`` 이 만든다(손 DDL 없음).
기본 꺼짐(``MEDIA_AUTO_STOP_ENABLED=1`` 일 때만 돈다) — 되돌리기는 이 값을 0 으로.

12-18 추가(승준):

- **시간 상한**: 보관 안 된 경기가 남아 있어도 스트림·녹화가 ``idle_cap_minutes``(기본 3시간) 동안 없으면
  같은 순서(예고 → 유예 → 끔)로 끈다. 경기 뒤 보관을 잊어 서버가 며칠 켜져 있던 일(12-15~17) 방지.
  HLS 는 ``delete_segments`` 실시간 전용이라 경기 뒤 다시 보기는 미디어 서버를 거치지 않는다.
  시계는 마지막 스트림·녹화, 켜진 시각, 가장 최근에 만든 보관 안 된 경기 중 늦은 쪽부터 잰다.
  이렇게 끈 뒤에는 남아 있던 경기로 다시 켜지 않는다(그 뒤 새로 만든 경기만 켜는 이유).
- **경기 전후 보호**: 일정 표(``schedule_entries``)에 경기 ``schedule_lead_minutes``(60분) 전부터
  시작 ``schedule_after_minutes``(30분) 뒤 사이인 경기가 있으면 끄지 않는다. 일정 60분 전 알림 때
  꺼져 있으면 켜는 일(``main._schedule_media_auto_start_if_due``)과 짝 — FLA 경기를 만들기 전에 꺼지지 않게.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import notify_channels
from .db import Base
from .gpu_auto_stop import (HOLD_MAX_CHOSEN_MINUTES, HOLD_MAX_MINUTES, KST_OFFSET, STOPPED_STATES,
                            STOPPING_STATES, next_kst_midnight)
from .models import AuditLog, Match, ScheduleEntry

logger = logging.getLogger("media_auto_stop")

STATE_ID = "media-server"
FLA_EXCLUDED_CLASS = "FPA"
SPORT_LABELS = {"FOOTBALL": "축구", "FUTSAL": "풋살", "BASKETBALL": "농구"}
# 게이트웨이 status.sh 가 내는 상태 중 "스트림을 받는 중·받으려는 중"
GATEWAY_LIVE = ("RUNNING", "RETRYING")
DEFAULT_RECORDING_URL = "http://recording:8010"
# 시간 상한으로 끌 때 감사 로그·결과에 남기는 이유 값
STOP_REASON_EMPTY = "list_empty"
STOP_REASON_IDLE = "idle_cap"


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    enabled: bool
    check_seconds: int = 60
    # 목록이 빈 뒤 끄기까지(예고 → 끔). 0 이면 예고 없이 바로 끈다.
    grace_minutes: int = 10
    # 켠 직후 최소 유지 시간.
    min_on_minutes: int = 15
    # 사람이 손으로 끈 뒤 자동으로 켜지 않는 시간(이 뒤에도 "새 경기"가 있어야 켠다).
    manual_hold_minutes: int = 10
    # 스트림 확인이 안 될 때 보류하는 최대 시간.
    unknown_minutes: int = 30
    auto_start: bool = True
    slack_webhook_url: str = ""
    # 경기 일정 공간(Google Chat). 슬랙은 slack_until 전까지만 같이 보낸다(2026-12-21, notify_channels).
    chat_webhook_url: str = ""
    slack_until: datetime | None = None
    # 빈 값이면 녹화 확인을 건너뛴다(녹화 컨테이너가 없는 환경).
    recording_url: str = DEFAULT_RECORDING_URL
    # 보관 안 된 경기가 있어도 스트림·녹화가 이만큼 없으면 끈다. 0 이면 쓰지 않는다.
    idle_cap_minutes: int = 180
    # 일정 경기 시작 몇 분 전부터 끄지 않는지(일정 알림과 같은 값) / 시작 몇 분 뒤까지.
    schedule_lead_minutes: int = 60
    schedule_after_minutes: int = 30
    # 일정 60분 전 알림 때 꺼져 있으면 켠다.
    schedule_start: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            enabled=_flag("MEDIA_AUTO_STOP_ENABLED", "0"),
            check_seconds=_int("MEDIA_AUTO_STOP_CHECK_SECONDS", 60, 30),
            grace_minutes=_int("MEDIA_AUTO_STOP_GRACE_MINUTES", 10, 0),
            min_on_minutes=_int("MEDIA_AUTO_STOP_MIN_ON_MINUTES", 15, 0),
            manual_hold_minutes=_int("MEDIA_AUTO_START_MANUAL_HOLD_MINUTES", 10, 0),
            unknown_minutes=_int("MEDIA_AUTO_STOP_UNKNOWN_MINUTES", 30, 5),
            auto_start=_flag("MEDIA_AUTO_START_ENABLED", "1"),
            slack_webhook_url=(
                os.getenv("MEDIA_AUTO_STOP_SLACK_WEBHOOK_URL", "").strip()
                or os.getenv("SYSTEM_MONITOR_SLACK_WEBHOOK_URL", "").strip()
            ),
            chat_webhook_url=notify_channels.schedule_chat_webhook_from_env(),
            slack_until=notify_channels.slack_until_from_env(),
            recording_url=os.getenv("MEDIA_AUTO_STOP_RECORDING_URL", DEFAULT_RECORDING_URL).strip().rstrip("/"),
            idle_cap_minutes=_int("MEDIA_AUTO_STOP_IDLE_CAP_MINUTES", 180, 0),
            schedule_lead_minutes=_int("SCHEDULE_SLACK_REMINDER_MINUTES", 60, 1),
            schedule_after_minutes=_int("MEDIA_AUTO_STOP_SCHEDULE_AFTER_MINUTES", 30, 0),
            schedule_start=_flag("MEDIA_SCHEDULE_START_ENABLED", "1"),
        )

    @property
    def schedule_start_active(self) -> bool:
        return self.enabled and self.schedule_start


class MediaAutoStopState(Base):
    __tablename__ = "media_auto_stop_state"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    # 시각은 다른 표와 같이 UTC naive.
    last_state: Mapped[str | None] = mapped_column(String, nullable=True)
    running_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    open_matches: Mapped[int | None] = mapped_column(Integer, nullable=True)
    open_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    streams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stream_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    stream_unknown_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    warned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_stop_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_start_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_manual_stop_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    start_pending_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 스트림·녹화가 마지막으로 없어진 시각(시간 상한 시계). 스트림이 있으면 비운다.
    idle_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 시간 상한으로 끈 시각. 다시 켜질 때까지 남아 있던 경기로는 켜지 않는다.
    idle_stop_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hold_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hold_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    hold_by: Mapped[str | None] = mapped_column(String, nullable=True)
    last_decision: Mapped[str | None] = mapped_column(String, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


@dataclass
class MediaWork:
    open_matches: int = 0
    open_by_sport: dict = field(default_factory=dict)
    gateway_live: int | None = None  # None = 확인 안 함(설정 없음)
    gateway_error: str | None = None
    recordings: int | None = None
    recording_error: str | None = None
    recording_legacy: bool = False

    @property
    def streams(self) -> int:
        return (self.gateway_live or 0) + (self.recordings or 0)

    @property
    def stream_unknown(self) -> bool:
        return bool(self.gateway_error or self.recording_error)

    def open_text(self) -> str | None:
        parts = [f"{SPORT_LABELS.get(sport, sport)} {count}" for sport, count in sorted(self.open_by_sport.items()) if count]
        return ", ".join(parts) or None

    def stream_text(self) -> str | None:
        parts = []
        if self.gateway_live:
            parts.append(f"게이트웨이 {self.gateway_live}")
        if self.recordings:
            parts.append(f"농구 녹화 {self.recordings}")
        if self.gateway_error:
            parts.append("게이트웨이 확인 안 됨")
        if self.recording_error:
            parts.append("녹화 확인 안 됨")
        return ", ".join(parts) or None

    def summary(self) -> dict:
        return {
            "open_matches": self.open_matches,
            "open_by_sport": dict(self.open_by_sport),
            "gateway_live": self.gateway_live,
            "gateway_error": self.gateway_error,
            "recordings": self.recordings,
            "recording_error": self.recording_error,
        }


def fla_open_query(db: Session):
    """FLA 목록(운영 현황 "진행 중")에 보이는 경기 — list_dashboard_matches 와 같은 조건."""
    return db.query(Match).filter(Match.archived.is_(False), Match.competition_class != FLA_EXCLUDED_CLASS)


def count_open_matches(db: Session) -> dict[str, int]:
    rows = (fla_open_query(db).with_entities(Match.sport, func.count(Match.id))
            .group_by(Match.sport).order_by(None).all())
    return {sport: int(count) for sport, count in rows}


def newest_open_created_at(db: Session) -> datetime | None:
    return fla_open_query(db).with_entities(func.max(Match.created_at)).order_by(None).scalar()


def schedule_leagues() -> set[str]:
    """일정 알림에 미디어 서버를 붙이는 리그(main.SCHEDULE_MEDIA_SERVER_LEAGUES 와 같은 env)."""
    return {item.strip().upper() for item in os.getenv("SCHEDULE_MEDIA_SERVER_LEAGUES", "*").split(",") if item.strip()}


def schedule_needs_media(row: ScheduleEntry, leagues: set[str] | None = None) -> bool:
    leagues = schedule_leagues() if leagues is None else leagues
    return "*" in leagues or (row.league or "").strip().upper() in leagues


def schedule_kickoff_utc(row: ScheduleEntry) -> datetime | None:
    """일정의 날짜·시각(한국 시간 문자열)을 UTC naive 로."""
    try:
        kst = datetime.strptime(f"{row.match_date} {row.kickoff_time}", "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None
    return kst - KST_OFFSET


def schedule_rows_near(db: Session, now: datetime, *, before_minutes: int,
                       after_minutes: int) -> list[tuple[ScheduleEntry, datetime]]:
    """시작 ``before_minutes`` 전 ≤ 지금 < 시작 ``after_minutes`` 뒤인 일정(미디어 서버가 필요한 리그만)."""
    kst_today = (now + KST_OFFSET).date()
    dates = [(kst_today + timedelta(days=offset)).strftime("%Y-%m-%d") for offset in (-1, 0, 1)]
    leagues = schedule_leagues()
    found = []
    rows = (db.query(ScheduleEntry).filter(ScheduleEntry.match_date.in_(dates))
            .order_by(ScheduleEntry.match_date.asc(), ScheduleEntry.kickoff_time.asc()).all())
    for row in rows:
        kickoff = schedule_kickoff_utc(row)
        if kickoff is None or not schedule_needs_media(row, leagues):
            continue
        if kickoff - timedelta(minutes=before_minutes) <= now < kickoff + timedelta(minutes=after_minutes):
            found.append((row, kickoff))
    return found


def gateway_live_count(status: dict) -> int:
    count = 0
    for line in (status or {}).get("lines") or []:
        if not isinstance(line, str):
            continue
        parts = line.split(maxsplit=2)
        if len(parts) >= 2 and parts[1] in GATEWAY_LIVE:
            count += 1
    return count


class LegacyRecordingHealth(ValueError):
    """녹화 컨테이너가 살아 있지만 옛 버전이라 녹화 중인지 알 수 없음(/health 에 active 없음)."""


def fetch_recording_activity(base_url: str) -> dict:
    with httpx.Client(timeout=httpx.Timeout(5.0, connect=3.0)) as client:
        response = client.get(base_url + "/health")
        response.raise_for_status()
        value = response.json()
    if not isinstance(value, dict) or not isinstance(value.get("active"), int):
        # 예전 녹화 컨테이너(active 없음)는 녹화 중인지 알 수 없다. 살아는 있으므로 "죽어서 녹화도 없다"로
        # 볼 수 없다 → 시간이 지나도 끄지 않는다(run_tick). 배포 워크플로가 recording 을 다시 만들지 않으므로
        # 기능을 켜기 전에 녹화 없는 시간에 손으로 다시 빌드한다.
        raise LegacyRecordingHealth("녹화 컨테이너가 옛 버전(active 없음) — 다시 빌드 필요")
    return value


def collect_media_work(db: Session, gateway: Callable[[], dict] | None,
                       recordings: Callable[[], dict] | None, *, check_streams: bool = True) -> MediaWork:
    work = MediaWork()
    work.open_by_sport = count_open_matches(db)
    work.open_matches = sum(work.open_by_sport.values())
    if not check_streams:
        return work
    if gateway is not None:
        try:
            work.gateway_live = gateway_live_count(gateway())
        except Exception as exc:  # 확인 실패 = 모름. run_tick 이 보류로 처리한다.
            work.gateway_error = (str(getattr(exc, "detail", "") or exc)[:300]) or exc.__class__.__name__
    if recordings is not None:
        try:
            work.recordings = int(recordings().get("active") or 0)
        except Exception as exc:
            work.recording_error = str(exc)[:300] or exc.__class__.__name__
            work.recording_legacy = isinstance(exc, LegacyRecordingHealth)
    return work


def load_state(db: Session) -> MediaAutoStopState:
    state = db.get(MediaAutoStopState, STATE_ID)
    if state is None:
        state = MediaAutoStopState(id=STATE_ID)
        db.add(state)
        db.flush()
    return state


def hold_active(state: MediaAutoStopState | None, now: datetime) -> bool:
    return bool(state and state.hold_until and now < state.hold_until)


@dataclass
class TickResult:
    decision: str
    stopped: bool = False
    started: bool = False
    warned: bool = False
    state: str | None = None
    error: str | None = None
    reason: str | None = None
    work: dict | None = None


def _kst(now: datetime) -> str:
    return f"{(now + KST_OFFSET):%m-%d %H:%M} KST"


def _safe_notify(notify: Callable[[str], None] | None, message: str) -> None:
    if not notify:
        return
    try:
        notify(message)
    except Exception as exc:  # 알림 실패가 켜기·끄기 기록을 되돌리면 안 된다.
        logger.warning("media auto on/off: notice failed: %s", exc)


def run_tick(
    db: Session,
    *,
    now: datetime,
    settings: Settings,
    control: Callable[[str], dict],
    gateway: Callable[[], dict] | None = None,
    recordings: Callable[[], dict] | None = None,
    notify: Callable[[str], None] | None = None,
) -> TickResult:
    """한 번 판단한다. 예외를 밖으로 내지 않는다 — 실패는 기록하고 다음 차례에 다시 본다."""
    state = load_state(db)
    previous_check = state.last_checked_at
    state.last_checked_at = now
    state.updated_at = now

    def finish(result: TickResult) -> TickResult:
        state.last_decision = result.decision
        state.last_error = result.error
        db.commit()
        return result

    try:
        status = control("status")
        media_state = str(status.get("state") or "unknown").lower()
    except Exception as exc:
        logger.warning("media auto on/off: status check failed: %s", exc)
        return finish(TickResult("status_failed", error=f"상태 확인 실패: {str(getattr(exc, 'detail', '') or exc)[:300]}"))

    if media_state != "running":
        return _tick_not_running(db, state, now, settings, control, recordings, notify, media_state, finish)

    if (state.last_state != "running" or state.running_since is None or previous_check is None
            or now - previous_check > timedelta(minutes=20)):
        # 처음 보았거나(녹화 sidecar·사람이 켬) 관측이 오래 끊김 → 지금 막 켜진 것으로 본다(늦게 끄는 쪽).
        state.running_since = now
        state.idle_since = None
    state.last_state = "running"
    state.start_pending_reason = None
    if not (state.last_stop_requested_at and now - state.last_stop_requested_at < timedelta(minutes=15)):
        # 끈 직후 상태가 잠깐 running 으로 보여도 시간 상한 기록은 지우지 않는다(지우면 남은 경기로 다시 켜짐).
        state.idle_stop_at = None

    work = collect_media_work(db, gateway, recordings)
    state.open_matches = work.open_matches
    state.open_detail = work.open_text()
    state.streams = work.streams
    state.stream_detail = work.stream_text()
    state.stream_unknown_since = (state.stream_unknown_since or now) if work.stream_unknown else None
    if work.streams:
        state.idle_since = None
    elif not work.stream_unknown:
        state.idle_since = state.idle_since or now

    def cancel_warning() -> bool:
        if state.warned_at is None:
            return False
        state.warned_at = None
        return True

    stop_reason = STOP_REASON_EMPTY
    if work.open_matches:
        idle_from = None
        if not work.streams and state.idle_since is not None and settings.idle_cap_minutes > 0:
            newest = newest_open_created_at(db)
            idle_from = max(value for value in (state.idle_since, state.running_since, newest) if value is not None)
        if idle_from is None or now - idle_from < timedelta(minutes=settings.idle_cap_minutes):
            cancelled = cancel_warning()
            return finish(TickResult("warn_cancelled" if cancelled else "matches_open", state=media_state,
                                     work=work.summary()))
        # 경기는 남아 있지만 스트림·녹화가 상한 넘게 없음 → 아래 끄기 순서로.
        stop_reason = STOP_REASON_IDLE

    if work.streams:
        cancelled = cancel_warning()
        return finish(TickResult("warn_cancelled" if cancelled else "streaming", state=media_state, work=work.summary()))

    if work.recording_legacy:
        # 옛 녹화 컨테이너: 녹화 중인지 끝내 알 수 없으니 시간이 지나도 끄지 않는다.
        cancel_warning()
        return finish(TickResult("recording_legacy", state=media_state, work=work.summary(),
                                 error="녹화 컨테이너가 옛 버전이라 녹화 중인지 알 수 없어 끄지 않음 — recording 다시 빌드 필요"))

    if work.stream_unknown and now - state.stream_unknown_since < timedelta(minutes=settings.unknown_minutes):
        cancel_warning()
        return finish(TickResult("stream_unknown", state=media_state, work=work.summary(),
                                 error=f"스트림 확인 실패: {work.stream_text()}"))
    # (unknown_minutes 넘게 계속 확인이 안 되면 받는 스트림 없음으로 보고 아래로 진행한다.)

    if schedule_rows_near(db, now, before_minutes=settings.schedule_lead_minutes,
                          after_minutes=settings.schedule_after_minutes):
        cancel_warning()
        return finish(TickResult("schedule_window", state=media_state, work=work.summary()))

    if hold_active(state, now):
        cancel_warning()
        return finish(TickResult("held", state=media_state, work=work.summary()))

    on_since = max(value for value in (state.running_since, state.last_start_requested_at) if value is not None)
    if now - on_since < timedelta(minutes=settings.min_on_minutes):
        return finish(TickResult("min_on_hold", state=media_state, work=work.summary()))

    if state.last_stop_requested_at and now - state.last_stop_requested_at < timedelta(minutes=15):
        return finish(TickResult("stop_pending", state=media_state, work=work.summary()))

    if settings.grace_minutes > 0:
        if state.warned_at is None:
            state.warned_at = now
            outcome = finish(TickResult("warned", warned=True, state=media_state, work=work.summary()))
            if stop_reason == STOP_REASON_IDLE:
                _safe_notify(notify, f"보관 안 된 경기가 {work.open_matches}개 있지만 "
                                     f"{_hours_text(settings.idle_cap_minutes)} 동안 스트림·녹화가 없어 미디어 서버를 "
                                     f"{settings.grace_minutes}분 뒤 끕니다. 그 사이 송출을 시작하거나 경기를 만들면 "
                                     f"취소됩니다. ({_kst(now)})")
            else:
                _safe_notify(notify, f"FLA 목록에 보관 안 된 경기가 없어 미디어 서버를 {settings.grace_minutes}분 뒤 끕니다. "
                                     f"그 사이 경기를 만들거나 송출을 시작하면 취소됩니다. ({_kst(now)})")
            return outcome
        if now - state.warned_at < timedelta(minutes=settings.grace_minutes):
            return finish(TickResult("warning", state=media_state, work=work.summary()))

    # stop 직전에 목록을 한 번 더 센다(판단과 stop 사이에 생긴 경기를 놓치지 않게).
    # 시간 상한으로 끄는 중이면 남은 경기는 이미 알고 있으니 예고 뒤에 새로 만든 경기만 본다
    # (예고 전에 만든 경기는 시간 상한 시계에 이미 들어가 있다 — idle_since 기준이면 쉬는 중 만든 경기가
    # 끝없이 취소를 일으킨다, 12-18 검증).
    recheck = fla_open_query(db)
    if stop_reason == STOP_REASON_IDLE:
        recheck = recheck.filter(Match.created_at > (state.warned_at or now))
    if recheck.order_by(None).count():
        cancel_warning()
        return finish(TickResult("warn_cancelled", state=media_state, work=work.summary()))

    try:
        result = control("stop")
    except Exception as exc:
        logger.warning("media auto on/off: stop request failed: %s", exc)
        return finish(TickResult("stop_failed", state=media_state, work=work.summary(),
                                 error=f"종료 요청 실패: {str(getattr(exc, 'detail', '') or exc)[:300]}"))

    state.last_stop_requested_at = now
    state.running_since = None
    state.warned_at = None
    state.idle_stop_at = now if stop_reason == STOP_REASON_IDLE else None
    state.last_state = str(result.get("state") or "stopping").lower() if isinstance(result, dict) else "stopping"
    db.add(AuditLog(
        action="MEDIA_EC2_AUTO_STOP",
        target_type="system",
        target_id=str((result or {}).get("instance_id") or STATE_ID),
        actor_name="미디어 서버 자동 끄기",
        severity="WARN",
        details={
            "reason": stop_reason,
            "idle_cap_minutes": settings.idle_cap_minutes if stop_reason == STOP_REASON_IDLE else None,
            "idle_since": state.idle_since.isoformat() if state.idle_since else None,
            "grace_minutes": settings.grace_minutes,
            "work": work.summary(),
            "stream_unknown_since": state.stream_unknown_since.isoformat() if state.stream_unknown_since else None,
            "result_state": (result or {}).get("state"),
            "detail": (result or {}).get("detail"),
        },
        created_at=now,
    ))
    outcome = finish(TickResult("stopped", stopped=True, state=media_state, work=work.summary(), reason=stop_reason))
    if stop_reason == STOP_REASON_IDLE:
        _safe_notify(notify, f"{_hours_text(settings.idle_cap_minutes)} 동안 스트림·녹화가 없어 미디어 서버를 껐습니다"
                             f"(보관 안 된 경기 {work.open_matches}개는 그대로). 새 경기를 만들거나 System Control 에서 "
                             f"켜면 다시 켜집니다. ({_kst(now)})")
    else:
        _safe_notify(notify, f"FLA 목록이 비어 미디어 서버를 껐습니다. 경기를 만들면 다시 켜집니다(약 2분). ({_kst(now)})")
    return outcome


def _hours_text(minutes: int) -> str:
    return f"{minutes // 60}시간" if minutes % 60 == 0 else f"{minutes}분"


def _start_reason(db: Session, state: MediaAutoStopState, recordings_active: int) -> str | None:
    manual_last = bool(state.last_manual_stop_at and (state.last_stop_requested_at is None
                                                      or state.last_manual_stop_at >= state.last_stop_requested_at))
    query = fla_open_query(db)
    cutoff = state.last_manual_stop_at if manual_last else None
    if state.idle_stop_at and (cutoff is None or state.idle_stop_at > cutoff):
        # 시간 상한으로 끈 뒤에도 남아 있던 경기로는 다시 켜지 않는다.
        cutoff = state.idle_stop_at
    if cutoff is not None:
        # 손으로 끈 뒤에는 그 뒤에 새로 만든 경기만 켜는 이유가 된다.
        query = query.filter(Match.created_at > cutoff)
    row = query.order_by(Match.created_at.desc()).first()
    if row is not None:
        return f"보관 안 된 경기({row.name or row.id})"
    if recordings_active:
        return f"농구 녹화 대기 {recordings_active}건"
    return None


def _tick_not_running(db, state, now, settings, control, recordings, notify, media_state, finish) -> TickResult:
    state.last_state = media_state
    state.warned_at = None
    state.open_matches = None
    state.streams = None
    state.stream_detail = None
    state.stream_unknown_since = None
    if media_state in STOPPED_STATES | STOPPING_STATES:
        state.running_since = None
    if not settings.auto_start or media_state not in STOPPED_STATES | STOPPING_STATES:
        return finish(TickResult("not_running", state=media_state))

    if state.last_manual_stop_at and now - state.last_manual_stop_at < timedelta(minutes=settings.manual_hold_minutes):
        state.start_pending_reason = None
        return finish(TickResult("manual_hold", state=media_state))

    active = 0
    if recordings is not None:
        try:
            active = int(recordings().get("active") or 0)
        except Exception:
            active = 0  # 꺼져 있을 때 녹화 확인 실패는 켜는 이유가 아니다(녹화는 걸 때 스스로 켠다).
    reason = _start_reason(db, state, active) or state.start_pending_reason
    if reason is None:
        return finish(TickResult("not_running", state=media_state))

    if media_state in STOPPING_STATES:
        state.start_pending_reason = reason
        return finish(TickResult("start_after_stop", state=media_state, reason=reason))

    if state.last_start_requested_at and now - state.last_start_requested_at < timedelta(minutes=5):
        return finish(TickResult("start_pending", state=media_state, reason=reason))

    try:
        result = control("start")
    except Exception as exc:
        logger.warning("media auto on/off: start request failed: %s", exc)
        # 실패도 요청 시각으로 남겨 5분 뒤에 다시 시도한다(Lambda 장애 때 매분 부르지 않게).
        state.last_start_requested_at = now
        return finish(TickResult("start_failed", state=media_state, reason=reason,
                                 error=f"켜기 요청 실패: {str(getattr(exc, 'detail', '') or exc)[:300]}"))

    state.last_start_requested_at = now
    state.start_pending_reason = None
    state.last_state = str(result.get("state") or "pending").lower() if isinstance(result, dict) else "pending"
    db.add(AuditLog(
        action="MEDIA_EC2_AUTO_START",
        target_type="system",
        target_id=str((result or {}).get("instance_id") or STATE_ID),
        actor_name="미디어 서버 자동 켜기",
        severity="WARN",
        details={"reason": reason, "result_state": (result or {}).get("state"), "detail": (result or {}).get("detail")},
        created_at=now,
    ))
    outcome = finish(TickResult("started", started=True, state=media_state, reason=reason))
    _safe_notify(notify, f"미디어 서버를 켰습니다 — 이유: {reason}. 켜지는 데 약 2분 걸립니다. ({_kst(now)})")
    return outcome


def note_manual_start(db: Session, now: datetime) -> None:
    state = load_state(db)
    state.running_since = now
    state.last_state = "running"
    state.last_start_requested_at = now
    state.last_stop_requested_at = None
    state.last_manual_stop_at = None
    state.idle_stop_at = None
    state.idle_since = None
    state.warned_at = None
    state.start_pending_reason = None
    state.updated_at = now


def note_schedule_start(db: Session, now: datetime) -> None:
    """일정 60분 전 알림이 켰을 때. 켠 직후 유지 시간·시간 상한 시계를 여기서부터 잰다."""
    state = load_state(db)
    state.last_start_requested_at = now
    state.idle_stop_at = None
    state.idle_since = None
    state.warned_at = None
    state.start_pending_reason = None
    state.updated_at = now


def note_manual_stop(db: Session, now: datetime) -> None:
    state = load_state(db)
    state.running_since = None
    state.last_state = "stopping"
    state.last_manual_stop_at = now
    state.warned_at = None
    state.start_pending_reason = None
    state.updated_at = now


def set_hold(db: Session, now: datetime, *, minutes: int | None, until_midnight: bool, reason: str,
             actor: str | None, until: datetime | None = None) -> MediaAutoStopState:
    """자동 끄기를 정한 시각까지 끈다. 셋 다 없으면 푼다(GPU set_hold 와 같은 범위)."""
    state = load_state(db)
    if until is not None:
        if until < now + timedelta(minutes=10) or until > now + timedelta(minutes=HOLD_MAX_CHOSEN_MINUTES):
            raise ValueError("hold_until_out_of_range")
    elif until_midnight:
        until = next_kst_midnight(now)
    elif minutes:
        until = now + timedelta(minutes=max(10, min(HOLD_MAX_MINUTES, int(minutes))))
    state.hold_until = until
    state.hold_reason = ((reason or "").strip()[:200] or None) if until else None
    state.hold_by = actor if until else None
    if until:
        state.warned_at = None
    state.updated_at = now
    return state


def status_line(state: MediaAutoStopState | None, now: datetime, settings: Settings) -> str:
    """System 화면 미디어 서버 카드의 한 줄."""
    if not settings.enabled:
        return "자동 끄기 꺼짐"
    if state is None or state.last_checked_at is None:
        return "아직 확인 전"
    last = (state.last_state or "").lower()
    if last in STOPPED_STATES:
        if not settings.auto_start:
            return "꺼짐"
        if settings.schedule_start:
            return "꺼짐 — 경기를 만들거나 일정 1시간 전이면 자동으로 켜짐"
        return "꺼짐 — 경기를 만들면 자동으로 켜짐"
    if last in STOPPING_STATES:
        return "끄는 중" + (" — 꺼지면 다시 켬" if state.start_pending_reason else "")
    if last == "pending":
        return "켜는 중 (약 2분)"
    if last != "running":
        return "상태 확인 안 됨"
    if state.last_decision == "schedule_window" and not state.streams:
        return "경기 일정 전후 — 켜 둠"
    if state.open_matches and state.warned_at:
        left = max(0, int(((state.warned_at + timedelta(minutes=settings.grace_minutes)) - now).total_seconds()))
        return (f"보관 안 된 경기 {state.open_matches}개, 스트림·녹화 {_hours_text(settings.idle_cap_minutes)} 없음"
                f" — {max(1, -(-left // 60))}분 뒤 끔")
    if state.open_matches:
        return f"보관 안 된 경기 {state.open_matches}개 — 켜 둠" + (f" ({state.open_detail})" if state.open_detail else "")
    if state.streams:
        return f"스트림 수신 중 — 켜 둠 ({state.stream_detail})"
    if state.last_decision == "recording_legacy":
        return "녹화 컨테이너가 옛 버전 — 녹화 확인이 안 돼 켜 둠"
    if state.last_decision == "stream_unknown":
        return f"스트림 확인 안 됨 — 켜 둠 ({state.stream_detail})"
    if hold_active(state, now):
        return f"목록 비어 있음 — 자동 끄기 잠시 꺼 둠 ({(state.hold_until + KST_OFFSET):%H:%M}까지)"
    if state.warned_at:
        left = max(0, int(((state.warned_at + timedelta(minutes=settings.grace_minutes)) - now).total_seconds()))
        return f"목록 비어 있음 — {max(1, -(-left // 60))}분 뒤 끔"
    if state.last_decision == "min_on_hold":
        return "목록 비어 있음 — 켠 직후라 잠시 유지"
    return "목록 비어 있음"


def status_payload(db: Session, now: datetime, settings: Settings) -> dict[str, Any]:
    state = db.get(MediaAutoStopState, STATE_ID)

    def iso(value: datetime | None) -> str | None:
        return value.isoformat() + "Z" if value else None

    held = hold_active(state, now)
    stop_at = state.warned_at + timedelta(minutes=settings.grace_minutes) if state and state.warned_at else None
    return {
        "enabled": settings.enabled,
        "auto_start": settings.enabled and settings.auto_start,
        "grace_minutes": settings.grace_minutes,
        "idle_cap_minutes": settings.idle_cap_minutes,
        "schedule_start": settings.schedule_start_active,
        "idle_since": iso(state.idle_since) if state else None,
        "check_seconds": settings.check_seconds,
        "slack_configured": bool(settings.slack_webhook_url),
        "google_chat_configured": bool(settings.chat_webhook_url),
        "line": status_line(state, now, settings),
        "open_matches": state.open_matches if state else None,
        "open_detail": state.open_detail if state else None,
        "streams": state.streams if state else None,
        "stream_detail": state.stream_detail if state else None,
        "last_state": state.last_state if state else None,
        "last_checked_at": iso(state.last_checked_at) if state else None,
        "warned_at": iso(state.warned_at) if state else None,
        "stop_at": iso(stop_at),
        "stop_in_seconds": max(0, int((stop_at - now).total_seconds())) if stop_at else None,
        "hold_until": iso(state.hold_until) if held else None,
        "hold_reason": state.hold_reason if held else None,
        "hold_by": state.hold_by if held else None,
        "last_stop_requested_at": iso(state.last_stop_requested_at) if state else None,
        "last_start_requested_at": iso(state.last_start_requested_at) if state else None,
        "last_manual_stop_at": iso(state.last_manual_stop_at) if state else None,
        "last_decision": state.last_decision if state else None,
        "last_error": state.last_error if state else None,
    }


# ── API 묶음: main.py 를 적게 건드리려고 라우터를 여기서 만든다 ──

def build_router(require_superuser, get_db) -> APIRouter:
    router = APIRouter()

    @router.get("/api/admin/media-auto-stop")
    def get_media_auto_stop(db: Session = Depends(get_db), _user=Depends(require_superuser)):
        return {"ok": True, "media_auto_stop": status_payload(db, datetime.utcnow(), Settings.from_env())}

    @router.post("/api/admin/media-auto-stop/hold")
    def set_media_auto_stop_hold(body: dict = Body(default={}), db: Session = Depends(get_db),
                                 user=Depends(require_superuser)):
        now = datetime.utcnow()
        minutes = body.get("minutes")
        until_raw = body.get("until")
        until = None
        if until_raw:
            try:
                parsed = datetime.fromisoformat(str(until_raw).replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(status_code=400, detail="끝 시각 형식이 올바르지 않습니다.")
            until = parsed.replace(tzinfo=None) - (parsed.utcoffset() or timedelta(0))
        try:
            state = set_hold(db, now, minutes=int(minutes) if minutes else None,
                             until_midnight=bool(body.get("untilMidnight")), reason=str(body.get("reason") or ""),
                             actor=getattr(user, "name", None) or getattr(user, "id", None), until=until)
        except ValueError:
            raise HTTPException(status_code=400, detail="끝 시각은 10분 뒤부터 24시간 안이어야 합니다.")
        db.add(AuditLog(
            actor_id=getattr(user, "id", None), actor_name=getattr(user, "name", None),
            actor_role=getattr(user, "role", None),
            action="MEDIA_AUTO_STOP_HOLD" if state.hold_until else "MEDIA_AUTO_STOP_HOLD_CLEAR",
            target_type="system", target_id=STATE_ID, severity="INFO",
            details={"hold_until": state.hold_until.isoformat() if state.hold_until else None,
                     "reason": state.hold_reason},
            created_at=now,
        ))
        db.commit()
        return {"ok": True, "media_auto_stop": status_payload(db, now, Settings.from_env())}

    return router


def _tick(session_factory, settings: Settings, control, gateway, recordings) -> TickResult:
    db = session_factory()
    try:
        return run_tick(db, now=datetime.utcnow(), settings=settings, control=control, gateway=gateway,
                        recordings=recordings, notify=notify_channels.slack_and_chat_notifier(
                            settings.slack_webhook_url, settings.chat_webhook_url, settings.slack_until))
    finally:
        db.close()


async def worker(stop_event: asyncio.Event, session_factory, control, gateway, *, control_configured: bool) -> None:
    """1분마다 판단. 기본 꺼짐. 제어 URL 이 없으면 끌 방법이 없으니 돌지 않는다."""
    settings = Settings.from_env()
    recording_url = settings.recording_url
    recordings = (lambda: fetch_recording_activity(recording_url)) if recording_url else None
    while not stop_event.is_set():
        if settings.enabled and control_configured:
            try:
                result = await asyncio.to_thread(_tick, session_factory, settings, control, gateway, recordings)
                if result.error or result.stopped or result.started or result.warned:
                    print(f"media auto-stop: {result.decision} {result.error or ''}".rstrip())
            except Exception as ex:  # DB 끊김 등도 루프를 죽이지 않는다.
                print(f"media auto-stop failed: {ex}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.check_seconds)
        except asyncio.TimeoutError:
            pass
