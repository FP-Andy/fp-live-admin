"""GPU(FHL) 서버 자동 켜고 끄기 (1단계, 2026-12-02).

GPU 서버(g4dn.xlarge)는 일이 없으면 스스로 끄고, 다시 쓰기 시작하면 스스로 켠다.
API가 1분마다 상태를 보고 기존 제어 URL(media-control Lambda)의 status/start/stop 만 부른다.
GPU 서버에 따로 설치할 것이 없고, 새 AWS 권한도 없다.

끄기 순서: 30분 동안 "사용 중"이 아님 → 끄기 예고(슬랙 1회) → 5분 유예 동안 다시 "사용 중"이
되거나 누가 [계속 사용]을 누르면 취소 → 그대로면 stop(슬랙 1회). 켠 직후 15분은 끄지 않는다.

켜기: 꺼져 있을 때 GPU 작업이 대기 중이거나 누가 코트사이드 **작업 화면**(경기 상세·판독·검수 등)을 새로 열면 start.
보기만 하는 화면(경기 라이브러리 목록·리포트 보기, ``COURTSIDE_VIEW_ONLY_PAGES``)은 켜지 않는다(2026-12-09 승준).
끄는 중(stopping, 약 6분 30초, 취소 불가)이면 꺼짐을 기다렸다가 켠다. 사람이 손으로 끈 뒤
10분은 자동으로 켜지 않는다.

"사용 중"의 정의 — 하나라도 해당하면 끄지 않는다 (코드 기준):

1. ``highlight_jobs`` — GPU 작업자(``app.highlight_worker``)가 ``status='queued'`` 이고
   ``mode != 'operator'`` 인 행을 집어 ``processing`` 으로 바꾼 뒤 ``done``/``error`` 로 끝낸다.
   실제로 queued 로 만들어지는 모드는 ``ai``·``log_ai``·``player`` 뿐이다.
   → 대기·처리 중: ``status IN ('queued','processing') AND mode <> 'operator'``
   → 마지막 종료 시각: ``mode IN ('ai','log_ai','player') AND status IN ('done','error')`` 의 ``updated_at``
2. ``broadcast_overlay_projects`` — 같은 GPU 작업자가 ``queued`` → ``rendering`` → ``done``/``error``.
3. FPA-CV — ``GET {FPA_CV_WORKER_URL}/api/tracking/queue`` 의 ``activeCount``·``queuedCount``.
4. 코트사이드 T4 작업 — 코트사이드 작업자(``scripts/kbl_grayzone/gpu_bridge.py``)는 작업마다
   ``transport.lock`` 을 flock 으로 잡고 ``transport.json`` 의 ``state`` 를
   preparing → submitted → (GPU 쪽 phase) → receiving → complete/failed 로 고쳐 쓴다.
   연결이 끊기면 ``interrupted`` 로 남고 같은 작업 ID로 이어받는다.
   위치(``gpu_retention.candidates`` 와 같음): ``outputs/kbl-pose-frames/*/``,
   ``outputs/kbl-cases/*/gpu-jobs/*/``, ``outputs/kbl-cases/*/multiview/**/``.
   API 컨테이너에서는 ``COURTSIDE_DATA_ROOT``(운영 ``/courtside-data`` = ``/app/runtime/courtside-v2``)로 보인다.
   → ``transport.lock`` 이 잡혀 있으면 사용 중.
   → state 가 진행 상태(preparing/submitted/queued/running/receiving 등)이고 마지막 기록
     (``lastSeenAt``·``dispatchedAt``·``createdAt`` 중 가장 늦은 것)이 최근이면 사용 중. 폴링 중에는
     lastSeenAt 이 1.5초마다 갱신되므로 GPU 쪽 phase(queued/running/receiving)는 10분, 아직 폴링 전인
     preparing/submitted(원본 올리는 중)는 30분 넘게 멈춰 있으면 버려진 것으로 본다.
   → 노트북(FHL) 작업자가 맡은 작업(``executor=local-agent``, awaiting-agent/agent-running/agent-receiving)은
     T4 사용이 아니다(lock 도 세지 않음). 노트북이 못 받아 T4 로 넘어온 ``awaiting-t4`` 는 사용 중이고 켜기 이유다.
     받기를 켠 노트북이 1분 안에 폴링했으면 화면 조작으로는 켜지 않는다(``courtside_gpu_agent.alive_agents``).
   → ``interrupted`` 는 사용 중이 아니다. GPU 가 꺼지거나 연결이 끊긴 작업이 그대로 남는 상태라,
     세면 끊긴 작업 하나가 GPU 를 켜 둔다. 사람이 이어받기를 누르면 다시 진행 상태가 되고 lock 이 잡힌다.
5. 열린 화면의 마지막 조작 — 콘솔·코트사이드 화면(``gpu-notice``)이 1분마다 마지막 조작 시각
   (클릭·키·스크롤·포인터, 탭이 보일 때만)을 ``gpu_screen_activity`` 에 보낸다. 코트사이드 화면 전체와
   GPU 를 쓰는 콘솔 화면(``GPU_SCREEN_PATH_PREFIXES``)만 센다. 이 시각을 유휴 시계에 더한다.
   ``courtside_presence``(판독 작업대가 보내는 작업 상태)는 자동 켜기 이유·DM 대상에만 쓴다 — 화면 신호가
   코트사이드 모든 화면과 "탭 숨김"을 함께 다루므로 끄기 판단은 그쪽 하나로 한다.
6. 콘솔 "오늘 자동 종료 안 함".

GPU를 쓰지 않는 것: ``highlight_render_queue``(highlight-render, 앱 서버 CPU),
``scene_motion_queue``(scene-render, 앱 서버 CPU), ``competition_send_queue``(전송).

판단 상태는 ``gpu_auto_stop_state`` 한 행에 저장한다. API를 재시작해도 유휴 시계·예고가 이어진다.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import struct
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
from sqlalchemy import DateTime, String, Text, func, inspect, text
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import gpu_cost
from .db import Base
from .models import AuditLog, BroadcastOverlayProject, CourtsidePresence, HighlightJob

logger = logging.getLogger("gpu_auto_stop")

STATE_ID = "fhl-gpu"
KST_OFFSET = timedelta(hours=9)

# GPU 작업자가 실제로 집어 가는 하이라이트 모드. 종료 시각 계산에만 쓴다 — 대기·처리
# 판단은 작업자와 같은 조건(mode != operator)을 써서, 새 모드가 생겨도 놓치지 않게 한다.
GPU_HIGHLIGHT_MODES = ("ai", "log_ai", "player")
HIGHLIGHT_BUSY = ("queued", "processing")
HIGHLIGHT_FINISHED = ("done", "error")
OVERLAY_BUSY = ("queued", "rendering")
OVERLAY_FINISHED = ("done", "error")

COURTSIDE_DEFAULT_ROOT = "/app/runtime/courtside-v2"
COURTSIDE_TRANSPORT_GLOBS = (
    "outputs/kbl-pose-frames/*/transport.json",
    "outputs/kbl-cases/*/gpu-jobs/*/transport.json",
    "outputs/kbl-cases/*/multiview/**/transport.json",
)
COURTSIDE_LOCK_GLOBS = tuple(pattern.replace("transport.json", "transport.lock") for pattern in COURTSIDE_TRANSPORT_GLOBS)
# interrupted 도 "끝남"으로 본다 — 위 설명 4 참고.
TRANSPORT_IDLE = ("complete", "failed", "interrupted")
# 노트북 작업자가 맡은 상태(scripts/kbl_grayzone/local_agent.py AGENT_STATES). T4 를 켜 두거나 켤 이유가 아니다.
TRANSPORT_LOCAL_AGENT = ("awaiting-agent", "agent-running", "agent-receiving")
TRANSPORT_AWAITING_T4 = "awaiting-t4"
TRANSPORT_PRE_POLL = ("preparing", "submitted")
SCREEN_SURFACES = ("console", "courtside")
# 코트사이드에서 GPU 작업을 넣지 않는 화면 — 이 화면의 신호로는 GPU 를 켜지도, 켜 두지도 않는다(2026-12-09 승준:
# "목록 화면에 들어가기만 해도 켜진다"). 화면 주소 마지막 파일 이름으로 가른다(직접 열기·콘솔 안·중계 경로 모두 같음).
COURTSIDE_VIEW_ONLY_PAGES = ("fpc-library.html", "report-review.html")


def courtside_page_counts(path: str | None) -> bool:
    """코트사이드 화면 신호가 GPU 켜기·켜 두기에 들어가는가 — 보기만 하는 화면이면 False."""
    name = (path or "").split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    return name not in COURTSIDE_VIEW_ONLY_PAGES


DEFAULT_SCREEN_PATHS = (
    "/admin/highlight",
    "/admin/fpa/tracking",
    "/admin/futsal/fpa/tracking",
    "/admin/basketball/courtside",
    "/admin/system",
)

# 켜기 이유(슬랙·화면 표시용)
REASON_PRESENCE = "코트사이드 화면 접속"
REASON_GPU_WORK = "FHL 작업 대기"
STOPPED_STATES = {"stopped", "terminated"}
STOPPING_STATES = {"stopping", "shutting-down"}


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
    idle_minutes: int
    check_seconds: int
    # 처리 중으로 남은 행이 이 시간 넘게 갱신되지 않으면 "멈춘 행"으로 본다. GPU를 손으로
    # 끈 사이 processing 으로 남은 행이 자동 종료를 영원히 막지 않게 하는 장치다.
    # 기본 12시간 = 오버레이 렌더에 주는 S3 업로드 URL 수명. 그 뒤엔 어차피 결과를 못 올린다.
    stale_hours: int
    # 재시작·장애로 관측이 이만큼 끊기면 그 사이 GPU가 꺼졌다 켜졌을 수 있으니
    # "켜진 시각"을 지금으로 다시 잡는다(늦게 끄는 쪽으로만 틀린다).
    observation_gap_minutes: int
    slack_webhook_url: str
    # 끄기 예고 후 실제로 끄기까지. 0 이면 예고 없이 바로 끈다.
    grace_minutes: int = 0
    # 켠 직후 최소 유지 시간 — 켜자마자 꺼지는 반복을 막는다.
    min_on_minutes: int = 15
    # 사람이 System 화면에서 끈 뒤 자동으로 켜지 않는 시간.
    manual_hold_minutes: int = 10
    # 코트사이드 화면 조작이 이 시간 안이면 "지금 화면을 보고 있다"로 보고 켠다.
    presence_fresh_minutes: int = 3
    # 코트사이드 진행 상태가 이만큼 갱신이 없으면 버려진 것으로 본다(폴링 중 / 폴링 전).
    transport_poll_stale_minutes: int = 10
    transport_prepare_stale_minutes: int = 30
    # 콘솔에서 화면 조작을 "GPU 사용"으로 볼 경로. 코트사이드는 전부 센다.
    screen_paths: tuple[str, ...] = DEFAULT_SCREEN_PATHS
    # 자동 켜기를 쓸지. 끄기와 같은 스위치(enabled) 아래에서만 동작한다.
    auto_start: bool = True
    courtside_root: str = ""
    # 화면 조작만으로도 GPU 를 켜 둘지. 기본 꺼짐(12-02 승준) — 코트사이드는 거의 모든 화면이 GPU 작업을
    # 부를 수 있어 화면 목록으로는 못 가른다. 그래서 "실제 GPU 작업" 기준으로 켜 두고, 화면 조작은
    # 꺼져 있을 때 켜는 이유로만 쓴다. GPU 작업 없이 30분이 지나면 예고가 뜨고, 계속 쓸 사람은
    # [계속 사용] 또는 "자동 종료 잠시 끄기"(hold)로 이어 간다.
    screen_keeps_on: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        check_seconds = _int("GPU_AUTO_STOP_CHECK_SECONDS", 60, 30)
        return cls(
            enabled=_flag("GPU_AUTO_STOP_ENABLED", "0"),
            idle_minutes=_int("GPU_AUTO_STOP_IDLE_MINUTES", 30, 10),
            check_seconds=check_seconds,
            stale_hours=_int("GPU_AUTO_STOP_STALE_HOURS", 12, 1),
            observation_gap_minutes=max(20, (check_seconds * 3) // 60),
            slack_webhook_url=(
                os.getenv("GPU_AUTO_STOP_SLACK_WEBHOOK_URL", "").strip()
                or os.getenv("SYSTEM_MONITOR_SLACK_WEBHOOK_URL", "").strip()
            ),
            grace_minutes=_int("GPU_AUTO_STOP_GRACE_MINUTES", 5, 0),
            min_on_minutes=_int("GPU_AUTO_STOP_MIN_ON_MINUTES", 15, 0),
            manual_hold_minutes=_int("GPU_AUTO_START_MANUAL_HOLD_MINUTES", 10, 0),
            auto_start=_flag("GPU_AUTO_START_ENABLED", "1"),
            screen_keeps_on=_flag("GPU_SCREEN_KEEPS_ON", "0"),
            courtside_root=(os.getenv("COURTSIDE_DATA_ROOT", "").strip() or COURTSIDE_DEFAULT_ROOT),
            screen_paths=tuple(value.strip() for value in os.getenv("GPU_SCREEN_PATH_PREFIXES", "").split(",")
                               if value.strip()) or DEFAULT_SCREEN_PATHS,
        )


class GpuAutoStopState(Base):
    __tablename__ = "gpu_auto_stop_state"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    # 모든 시각은 다른 표와 같이 UTC naive(datetime.utcnow)로 저장한다.
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    running_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_state: Mapped[str | None] = mapped_column(String, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_stop_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fpa_unreachable_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # "오늘 자동 종료 안 함" — 한국 날짜(YYYY-MM-DD). 날짜가 바뀌면 저절로 풀린다.
    skip_date: Mapped[str | None] = mapped_column(String, nullable=True)
    skip_by: Mapped[str | None] = mapped_column(String, nullable=True)
    last_decision: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # ── 1단계(2026-12-02) 추가. 운영 표에는 ensure_schema() 가 시작 때 붙인다. ──
    # 끄기 예고를 보낸 시각. 사용 중이 되거나 [계속 사용]을 누르면 비운다.
    warned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 마지막 start 요청 시각(자동·수동). 켠 직후 최소 유지 시간 계산용.
    last_start_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 사람이 System 화면에서 끈 시각. 그 뒤 일정 시간 자동으로 켜지 않는다.
    last_manual_stop_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 끄는 중에 켜야 할 일이 생기면 이유를 남겨 두고, 꺼진 뒤 켠다.
    start_pending_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 지금 "사용 중"인 이유(화면 표시용, 쉼표로 구분).
    busy_reasons: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 끄기 예고 DM 을 받은 슬랙 사용자 ID(JSON 배열). 꺼짐 DM 을 같은 사람에게 보낸다.
    dm_targets: Mapped[str | None] = mapped_column(Text, nullable=True)
    # "자동 종료 잠시 끄기" — 이 시각까지 끄지 않는다. 시간이 지나면 저절로 풀린다(잊어도 계속 켜지지 않게).
    hold_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hold_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    hold_by: Mapped[str | None] = mapped_column(String, nullable=True)


class GpuScreenActivity(Base):
    """열린 화면의 마지막 조작 시각. 사람·화면 종류마다 한 행(여러 탭은 가장 늦은 값으로 덮는다)."""
    __tablename__ = "gpu_screen_activity"

    user_id: Mapped[str] = mapped_column(String, primary_key=True)
    surface: Mapped[str] = mapped_column(String(16), primary_key=True)
    path: Mapped[str | None] = mapped_column(String(200), nullable=True)
    match_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 이 행이 GPU 사용으로 세어지는지(코트사이드 전부 + 콘솔 GPU 화면). 받을 때 정해 둔다.
    counts: Mapped[bool] = mapped_column(default=False, nullable=False)
    last_input_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


# 운영 표에 붙일 새 컬럼. create_all 은 이미 있는 표에 컬럼을 더하지 않으므로 시작 때 직접 붙인다.
NEW_COLUMNS = {
    "warned_at": "TIMESTAMP",
    "last_start_requested_at": "TIMESTAMP",
    "last_manual_stop_at": "TIMESTAMP",
    "start_pending_reason": "TEXT",
    "busy_reasons": "TEXT",
    "dm_targets": "TEXT",
    "hold_until": "TIMESTAMP",
    "hold_reason": "TEXT",
    "hold_by": "VARCHAR",
}


def ensure_schema(engine) -> list[str]:
    """``gpu_auto_stop_state`` 에 1단계 컬럼을 더한다. 모두 NULL 허용이라 잠금이 짧고 되돌릴 일이 없다."""
    inspector = inspect(engine)
    if "gpu_auto_stop_state" not in set(inspector.get_table_names()):
        return []
    have = {column["name"] for column in inspector.get_columns("gpu_auto_stop_state")}
    statements = [f"ALTER TABLE gpu_auto_stop_state ADD COLUMN {name} {kind}"
                  for name, kind in NEW_COLUMNS.items() if name not in have]
    if statements:
        with engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
    return statements


@dataclass
class CourtsideWork:
    transports: int = 0
    locked: int = 0
    abandoned: int = 0
    error: str | None = None
    # 노트북(FHL) 작업자 — T4 사용이 아니다(2026-12-09). awaiting_t4 는 노트북이 못 받아 T4 로 넘어온 작업.
    local_agent: int = 0
    awaiting_t4: int = 0
    agents_alive: int = 0

    @property
    def busy(self) -> bool:
        return bool(self.transports or self.locked)


@dataclass
class GpuWork:
    highlight_jobs: int = 0
    overlay_projects: int = 0
    stale_rows: int = 0
    fpa_active: int | None = None
    fpa_queued: int | None = None
    fpa_checked: bool = False
    fpa_error: str | None = None
    last_finished_at: datetime | None = None
    courtside: CourtsideWork = field(default_factory=CourtsideWork)
    presence_at: datetime | None = None
    screen_at: datetime | None = None
    courtside_screen_at: datetime | None = None
    detail: dict = field(default_factory=dict)

    @property
    def gpu_jobs_busy(self) -> bool:
        return bool(self.highlight_jobs or self.overlay_projects or self.fpa_active or self.fpa_queued)

    @property
    def busy(self) -> bool:
        return self.gpu_jobs_busy or self.courtside.busy

    def reasons(self) -> list[str]:
        out = []
        if self.highlight_jobs:
            out.append(f"FHL 작업 {self.highlight_jobs}건")
        if self.overlay_projects:
            out.append(f"방송 그래픽 {self.overlay_projects}건")
        if self.fpa_active or self.fpa_queued:
            out.append(f"FPA 분석 {(self.fpa_active or 0) + (self.fpa_queued or 0)}건")
        courtside = max(self.courtside.transports, self.courtside.locked)
        if courtside:
            out.append(f"코트사이드 작업 {courtside}건")
        return out

    def summary(self) -> dict:
        return {
            "highlight_jobs": self.highlight_jobs,
            "overlay_projects": self.overlay_projects,
            "stale_rows": self.stale_rows,
            "fpa_cv_active": self.fpa_active,
            "fpa_cv_queued": self.fpa_queued,
            "fpa_cv_error": self.fpa_error,
            "courtside_transports": self.courtside.transports,
            "courtside_locked": self.courtside.locked,
            "courtside_abandoned": self.courtside.abandoned,
            "courtside_local_agent": self.courtside.local_agent,
            "courtside_awaiting_t4": self.courtside.awaiting_t4,
            "courtside_agents_alive": self.courtside.agents_alive,
            "courtside_error": self.courtside.error,
            "courtside_presence_at": self.presence_at.isoformat() if self.presence_at else None,
            "screen_at": self.screen_at.isoformat() if self.screen_at else None,
        }


def kst_date(now: datetime) -> str:
    return (now + KST_OFFSET).date().isoformat()


def load_state(db: Session) -> GpuAutoStopState:
    state = db.get(GpuAutoStopState, STATE_ID)
    if state is None:
        state = GpuAutoStopState(id=STATE_ID)
        db.add(state)
        db.flush()
    return state


def fetch_fpa_queue() -> dict | None:
    """GPU 서버 FPA 작업자의 대기열 요약. 연결 설정이 없으면 None(=FPA 검사 생략)."""
    base = os.getenv("FPA_CV_WORKER_URL", "").strip().rstrip("/")
    token = os.getenv("FPA_CV_WORKER_TOKEN", "").strip()
    if not base or not token:
        return None
    with httpx.Client(timeout=httpx.Timeout(5.0, connect=3.0)) as client:
        response = client.get(base + "/api/tracking/queue", headers={"Authorization": "Bearer " + token})
        response.raise_for_status()
        value = response.json()
    if not isinstance(value, dict):
        raise ValueError("FPA 대기열 응답 형식 오류")
    return value


def slack_notifier(webhook_url: str) -> Callable[[str], None] | None:
    """기존 서버 경고와 같은 방식(웹훅에 text 한 줄)으로 보낸다. 주소는 로그에 남기지 않는다."""
    if not webhook_url:
        return None

    def send(message: str) -> None:
        with httpx.Client(timeout=5.0) as client:
            client.post(webhook_url, json={"text": message}).raise_for_status()

    return send


def _lock_held_by_other(path: Path) -> bool:
    """다른 프로세스가 ``transport.lock`` 을 잡고 있는지 잠그지 않고 묻는다(F_GETLK).

    잠가 보는 방식(flock LOCK_NB)은 그 순간 코트사이드 작업자의 잠금을 실패시킬 수 있어 쓰지 않는다.
    운영 저장소는 EFS(NFSv4, local_lock=none)라 작업자의 flock 이 POSIX 잠금으로 서버에 걸리고,
    F_GETLK 로 보인다. 로컬 파일시스템에서는 flock 이 F_GETLK 에 안 보일 수 있다 — 그래서
    이 값은 보조 신호이고, 주 신호는 ``transport.json`` 의 state 다.
    """
    if not sys.platform.startswith("linux"):
        return False
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        # struct flock (Linux x86_64/aarch64): short l_type, short l_whence, off_t l_start, off_t l_len, pid_t l_pid
        request = struct.pack("hhqqi", fcntl.F_WRLCK, 0, 0, 0, 0)
        answer = fcntl.fcntl(fd, fcntl.F_GETLK, request)
        return struct.unpack("hhqqi", answer[: struct.calcsize("hhqqi")])[0] != fcntl.F_UNLCK
    finally:
        os.close(fd)


def _parse_utc(value) -> datetime | None:
    """코트사이드 시각(``2026-11-19T16:35:18.627042+00:00``)을 UTC naive 로."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def collect_courtside_work(root: str, now: datetime, settings: Settings,
                           lock_check: Callable[[Path], bool] = _lock_held_by_other) -> CourtsideWork:
    work = CourtsideWork()
    if not root:
        return work
    base = Path(root)
    try:
        if not (base / "outputs").is_dir():
            return work
        seen: set[Path] = set()
        local_locks: set[Path] = set()
        for pattern in COURTSIDE_TRANSPORT_GLOBS:
            for ticket in base.glob(pattern):
                if ticket in seen or ticket.is_symlink():
                    continue
                seen.add(ticket)
                try:
                    data = json.loads(ticket.read_text())
                    mtime = datetime.utcfromtimestamp(ticket.stat().st_mtime)
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict) or data.get("state") in TRANSPORT_IDLE:
                    continue
                if data.get("executor") == "local-agent" and data.get("state") in TRANSPORT_LOCAL_AGENT:
                    work.local_agent += 1
                    local_locks.add(ticket.with_name("transport.lock"))
                    continue
                stamps = [_parse_utc(data.get(key)) for key in ("lastSeenAt", "dispatchedAt", "createdAt")]
                stamps = [value for value in stamps if value is not None]
                last = max(stamps) if stamps else mtime
                limit = (settings.transport_prepare_stale_minutes if data.get("state") in TRANSPORT_PRE_POLL
                         else settings.transport_poll_stale_minutes)
                if now - last <= timedelta(minutes=limit):
                    work.transports += 1
                    if data.get("state") == TRANSPORT_AWAITING_T4:
                        work.awaiting_t4 += 1
                else:
                    work.abandoned += 1
        checked: set[Path] = set()
        for pattern in COURTSIDE_LOCK_GLOBS:
            for lock in base.glob(pattern):
                if lock in checked or lock.is_symlink() or lock in local_locks:
                    continue
                checked.add(lock)
                try:
                    if lock_check(lock):
                        work.locked += 1
                except OSError:
                    continue
    except OSError as exc:
        work.error = str(exc)[:300] or exc.__class__.__name__
    try:
        from .courtside_gpu_agent import alive_agents
        work.agents_alive = alive_agents(base, now)
    except (OSError, ValueError):
        pass
    return work


def collect_gpu_work(db: Session, now: datetime, settings: Settings,
                     fpa_queue: Callable[[], dict | None] | None,
                     courtside: Callable[[], CourtsideWork] | None = None) -> GpuWork:
    work = GpuWork()
    stale_before = now - timedelta(hours=settings.stale_hours)

    def busy_count(model, statuses, *extra):
        # queued 는 아직 아무도 손대지 않은 일이라 오래돼도 "일감"으로 센다. 멈춘 행으로
        # 거르는 건 작업자가 집어 간 뒤(processing/rendering) 갱신이 끊긴 행뿐이다.
        rows = db.query(model.status, model.updated_at).filter(model.status.in_(statuses), *extra).all()
        live = stale = 0
        for status, updated_at in rows:
            if status != "queued" and updated_at is not None and updated_at < stale_before:
                stale += 1
            else:
                live += 1
        return live, stale

    work.highlight_jobs, stale_h = busy_count(HighlightJob, HIGHLIGHT_BUSY, HighlightJob.mode != "operator")
    work.overlay_projects, stale_o = busy_count(BroadcastOverlayProject, OVERLAY_BUSY)
    work.stale_rows = stale_h + stale_o

    finished = [
        db.query(func.max(HighlightJob.updated_at)).filter(
            HighlightJob.mode.in_(GPU_HIGHLIGHT_MODES), HighlightJob.status.in_(HIGHLIGHT_FINISHED)).scalar(),
        db.query(func.max(BroadcastOverlayProject.updated_at)).filter(
            BroadcastOverlayProject.status.in_(OVERLAY_FINISHED)).scalar(),
    ]
    finished = [value for value in finished if value is not None and value <= now]
    work.last_finished_at = max(finished) if finished else None

    presence = db.query(func.max(CourtsidePresence.updated_at)).scalar()
    work.presence_at = presence if presence is not None and presence <= now + timedelta(minutes=1) else None
    future = now + timedelta(minutes=1)
    screen = db.query(func.max(GpuScreenActivity.last_input_at)).filter(
        GpuScreenActivity.counts.is_(True), GpuScreenActivity.last_input_at <= future).scalar()
    work.screen_at = screen
    # 켜기 이유 — 코트사이드 작업 화면만(보기 화면은 counts=False, record_screen_activity).
    work.courtside_screen_at = db.query(func.max(GpuScreenActivity.last_input_at)).filter(
        GpuScreenActivity.surface == "courtside", GpuScreenActivity.counts.is_(True),
        GpuScreenActivity.last_input_at <= future).scalar()

    if courtside is not None:
        work.courtside = courtside()

    if fpa_queue is not None:
        try:
            queue = fpa_queue()
            if queue is not None:
                work.fpa_checked = True
                work.fpa_active = int(queue.get("activeCount") or 0)
                work.fpa_queued = int(queue.get("queuedCount") or 0)
        except Exception as exc:  # 연결 실패는 "모름"이다. 아래 run_tick 이 보류로 처리한다.
            work.fpa_checked = True
            work.fpa_error = str(exc)[:300] or exc.__class__.__name__
    return work


@dataclass
class TickResult:
    decision: str
    stopped: bool = False
    started: bool = False
    warned: bool = False
    state: str | None = None
    idle_minutes: float | None = None
    error: str | None = None
    work: dict | None = None
    reason: str | None = None


def _minutes(delta: timedelta) -> float:
    return round(delta.total_seconds() / 60, 1)


def _kst(now: datetime) -> str:
    return f"{(now + KST_OFFSET):%m-%d %H:%M} KST"


def _safe_notify(notify: Callable[[str], None] | None, message: str) -> None:
    if not notify:
        return
    try:
        notify(message)
    except Exception as exc:  # 알림 실패가 켜기·끄기 기록을 되돌리면 안 된다.
        logger.warning("GPU auto on/off: Slack notice failed: %s", exc)


def _start_reason(work: GpuWork, state: GpuAutoStopState, now: datetime, settings: Settings) -> str | None:
    """꺼져 있을 때 켜야 할 이유. 없으면 None."""
    if work.highlight_jobs or work.overlay_projects or work.courtside.awaiting_t4:
        return REASON_GPU_WORK
    # 받기를 켠 노트북이 살아 있으면 코트사이드 GPU 작업은 노트북이 먼저 받는다 — 화면을 열었다고 T4 를 켜지 않는다.
    # 노트북이 못 받으면 작업이 awaiting-t4 가 되어 위 조건으로 켜진다.
    if work.courtside.agents_alive:
        return None
    # "새로" 연 코트사이드 화면만 — 마지막으로 끈 뒤에 생긴 조작이어야 한다. 콘솔 화면 조작으로는
    # 켜지 않는다(콘솔은 GPU 없이 하는 일이 대부분이고, GPU 작업을 넣으면 위 이유로 켜진다).
    stopped_at = max((value for value in (state.last_stop_requested_at, state.last_manual_stop_at)
                      if value is not None), default=None)
    for seen in (work.presence_at, work.courtside_screen_at):
        if (seen is not None and now - seen <= timedelta(minutes=settings.presence_fresh_minutes)
                and (stopped_at is None or seen > stopped_at)):
            return REASON_PRESENCE
    return None


DirectNotify = Callable[[str, Session, "GpuAutoStopState", datetime, str], list]


def _safe_direct(direct: DirectNotify | None, kind: str, db: Session, state, now: datetime, text: str) -> list:
    if not direct:
        return []
    try:
        return list(direct(kind, db, state, now, text) or [])
    except Exception as exc:  # DM 실패가 켜기·끄기 기록을 되돌리면 안 된다.
        logger.warning("GPU auto on/off: Slack DM failed: %s", exc)
        return []


def run_tick(
    db: Session,
    *,
    now: datetime,
    settings: Settings,
    control: Callable[[str], dict],
    fpa_queue: Callable[[], dict | None] = fetch_fpa_queue,
    notify: Callable[[str], None] | None = None,
    courtside: Callable[[], CourtsideWork] | None = None,
    direct: DirectNotify | None = None,
) -> TickResult:
    """한 번 판단한다. 예외를 밖으로 내지 않는다 — 실패는 기록하고 다음 차례에 다시 본다."""
    state = load_state(db)
    previous_check = state.last_checked_at
    state.last_checked_at = now
    state.updated_at = now
    if courtside is None:
        root = settings.courtside_root
        courtside = (lambda: collect_courtside_work(root, now, settings)) if root else None

    def finish(result: TickResult) -> TickResult:
        state.last_decision = result.decision
        state.last_error = result.error
        db.commit()
        return result

    try:
        status = control("status")
        gpu_state = str(status.get("state") or "unknown").lower()
    except Exception as exc:
        logger.warning("GPU auto on/off: status check failed: %s", exc)
        return finish(TickResult("status_failed", error=f"상태 확인 실패: {str(exc)[:300]}"))

    gpu_cost.safe(gpu_cost.observe, db, now, gpu_state)  # 켜진 시간(비용 표시)

    if gpu_state != "running":
        return _tick_not_running(db, state, now, settings, control, notify, courtside, gpu_state, finish)

    gap = timedelta(minutes=settings.observation_gap_minutes)
    if (state.last_state != "running" or state.running_since is None
            or previous_check is None or now - previous_check > gap):
        # 처음 보았거나 관측이 오래 끊겼다 → 지금 막 켜진 것으로 본다(일찍 끄지 않는 쪽).
        state.running_since = now
    state.last_state = "running"
    state.start_pending_reason = None

    work = collect_gpu_work(db, now, settings, fpa_queue, courtside)
    for seen in (work.last_finished_at, work.screen_at if settings.screen_keeps_on else None):
        if seen and (state.last_activity_at is None or seen > state.last_activity_at):
            state.last_activity_at = min(seen, now)
    reasons = work.reasons()
    if settings.screen_keeps_on and work.screen_at and now - work.screen_at < timedelta(minutes=settings.idle_minutes):
        reasons.append("화면 사용")
    held = hold_active(state, now)  # 화면에는 따로(자동 종료 꺼짐 · 몇 시까지) 보이므로 사용 중 이유엔 넣지 않는다.
    state.busy_reasons = ", ".join(reasons) or None

    def cancel_warning() -> bool:
        if state.warned_at is None:
            return False
        state.warned_at = None
        state.dm_targets = None
        return True

    if work.busy:
        state.last_activity_at = now
        state.fpa_unreachable_since = None
        cancelled = cancel_warning()
        return finish(TickResult("warn_cancelled" if cancelled else "busy", state=gpu_state, work=work.summary()))

    if work.fpa_error:
        # FPA 작업자에 닿지 않으면 그쪽이 바쁜지 알 수 없다. 켜지는 중이거나 잠깐 끊긴
        # 경우가 대부분이라 보류하고, 유휴 기준 시간만큼 계속 닿지 않을 때만 일이 없다고 본다
        # (작업자 컨테이너가 죽어 있으면 GPU도 일을 하지 않으므로).
        state.fpa_unreachable_since = state.fpa_unreachable_since or now
        if now - state.fpa_unreachable_since < timedelta(minutes=settings.idle_minutes):
            cancel_warning()
            return finish(TickResult("fpa_unknown", state=gpu_state, work=work.summary(),
                                     error=f"FPA 대기열 확인 실패: {work.fpa_error}"))
    else:
        state.fpa_unreachable_since = None

    idle_from = max(value for value in (state.last_activity_at, state.running_since) if value is not None)
    idle = now - idle_from
    idle_min = _minutes(idle)
    if idle < timedelta(minutes=settings.idle_minutes):
        cancelled = cancel_warning()
        return finish(TickResult("warn_cancelled" if cancelled else "idle_waiting",
                                 state=gpu_state, idle_minutes=idle_min, work=work.summary()))

    if state.skip_date == kst_date(now):
        cancel_warning()
        return finish(TickResult("skipped_today", state=gpu_state, idle_minutes=idle_min, work=work.summary()))

    if held:
        cancel_warning()
        return finish(TickResult("held", state=gpu_state, idle_minutes=idle_min, work=work.summary()))

    if state.last_start_requested_at and now - state.last_start_requested_at < timedelta(minutes=settings.min_on_minutes):
        return finish(TickResult("min_on_hold", state=gpu_state, idle_minutes=idle_min, work=work.summary()))

    if state.last_stop_requested_at and now - state.last_stop_requested_at < timedelta(minutes=15):
        # 방금 stop 을 보냈는데 아직 running 으로 보이는 경우. 같은 요청을 겹쳐 보내지 않는다.
        return finish(TickResult("stop_pending", state=gpu_state, idle_minutes=idle_min, work=work.summary()))

    if settings.grace_minutes > 0:
        if state.warned_at is None:
            state.warned_at = now
            text = f"GPU를 {settings.idle_minutes}분 동안 쓰지 않아 {settings.grace_minutes}분 뒤 끕니다."
            targets = _safe_direct(direct, "warn", db, state, now, text + " 계속 쓰려면 [계속 사용]을 누르세요.")
            state.dm_targets = json.dumps(targets) if targets else None
            outcome = finish(TickResult("warned", warned=True, state=gpu_state, idle_minutes=idle_min,
                                        work=work.summary()))
            _safe_notify(notify, f"{text} 계속 쓰려면 콘솔 화면에서 [계속 사용]을 누르세요. ({_kst(now)})")
            return outcome
        if now - state.warned_at < timedelta(minutes=settings.grace_minutes):
            return finish(TickResult("warning", state=gpu_state, idle_minutes=idle_min, work=work.summary()))

    try:
        result = control("stop")
    except Exception as exc:
        logger.warning("GPU auto on/off: stop request failed: %s", exc)
        return finish(TickResult("stop_failed", state=gpu_state, idle_minutes=idle_min,
                                 work=work.summary(), error=f"종료 요청 실패: {str(exc)[:300]}"))

    state.last_stop_requested_at = now
    state.running_since = None
    state.warned_at = None
    state.busy_reasons = None
    gpu_cost.safe(gpu_cost.mark_off, db, now, "stop_request")
    state.last_state = str(result.get("state") or "stopping").lower() if isinstance(result, dict) else "stopping"
    db.add(AuditLog(
        action="HIGHLIGHT_WORKER_EC2_AUTO_STOP",
        target_type="system",
        target_id=str((result or {}).get("instance_id") or STATE_ID),
        actor_name="GPU 자동 종료",
        severity="WARN",
        details={
            "idle_minutes": idle_min,
            "threshold_minutes": settings.idle_minutes,
            "grace_minutes": settings.grace_minutes,
            "last_activity_at": state.last_activity_at.isoformat() if state.last_activity_at else None,
            "work": work.summary(),
            "result_state": (result or {}).get("state"),
            "detail": (result or {}).get("detail"),
        },
        created_at=now,
    ))
    stopped_text = "GPU를 껐습니다. 코트사이드 화면을 열거나 작업을 넣으면 다시 켜집니다."
    _safe_direct(direct, "stopped", db, state, now, stopped_text)
    state.dm_targets = None
    outcome = finish(TickResult("stopped", stopped=True, state=gpu_state, idle_minutes=idle_min, work=work.summary()))
    _safe_notify(notify, f"{stopped_text} ({_kst(now)})")
    return outcome


def _tick_not_running(db, state, now, settings, control, notify, courtside, gpu_state, finish) -> TickResult:
    # 꺼져 있거나 켜지는·꺼지는 중. 다음에 running 을 보면 그때부터 켜진 시간을 잰다.
    state.last_state = gpu_state
    state.warned_at = None
    state.busy_reasons = None
    if gpu_state in STOPPED_STATES | STOPPING_STATES:
        state.running_since = None
    if not settings.auto_start or gpu_state not in STOPPED_STATES | STOPPING_STATES:
        return finish(TickResult("not_running", state=gpu_state))

    if state.last_manual_stop_at and now - state.last_manual_stop_at < timedelta(minutes=settings.manual_hold_minutes):
        # 사람이 손으로 끈 직후. 그 사이 생긴 켜기 이유는 기억하지 않는다 — 대기가 끝난 뒤 다시 본다.
        state.start_pending_reason = None
        return finish(TickResult("manual_hold", state=gpu_state))

    # FPA 대기열은 GPU 서버 안에 있어 꺼져 있을 땐 물을 곳이 없다. 코트사이드 작업 파일은
    # 노트북이 못 받아 T4 로 넘어온 작업(awaiting-t4)만 켜기 이유다. 그 밖엔 화면 조작으로 켠다 —
    # 단 받기를 켠 노트북이 살아 있으면 화면으로는 켜지 않는다(2026-12-09, 노트북 GPU 작업자).
    work = collect_gpu_work(db, now, settings, None, None)
    if courtside is not None:
        work.courtside = courtside()
    elif settings.courtside_root:
        work.courtside = collect_courtside_work(settings.courtside_root, now, settings)
    reason = _start_reason(work, state, now, settings) or state.start_pending_reason
    if reason is None:
        return finish(TickResult("not_running", state=gpu_state))

    if gpu_state in STOPPING_STATES:
        # 끄기는 취소할 수 없다. 이유를 남겨 두고 꺼진 뒤 켠다.
        state.start_pending_reason = reason
        return finish(TickResult("start_after_stop", state=gpu_state, reason=reason))

    if state.last_start_requested_at and now - state.last_start_requested_at < timedelta(minutes=5):
        # 방금 start 를 보냈는데 아직 stopped 로 보이는 경우. 겹쳐 보내지 않는다.
        return finish(TickResult("start_pending", state=gpu_state, reason=reason))

    try:
        result = control("start")
    except Exception as exc:
        logger.warning("GPU auto on/off: start request failed: %s", exc)
        return finish(TickResult("start_failed", state=gpu_state, reason=reason,
                                 error=f"켜기 요청 실패: {str(exc)[:300]}"))

    state.last_start_requested_at = now
    state.last_activity_at = now
    state.start_pending_reason = None
    gpu_cost.safe(gpu_cost.mark_on, db, now, "request")
    state.last_state = str(result.get("state") or "pending").lower() if isinstance(result, dict) else "pending"
    db.add(AuditLog(
        action="HIGHLIGHT_WORKER_EC2_AUTO_START",
        target_type="system",
        target_id=str((result or {}).get("instance_id") or STATE_ID),
        actor_name="GPU 자동 켜기",
        severity="WARN",
        details={
            "reason": reason,
            "work": work.summary(),
            "result_state": (result or {}).get("state"),
            "detail": (result or {}).get("detail"),
        },
        created_at=now,
    ))
    outcome = finish(TickResult("started", started=True, state=gpu_state, reason=reason))
    _safe_notify(notify, f"GPU를 켰습니다 — 이유: {reason} ({_kst(now)})")
    return outcome


def note_manual_start(db: Session, now: datetime) -> None:
    """사람이 켰다면 그 시각부터 유휴 시간을 다시 잰다.

    5분 사이에 껐다 켜면 상태 확인으로는 그 변화를 못 본다. 그러면 예전 "켜진 시각"이
    남아 켜자마자 꺼질 수 있어서, 시작 버튼 경로에서 직접 알려 준다.
    """
    state = load_state(db)
    state.running_since = now
    state.last_activity_at = now
    state.last_state = "running"
    state.last_stop_requested_at = None
    state.last_start_requested_at = now
    state.last_manual_stop_at = None
    state.warned_at = None
    state.start_pending_reason = None
    state.updated_at = now
    gpu_cost.safe(gpu_cost.mark_on, db, now, "request")


def note_manual_stop(db: Session, now: datetime) -> None:
    state = load_state(db)
    state.running_since = None
    state.last_state = "stopping"
    state.last_manual_stop_at = now
    state.warned_at = None
    state.start_pending_reason = None
    state.updated_at = now
    gpu_cost.safe(gpu_cost.mark_off, db, now, "stop_request")


def keep_using(db: Session, now: datetime) -> GpuAutoStopState:
    """[계속 사용] — 끄기 예고를 취소하고 유휴 시간을 지금부터 다시 센다."""
    state = load_state(db)
    state.last_activity_at = now
    state.warned_at = None
    state.dm_targets = None
    state.updated_at = now
    return state


def set_skip_today(db: Session, now: datetime, skip: bool, actor: str | None) -> GpuAutoStopState:
    state = load_state(db)
    state.skip_date = kst_date(now) if skip else None
    state.skip_by = actor if skip else None
    state.updated_at = now
    return state


HOLD_MAX_MINUTES = 12 * 60
# 끝 시각을 사람이 직접 고른 경우(이 시각까지·오늘 밤 12시)는 하루까지 — 오전에 고른 "오늘 밤 12시"가 잘리지 않게.
HOLD_MAX_CHOSEN_MINUTES = 24 * 60


def hold_active(state: GpuAutoStopState | None, now: datetime) -> bool:
    return bool(state and state.hold_until and now < state.hold_until)


def next_kst_midnight(now: datetime) -> datetime:
    """UTC naive now → 다음 한국 0시(UTC naive)."""
    kst = now + KST_OFFSET
    return datetime(kst.year, kst.month, kst.day) + timedelta(days=1) - KST_OFFSET


def set_hold(db: Session, now: datetime, *, minutes: int | None, until_midnight: bool, reason: str,
             actor: str | None, until: datetime | None = None) -> GpuAutoStopState:
    """자동 종료를 정해진 시간 동안 끈다. 셋 다 없으면 푼다. 시간(분)으로는 최대 12시간.

    until: 사람이 고른 끝 시각(UTC naive). 지금보다 10분 이상 뒤, 24시간 안이어야 한다(밖이면 ValueError).
    until_midnight: 다음 한국 0시까지(최대 하루).
    """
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
        state.dm_targets = None
    else:
        # 풀 때는 지금부터 유휴를 다시 센다 — 풀자마자 예고가 뜨지 않게.
        state.last_activity_at = now
    state.updated_at = now
    return state


def status_payload(db: Session, now: datetime, settings: Settings) -> dict[str, Any]:
    state = db.get(GpuAutoStopState, STATE_ID)

    def iso(value: datetime | None) -> str | None:
        # 저장은 UTC naive 라 화면이 시간대를 오해하지 않게 Z 를 붙여 준다.
        return value.isoformat() + "Z" if value else None

    idle_from = None
    if state and state.last_state == "running":
        candidates = [value for value in (state.last_activity_at, state.running_since) if value is not None]
        idle_from = max(candidates) if candidates else None
    warned_at = state.warned_at if state else None
    stop_at = warned_at + timedelta(minutes=settings.grace_minutes) if warned_at else None
    next_check = state.last_checked_at + timedelta(seconds=settings.check_seconds) if state and state.last_checked_at else None
    return {
        "enabled": settings.enabled,
        "auto_start": settings.enabled and settings.auto_start,
        "idle_minutes": settings.idle_minutes,
        "grace_minutes": settings.grace_minutes,
        "check_seconds": settings.check_seconds,
        "slack_configured": bool(settings.slack_webhook_url),
        "skip_today": bool(state and state.skip_date == kst_date(now)),
        "skip_by": state.skip_by if state and state.skip_date == kst_date(now) else None,
        "hold_until": iso(state.hold_until) if hold_active(state, now) else None,
        "hold_reason": state.hold_reason if hold_active(state, now) else None,
        "hold_by": state.hold_by if hold_active(state, now) else None,
        "screen_keeps_on": settings.screen_keeps_on,
        "last_state": state.last_state if state else None,
        "last_checked_at": iso(state.last_checked_at) if state else None,
        "next_check_at": iso(next_check),
        "last_activity_at": iso(state.last_activity_at) if state else None,
        "running_since": iso(state.running_since) if state else None,
        "idle_for_minutes": _minutes(now - idle_from) if idle_from else None,
        "busy_reasons": state.busy_reasons if state else None,
        "warned_at": iso(warned_at),
        "stop_at": iso(stop_at),
        "stop_in_seconds": max(0, int((stop_at - now).total_seconds())) if stop_at else None,
        "start_pending_reason": state.start_pending_reason if state else None,
        "last_start_requested_at": iso(state.last_start_requested_at) if state else None,
        "last_manual_stop_at": iso(state.last_manual_stop_at) if state else None,
        "last_stop_requested_at": iso(state.last_stop_requested_at) if state else None,
        "last_decision": state.last_decision if state else None,
        "last_error": state.last_error if state else None,
    }


def manual_stop_blockers(db: Session, now: datetime, settings: Settings,
                         fpa_queue: Callable[[], dict | None] = fetch_fpa_queue,
                         courtside: Callable[[], CourtsideWork] | None = None) -> list[str]:
    """손으로 끄기 전에 확인받을 진행 중 작업. 자동 종료와 같은 판정(collect_gpu_work)을 쓴다."""
    if courtside is None and settings.courtside_root:
        root = settings.courtside_root
        courtside = lambda: collect_courtside_work(root, now, settings)  # noqa: E731
    work = collect_gpu_work(db, now, settings, fpa_queue, courtside)
    return work.reasons()


def record_screen_activity(db: Session, now: datetime, settings: Settings, user_id: str, *,
                           surface: str, path: str | None, match_id: str | None,
                           last_input_ms: float | int | None) -> GpuScreenActivity | None:
    """화면이 보낸 마지막 조작 시각을 저장한다. 미래 시각·이전보다 이른 값은 받지 않는다."""
    if surface not in SCREEN_SURFACES:
        raise ValueError("surface")
    if last_input_ms is None:
        return None
    try:
        at = datetime.utcfromtimestamp(float(last_input_ms) / 1000)
    except (OverflowError, OSError, ValueError):
        raise ValueError("lastInputAt") from None
    at = min(at, now)
    if now - at > timedelta(hours=12):
        return None
    path = (path or "")[:200] or None
    counts = (surface == "courtside" and courtside_page_counts(path)) or (surface != "courtside" and bool(path and any(
        path == prefix or path.startswith(prefix.rstrip("/") + "/") for prefix in settings.screen_paths)))
    row = db.get(GpuScreenActivity, (user_id, surface))
    if row is None:
        row = GpuScreenActivity(user_id=user_id, surface=surface, last_input_at=at, updated_at=now)
        db.add(row)
    elif at < row.last_input_at:
        # 여러 탭 중 가장 늦은 조작만 남긴다. 숨긴 탭의 오래된 값이 새 값을 덮지 않게 한다.
        row.updated_at = now
        return row
    row.last_input_at = at
    row.path = path
    row.counts = counts
    row.match_id = match_id[:64] if match_id else None
    row.updated_at = now
    return row


# 화면 진행 막대용 예상 시간(초). 끄기는 11-20 실측 약 6분 30초, 켜기는 부팅 약 22초 + 상태 확인 주기(1분).
STOP_EXPECTED_SECONDS = _int("GPU_STOP_EXPECTED_SECONDS", 390, 30)
START_EXPECTED_SECONDS = _int("GPU_START_EXPECTED_SECONDS", 75, 10)


def notice_payload(db: Session, now: datetime, settings: Settings) -> dict[str, Any]:
    """로그인한 사람이면 누구나 보는 좁은 상태. 인스턴스 정보·오류 원문은 넣지 않는다."""
    state = db.get(GpuAutoStopState, STATE_ID)
    if not settings.enabled or state is None:
        return {"enabled": settings.enabled, "phase": "unknown"}
    last = (state.last_state or "").lower()
    stop_in = None
    if last == "running" and state.warned_at:
        phase = "warning"
        stop_at = state.warned_at + timedelta(minutes=settings.grace_minutes)
        stop_in = max(0, int((stop_at - now).total_seconds()))
    elif last in STOPPING_STATES:
        phase = "stopping"
    elif last in {"pending"}:
        phase = "starting"
    elif last in STOPPED_STATES:
        phase = "off"
    elif last == "running":
        phase = "on"
    else:
        phase = "unknown"

    def iso(value: datetime | None) -> str | None:
        return value.isoformat() + "Z" if value else None

    # 끄는 중·켜는 중 진행 막대: 시작 시각과 예상 시간만 준다(퍼센트는 화면이 1초마다 계산).
    phase_started = None
    expected = None
    if phase == "stopping":
        phase_started = state.last_stop_requested_at or state.last_manual_stop_at
        expected = STOP_EXPECTED_SECONDS
    elif phase == "starting":
        phase_started = state.last_start_requested_at
        expected = START_EXPECTED_SECONDS

    return {
        "enabled": True,
        "phase": phase,
        "phaseStartedAt": iso(phase_started),
        "expectedSeconds": expected,
        "serverNow": iso(now),
        "stopInSeconds": stop_in,
        "idleMinutes": settings.idle_minutes,
        "graceMinutes": settings.grace_minutes,
        "startAfterStop": bool(state.start_pending_reason) if phase == "stopping" else False,
        "stoppedAt": iso(state.last_stop_requested_at or state.last_manual_stop_at),
        "checkSeconds": settings.check_seconds,
        "screenPaths": list(settings.screen_paths),
        "screenKeepsOn": settings.screen_keeps_on,
        "holdUntil": iso(state.hold_until) if hold_active(state, now) else None,
    }
