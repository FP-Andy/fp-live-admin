"""GPU(FHL) 서버 비용 표시 (2026-12-09 승준: "GPU 쓸 때마다 나가는 돈을 FPC에 보이게").

System 화면 GPU 카드에 "이번 달 GPU 비용"과 "지금 켜진 뒤 비용"을 보여 준다.

켜진 시간 — ``gpu_usage_span`` 표에 켜짐 구간(시작~끝)을 쌓는다.

- 1분 판단 루프(``gpu_auto_stop.run_tick``)가 제어 URL status 를 볼 때마다 ``observe`` 로 알려 준다.
  running → 열린 구간을 이어 간다(없으면 연다). stopped/stopping → 닫는다. pending(켜는 중) → 그대로.
  상태 확인 실패는 아무것도 바꾸지 않는다.
- 켜기·끄기 요청(System 화면 버튼·자동 켜고 끄기·배포 창)은 요청한 순간 바로 열고 닫는다.
  AWS 청구도 켜기 요청 ~ 끄기 요청 사이로 거의 맞는다 — 12/1~8 CloudTrail StartInstances→StopInstances
  재구성 57.94시간 vs Cost Explorer BoxUsage:g4dn.xlarge 57.9시간(2026-12-09 실측).
- 관측이 ``GAP_MINUTES`` 넘게 끊겼다가(앱 재시작·배포·장애) 다시 running 이면, 그 사이도 켜져 있었다고 본다
  (GPU 를 켜고 끄는 길은 모두 이 앱을 거치고, 끄기는 6분 넘게 걸리므로). 단 ``MAX_FILL_HOURS`` 넘게
  끊겼으면 모르는 시간으로 두고 지금부터 새로 연다(많이 세는 쪽으로 틀리지 않게).
- 처음 켤 때(표가 비어 있을 때) 이번 달 1일부터는 감사 로그(켜기·끄기 기록)로 한 번 채운다(``backfill_from_audit``).
  AWS 콘솔에서 직접 켜고 끈 것은 감사 로그에 없어 빠진다(12/1~8 에서 약 1.4시간).

자동 켜고 끄기(``GPU_AUTO_STOP_ENABLED``)가 꺼져 있어도 비용은 센다 — main 의 루프가 status 만 따로 본다.

돈 — 온디맨드 단가 × 켜진 시간(추정). 단가·환율은 설정값(``GPU_COST_USD_PER_HOUR`` 기본 0.526 = us-east-1
g4dn.xlarge Linux 온디맨드, ``GPU_COST_KRW_PER_USD`` 기본 1380). 디스크(EBS)·전송비는 넣지 않는다.
"이번 달"은 한국 날짜 기준(AWS 청구는 UTC 기준이라 월 경계 9시간이 다르다).
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, Integer, String
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base
from .models import AuditLog

logger = logging.getLogger("gpu_cost")

KST_OFFSET = timedelta(hours=9)
# 이만큼 안에 다시 running 을 보면 끊김 없이 켜져 있던 것으로 본다(1분 루프 + 앱 재시작 여유).
GAP_MINUTES = 20
# 이보다 오래 관측이 끊겼으면 그 사이는 모르는 시간으로 둔다.
MAX_FILL_HOURS = 6

RUNNING = "running"
WARMING = {"pending"}
OFF = {"stopped", "stopping", "shutting-down", "terminated"}

AUDIT_STARTS = ("HIGHLIGHT_WORKER_EC2_START", "HIGHLIGHT_WORKER_EC2_AUTO_START", "GPU_DEPLOY_START")
AUDIT_STOPS = ("HIGHLIGHT_WORKER_EC2_STOP", "HIGHLIGHT_WORKER_EC2_AUTO_STOP", "GPU_DEPLOY_STOP")


def _float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class CostSettings:
    usd_per_hour: float = 0.526
    krw_per_usd: float = 1380.0
    track: bool = True

    @classmethod
    def from_env(cls) -> "CostSettings":
        return cls(
            usd_per_hour=_float("GPU_COST_USD_PER_HOUR", 0.526),
            krw_per_usd=_float("GPU_COST_KRW_PER_USD", 1380.0),
            track=os.getenv("GPU_COST_TRACK_ENABLED", "1").strip().lower() in {"1", "true", "yes", "on"},
        )


class GpuUsageSpan(Base):
    """GPU 켜짐 구간 한 개. 시각은 다른 표와 같이 UTC naive."""
    __tablename__ = "gpu_usage_span"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    # 비어 있으면 아직 켜져 있다(열린 구간).
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    # 마지막으로 running(또는 켜기 요청)을 확인한 시각. 관측 끊김 판단용.
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 어떻게 알았나: status(1분 확인) · request(켜기 요청) · audit(감사 로그로 채움)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="status")
    # 닫힌 이유: stopped(꺼짐 확인) · stop_request(끄기 요청) · gap(관측이 너무 오래 끊김) · audit
    end_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)


def _open_span(db: Session) -> GpuUsageSpan | None:
    return (db.query(GpuUsageSpan).filter(GpuUsageSpan.ended_at.is_(None))
            .order_by(GpuUsageSpan.started_at.desc()).first())


def mark_on(db: Session, now: datetime, source: str = "status") -> GpuUsageSpan:
    """running 을 봤거나 켜기를 요청했다. 열린 구간을 이어 가거나 새로 연다."""
    span = _open_span(db)
    if span is not None:
        if now - span.last_seen_at <= timedelta(hours=MAX_FILL_HOURS):
            span.last_seen_at = max(span.last_seen_at, now)
            return span
        # 너무 오래 관측이 끊겼다 — 마지막으로 본 시각에 닫고 지금부터 새로 연다.
        span.ended_at = span.last_seen_at
        span.end_reason = "gap"
    span = GpuUsageSpan(started_at=now, last_seen_at=now, source=source)
    db.add(span)
    db.flush()
    return span


def mark_off(db: Session, now: datetime, reason: str = "stopped") -> None:
    """꺼짐·끄는 중을 봤거나 끄기를 요청했다. 열린 구간을 닫는다."""
    span = _open_span(db)
    if span is None:
        return
    # 끄기 요청은 끈 시각이 확실하다 — 확인이 좀 끊겼어도(켜기 쪽과 같은 한도) 지금 닫는다.
    limit = timedelta(hours=MAX_FILL_HOURS) if reason == "stop_request" else timedelta(minutes=GAP_MINUTES)
    if now - span.last_seen_at <= limit:
        span.ended_at = max(span.started_at, now)
    else:
        # 오래 못 본 사이 꺼졌다 — 언제 꺼졌는지 모르니 마지막으로 켜진 걸 본 시각에 닫는다.
        span.ended_at = span.last_seen_at
        reason = "gap"
    span.end_reason = reason


def observe(db: Session, now: datetime, state: str | None) -> None:
    """1분 확인 결과를 반영한다. 모르는 상태는 무시한다."""
    state = (state or "").lower()
    if state == RUNNING:
        mark_on(db, now)
    elif state in WARMING:
        span = _open_span(db)
        if span is not None:
            span.last_seen_at = max(span.last_seen_at, now)
    elif state in OFF:
        mark_off(db, now)


def safe(fn, *args, **kwargs) -> None:
    """비용 기록이 켜고 끄기 판단·버튼을 실패시키지 않게 한다(저장점 안에서 하고 실패하면 되돌린다)."""
    db: Session = args[0]
    try:
        with db.begin_nested():
            fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.warning("GPU cost: record failed: %s", exc)


def backfill_from_audit(db: Session, now: datetime) -> int:
    """표가 비어 있으면 이번 달(한국 날짜) 1일부터 지금까지를 감사 로그로 채운다. 채운 구간 수를 돌려준다."""
    if db.query(GpuUsageSpan.id).first() is not None:
        return 0
    month_start = month_start_utc(now)
    # 이번 달 기록만 쓴다. 지난달 켜기에 짝이 되는 끄기가 콘솔 조작이라 감사 로그에 없으면(11-27 실제로 그랬다)
    # 이번 달 첫 끄기까지 며칠을 켜진 것으로 잘못 센다. 그래서 1일 0시에는 꺼져 있었다고 본다.
    events = (db.query(AuditLog.created_at, AuditLog.action)
              .filter(AuditLog.action.in_(AUDIT_STARTS + AUDIT_STOPS),
                      AuditLog.created_at >= month_start, AuditLog.created_at <= now)
              .order_by(AuditLog.created_at).all())
    spans = spans_from_events([(at, "start" if action in AUDIT_STARTS else "stop") for at, action in events])
    added = 0
    for start, end in spans:
        if end is None:
            # 지금도 켜져 있을 수 있다 — 열어 두고, 다음 1분 확인이 이어 가거나 닫는다.
            db.add(GpuUsageSpan(started_at=start, last_seen_at=now, source="audit"))
        else:
            db.add(GpuUsageSpan(started_at=start, ended_at=end, last_seen_at=end, source="audit", end_reason="audit"))
        added += 1
    if added == 0:
        # 빈 표가 다음 시작 때 다시 채우지 않게 표시 행 하나(0초)를 남긴다.
        db.add(GpuUsageSpan(started_at=now, ended_at=now, last_seen_at=now, source="audit", end_reason="audit"))
    db.flush()
    return added


def spans_from_events(events: list[tuple[datetime, str]]) -> list[tuple[datetime, datetime | None]]:
    """시간순 (시각, start|stop) → 켜짐 구간. 켜진 채 또 켜기·꺼진 채 또 끄기는 무시한다."""
    spans: list[tuple[datetime, datetime | None]] = []
    opened: datetime | None = None
    for at, kind in sorted(events):
        if kind == "start" and opened is None:
            opened = at
        elif kind == "stop" and opened is not None:
            spans.append((opened, at))
            opened = None
    if opened is not None:
        spans.append((opened, None))
    return spans


def month_start_utc(now: datetime) -> datetime:
    """UTC naive now → 그 시각의 한국 달 1일 0시(UTC naive)."""
    kst = now + KST_OFFSET
    return datetime(kst.year, kst.month, 1) - KST_OFFSET


def _span_end(span: GpuUsageSpan, now: datetime) -> datetime:
    if span.ended_at is not None:
        return span.ended_at
    # 열린 구간 — 최근에 확인했으면 지금까지, 오래 못 봤으면 마지막 확인까지만 센다.
    if now - span.last_seen_at <= timedelta(minutes=GAP_MINUTES):
        return now
    return span.last_seen_at


def summary(db: Session, now: datetime, settings: CostSettings | None = None) -> dict[str, Any]:
    settings = settings or CostSettings.from_env()
    start = month_start_utc(now)
    rows = (db.query(GpuUsageSpan)
            .filter((GpuUsageSpan.ended_at.is_(None)) | (GpuUsageSpan.ended_at > start),
                    GpuUsageSpan.started_at <= now).all())
    seconds = 0.0
    for row in rows:
        lo = max(row.started_at, start)
        hi = min(_span_end(row, now), now)
        if hi > lo:
            seconds += (hi - lo).total_seconds()
    hours = seconds / 3600

    span = _open_span(db)
    current = None
    if span is not None and now - span.last_seen_at <= timedelta(minutes=GAP_MINUTES):
        run_hours = max(0.0, (now - span.started_at).total_seconds() / 3600)
        current = {
            "since": span.started_at.isoformat() + "Z",
            "hours": round(run_hours, 4),
            "usd": round(run_hours * settings.usd_per_hour, 4),
        }
    kst = now + KST_OFFSET
    return {
        "usd_per_hour": settings.usd_per_hour,
        "krw_per_usd": settings.krw_per_usd,
        "month": f"{kst.year:04d}-{kst.month:02d}",
        "month_start": start.isoformat() + "Z",
        "month_hours": round(hours, 4),
        "month_usd": round(hours * settings.usd_per_hour, 4),
        "running": current,
        "server_now": now.isoformat() + "Z",
    }


def summary_or_none(db: Session, now: datetime) -> dict[str, Any] | None:
    """System 화면용 — 비용 계산이 실패해도 화면 전체는 뜨게 한다."""
    try:
        return summary(db, now)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("GPU cost: summary failed: %s", exc)
        return None


# ── 알림 문구용 금액 (12-09 승준 "GPU 알림에 금액도") ──────────────────────────────
def krw_text(usd: float, rate: float) -> str:
    krw = usd * rate
    if krw >= 10_000:
        return f"약 {krw / 10_000:.1f}".rstrip("0").rstrip(".") + "만 원"
    if krw >= 1_000:
        return f"약 {int(round(krw / 10) * 10):,}원"
    return f"약 {int(round(krw)):,}원"


def money_text(usd: float, rate: float) -> str:
    return f"{krw_text(usd, rate)}(${usd:.2f})"


def _duration_text(hours: float) -> str:
    minutes = int(hours * 60)
    if minutes < 1:
        return "1분 미만"
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m}분"
    return f"{h}시간 {m}분" if m else f"{h}시간"


def notice_cost_text(db: Session, now: datetime, kind: str) -> str:
    """알림 끝에 붙일 금액 한 줄 — 실패하면 빈 문자열(알림은 그대로 나간다).

    start: 시간당 값 / warn: 이번 켜짐 지금까지 + 이번 달 누적 / stopped: 방금 끝난 켜짐 + 이번 달 누적."""
    try:
        settings = CostSettings.from_env()
        rate = settings.krw_per_usd
        info = summary(db, now, settings)
        month = f"{int(info['month'][5:7])}월 누적 {money_text(info['month_usd'], rate)}"
        if kind == "start":
            return f"켜 두면 시간당 {money_text(settings.usd_per_hour, rate)}."
        if kind == "warn":
            run = info.get("running")
            if run:
                return f"이번에 켜진 지 {_duration_text(run['hours'])} · {money_text(run['usd'], rate)} · {month}."
            return f"{month}."
        if kind == "stopped":
            last = (db.query(GpuUsageSpan).filter(GpuUsageSpan.ended_at.isnot(None))
                    .order_by(GpuUsageSpan.ended_at.desc()).first())
            if last is not None and now - last.ended_at <= timedelta(minutes=5):
                hours = max(0.0, (last.ended_at - last.started_at).total_seconds() / 3600)
                return f"이번에 켜져 있던 시간 {_duration_text(hours)} · {money_text(hours * settings.usd_per_hour, rate)} · {month}."
            return f"{month}."
    except Exception as exc:  # 금액 계산 실패가 켜고 끄기 알림을 막으면 안 된다
        logger.warning("GPU cost notice text failed: %s", exc)
    return ""
