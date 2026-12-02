"""GPU 자동 끄기 화면 안내용 좁은 API — 로그인한 운영자·코트사이드 작업자용.

System 화면의 GPU API 는 최고 관리자 전용이다. 여기는 그보다 좁다:
- 상태 읽기: 예고 남은 시간·단계만. 인스턴스 ID·IP·오류 원문은 주지 않는다.
- 계속 사용: 끄기 예고 취소(유휴 30분 다시 셈)만. 켜기·끄기 권한이 아니다.
- 화면 활동: 열린 화면의 마지막 조작 시각(탭이 보일 때만 갱신된 값)을 받는다.
"""
from __future__ import annotations

import re
from datetime import datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from . import gpu_auto_stop as gas
from .auth import require_session_user
from .db import get_db
from .models import AuditLog, User

router = APIRouter()
MATCH_ID = re.compile(r"^[0-9a-fA-F-]{32,36}$")


@router.get("/api/gpu-notice/status")
def gpu_notice_status(response: Response, db: Session = Depends(get_db), _user: User = Depends(require_session_user)):
    response.headers["Cache-Control"] = "private, no-store"
    return gas.notice_payload(db, datetime.utcnow(), gas.Settings.from_env())


@router.post("/api/gpu-notice/keep-using")
def gpu_notice_keep_using(db: Session = Depends(get_db), user: User = Depends(require_session_user)):
    now = datetime.utcnow()
    state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
    was_warned = bool(state and state.warned_at)
    gas.keep_using(db, now)
    db.add(AuditLog(actor_id=user.id, actor_name=user.name, actor_role=user.role,
                    action="GPU_AUTO_STOP_KEEP_USING", target_type="system", target_id=gas.STATE_ID,
                    severity="INFO", details={"via": "screen", "was_warned": was_warned}, created_at=now))
    db.commit()
    return gas.notice_payload(db, now, gas.Settings.from_env())


@router.post("/api/gpu-notice/activity")
def gpu_notice_activity(body: dict = Body(default={}), db: Session = Depends(get_db),
                        user: User = Depends(require_session_user)):
    surface = body.get("surface")
    path = body.get("path")
    match_id = body.get("matchId")
    last = body.get("lastInputAt")
    if surface not in gas.SCREEN_SURFACES or (path is not None and not isinstance(path, str)):
        raise HTTPException(400, "화면 신호를 확인하세요.")
    if match_id is not None and (not isinstance(match_id, str) or not MATCH_ID.fullmatch(match_id)):
        match_id = None
    if last is not None and (isinstance(last, bool) or not isinstance(last, (int, float))):
        raise HTTPException(400, "화면 신호를 확인하세요.")
    now = datetime.utcnow()
    try:
        gas.record_screen_activity(db, now, gas.Settings.from_env(), user.id, surface=surface,
                                   path=path, match_id=match_id, last_input_ms=last)
    except ValueError:
        raise HTTPException(400, "화면 신호를 확인하세요.") from None
    db.commit()
    return {"ok": True}
