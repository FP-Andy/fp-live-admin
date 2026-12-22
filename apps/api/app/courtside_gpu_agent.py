"""코트사이드 GPU 작업을 당직 노트북(FHL)이 가져가 처리하는 작업자 API — `/api/courtside-agent/**` (2026-12-09).

구조(보안 검증용 요약)
- 코트사이드 작업자(courtside-v2, 네트워크 없음)가 공유 저장소 ``runtime/kbl-cv/agent-queue/queued/<job>.json`` 에
  작업을 올린다(``scripts/kbl_grayzone/local_agent.py``). 이 API 는 같은 저장소를 ``COURTSIDE_DATA_ROOT`` 로 본다.
- 상태 바꾸기는 전부 폴더 사이 원자적 rename 이다: 가져가기(queued→claimed)·결과(claimed→done)는 이 API,
  회수(queued→withdrawn)·끊김(claimed→abandoned)은 코트사이드. 둘 중 먼저 한 쪽만 성공한다 → 노트북과 T4 가 같은
  작업을 둘 다 "완료"하지 못한다. 회수된 작업에 늦게 온 하트비트·결과는 409.
- 인증은 ``Authorization: Bearer fpccsg_…`` 하나(사람별 기계 토큰, 해시만 저장, 범위 ``courtside-gpu``, 만료·폐기·감사).
  세션 쿠키는 토큰 발급(관리자 본인/관리자가 직원에게)에만 쓴다. 이 토큰은 다른 라우트를 열지 못한다.
- 노트북이 받는 파일은 작업 항목에 코트사이드가 적은 저장소 상대 경로뿐이다(노트북이 경로를 고르지 못함).
  모델 파일은 고정 허용 목록 + sha256.
- Roboflow 키는 노트북에 주지 않는다 — 코트 기준점은 이 API 가 대신 호출한다(작업당 횟수 제한).
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import tarfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, ForeignKey, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from .auth import require_admin
from .auth_security import fingerprint
from .db import Base, get_db
from .models import AdminAccount, AuditLog, User

router = APIRouter()

TOKEN_PREFIX = "fpccsg_"
SCOPE = "courtside-gpu"
JOB = re.compile(r"^[a-f0-9]{24}$")
CLAIM = re.compile(r"^[a-f0-9]{32}$")
QUEUE_REL = "runtime/kbl-cv/agent-queue"
STATES = ("queued", "claimed", "done", "withdrawn", "abandoned")
FILE_KINDS = ("request", "media", "code", "reuseCache")
RESULT_ALLOWED = {"gpu-result.json", "tracks.json", "court-raw.json", "result.json", "meshes.json", "frame.jpg",
                  "fitted.json", "wide-result.json", "wide-frame.jpg"}
RESULT_MAX_BYTES = 256 * 1024 * 1024
COURT_IMAGE_MAX_BYTES = 8 * 1024 * 1024
COURT_CALLS_PER_JOB = 12
MAX_ACTIVE_TOKENS_PER_USER = 3
COURT_MODEL = "basketball-court-detection-2/14"
# 노트북이 처음 켤 때 받는 모델(저장소 상대 경로). 광각 모델은 manifest 의 onnxFile 을 따라간다.
RUNTIME_ASSETS = {
    "detector": "runtime/kbl-cv/models/rfdetr_m_640.onnx",
    "pose": "runtime/kbl-pose/rtmw3d-x.onnx",
    "role-model": "outputs/kbl-broadcast-20261025/role-learning/role-resnet18.pt",
    "role-training": "outputs/kbl-broadcast-20261025/role-learning/training.json",
    "wide-manifest": "runtime/kbl-cv/models/kbl-refree-v1/manifest.json",
}


def _env_flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "false", "no", "off", "")


ENABLED = _env_flag("COURTSIDE_GPU_AGENT_ENABLED", "1")


def _utcnow() -> datetime:
    return datetime.utcnow()


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── 표 ────────────────────────────────────────────────────────────────────────

class CourtsideGpuAgentToken(Base):
    __tablename__ = "courtside_gpu_agent_tokens"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    display_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    scopes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ── 저장소 ────────────────────────────────────────────────────────────────────

def data_root() -> Path:
    value = os.getenv("COURTSIDE_DATA_ROOT", "").strip()
    if not value:
        raise HTTPException(503, "코트사이드 저장소가 연결되지 않았습니다.")
    root = Path(value).resolve()
    if not root.is_dir():
        raise HTTPException(503, "코트사이드 저장소를 확인하세요.")
    return root


def queue_dir(root: Path, state: str) -> Path:
    if state not in STATES and state not in ("meta", "agents"):
        raise ValueError(state)
    return own_dir(root, root / QUEUE_REL / state)


def own_dir(root: Path, path: Path) -> Path:
    """폴더를 만들고 중간 폴더까지 저장소 주인으로 — API(root)가 먼저 만들어도 작업자(UID 1000)가 그 안에 쓸 수 있게."""
    path.mkdir(parents=True, exist_ok=True)
    for part in (path, *path.parents):
        if part == root or root not in part.parents:
            break
        _match_owner(root, part)
    return path


def _match_owner(root: Path, path: Path) -> None:
    """코트사이드 작업자(UID 1000)가 읽고 옮길 수 있게 저장소 주인으로 맞춘다(되면)."""
    try:
        owner = root.stat()
        info = path.stat()
        if (info.st_uid, info.st_gid) != (owner.st_uid, owner.st_gid) and os.geteuid() == 0:
            os.chown(path, owner.st_uid, owner.st_gid)
    except OSError:
        pass


def _write_json(root: Path, path: Path, value: dict) -> None:
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    os.chmod(tmp, 0o664)
    _match_owner(root, tmp)
    tmp.replace(path)


def _read_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def locate(root: Path, job: str) -> tuple[str | None, Path | None]:
    for state in STATES:
        path = root / QUEUE_REL / state / f"{job}.json"
        if path.is_file() and not path.is_symlink():
            return state, path
    return None, None


def store_file(root: Path, rel: str) -> Path:
    """코트사이드가 적은 저장소 상대 경로만 연다. 저장소 밖(심볼릭 링크로 나가는 작업 저장소 포함)은
    ``courtside_bridge.safe_read`` 와 같은 kbl-storage 표식이 맞을 때만."""
    parts = PurePosixPath(rel).parts
    if not rel or PurePosixPath(rel).is_absolute() or any(p in ("", ".", "..") for p in parts):
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    target = (root / rel).resolve()
    if not target.is_relative_to(root):
        allowed = ("kbl-cases", "kbl-intake", "kbl-wide-preparation", "kbl-pose-frames", "kbl-video-jobs", "kbl-fpc-relay")
        try:
            if len(parts) < 3 or parts[0] != "outputs" or parts[1] not in allowed:
                raise ValueError()
            cfg = json.loads((root / "runtime/kbl-storage.json").read_text())
            mount = Path(cfg["mount"])
            if cfg["schema"] != "fpc-kbl-storage/v1" or not mount.is_absolute():
                raise ValueError()
            if (mount / ".fpc-kbl-work-storage").read_text().strip() != cfg["token"]:
                raise ValueError()
            if not target.is_relative_to(mount.resolve() / "kbl-work" / parts[1]):
                raise ValueError()
        except (OSError, ValueError, KeyError, TypeError):
            raise HTTPException(404, "파일을 찾을 수 없습니다.") from None
    if not target.is_file():
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    return target


_HASHES: dict[tuple[str, int, int], str] = {}
_HASH_LOCK = threading.Lock()


def file_sha256(path: Path) -> str:
    info = path.stat()
    key = (str(path), info.st_size, info.st_mtime_ns)
    with _HASH_LOCK:
        if key in _HASHES:
            return _HASHES[key]
    with path.open("rb") as f:
        value = hashlib.file_digest(f, "sha256").hexdigest()
    with _HASH_LOCK:
        _HASHES[key] = value
    return value


# ── 인증 ──────────────────────────────────────────────────────────────────────

class AgentPrincipal:
    def __init__(self, token: CourtsideGpuAgentToken, user: User):
        self.token = token
        self.user = user


def _unauthorized(detail: str = "작업자 토큰이 없거나 올바르지 않습니다.") -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def agent_principal(request: Request, db: Session = Depends(get_db)) -> AgentPrincipal:
    if not ENABLED:
        raise HTTPException(503, "노트북 GPU 작업자 API 가 꺼져 있습니다.")
    scheme, _, raw = (request.headers.get("authorization") or "").partition(" ")
    raw = raw.strip()
    if scheme.lower() != "bearer" or not raw.startswith(TOKEN_PREFIX) or len(raw) > 200:
        raise _unauthorized()
    digest = fingerprint(raw)
    row = db.scalar(select(CourtsideGpuAgentToken).where(CourtsideGpuAgentToken.token_hash == digest))
    if row is None or not hmac.compare_digest(row.token_hash, digest):
        raise _unauthorized()
    now = _utcnow()
    if row.revoked_at is not None:
        raise _unauthorized("폐기된 토큰입니다. 다시 로그인하세요.")
    if row.expires_at <= now:
        raise _unauthorized("만료된 토큰입니다. 다시 로그인하세요.")
    if SCOPE not in (row.scopes or []):
        raise HTTPException(403, "이 토큰에는 코트사이드 GPU 권한이 없습니다.")
    user = db.get(User, row.user_id)
    if user is None:
        raise _unauthorized()
    if user.role == "SUPERADMIN":
        account = db.scalar(select(AdminAccount).where(AdminAccount.user_id == user.id))
        if account is None or not account.active:
            raise _unauthorized("이 토큰에 묶인 관리자 계정이 비활성입니다.")
    elif user.role != "STAFF":
        raise _unauthorized()
    if row.last_used_at is None or now - row.last_used_at > timedelta(seconds=60):
        row.last_used_at = now
        db.commit()
    return AgentPrincipal(row, user)


def _audit(db: Session, actor: User, action: str, target_id: str | None, details: dict, severity: str = "INFO") -> None:
    db.add(AuditLog(actor_id=actor.id, actor_name=actor.name, actor_role=actor.role, action=action,
                    target_type="courtside_gpu_agent", target_id=target_id, severity=severity, details=details))


def _token_view(db: Session, row: CourtsideGpuAgentToken) -> dict:
    user = db.get(User, row.user_id)
    now = _utcnow()
    state = "revoked" if row.revoked_at else ("expired" if row.expires_at <= now else "active")
    return {"id": row.id, "display_prefix": row.display_prefix, "person_name": user.name if user else None,
            "label": row.label, "scopes": row.scopes, "state": state, "created_at": row.created_at.isoformat(),
            "expires_at": row.expires_at.isoformat(),
            "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None}


def _issue(db: Session, user: User, actor: User, label: str, days: int) -> tuple[str, CourtsideGpuAgentToken]:
    now = _utcnow()
    label = label.strip()[:120]
    active = (db.query(CourtsideGpuAgentToken)
              .filter(CourtsideGpuAgentToken.user_id == user.id, CourtsideGpuAgentToken.revoked_at.is_(None),
                      CourtsideGpuAgentToken.expires_at > now).with_for_update().all())
    for old in active:
        if old.label == label:  # 같은 노트북에서 다시 로그인 → 이전 토큰 폐기
            old.revoked_at = now
            old.revoked_by = actor.id
    if sum(1 for old in active if old.revoked_at is None) >= MAX_ACTIVE_TOKENS_PER_USER:
        raise HTTPException(409, f"노트북 토큰은 한 사람당 {MAX_ACTIVE_TOKENS_PER_USER}개까지입니다. 쓰지 않는 노트북 토큰을 먼저 폐기하세요.")
    plain = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = CourtsideGpuAgentToken(token_hash=fingerprint(plain), display_prefix=plain[:13], user_id=user.id, label=label,
                                 scopes=[SCOPE], created_by=actor.id, created_at=now,
                                 expires_at=now + timedelta(days=days))
    db.add(row)
    db.flush()
    _audit(db, actor, "COURTSIDE_GPU_AGENT_TOKEN_ISSUED", row.id,
           {"person": user.name, "label": label, "display_prefix": row.display_prefix, "expires_at": row.expires_at.isoformat()},
           "WARN")
    return plain, row


class SelfIssueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=120)
    expires_days: int = Field(default=90, ge=1, le=365)


class IssueRequest(SelfIssueRequest):
    user_id: str = Field(min_length=1, max_length=64)


@router.post("/api/courtside-agent/tokens/self")
def issue_self(body: SelfIssueRequest, response: Response, db: Session = Depends(get_db),
               user: User = Depends(require_admin)):
    """FHL "GPU 작업" 탭에서 FPC 로그인 직후 한 번 부른다. 토큰은 이 응답에만 보인다."""
    response.headers["Cache-Control"] = "no-store"
    plain, row = _issue(db, user, user, body.label, body.expires_days)
    db.commit()
    return {"token": plain, "shown_once": True, **_token_view(db, row)}


@router.get("/api/admin/courtside-gpu-agent/tokens")
def admin_list(response: Response, db: Session = Depends(get_db), _admin: User = Depends(require_admin)):
    response.headers["Cache-Control"] = "no-store"
    rows = db.query(CourtsideGpuAgentToken).order_by(CourtsideGpuAgentToken.created_at.desc()).all()
    return {"items": [_token_view(db, r) for r in rows]}


@router.post("/api/admin/courtside-gpu-agent/tokens")
def admin_issue(body: IssueRequest, response: Response, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    response.headers["Cache-Control"] = "no-store"
    user = db.get(User, body.user_id)
    if user is None or user.role not in {"SUPERADMIN", "STAFF"}:
        raise HTTPException(400, "관리자 계정이나 직원(STAFF) 행에만 묶을 수 있습니다.")
    plain, row = _issue(db, user, admin, body.label, body.expires_days)
    db.commit()
    return {"token": plain, "shown_once": True, **_token_view(db, row)}


@router.post("/api/admin/courtside-gpu-agent/tokens/{token_id}/revoke")
def admin_revoke(token_id: str, response: Response, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    response.headers["Cache-Control"] = "no-store"
    row = db.query(CourtsideGpuAgentToken).filter(CourtsideGpuAgentToken.id == token_id).with_for_update().first()
    if row is None:
        raise HTTPException(404, "토큰이 없습니다.")
    if row.revoked_at is None:
        row.revoked_at = _utcnow()
        row.revoked_by = admin.id
        _audit(db, admin, "COURTSIDE_GPU_AGENT_TOKEN_REVOKED", row.id, {"display_prefix": row.display_prefix}, "WARN")
        db.commit()
    return _token_view(db, row)


@router.get("/api/admin/courtside-gpu-agent/agents")
def admin_agents(response: Response, _admin: User = Depends(require_admin)):
    response.headers["Cache-Control"] = "no-store"
    root = data_root()
    return {"items": [row for row in (_read_json(p) for p in sorted((root / QUEUE_REL / "agents").glob("*.json"))) if row]}


# ── 작업자(노트북) ────────────────────────────────────────────────────────────

class PollRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    accepting: bool = True
    host: str = Field(default="", max_length=80)
    device: str = Field(default="", max_length=40)
    app_version: str = Field(default="", max_length=40)
    runtime_sha256: str = Field(default="", max_length=64)
    operations: list[str] = Field(default_factory=lambda: ["tracking", "pose", "wide-assist"])
    system: dict = Field(default_factory=dict)


def _agent_info(principal: AgentPrincipal, body: PollRequest | None = None) -> dict:
    info = {"tokenId": principal.token.id, "person": principal.user.name, "label": principal.token.label}
    if body is not None:
        info.update(host=body.host[:80], device=body.device[:40], appVersion=body.app_version[:40])
    return info


def _claim_of(root: Path, job: str, claim_id: str) -> dict:
    """claimed 에 있고 이 가져가기 번호와 같을 때만. 아니면 409(코트사이드가 T4 로 넘김)."""
    if not JOB.fullmatch(job) or not CLAIM.fullmatch(claim_id or ""):
        raise HTTPException(404, "작업을 찾을 수 없습니다.")
    state, path = locate(root, job)
    claim = _read_json(root / QUEUE_REL / "meta" / f"{job}.claim.json") or {}
    if state != "claimed" or not hmac.compare_digest(str(claim.get("claimId", "")), claim_id):
        raise HTTPException(409, "이 작업은 더 이상 이 노트북 몫이 아닙니다(T4 로 넘어갔거나 끝났습니다).")
    entry = _read_json(path) or {}
    return {**entry, "claim": claim}


@router.get("/api/courtside-agent/me")
def me(response: Response, principal: AgentPrincipal = Depends(agent_principal)):
    response.headers["Cache-Control"] = "no-store"
    return {"name": principal.user.name, "label": principal.token.label, "token_id": principal.token.id,
            "expires_at": principal.token.expires_at.isoformat()}


@router.post("/api/courtside-agent/poll")
def poll(body: PollRequest, response: Response, db: Session = Depends(get_db),
         principal: AgentPrincipal = Depends(agent_principal)):
    """살아 있음 알리기 + (받기 켜짐이면) 가장 오래된 대기 작업 하나 가져가기."""
    response.headers["Cache-Control"] = "no-store"
    root = data_root()
    info = _agent_info(principal, body)
    _write_json(root, queue_dir(root, "agents") / f"{principal.token.id}.json",
                {**info, "accepting": bool(body.accepting), "lastSeenAt": _iso_now(), "busyJob": None,
                 "runtimeSha256": body.runtime_sha256[:64], "operations": body.operations[:5],
                 "system": {k: body.system[k] for k in list(body.system)[:12]}})
    if not body.accepting:
        return {"job": None}
    queued = queue_dir(root, "queued")
    candidates = sorted((p for p in queued.glob("*.json") if JOB.fullmatch(p.stem)), key=lambda p: p.stat().st_mtime)
    for path in candidates:
        entry = _read_json(path)
        if not entry or entry.get("operation") not in body.operations:
            continue
        job = path.stem
        claim = {"claimId": uuid.uuid4().hex, "claimedAt": _iso_now(), "agent": info}
        meta = queue_dir(root, "meta")
        try:
            # 두 노트북이 동시에 와도 진 쪽이 이긴 쪽의 claim 을 덮지 않게 한 번에 하나만.
            with open(meta / f"{job}.lock", "a+") as guard:
                fcntl.flock(guard, fcntl.LOCK_EX)
                if not path.exists():
                    continue
                _write_json(root, meta / f"{job}.claim.json", claim)
                _write_json(root, meta / f"{job}.beat.json", {"heartbeatAt": claim["claimedAt"], "progress": {"phase": "입력 받는 중"}})
                os.rename(path, queue_dir(root, "claimed") / f"{job}.json")
        except FileNotFoundError:
            continue  # 코트사이드가 방금 회수(T4 로)했거나 다른 노트북이 가져감
        _audit(db, principal.user, "COURTSIDE_GPU_AGENT_CLAIM", job,
               {"token_id": principal.token.id, "operation": entry.get("operation"), "host": info.get("host")})
        db.commit()
        return {"job": {"jobId": job, "claimId": claim["claimId"], "operation": entry.get("operation"),
                        "inputSha256": entry.get("inputSha256"), "workerCodeSha256": entry.get("workerCodeSha256"),
                        "requestSha256": entry.get("requestSha256"), "cacheJob": entry.get("cacheJob"),
                        "files": sorted((entry.get("files") or {}).keys()), "sizes": entry.get("sizes") or {}}}
    return {"job": None}


class HeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    claim_id: str
    progress: dict = Field(default_factory=dict)


@router.post("/api/courtside-agent/jobs/{job}/heartbeat")
def heartbeat(job: str, body: HeartbeatRequest, response: Response, principal: AgentPrincipal = Depends(agent_principal)):
    response.headers["Cache-Control"] = "no-store"
    root = data_root()
    _claim_of(root, job, body.claim_id)
    progress = {k: body.progress[k] for k in ("phase", "completed", "total", "unit", "percent") if k in body.progress}
    if "phase" in progress:
        progress["phase"] = str(progress["phase"])[:160]
    _write_json(root, queue_dir(root, "meta") / f"{job}.beat.json", {"heartbeatAt": _iso_now(), "progress": progress})
    # 작업 중인 노트북은 poll 을 쉬므로 하트비트가 '살아 있음'도 갱신한다(안 하면 60초 넘는 작업 뒤 다음 작업이 T4 로 샌다).
    agent_path = queue_dir(root, "agents") / f"{principal.token.id}.json"
    row = _read_json(agent_path)
    if row:
        _write_json(root, agent_path, {**row, "lastSeenAt": _iso_now(), "busyJob": job})
    return {"ok": True}


@router.get("/api/courtside-agent/jobs/{job}/files/{kind}")
def job_file(job: str, kind: str, claim_id: str = Query(alias="claim"), principal: AgentPrincipal = Depends(agent_principal)):
    if kind not in FILE_KINDS:
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    root = data_root()
    entry = _claim_of(root, job, claim_id)
    rel = (entry.get("files") or {}).get(kind)
    if not isinstance(rel, str):
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    return FileResponse(store_file(root, rel), media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store"})


@router.post("/api/courtside-agent/jobs/{job}/release")
def release(job: str, body: HeartbeatRequest, response: Response, db: Session = Depends(get_db),
            principal: AgentPrincipal = Depends(agent_principal)):
    """노트북이 스스로 포기(앱 종료·받기 끄기·런타임 오류) → 코트사이드가 바로 T4 로 넘긴다."""
    response.headers["Cache-Control"] = "no-store"
    root = data_root()
    _claim_of(root, job, body.claim_id)
    try:
        os.rename(root / QUEUE_REL / "claimed" / f"{job}.json", queue_dir(root, "abandoned") / f"{job}.json")
    except FileNotFoundError:
        raise HTTPException(409, "이미 넘어간 작업입니다.") from None
    _audit(db, principal.user, "COURTSIDE_GPU_AGENT_RELEASE", job,
           {"token_id": principal.token.id, "reason": str(body.progress.get("reason", ""))[:200]})
    db.commit()
    return {"ok": True}


def _check_result(data: bytes, entry: dict, job: str) -> dict:
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            members = tar.getmembers()
            if not members or any(not m.isfile() or m.name not in RESULT_ALLOWED for m in members):
                raise ValueError("목록")
            if len({m.name for m in members}) != len(members):
                raise ValueError("중복")
            raw = tar.extractfile("gpu-result.json")
            result = json.loads(raw.read()) if raw else None
    except (tarfile.TarError, KeyError, ValueError, OSError):
        raise HTTPException(422, "결과 파일 목록이 올바르지 않습니다.") from None
    if (not isinstance(result, dict) or result.get("jobId") != job or result.get("inputSha256") != entry.get("inputSha256")
            or result.get("workerCodeSha256") != entry.get("workerCodeSha256")):
        raise HTTPException(422, "결과의 작업 ID·원본·작업 코드가 요청과 다릅니다.")
    return result


@router.post("/api/courtside-agent/jobs/{job}/result")
async def upload_result(job: str, request: Request, claim_id: str = Query(alias="claim"),
                        db: Session = Depends(get_db), principal: AgentPrincipal = Depends(agent_principal)):
    root = data_root()
    entry = _claim_of(root, job, claim_id)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > RESULT_MAX_BYTES:
            raise HTTPException(413, "결과 파일이 너무 큽니다.")
        chunks.append(chunk)
    data = b"".join(chunks)
    result = _check_result(data, entry, job)
    output_rel = entry.get("output")
    if not isinstance(output_rel, str):
        raise HTTPException(409, "작업 위치를 확인할 수 없습니다.")
    output = store_file(root, entry["files"]["request"]).parent
    name = f"agent-result-{claim_id}.tar"
    tmp = output / (name + ".part")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o664)
    _match_owner(root, tmp)
    tmp.replace(output / name)
    _write_json(root, queue_dir(root, "meta") / f"{job}.result.json",
                {"resultFile": f"{output_rel}/{name}", "finishedAt": _iso_now(), "sha256": hashlib.sha256(data).hexdigest(),
                 "agent": _agent_info(principal), "state": result.get("state")})
    try:
        os.rename(root / QUEUE_REL / "claimed" / f"{job}.json", queue_dir(root, "done") / f"{job}.json")
    except FileNotFoundError:
        try:
            (output / name).unlink()
        except OSError:
            pass
        raise HTTPException(409, "결과가 늦었습니다. 이 작업은 T4 로 넘어갔습니다.") from None
    _audit(db, principal.user, "COURTSIDE_GPU_AGENT_RESULT", job,
           {"token_id": principal.token.id, "state": result.get("state"), "bytes": size,
            "worker_seconds": result.get("workerSeconds"), "runtime": result.get("runtime")})
    db.commit()
    return {"ok": True, "state": result.get("state")}


# ── 코트 기준점 대리 호출(Roboflow 키는 서버에만) ─────────────────────────────

_COURT_CALLS: dict[str, int] = {}
_COURT_LOCK = threading.Lock()


def roboflow_key(root: Path) -> str:
    env = root / "runtime/kbl-cv/roboflow.env"
    try:
        for line in env.read_text().splitlines():
            if line.startswith("ROBOFLOW_API_KEY="):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


def call_roboflow(key: str, image: bytes, confidence: int) -> dict:
    import base64
    url = "https://serverless.roboflow.com/" + COURT_MODEL
    with httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0)) as client:
        reply = client.post(url, params={"api_key": key, "confidence": confidence}, content=base64.b64encode(image),
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
    if reply.status_code >= 400:
        raise HTTPException(502, f"코트 모델 응답 오류({reply.status_code}).")
    value = reply.json()
    if not isinstance(value, dict):
        raise HTTPException(502, "코트 모델 응답 형식 오류.")
    return value


@router.post("/api/courtside-agent/jobs/{job}/court")
async def court(job: str, request: Request, claim_id: str = Query(alias="claim"),
                confidence: int = Query(default=30, ge=1, le=99), principal: AgentPrincipal = Depends(agent_principal)):
    root = data_root()
    _claim_of(root, job, claim_id)
    with _COURT_LOCK:
        used = _COURT_CALLS.get(job, 0)
        if used >= COURT_CALLS_PER_JOB:
            raise HTTPException(429, "이 작업의 코트 기준점 호출 한도를 넘었습니다.")
        _COURT_CALLS[job] = used + 1
    image = await request.body()
    if not image or len(image) > COURT_IMAGE_MAX_BYTES or not image.startswith(b"\xff\xd8"):
        raise HTTPException(422, "JPEG 프레임 한 장만 받습니다.")
    key = roboflow_key(root)
    if not key:
        raise HTTPException(503, "서버의 코트 모델 설정이 없습니다.")
    import anyio
    return await anyio.to_thread.run_sync(call_roboflow, key, image, confidence)


# ── 런타임(모델) 받기 ─────────────────────────────────────────────────────────

def runtime_assets(root: Path) -> dict[str, str]:
    assets = dict(RUNTIME_ASSETS)
    manifest = _read_json(root / RUNTIME_ASSETS["wide-manifest"])
    if manifest and isinstance(manifest.get("onnxFile"), str) and re.fullmatch(r"[A-Za-z0-9._-]+\.onnx", manifest["onnxFile"]):
        assets["wide-model"] = str(PurePosixPath(RUNTIME_ASSETS["wide-manifest"]).parent / manifest["onnxFile"])
    return assets


@router.get("/api/courtside-agent/runtime")
def runtime_manifest(response: Response, principal: AgentPrincipal = Depends(agent_principal)):
    """노트북이 처음 켤 때 받을 모델 목록(경로는 작업 공간 기준, sha256 로 확인)."""
    response.headers["Cache-Control"] = "no-store"
    root = data_root()
    files = []
    for name, rel in runtime_assets(root).items():
        path = root / rel
        if path.is_file():
            files.append({"name": name, "path": rel, "size": path.stat().st_size, "sha256": file_sha256(path)})
    return {"schema": "courtside-agent-runtime/v1", "files": files}


@router.get("/api/courtside-agent/runtime/files/{name}")
def runtime_file(name: str, principal: AgentPrincipal = Depends(agent_principal)):
    root = data_root()
    rel = runtime_assets(root).get(name)
    if rel is None:
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    return FileResponse(store_file(root, rel), media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


def alive_agents(root: str | Path, now: datetime | None = None, alive_seconds: int = 60) -> int:
    """gpu_auto_stop 용: 받기를 켠 노트북이 최근(alive_seconds) 폴링했으면 그 수."""
    base = Path(root) / QUEUE_REL / "agents"
    if not base.is_dir():
        return 0
    now = now or _utcnow()
    count = 0
    for path in base.glob("*.json"):
        row = _read_json(path)
        if not row or not row.get("accepting"):
            continue
        try:
            seen = datetime.fromisoformat(str(row.get("lastSeenAt")))
        except ValueError:
            continue
        if seen.tzinfo is not None:
            seen = seen.astimezone(timezone.utc).replace(tzinfo=None)
        if timedelta(0) <= now - seen <= timedelta(seconds=alive_seconds) or timedelta(seconds=-5) < now - seen < timedelta(0):
            count += 1
    return count
