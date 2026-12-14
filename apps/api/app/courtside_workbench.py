"""노트북(FHL)에서 코트사이드 작업대 전체를 돌릴 때 서버가 맡는 것 — `/api/courtside-agent/workbench**` 등 (2026-12-14).

- 작업대 코드 묶음: 코트사이드 작업자가 시작할 때 공유 저장소 ``runtime/kbl-cv/workbench/`` 에 만든 것을
  그대로 내준다(``scripts/kbl_grayzone/workbench_bundle.py``). 노트북은 해시를 확인하고 풀어 쓴다 →
  코트사이드 코드가 바뀌어도 FHL 재배포가 필요 없고, 노트북 작업대는 늘 배포된 코트사이드와 같은 버전.
- 노트북 GPU 설정: ``gpu.json`` 에서 추적 결과 계약에 들어가는 값(이미지 digest·캐시 계약)만. 접속 정보는 주지 않는다.
- 코트 기준점 대리 호출: Roboflow 키는 서버에만. 토큰당 10분 60회.
- 인체 메시 대리 생성: Blender/MPFB 는 서버 CPU(1단계 결정). 노트북이 보낸 fitted.json 으로 코트사이드 작업자가 만든다.
인증은 1단계와 같은 노트북 토큰(``courtside_gpu_agent.agent_principal``) 하나.
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from .courtside_gpu_agent import AgentPrincipal, agent_principal, call_roboflow, data_root, roboflow_key, store_file

router = APIRouter()

BUNDLE_REL = "runtime/kbl-cv/workbench"
SHA = re.compile(r"^[a-f0-9]{64}$")
JOB = re.compile(r"^[a-f0-9]{24}$")
CLIP = re.compile(r"^[a-z0-9-]{1,80}$")
COURT_WINDOW_SECONDS = 600
COURT_CALLS_PER_WINDOW = 60
COURT_IMAGE_MAX_BYTES = 8 * 1024 * 1024
MESH_MAX_BYTES = 8 * 1024 * 1024

_COURT_CALLS: dict[str, list[float]] = {}
_COURT_LOCK = threading.Lock()


def _read_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def laptop_gpu_config(root: Path) -> dict:
    """노트북 작업대의 gpu.json — 추적 결과 계약(object_cache.contract·새 판독 고정 계약)에 들어가는 값만."""
    source = _read_json(root / "runtime/kbl-cv/gpu.json") or {}
    out: dict = {"transport": "laptop"}
    if isinstance(source.get("image"), str):
        out["image"] = source["image"]
    for key in ("trackingCacheContract", "trackingCacheForNewCases"):
        # 새 판독이 고정하는 모델 계약(case_registration). 모델 지문·버전뿐, 접속 정보 아님.
        if isinstance(source.get(key), dict):
            out[key] = source[key]
    return out


@router.get("/api/courtside-agent/workbench")
def workbench(response: Response, principal: AgentPrincipal = Depends(agent_principal)):
    response.headers["Cache-Control"] = "no-store"
    root = data_root()
    current = _read_json(root / BUNDLE_REL / "current.json")
    if (not current or current.get("schema") != "courtside-workbench-bundle/v1" or not SHA.fullmatch(str(current.get("sha256")))
            or not SHA.fullmatch(str(current.get("archiveSha256")))):
        raise HTTPException(503, "서버에 작업대 묶음이 아직 없습니다. 코트사이드 작업 서버를 확인하세요.")
    return {
        "schema": "courtside-workbench/v1",
        "bundle": {k: current[k] for k in ("sha256", "archiveSha256", "size", "files", "publishedAt") if k in current},
        "gpu": laptop_gpu_config(root),
        "person": principal.user.name,
    }


@router.get("/api/courtside-agent/workbench/bundle/{sha}.tar.gz")
def workbench_bundle(sha: str, principal: AgentPrincipal = Depends(agent_principal)):
    if not SHA.fullmatch(sha):
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    root = data_root()
    return FileResponse(store_file(root, f"{BUNDLE_REL}/{sha}.tar.gz"), media_type="application/gzip",
                        headers={"Cache-Control": "no-store"})


@router.post("/api/courtside-agent/court")
async def court(request: Request, confidence: int = Query(default=30, ge=1, le=99),
                principal: AgentPrincipal = Depends(agent_principal)):
    """노트북 작업대의 코트 기준점(작업 큐와 무관). 1단계 `/jobs/{job}/court` 와 같은 응답."""
    now = time.monotonic()
    with _COURT_LOCK:
        calls = [t for t in _COURT_CALLS.get(principal.token.id, []) if now - t < COURT_WINDOW_SECONDS]
        if len(calls) >= COURT_CALLS_PER_WINDOW:
            raise HTTPException(429, "코트 기준점 호출이 너무 많습니다. 잠시 뒤 다시 시도하세요.")
        calls.append(now)
        _COURT_CALLS[principal.token.id] = calls
    image = await request.body()
    if not image or len(image) > COURT_IMAGE_MAX_BYTES or not image.startswith(b"\xff\xd8"):
        raise HTTPException(422, "JPEG 프레임 한 장만 받습니다.")
    root = data_root()
    key = roboflow_key(root)
    if not key:
        raise HTTPException(503, "서버의 코트 모델 설정이 없습니다.")
    import anyio
    return await anyio.to_thread.run_sync(call_roboflow, key, image, confidence)


@router.post("/api/courtside-agent/mesh")
async def mesh(request: Request, principal: AgentPrincipal = Depends(agent_principal)):
    """노트북이 만든 최종 fitted.json 으로 서버 CPU 가 MPFB 인체 메시를 만든다(코트사이드 작업자 경유)."""
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "JSON 요청을 확인하세요.")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MESH_MAX_BYTES:
            raise HTTPException(413, "자세 자료가 너무 큽니다.")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "자세 자료를 확인하세요.") from None
    if (not isinstance(body, dict) or set(body) != {"jobId", "clipId", "fitted"} or not JOB.fullmatch(str(body["jobId"]))
            or not CLIP.fullmatch(str(body["clipId"])) or not isinstance(body["fitted"], dict)):
        raise HTTPException(400, "자세 자료를 확인하세요.")
    from .courtside_bridge import check_store, client_options, config
    root, base = config()
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5), follow_redirects=False, trust_env=False,
                                 **client_options(root)) as client:
        try:
            await check_store(client, root, base)
            reply = await client.post(base + "/api/internal/mesh-builds", content=bytes(raw),
                                      headers={"Host": urlsplit(base).netloc, "Origin": base, "Content-Type": "application/json"})
            data = reply.json()
        except (httpx.HTTPError, OSError, ValueError):
            raise HTTPException(503, "코트사이드 작업 서버에 연결할 수 없습니다.") from None
    if reply.status_code != 200 or not isinstance(data, dict):
        detail = data.get("error") if isinstance(data, dict) else None
        raise HTTPException(reply.status_code if reply.status_code >= 400 else 502, detail or "인체 메시를 만들지 못했습니다.")
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


# ── 노트북 작업대 앞단이 부르는 FPC 경기 정보(읽기) ──────────────────────────────
# 작업대 화면(경기 라이브러리·경기 화면)은 운영에서 FPC API 의 경기 목록·권한을 같은 주소로 부른다.
# 노트북에서는 앞단(scripts/kbl_grayzone/laptop_front.py)이 이 토큰 주소로 바꿔 부른다.
# 농구 경기만, 읽기만. 작업자 지정(editors)·녹화 원본은 여기서 주지 않는다.
from uuid import UUID  # noqa: E402

from sqlalchemy.orm import Session  # noqa: E402

from .db import get_db  # noqa: E402
from .models import Match  # noqa: E402

PRESENCE_MAX_BYTES = 64000


def _basketball(db: Session, match_id: UUID) -> Match:
    match = db.get(Match, match_id)
    if not match or match.sport != "BASKETBALL":
        raise HTTPException(404, "농구 경기를 찾을 수 없습니다.")
    return match


@router.get("/api/courtside-agent/fpc/matches/page")
def fpc_match_page(response: Response, archived: bool | None = Query(default=None), q: str | None = Query(default=None, max_length=80),
                   limit: int = Query(default=30, ge=1, le=100), offset: int = Query(default=0, ge=0), compact: bool = Query(default=True),
                   principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    from .main import list_match_page

    response.headers["Cache-Control"] = "private, no-store"
    return list_match_page(sport="BASKETBALL", archived=archived, q=q, limit=limit, offset=offset, compact=compact, db=db, _user=principal.user)


@router.get("/api/courtside-agent/fpc/matches/{match_id}")
def fpc_match(match_id: UUID, response: Response, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    from .courtside_access import can_edit_courtside
    from .courtside_bridge import match_date, match_teams
    from .main import _serialize_match

    match = _basketball(db, match_id)
    try:
        home, away = match_teams(match)
    except HTTPException:
        home = away = None
    response.headers["Cache-Control"] = "private, no-store"
    return {**_serialize_match(match), "courtside": {
        "canEdit": can_edit_courtside(match, principal.user, db), "role": principal.user.role,
        "home": home, "away": away, "date": match_date(match)}}


@router.get("/api/courtside-agent/fpc/matches/{match_id}/presence")
def fpc_presence(match_id: UUID, response: Response, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    from .courtside_access import presence

    return presence(match_id, response, db, principal.user)


@router.post("/api/courtside-agent/fpc/matches/{match_id}/presence")
async def fpc_record_presence(match_id: UUID, request: Request, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    """노트북 작업 화면의 활동 신호 — 서버 경기 화면의 '최근 2분 활동'에 같이 보이게."""
    from .courtside_access import can_edit_courtside, record_presence

    match = _basketball(db, match_id)
    if not can_edit_courtside(match, principal.user, db):
        raise HTTPException(403, "이 경기의 작업 권한이 없습니다.")
    raw = await request.body()
    if not 0 < len(raw) <= PRESENCE_MAX_BYTES:
        raise HTTPException(413, "작업 상태 크기를 확인하세요.")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "작업 상태를 확인하세요.") from None
    record_presence(db, match_id, principal.user, payload)
    return {"ok": True}
