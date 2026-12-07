"""FinePlay 하이라이트 예약 전송.

운영자가 KST 날짜·시각을 정해 두면, 그 시각에 서버가 'FinePlay로 전송' 버튼과 **같은 함수**를
부른다. 보낼 데이터는 보내는 순간 DB 에서 다시 만든다 — 예약 뒤에 고친 내용도 그대로 실린다.

API 프로세스가 여럿이고 언제든 재시작될 수 있다. 그래서
- 예약은 DB 표(scheduled_sends)에 남긴다 — 재시작해도 그대로 있다.
- 시각이 된 예약은 조건부 UPDATE(status='scheduled' → 'sending')로 집는다. 한 줄을 바꾼 쪽만
  보낸다 — 두 프로세스가 동시에 봐도 한 번만 나간다.
- 보내는 도중 프로세스가 죽으면 'sending' 에 남는다. 다시 보내면 두 번 나갈 수 있으니
  자동으로 다시 보내지 않는다 — 오래 남은 건 실패로 바꾸고 알린다(사람이 확인 후 다시 보낸다).
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import Boolean, DateTime, Integer, String, Text, update
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import HighlightJob

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

SCHEDULED = "scheduled"
SENDING = "sending"
SENT = "sent"
FAILED = "failed"
CANCELED = "canceled"

# 이만큼 넘게 늦게 나가면 '늦게 보냄' 으로 남긴다(확인 주기보다 넉넉히).
LATE_AFTER = timedelta(minutes=2)
# 이만큼 넘게 'sending' 에 머문 예약은 보내던 프로세스가 죽은 것으로 본다.
# 씬모션 mp4 를 같이 만들면 몇 분 걸리므로 넉넉히 잡는다.
STALE_AFTER = timedelta(minutes=30)


class ScheduledSend(Base):
    __tablename__ = "scheduled_sends"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    job_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    # 보낼 시각 — UTC(naive). 다른 표의 created_at 과 같은 기준이다.
    send_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    include_scene_motion_mp4: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default=SCHEDULED, index=True)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    # 집은 프로세스의 표식. 결과는 이 표식을 가진 쪽만 쓴다.
    claim_token: Mapped[str | None] = mapped_column(String, nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    late_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)


class ScheduleError(Exception):
    """화면에 그대로 보일 사유를 담는다(호출부가 HTTP 오류로 바꾼다)."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def parse_send_at(value: object) -> datetime:
    """화면 입력 → UTC(naive). 시간대가 없으면 KST 로 읽는다(datetime-local 입력값)."""
    text = str(value or "").strip()
    if not text:
        raise ScheduleError(400, "보낼 날짜와 시각을 입력하세요.")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ScheduleError(400, "날짜·시각 형식이 맞지 않습니다.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=KST)
    # 분 단위로 맞춘다 — 확인 주기가 그보다 촘촘하지 않다.
    return parsed.astimezone(timezone.utc).replace(tzinfo=None, second=0, microsecond=0)


def to_kst_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).astimezone(KST).isoformat()


def kst_label(value: datetime) -> str:
    """'12/8 09:00' — 알림·결과 문구용."""
    k = value.replace(tzinfo=timezone.utc).astimezone(KST)
    return f"{k.month}/{k.day} {k:%H:%M}"


def serialize(row: "ScheduledSend | None") -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "status": row.status,
        "send_at": to_kst_iso(row.send_at),
        "include_scene_motion_mp4": bool(row.include_scene_motion_mp4),
        "created_by": row.created_by,
        "created_at": to_kst_iso(row.created_at),
        "finished_at": to_kst_iso(row.finished_at),
        "late_minutes": row.late_minutes,
        "result": row.result,
    }


def active(db, match_id: str) -> "ScheduledSend | None":
    """아직 안 나간(또는 나가는 중인) 예약 하나."""
    return (
        db.query(ScheduledSend)
        .filter(ScheduledSend.match_id == str(match_id), ScheduledSend.status.in_([SCHEDULED, SENDING]))
        .order_by(ScheduledSend.id.desc())
        .first()
    )


def latest(db, match_id: str) -> "ScheduledSend | None":
    """화면에 보일 예약 — 걸린 게 있으면 그것, 없으면 마지막으로 끝난 것. 취소한 건 보이지 않는다."""
    row = active(db, match_id)
    if row is not None:
        return row
    return (
        db.query(ScheduledSend)
        .filter(ScheduledSend.match_id == str(match_id), ScheduledSend.status.in_([SENT, FAILED]))
        .order_by(ScheduledSend.id.desc())
        .first()
    )


def latest_by_match(db, match_ids: list[str] | None = None) -> dict[str, dict]:
    """목록 화면용 — 매치마다 latest() 와 같은 규칙으로 한 번에 읽는다. match_ids 가 None 이면 전부."""
    query = db.query(ScheduledSend).filter(ScheduledSend.status != CANCELED)
    if match_ids is not None:
        if not match_ids:
            return {}
        query = query.filter(ScheduledSend.match_id.in_([str(m) for m in match_ids]))
    rows = query.order_by(ScheduledSend.id.desc()).all()
    out: dict[str, ScheduledSend] = {}
    for row in rows:
        current = out.get(row.match_id)
        if current is None:
            out[row.match_id] = row
        elif current.status not in (SCHEDULED, SENDING) and row.status in (SCHEDULED, SENDING):
            out[row.match_id] = row
    return {mid: serialize(row) for mid, row in out.items()}


def create(db, *, match_id: str, job_id: str, send_at: datetime, include_mp4: bool,
           actor_id: str | None, now: datetime) -> ScheduledSend:
    if send_at <= now:
        raise ScheduleError(400, "지난 시각으로는 예약할 수 없습니다.")
    # 같은 잡을 잠가 두 사람이 동시에 예약해도 하나만 생기게 한다(대회 전송 대기열과 같은 방식).
    db.query(HighlightJob).filter_by(id=job_id).populate_existing().with_for_update().first()
    if active(db, match_id) is not None:
        db.rollback()
        raise ScheduleError(409, "이미 예약이 있습니다. 시간을 바꾸거나 취소하세요.")
    row = ScheduledSend(
        match_id=str(match_id), job_id=job_id, send_at=send_at, include_scene_motion_mp4=bool(include_mp4),
        status=SCHEDULED, created_by=actor_id, created_at=now, updated_at=now,
    )
    db.add(row)
    db.flush()
    return row


def reschedule(db, *, match_id: str, send_at: datetime, now: datetime) -> ScheduledSend:
    if send_at <= now:
        raise ScheduleError(400, "지난 시각으로는 예약할 수 없습니다.")
    row = active(db, match_id)
    if row is None:
        raise ScheduleError(404, "걸려 있는 예약이 없습니다.")
    # 집기와 같은 조건부 UPDATE — 이미 나가기 시작했으면 바꾸지 않는다.
    changed = db.execute(
        update(ScheduledSend)
        .where(ScheduledSend.id == row.id, ScheduledSend.status == SCHEDULED)
        .values(send_at=send_at, updated_at=now)
    ).rowcount
    if changed != 1:
        db.rollback()
        raise ScheduleError(409, "이미 보내는 중이라 바꿀 수 없습니다.")
    db.flush()
    db.refresh(row)
    return row


def cancel(db, *, match_id: str, now: datetime) -> ScheduledSend:
    row = active(db, match_id)
    if row is None:
        raise ScheduleError(404, "걸려 있는 예약이 없습니다.")
    changed = db.execute(
        update(ScheduledSend)
        .where(ScheduledSend.id == row.id, ScheduledSend.status == SCHEDULED)
        .values(status=CANCELED, updated_at=now, finished_at=now)
    ).rowcount
    if changed != 1:
        db.rollback()
        raise ScheduleError(409, "이미 보내는 중이라 취소할 수 없습니다.")
    db.flush()
    db.refresh(row)
    return row


def claim(db, row_id: int, *, now: datetime) -> str | None:
    """시각이 된 예약을 집는다. 이 프로세스가 집었으면 표식을, 아니면 None.

    status='scheduled' 인 줄만 바꾸는 UPDATE 라 동시에 두 곳이 와도 한쪽만 1줄을 바꾼다
    (PostgreSQL 은 행 잠금 뒤 조건을 다시 본다).
    """
    token = uuid.uuid4().hex
    changed = db.execute(
        update(ScheduledSend)
        .where(ScheduledSend.id == row_id, ScheduledSend.status == SCHEDULED, ScheduledSend.send_at <= now)
        .values(status=SENDING, claim_token=token, claimed_at=now, updated_at=now)
    ).rowcount
    db.commit()
    return token if changed == 1 else None


def _finish(db, row_id: int, token: str, *, status: str, result: str, late_minutes: int | None,
            now: datetime) -> None:
    db.execute(
        update(ScheduledSend)
        .where(ScheduledSend.id == row_id, ScheduledSend.claim_token == token)
        .values(status=status, result=result[:2000], late_minutes=late_minutes, finished_at=now, updated_at=now)
    )
    db.commit()


# send(match_id, include_mp4) → (성공 여부, 결과 문구). 예외도 실패로 받는다.
SendFn = Callable[[str, bool], tuple[bool, str]]
NotifyFn = Callable[[str], None]


def _notify(notify: NotifyFn | None, message: str) -> None:
    if notify is None:
        return
    try:
        notify(message)
    except Exception:  # noqa: BLE001 - 알림 실패가 예약 처리를 막지 않는다
        logger.exception("scheduled send notify failed")


def run_due(sessions, *, now: datetime, send: SendFn, notify: NotifyFn | None = None,
            describe: Callable[[ScheduledSend], str] | None = None) -> list[dict]:
    """한 차례 — 멈춘 'sending' 정리 후, 시각이 된 예약을 집어 보낸다. 처리한 것들을 돌려준다."""
    done: list[dict] = []
    name = describe or (lambda r: f"매치 {r.match_id}")

    with sessions() as db:
        stale = (
            db.query(ScheduledSend)
            .filter(ScheduledSend.status == SENDING, ScheduledSend.claimed_at < now - STALE_AFTER)
            .all()
        )
        for row in stale:
            reason = "보내던 중 서버가 멈췄습니다. 앱에 들어갔는지 확인하고 다시 보내 주세요."
            changed = db.execute(
                update(ScheduledSend)
                .where(ScheduledSend.id == row.id, ScheduledSend.status == SENDING,
                       ScheduledSend.claim_token == row.claim_token)
                .values(status=FAILED, result=reason, finished_at=now, updated_at=now)
            ).rowcount
            db.commit()
            if changed == 1:
                _notify(notify, f":warning: FinePlay 예약 전송 실패 — {name(row)} ({kst_label(row.send_at)} 예약)\n{reason}")
                done.append({"id": row.id, "status": FAILED, "result": reason})

        due = (
            db.query(ScheduledSend)
            .filter(ScheduledSend.status == SCHEDULED, ScheduledSend.send_at <= now)
            .order_by(ScheduledSend.send_at, ScheduledSend.id)
            .all()
        )
        due = [(r.id, r.match_id, bool(r.include_scene_motion_mp4), r.send_at, r) for r in due]

    for row_id, match_id, include_mp4, send_at, snapshot in due:
        # 앞 예약을 보내느라 시간이 흘렀을 수 있다 — 늦음은 실제로 집는 시각으로 잰다.
        started = max(now, datetime.utcnow())
        with sessions() as db:
            token = claim(db, row_id, now=started)
        if token is None:
            continue  # 다른 프로세스가 집었거나, 그 사이 취소·변경됐다
        late = started - send_at
        late_minutes = int(late.total_seconds() // 60) if late > LATE_AFTER else None
        try:
            ok, summary = send(match_id, include_mp4)
        except Exception as exc:  # noqa: BLE001 - 어떤 오류든 실패로 남기고 다음 예약으로 간다
            logger.exception("scheduled send %s failed", row_id)
            ok, summary = False, str(exc) or exc.__class__.__name__
        if late_minutes:
            summary = f"{summary} · {late_minutes}분 늦게 보냄"
        status = SENT if ok else FAILED
        with sessions() as db:
            _finish(db, row_id, token, status=status, result=summary, late_minutes=late_minutes,
                    now=max(started, datetime.utcnow()))
        if not ok:
            _notify(notify, f":warning: FinePlay 예약 전송 실패 — {name(snapshot)} ({kst_label(send_at)} 예약)\n{summary}")
        done.append({"id": row_id, "status": status, "result": summary, "late_minutes": late_minutes})
    return done
