"""노트북 작업대 단계별 서버 백업·이어받기·경기 잠금 — `/api/courtside-agent/workbench/matches/{id}/**` (2026-12-14).

작업은 노트북(FHL) 한 곳에서 하고, 기록은 서버에 둔다.
- 백업: 노트북이 단계가 바뀔 때마다 그 경기의 판독 파일 목록(경로·sha256·크기)을 올린다. 파일 내용은 sha256 으로
  한 번만 저장한다(``blobs/``) → 같은 영상을 단계마다 다시 올리지 않는다.
- 경기 잠금: 한 경기는 한 노트북(토큰)만 쓴다. 누가·언제부터·마지막 신호를 보여 주고, 다른 사람은 [넘겨받기]로
  강제로 가져올 수 있다(노트북 분실·당직 교대). 백업 저장은 잠금을 가진 노트북만, 그리고 서버의 마지막 판(seq)을
  알고 있을 때만 된다 → 잠금을 잃은 노트북이 늦게 올린 백업이 새 작업을 덮지 못한다.
- 이어받기: 다른 노트북은 manifest 를 받아 같은 파일을 받는다(같은 경기 파일만 내려준다).
- 보관: 마지막 백업 후 ``COURTSIDE_WORKBENCH_SYNC_DAYS``(기본 14일)가 지나면 지운다. 어느 경기에도 안 쓰이는
  파일 내용은 하루 뒤 지운다.
권한: 노트북 토큰 + 그 경기의 코트사이드 작업 권한(can_edit_courtside). 저장 위치는 코트사이드 공유 저장소
``runtime/kbl-workbench-sync/``.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from .courtside_gpu_agent import AgentPrincipal, _audit, _match_owner, _write_json, agent_principal, data_root
from .db import get_db
from .models import Match

router = APIRouter()

SYNC_REL = "runtime/kbl-workbench-sync"
SHA = re.compile(r"^[a-f0-9]{64}$")
BLOB_MAX_BYTES = 8 * 1024 ** 3
MANIFEST_MAX_FILES = 20000
MANIFEST_MAX_BYTES = 8 * 1024 * 1024
LIBRARY_MAX_BYTES = 64000
HISTORY = 20
ORPHAN_SECONDS = 86400
# 노트북이 올릴 수 있는 경로(그 경기의 판독 자료만). 둘째 칸은 판독·접수·자세 작업·경기 ID.
SCOPES = (
    re.compile(r"^outputs/kbl-cases/[a-z0-9-]{1,80}/"),
    re.compile(r"^outputs/kbl-intake/[a-f0-9]{24}/"),
    re.compile(r"^outputs/kbl-pose-frames/[a-f0-9]{24}/"),
    re.compile(r"^output/pdf/versions/[a-z0-9-]{1,80}/"),
    re.compile(r"^outputs/kbl-wide-preparation/[0-9a-f-]{36}/"),
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sync_root(root: Path) -> Path:
    path = root / SYNC_REL
    for sub in ("blobs", "matches", "incoming"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def _days() -> int:
    try:
        return max(1, int(os.getenv("COURTSIDE_WORKBENCH_SYNC_DAYS", "14")))
    except ValueError:
        return 14


@contextmanager
def _locked(sync: Path, mid: str):
    with open(sync / "matches" / f"{mid}.lock", "a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _read(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _editable(db: Session, mid: UUID, principal: AgentPrincipal) -> Match:
    from .courtside_access import can_edit_courtside

    match = db.get(Match, mid)
    if not match or match.sport != "BASKETBALL":
        raise HTTPException(404, "농구 경기를 찾을 수 없습니다.")
    if not can_edit_courtside(match, principal.user, db):
        raise HTTPException(403, "이 경기의 작업 권한이 없습니다.")
    return match


def _who(principal: AgentPrincipal) -> dict:
    return {"tokenId": principal.token.id, "person": principal.user.name, "label": principal.token.label}


def _view(state: dict, principal: AgentPrincipal, mid: str) -> dict:
    lock = state.get("lock")
    backup = state.get("backup")
    return {
        "matchId": mid,
        "lock": {k: lock.get(k) for k in ("person", "label", "since", "seenAt")} if lock else None,
        "mine": bool(lock and lock.get("tokenId") == principal.token.id),
        "backup": {k: backup.get(k) for k in ("seq", "at", "person", "label", "files", "bytes")} if backup else None,
        "history": state.get("history", [])[-5:],
    }


def _state(sync: Path, mid: str) -> dict:
    return _read(sync / "matches" / f"{mid}.json") or {}


def _save(root: Path, sync: Path, mid: str, state: dict) -> None:
    state["history"] = state.get("history", [])[-HISTORY:]
    _write_json(root, sync / "matches" / f"{mid}.json", state)


def _blob(sync: Path, sha: str) -> Path:
    return sync / "blobs" / sha[:2] / sha


@router.get("/api/courtside-agent/workbench/matches/{mid}/sync")
def sync_state(mid: UUID, response: Response, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    _editable(db, mid, principal)
    sync = _sync_root(data_root())
    response.headers["Cache-Control"] = "private, no-store"
    return _view(_state(sync, str(mid)), principal, str(mid))


@router.post("/api/courtside-agent/workbench/matches/{mid}/lock")
async def lock_action(mid: UUID, request: Request, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    """acquire(비어 있거나 내 것일 때) · heartbeat · release(내 것만) · takeover(남의 것을 가져오기)."""
    _editable(db, mid, principal)
    try:
        action = (await request.json()).get("action")
    except (ValueError, AttributeError):
        action = None
    if action not in ("acquire", "heartbeat", "release", "takeover"):
        raise HTTPException(400, "잠금 요청을 확인하세요.")
    root = data_root()
    sync = _sync_root(root)
    key = str(mid)
    with _locked(sync, key):
        state = _state(sync, key)
        lock = state.get("lock")
        mine = bool(lock and lock.get("tokenId") == principal.token.id)
        now = _now()
        if action == "takeover" and lock and not mine:
            state.setdefault("history", []).append({"event": "takeover", "at": now, "from": lock.get("person"),
                                                    "fromLabel": lock.get("label"), "by": principal.user.name})
            _audit(db, principal.user, "COURTSIDE_WORKBENCH_TAKEOVER", key,
                   {"token_id": principal.token.id, "from_person": lock.get("person"), "from_since": lock.get("since"),
                    "backup_seq": (state.get("backup") or {}).get("seq")})
            db.commit()
            state["lock"] = {**_who(principal), "since": now, "seenAt": now}
        elif action in ("acquire", "takeover"):
            if lock and not mine:
                raise HTTPException(409, {"message": f"{lock.get('person')} 님이 이 경기를 작업 중입니다.",
                                          "sync": _view(state, principal, key)})
            state["lock"] = {**_who(principal), "since": lock.get("since") if mine else now, "seenAt": now}
            if not mine:
                state.setdefault("history", []).append({"event": "start", "at": now, "by": principal.user.name})
        elif action == "heartbeat":
            if not mine:
                raise HTTPException(409, {"message": "이 노트북의 작업 잠금이 넘어갔습니다.", "sync": _view(state, principal, key)})
            lock["seenAt"] = now
        else:
            if not mine:
                raise HTTPException(409, {"message": "이 노트북이 잡은 잠금이 아닙니다.", "sync": _view(state, principal, key)})
            state["lock"] = None
            state.setdefault("history", []).append({"event": "handover", "at": now, "by": principal.user.name})
        _save(root, sync, key, state)
        return _view(state, principal, key)


@router.get("/api/courtside-agent/workbench/matches/{mid}/backup")
def backup_manifest(mid: UUID, response: Response, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    _editable(db, mid, principal)
    manifest = _read(_sync_root(data_root()) / "matches" / f"{mid}.manifest.json")
    if not manifest:
        raise HTTPException(404, "서버에 저장된 작업이 없습니다.")
    response.headers["Cache-Control"] = "private, no-store"
    return manifest


@router.post("/api/courtside-agent/workbench/matches/{mid}/blobs/missing")
async def missing_blobs(mid: UUID, request: Request, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    _editable(db, mid, principal)
    try:
        shas = (await request.json()).get("shas")
    except (ValueError, AttributeError):
        shas = None
    if not isinstance(shas, list) or len(shas) > MANIFEST_MAX_FILES or not all(isinstance(s, str) and SHA.fullmatch(s) for s in shas):
        raise HTTPException(400, "파일 목록을 확인하세요.")
    sync = _sync_root(data_root())
    return {"missing": [s for s in dict.fromkeys(shas) if not _blob(sync, s).is_file()]}


def _holder(sync: Path, mid: str, principal: AgentPrincipal) -> dict:
    state = _state(sync, mid)
    lock = state.get("lock")
    if not lock or lock.get("tokenId") != principal.token.id:
        raise HTTPException(409, {"message": "이 노트북의 작업 잠금이 넘어갔습니다. 서버에 저장하지 않았습니다.",
                                  "sync": _view(state, principal, mid)})
    return state


@router.put("/api/courtside-agent/workbench/matches/{mid}/blobs/{sha}")
async def put_blob(mid: UUID, sha: str, request: Request, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    _editable(db, mid, principal)
    if not SHA.fullmatch(sha):
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    root = data_root()
    sync = _sync_root(root)
    _holder(sync, str(mid), principal)
    target = _blob(sync, sha)
    if target.is_file():
        return {"ok": True, "stored": False}
    tmp = sync / "incoming" / f"{sha}.{uuid.uuid4().hex[:8]}.part"
    digest, size = hashlib.sha256(), 0
    try:
        with open(tmp, "wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > BLOB_MAX_BYTES:
                    raise HTTPException(413, "파일이 너무 큽니다.")
                digest.update(chunk)
                handle.write(chunk)
        if digest.hexdigest() != sha:
            raise HTTPException(400, "받은 파일이 손상되었습니다. 다시 시도하세요.")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(tmp, 0o664)
        _match_owner(root, tmp)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "stored": True, "bytes": size}


@router.get("/api/courtside-agent/workbench/matches/{mid}/blobs/{sha}")
def get_blob(mid: UUID, sha: str, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    _editable(db, mid, principal)
    sync = _sync_root(data_root())
    manifest = _read(sync / "matches" / f"{mid}.manifest.json") or {}
    files = manifest.get("files") or {}
    if not SHA.fullmatch(sha) or not any(isinstance(v, list) and v and v[0] == sha for v in files.values()):
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    path = _blob(sync, sha)
    if not path.is_file():
        raise HTTPException(404, "서버 백업 파일이 없습니다.")
    return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


def _check_files(files) -> tuple[dict, int]:
    if not isinstance(files, dict) or len(files) > MANIFEST_MAX_FILES:
        raise HTTPException(400, "파일 목록을 확인하세요.")
    total = 0
    for rel, value in files.items():
        parts = PurePosixPath(rel).parts if isinstance(rel, str) else ()
        if (not parts or len(rel) > 400 or rel.startswith("/") or any(p in ("", ".", "..") or len(p) > 200 for p in parts)
                or "\\" in rel or any(ord(c) < 32 for c in rel) or not any(s.match(rel) for s in SCOPES)):
            raise HTTPException(400, "올릴 수 없는 경로가 있습니다.")
        if (not isinstance(value, list) or len(value) != 2 or not isinstance(value[0], str) or not SHA.fullmatch(value[0])
                or not isinstance(value[1], int) or not 0 <= value[1] <= BLOB_MAX_BYTES):
            raise HTTPException(400, "파일 목록을 확인하세요.")
        total += value[1]
    return files, total


def _check_library(rows, mid: str) -> list:
    if (not isinstance(rows, list) or not 1 <= len(rows) <= 5 or not all(isinstance(r, dict) and r.get("fpcMatchId") == mid for r in rows)
            or len(json.dumps(rows, ensure_ascii=False).encode()) > LIBRARY_MAX_BYTES):
        raise HTTPException(400, "경기 정보를 확인하세요.")
    return rows


@router.post("/api/courtside-agent/workbench/matches/{mid}/backup")
async def save_backup(mid: UUID, request: Request, principal: AgentPrincipal = Depends(agent_principal), db: Session = Depends(get_db)):
    """manifest 저장. 모든 파일 내용이 먼저 올라와 있어야 하고, baseSeq 가 서버의 마지막 판과 같아야 한다."""
    _editable(db, mid, principal)
    raw = await request.body()
    if not 0 < len(raw) <= MANIFEST_MAX_BYTES:
        raise HTTPException(413, "파일 목록이 너무 큽니다.")
    try:
        body = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "파일 목록을 확인하세요.") from None
    if not isinstance(body, dict) or not isinstance(body.get("baseSeq"), int) or not isinstance(body.get("base"), str) or len(body["base"]) > 400:
        raise HTTPException(400, "파일 목록을 확인하세요.")
    key = str(mid)
    files, total = _check_files(body.get("files"))
    library = _check_library(body.get("library"), key)
    root = data_root()
    sync = _sync_root(root)
    missing = [v[0] for v in files.values() if not _blob(sync, v[0]).is_file()]
    if missing:
        raise HTTPException(409, {"message": "아직 올라오지 않은 파일이 있습니다.", "missing": missing[:50]})
    with _locked(sync, key):
        state = _holder(sync, key, principal)
        seq = (state.get("backup") or {}).get("seq", 0)
        if body["baseSeq"] != seq:
            raise HTTPException(409, {"message": "서버에 더 새로운 저장이 있습니다. 먼저 받아온 뒤 다시 저장하세요.",
                                      "sync": _view(state, principal, key)})
        now = _now()
        manifest = {"matchId": key, "seq": seq + 1, "at": now, "base": body["base"], "files": files, "library": library,
                    "person": principal.user.name, "label": principal.token.label}
        _write_json(root, sync / "matches" / f"{key}.manifest.json", manifest)
        state["backup"] = {"seq": seq + 1, "at": now, "files": len(files), "bytes": total, **_who(principal)}
        state["lock"]["seenAt"] = now
        _save(root, sync, key, state)
        view = _view(state, principal, key)
    _sweep(root, sync)
    return view


def _sweep(root: Path, sync: Path) -> None:
    """오래된 경기 백업과 어디에도 안 쓰이는 파일 내용을 지운다(실패해도 저장은 끝난 것)."""
    limit = datetime.now(timezone.utc) - timedelta(days=_days())
    referenced: set[str] = set()
    try:
        for path in (sync / "matches").glob("*.manifest.json"):
            mid = path.name.removesuffix(".manifest.json")
            manifest = _read(path) or {}
            try:
                at = datetime.fromisoformat(manifest.get("at", ""))
            except (TypeError, ValueError):
                at = None
            if at and at < limit:
                with _locked(sync, mid):
                    path.unlink(missing_ok=True)
                    (sync / "matches" / f"{mid}.json").unlink(missing_ok=True)
                continue
            referenced.update(v[0] for v in (manifest.get("files") or {}).values() if isinstance(v, list) and v)
        cutoff = time.time() - ORPHAN_SECONDS
        for blob in (sync / "blobs").glob("*/*"):
            if blob.name not in referenced and blob.stat().st_mtime < cutoff:
                blob.unlink(missing_ok=True)
        for part in (sync / "incoming").glob("*.part"):
            if part.stat().st_mtime < cutoff:
                part.unlink(missing_ok=True)
    except OSError:
        pass
