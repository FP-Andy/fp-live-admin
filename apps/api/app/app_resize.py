"""앱 서버 사양 바꾸기(평소 2코어 ↔ 다경기 4코어) — 콘솔 버튼 뒤의 API 쪽.

실제 끄기·사양 바꾸기·켜기는 서버 밖 Lambda(``infra/aws/app-resize-lambda``)가 한다.
이 모듈은 (1) Lambda 호출, (2) 누르기 전 안전 확인을 맡는다. 엔드포인트·감사 로그·알림은
``main.py`` 의 미디어·GPU 제어 옆에 있다.

안전 확인 — 하나라도 걸리면 막고 이유를 돌려준다(사유를 적으면 "그래도 진행" 가능):

1. 진행 중 경기: 보관 안 된 경기 중 시계가 돌고 있음(축구·풋살 ``states`` 최신 행 running,
   농구 ``basketball_fla.timer.running``) 또는 최근 10분 안에 입력(``states``·``events``·
   ``match_markers`` 생성, 농구 기록 갱신)이 있음. 6시간 넘게 갱신 없는 running 은 꺼 두지 않은
   시계로 보고 세지 않는다.
2. 송출 중: 미디어 게이트웨이가 RUNNING 으로 보고하는 스트림. 미디어 서버는 꺼지지 않지만
   시청 주소(/hls)가 앱 서버 nginx 를 거치므로 1~2분 끊긴다.
3. 녹화 중: 녹화 상태 파일(``*/state.json``)에서 ``desired`` 이거나 saving·assembling.
   앱 서버 API 컨테이너에 녹화 볼륨이 붙어 있을 때만 볼 수 있다(코트사이드 설정이
   ``/courtside-recordings`` 로 붙인다). 못 보면 "확인 못 함"으로 막는다.
4. 하이라이트 렌더: ``highlight_render_queue`` queued·running, ``highlight_jobs`` 처리 중.
5. 장면 영상: ``scene_motion_queue`` queued·running.
6. 코트사이드 작업: ``COURTSIDE_DATA_ROOT/outputs`` 아래 작업 상태 파일(status.json·
   progress.json)이 queued·running·starting 이고 최근 6시간 안에 바뀐 것. 코트사이드가 설정돼
   있지 않으면 확인할 것이 없다.

사양 자체(이미 그 사양·이미 바꾸는 중·설정 안 됨)는 "그래도 진행"으로도 넘길 수 없다.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from .highlight_render_queue import HighlightRenderTask
from .models import AuditLog, Event, HighlightJob, Match, MatchMarker, State
from .scene_motion_queue import SceneMotionTask

RECENT_INPUT_MINUTES = 10
STALE_RUNNING_HOURS = 6
COURTSIDE_ACTIVE_STATES = {"queued", "running", "starting"}
COURTSIDE_SCAN_LIMIT = 5000
HIGHLIGHT_JOB_BUSY = ("queued", "processing", "merging", "render_queued")
AUDIT_ACTIONS = ("APP_RESIZE_REQUEST", "APP_RESIZE_BLOCKED")
ACTIONS = {"scale_up": "matchday", "scale_down": "normal"}


class AppResizeRequest(BaseModel):
    action: str
    force: bool = False
    reason: str | None = Field(default=None, max_length=500)


def control_url() -> str:
    return os.getenv("APP_RESIZE_CONTROL_URL", "").strip()


def control_token() -> str:
    return os.getenv("APP_RESIZE_CONTROL_TOKEN", "").strip()


def configured() -> bool:
    return bool(control_url() and control_token())


class ControlError(Exception):
    def __init__(self, status_code: int, detail: str, body: dict | None = None):
        super().__init__(detail)
        self.status_code, self.detail, self.body = status_code, detail, body or {}


def control_request(action: str, requested_by: str = "", client_factory: Callable[..., httpx.Client] | None = None) -> tuple[int, dict]:
    """Lambda 를 부른다. 202·409 처럼 본문이 있는 응답은 그대로 돌려준다."""
    if not configured():
        raise ControlError(503, "APP_RESIZE_CONTROL_URL / APP_RESIZE_CONTROL_TOKEN 이 설정되지 않았습니다.")
    try:
        with (client_factory or httpx.Client)(timeout=10.0) as client:
            resp = client.post(control_url(), json={"action": action, "requested_by": requested_by},
                               headers={"Authorization": f"Bearer {control_token()}"})
    except Exception as ex:
        raise ControlError(502, f"사양 제어 함수에 연결하지 못했습니다: {ex.__class__.__name__}") from ex
    try:
        data = resp.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if resp.status_code >= 500 or resp.status_code in (401, 403):
        raise ControlError(502, str(data.get("detail") or f"사양 제어 함수 오류 ({resp.status_code})"), data)
    return resp.status_code, data


def control_status(client_factory: Callable[..., httpx.Client] | None = None) -> dict:
    if not configured():
        return {"configured": False, "ok": False, "state": "unknown", "mode": "unknown",
                "detail": "설정 안 됨"}
    try:
        _, data = control_request("status", client_factory=client_factory)
    except ControlError as ex:
        return {"configured": True, "ok": False, "state": "unknown", "mode": "unknown", "detail": ex.detail}
    return {
        "configured": True,
        "ok": bool(data.get("ok", True)),
        "state": data.get("state") or "unknown",
        "instance_id": data.get("instance_id"),
        "instance_name": data.get("instance_name"),
        "instance_type": data.get("instance_type"),
        "mode": data.get("mode") or "other",
        "types": data.get("types") if isinstance(data.get("types"), dict) else {},
        "mode_since": data.get("mode_since"),
        "resize": data.get("resize") if isinstance(data.get("resize"), dict) else {},
        "detail": data.get("detail"),
    }


# ---------------------------------------------------------------- 안전 확인


@dataclass
class Check:
    key: str
    label: str
    blocked: bool = False
    detail: str = ""
    unknown: bool = False
    overridable: bool = True
    items: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "blocked": self.blocked, "detail": self.detail,
                "unknown": self.unknown, "overridable": self.overridable, "items": self.items[:8]}


def _names(db: Session, match_ids) -> dict:
    ids = list({mid for mid in match_ids if mid})
    if not ids:
        return {}
    return {row.id: row.name for row in db.query(Match.id, Match.name).filter(Match.id.in_(ids)).all()}


def check_live_matches(db: Session, now: datetime) -> Check:
    check = Check("live_match", "진행 중인 경기")
    recent = now - timedelta(minutes=RECENT_INPUT_MINUTES)
    stale = now - timedelta(hours=STALE_RUNNING_HOURS)
    archived = {row.id for row in db.query(Match.id).filter(Match.archived.is_(True)).all()}

    # 경기마다 마지막 시계 상태 한 줄만 본다(시계 상태는 자주 쌓이므로 전부 읽지 않는다).
    running: set = set()
    latest = (
        db.query(State.match_id, func.max(State.created_at))
        .filter(State.created_at >= stale)
        .group_by(State.match_id)
        .all()
    )
    for match_id, created_at in latest:
        if match_id in archived:
            continue
        row = (
            db.query(State.running)
            .filter(State.match_id == match_id, State.created_at == created_at)
            .first()
        )
        if row and row[0]:
            running.add(match_id)

    inputs: set = set()
    for model in (State, Event, MatchMarker):
        for (match_id,) in db.query(model.match_id).filter(model.created_at >= recent).distinct().all():
            if match_id not in archived:
                inputs.add(match_id)

    for row in db.query(Match).filter(Match.archived.is_(False), Match.sport == "BASKETBALL").all():
        meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
        state = meta.get("basketball_fla") if isinstance(meta.get("basketball_fla"), dict) else {}
        try:
            updated = datetime.fromisoformat(str(state.get("updated_at") or ""))
        except ValueError:
            continue
        timer = state.get("timer") if isinstance(state.get("timer"), dict) else {}
        if timer.get("running") and updated >= stale:
            running.add(row.id)
        if updated >= recent:
            inputs.add(row.id)

    names = _names(db, running | inputs)
    if running or inputs:
        check.blocked = True
        parts = []
        if running:
            parts.append(f"시계가 도는 경기 {len(running)}개")
        if inputs - running:
            parts.append(f"최근 {RECENT_INPUT_MINUTES}분 안에 기록한 경기 {len(inputs - running)}개")
        check.detail = " · ".join(parts)
        check.items = [names.get(mid, str(mid)) for mid in list(running) + list(inputs - running)]
    else:
        check.detail = "없음"
    return check


def check_streams(running_match_ids: list[str] | None) -> Check:
    check = Check("stream", "송출 중인 영상")
    if running_match_ids is None:
        check.detail = "송출 서버 응답 없음 (꺼져 있으면 문제 없음)"
        return check
    if running_match_ids:
        check.blocked = True
        check.detail = f"{len(running_match_ids)}개 송출 중 · 시청 화면이 1~2분 끊깁니다"
        check.items = list(running_match_ids)
    else:
        check.detail = "없음"
    return check


def recording_root() -> Path | None:
    for name in ("APP_RESIZE_RECORDING_ROOT", "COURTSIDE_RECORDING_ROOT", "RECORDING_ROOT"):
        value = os.getenv(name, "").strip()
        if value:
            return Path(value)
    return None


def check_recordings(root: Path | None) -> Check:
    check = Check("recording", "녹화")
    if root is None or not root.is_dir():
        check.blocked = check.unknown = True
        check.detail = "녹화 상태를 확인하지 못했습니다 (녹화 화면에서 직접 확인하세요)"
        return check
    active = []
    for path in root.glob("*/state.json"):
        try:
            state = json.loads(path.read_text())
        except Exception:
            continue
        if state.get("desired") or state.get("status") in ("saving", "assembling"):
            active.append(str(state.get("match_id") or path.parent.name))
    if active:
        check.blocked = True
        check.detail = f"{len(active)}건 녹화·저장 중"
        check.items = active
    else:
        check.detail = "없음"
    return check


def check_highlight_renders(db: Session) -> Check:
    check = Check("highlight_render", "하이라이트 만들기")
    tasks = db.query(HighlightRenderTask.status).filter(HighlightRenderTask.status.in_(("queued", "running"))).all()
    jobs = db.query(HighlightJob.id).filter(HighlightJob.status.in_(HIGHLIGHT_JOB_BUSY)).count()
    running = sum(1 for (status,) in tasks if status == "running")
    waiting = len(tasks) - running
    if tasks or jobs:
        check.blocked = True
        parts = []
        if running:
            parts.append(f"합치는 중 {running}개")
        if waiting:
            parts.append(f"대기 {waiting}개")
        if jobs:
            parts.append(f"진행 중 작업 {jobs}개")
        check.detail = " · ".join(parts)
    else:
        check.detail = "없음"
    return check


def check_scene_motion(db: Session) -> Check:
    check = Check("scene_motion", "장면 영상")
    rows = db.query(SceneMotionTask.status).filter(SceneMotionTask.status.in_(("queued", "running"))).all()
    if rows:
        running = sum(1 for (status,) in rows if status == "running")
        check.blocked = True
        check.detail = f"만드는 중 {running}개 · 대기 {len(rows) - running}개"
    else:
        check.detail = "없음"
    return check


def courtside_root() -> Path | None:
    value = os.getenv("COURTSIDE_DATA_ROOT", "").strip()
    return Path(value) if value else None


def check_courtside(root: Path | None, now: datetime) -> Check:
    check = Check("courtside", "코트사이드 작업")
    if root is None:
        check.detail = "사용 안 함"
        return check
    outputs = root / "outputs"
    if not outputs.is_dir():
        if root.is_dir():
            check.detail = "없음"
            return check
        check.blocked = check.unknown = True
        check.detail = "코트사이드 작업 상태를 확인하지 못했습니다"
        return check
    fresh_after = (now - timedelta(hours=STALE_RUNNING_HOURS)).timestamp()
    active: list[str] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(outputs):
        depth = len(Path(dirpath).relative_to(outputs).parts)
        if depth >= 5:
            dirnames[:] = []
        for name in ("status.json", "progress.json"):
            if name not in filenames:
                continue
            scanned += 1
            path = Path(dirpath) / name
            try:
                if path.stat().st_mtime < fresh_after:
                    continue
                state = json.loads(path.read_text()).get("state")
            except Exception:
                continue
            if state in COURTSIDE_ACTIVE_STATES:
                active.append(str(path.parent.relative_to(outputs)))
        if scanned >= COURTSIDE_SCAN_LIMIT:
            break
    if active:
        check.blocked = True
        check.detail = f"{len(active)}건 진행 중"
        check.items = active
    else:
        check.detail = "없음"
    return check


def check_target(status: dict, action: str) -> Check:
    check = Check("server_type", "앱 서버 사양", overridable=False)
    if not status.get("configured"):
        check.blocked, check.detail = True, "사양 바꾸기 기능이 설정되지 않았습니다"
        return check
    if not status.get("ok"):
        check.blocked, check.detail = True, f"서버 사양을 확인하지 못했습니다 ({status.get('detail') or '응답 없음'})"
        return check
    resize = status.get("resize") or {}
    if resize.get("in_progress"):
        check.blocked, check.detail = True, "이미 사양을 바꾸는 중입니다"
        return check
    if status.get("mode") == ACTIONS[action]:
        check.blocked = True
        check.detail = "이미 다경기 모드입니다" if action == "scale_up" else "이미 평소 모드입니다"
        return check
    check.detail = f"지금 {status.get('instance_type') or '-'}"
    return check


def run_checks(db: Session, now: datetime, status: dict, action: str, running_streams: list[str] | None) -> list[Check]:
    return [
        check_target(status, action),
        check_live_matches(db, now),
        check_streams(running_streams),
        check_recordings(recording_root()),
        check_highlight_renders(db),
        check_scene_motion(db),
        check_courtside(courtside_root(), now),
    ]


def recent_history(db: Session, limit: int = 5) -> list[dict]:
    rows = (
        db.query(AuditLog)
        .filter(AuditLog.action.in_(AUDIT_ACTIONS))
        .order_by(desc(AuditLog.created_at))
        .limit(limit)
        .all()
    )
    out = []
    for row in rows:
        details = row.details or {}
        out.append({
            "id": str(row.id),
            "action": row.action,
            "actor_name": row.actor_name,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "request": details.get("action"),
            "from_type": details.get("from_type"),
            "target_type": details.get("target_type"),
            "forced": bool(details.get("forced")),
            "reason": details.get("reason"),
            "blocked": details.get("blocked") or [],
            "accepted": bool(details.get("accepted")),
        })
    return out
