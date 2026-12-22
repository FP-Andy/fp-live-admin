"""노트북(FHL) 작업대의 광각 원본 받기 — `/api/courtside-agent/workbench/matches/{mid}/recording-*` (2026-12-22).

- 녹화 조각 목록: 웹(`courtside_bridge.recording_parts`)과 같은 자료에 조각별 저장 시각·크기를 더한 것.
  노트북이 판독 시각으로 필요한 조각을 고른다. 스트림 키·S3 경로는 주지 않는다.
- 조각 받기 주소: 조각 하나만, 몇 분 동안만 열리는 S3 주소. 노트북이 S3 에서 바로 받으므로
  서버 디스크(EFS)에 복사본을 만들지 않고 서버 회선도 쓰지 않는다.
둘 다 노트북 토큰 + 그 경기의 작업 권한이 있어야 하고, 다른 사람이 작업 중(잠금)인 경기의 주소는 주지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from .courtside_gpu_agent import AgentPrincipal, agent_principal, data_root
from .courtside_recording_source import MAX_PART_BYTES, recording_key
from .courtside_workbench_sync import _editable, _state, _sync_root, _view
from .db import get_db

router = APIRouter()
LINK_SECONDS = 600


def _recording_root() -> str:
    root = os.environ.get("COURTSIDE_RECORDING_ROOT", "")
    if os.environ.get("COURTSIDE_ALLOW_RECORDING_RELAY") != "1" or not Path(root).is_absolute():
        raise HTTPException(503, "FPC 녹화 원본 연결이 아직 설정되지 않았습니다.")
    return root


def _s3():
    """조각 주소 전용 클라이언트 — 버킷이 있는 지역 주소로 서명한다(기본 전역 주소는 다른 지역 버킷에서 거절된다)."""
    import boto3
    from botocore.config import Config

    region = os.environ.get("HIGHLIGHT_S3_REGION") or None
    return boto3.client("s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com" if region else None,
                        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"},
                                      connect_timeout=5, read_timeout=30, retries={"max_attempts": 2}))


@router.get("/api/courtside-agent/workbench/matches/{mid}/recording-parts")
def recording_parts(mid: UUID, response: Response, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    from .courtside_recording_catalogue import parts_for_match

    _editable(db, mid, principal)
    root = _recording_root()
    try:
        rows = parts_for_match(root, mid, clock=True)
    except (OSError, ValueError, OverflowError):
        raise HTTPException(503, "FPC 녹화 목록을 확인할 수 없습니다.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return {"recordings": rows}


@router.post("/api/courtside-agent/workbench/matches/{mid}/recording-sessions/{sid}/parts/{filename}/link")
def recording_part_link(mid: UUID, sid: UUID, filename: str, response: Response,
                        principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    from .courtside_recording_catalogue import parts_for_match

    _editable(db, mid, principal)
    root = _recording_root()
    state = _state(_sync_root(data_root()), str(mid))
    lock = state.get("lock")
    if lock and lock.get("tokenId") != principal.token.id:
        raise HTTPException(409, {"message": f"{lock.get('person')} 님이 이 경기를 작업 중입니다.", "sync": _view(state, principal, str(mid))})
    try:
        key = recording_key(mid, sid, filename)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    try:
        rows = parts_for_match(root, mid)
    except (OSError, ValueError, OverflowError):
        raise HTTPException(503, "FPC 녹화 목록을 확인할 수 없습니다.") from None
    if not any(row["id"] == str(sid) and any(p["sourcePartName"] == filename for p in row["parts"]) for row in rows):
        raise HTTPException(404, "이 경기의 녹화에 없는 구간입니다.")
    bucket = os.environ.get("HIGHLIGHT_S3_BUCKET")
    if not bucket:
        raise HTTPException(503, "FPC 녹화 저장소를 확인하세요.")
    try:
        s3 = _s3()
        size = s3.head_object(Bucket=bucket, Key=key).get("ContentLength")
        if type(size) is not int or not 0 < size <= MAX_PART_BYTES:
            raise ValueError("size")
        url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=LINK_SECONDS)
    except Exception:  # boto 오류 문구에는 버킷·경로가 들어 있어 그대로 내보내지 않는다.
        raise HTTPException(503, "녹화 원본을 확인하지 못했습니다. 잠시 후 다시 시도하세요.") from None
    response.headers["Cache-Control"] = "private, no-store"
    return {"sessionId": str(sid), "partName": filename, "bytes": size, "url": url, "expiresInSeconds": LINK_SECONDS}
