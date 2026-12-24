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

import asyncio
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
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from .courtside_gpu_agent import AgentPrincipal, _audit, _match_owner, _write_json, agent_principal, data_root, own_dir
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
        own_dir(root, path / sub)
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


def _view(state: dict, me, mid: str) -> dict:
    """me: 노트북 토큰(AgentPrincipal) 또는 잠금 주인 ID 문자열(웹 = "web:<사용자>")."""
    me = me.token.id if isinstance(me, AgentPrincipal) else me
    lock = state.get("lock")
    backup = state.get("backup")
    server = state.get("server")
    return {
        "matchId": mid,
        "lock": {k: lock.get(k) for k in ("person", "label", "since", "seenAt")} if lock else None,
        "mine": bool(lock and lock.get("tokenId") == me),
        "backup": {k: backup.get(k) for k in ("seq", "at", "person", "label", "files", "bytes")} if backup else None,
        # 웹(서버 작업대) 판독 자료가 반영한 저장본 번호. backup.seq 보다 작으면 웹은 옛 상태다.
        "server": {k: server.get(k) for k in ("seq", "at")} if server else None,
        "behind": (backup or {}).get("seq", 0) > (server or {}).get("seq", 0),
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
    web = (_state(sync, key).get("lock") or {}).get("tokenId", "")
    if action == "takeover" and str(web).startswith("web:"):
        await _save_web_work(root, sync, key, web)  # 웹에서 한 작업을 먼저 저장본으로 → 노트북이 받아 간다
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

    def write(handle, data):
        digest.update(data)
        handle.write(data)

    def finish():
        if digest.hexdigest() != sha:
            raise HTTPException(400, "받은 파일이 손상되었습니다. 다시 시도하세요.")
        own_dir(root, target.parent)
        os.chmod(tmp, 0o664)
        _match_owner(root, tmp)
        tmp.replace(target)

    # 네트워크 디스크(EFS) 쓰기는 다른 스레드에서 — 같은 API 를 쓰는 경기 태깅이 큰 영상 저장 때문에 멈추지 않게.
    handle = await run_in_threadpool(open, tmp, "wb")
    try:
        try:
            buffer = bytearray()
            async for chunk in request.stream():
                size += len(chunk)
                if size > BLOB_MAX_BYTES:
                    raise HTTPException(413, "파일이 너무 큽니다.")
                buffer += chunk
                if len(buffer) >= 1024 ** 2:
                    await run_in_threadpool(write, handle, bytes(buffer))
                    buffer.clear()
            await run_in_threadpool(write, handle, bytes(buffer))
        finally:
            await run_in_threadpool(handle.close)
        await run_in_threadpool(finish)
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
    root = data_root()
    sync = _sync_root(root)
    view = await run_in_threadpool(_save_backup, root, sync, key, principal, body)
    await run_in_threadpool(_sweep, root, sync)
    return view


def _save_backup(root: Path, sync: Path, key: str, principal: AgentPrincipal, body: dict) -> dict:
    with _locked(sync, key):
        state = _holder(sync, key, principal)
        # 보관 기간이 지나 저장본이 없으면: 마지막 판을 가진 노트북은 번호를 이어 저장하고, 옛 판이면 최종본을 덮지 않게 거절한다.
        if not state.get("backup") and body["baseSeq"] < state.get("lastSeq", 0):
            raise HTTPException(409, {"message": f"이 경기의 마지막 작업은 {state.get('lastBy') or '다른 노트북'}에 있습니다. "
                                                 "서버 보관 기간이 지나 받아올 수 없으니, 그 노트북에서 경기를 열어 [넘기기]한 뒤 이어 하세요.",
                                      "sync": _view(state, principal, key)})
        if state.get("backup") and body["baseSeq"] != state["backup"].get("seq", 0):
            raise HTTPException(409, {"message": "서버에 더 새로운 저장이 있습니다. 먼저 받아온 뒤 다시 저장하세요.",
                                      "sync": _view(state, principal, key)})
        _commit(root, sync, key, state, body, _who(principal))
        return _view(state, principal, key)


def _commit(root: Path, sync: Path, key: str, state: dict, body: dict, who: dict) -> int:
    """manifest 를 새 판으로 저장(잠금 파일을 잡은 채 부른다). 모든 파일 내용이 저장소에 있어야 한다."""
    files, total = _check_files(body.get("files"))
    library = _check_library(body.get("library"), key)
    missing = [v[0] for v in files.values() if not _blob(sync, v[0]).is_file()]
    if missing:
        raise HTTPException(409, {"message": "아직 올라오지 않은 파일이 있습니다.", "missing": missing[:50]})
    if state.get("backup"):
        seq = state["backup"].get("seq", 0) + 1
    else:
        base = body.get("baseSeq")
        seq = max(state.get("lastSeq", 0), base if isinstance(base, int) and 0 <= base < 10 ** 9 else 0) + 1
    now = _now()
    manifest = {"matchId": key, "seq": seq, "at": now, "base": body["base"], "files": files, "library": library,
                "person": who["person"], "label": who["label"]}
    _write_json(root, sync / "matches" / f"{key}.manifest.json", manifest)
    state["backup"] = {"seq": seq, "at": now, "files": len(files), "bytes": total, **who}
    if state.get("lock"):
        state["lock"]["seenAt"] = now
    _save(root, sync, key, state)
    return seq


def _sweep(root: Path, sync: Path) -> None:
    """오래된 경기 백업과 어디에도 안 쓰이는 파일 내용을 지운다(실패해도 저장은 끝난 것)."""
    limit = datetime.now(timezone.utc) - timedelta(days=_days())

    def expired(manifest: dict) -> bool:
        try:
            return datetime.fromisoformat(manifest.get("at", "")) < limit
        except (TypeError, ValueError):
            return False

    def referenced() -> set[str]:
        used: set[str] = set()
        for path in (sync / "matches").glob("*.manifest.json"):
            used.update(v[0] for v in ((_read(path) or {}).get("files") or {}).values() if isinstance(v, list) and v)
        return used

    try:
        for path in (sync / "matches").glob("*.manifest.json"):
            if not expired(_read(path) or {}):
                continue
            mid = path.name.removesuffix(".manifest.json")
            with _locked(sync, mid):
                manifest = _read(path) or {}
                if expired(manifest):   # 잠그는 사이 새로 저장됐으면 둔다
                    path.unlink(missing_ok=True)
                    # 저장 번호는 남긴다 — 지우면 그 경기를 마저 하려는 노트북의 번호와 어긋나 저장이 계속 거절된다.
                    # 하루 안에 신호가 있던(지금 작업 중인) 잠금도 남긴다.
                    state = {"lastSeq": manifest.get("seq", 0), "lastBy": f"{manifest.get('person')}({manifest.get('label')})"}
                    lock = _state(sync, mid).get("lock") or {}
                    if str(lock.get("seenAt") or "") > (datetime.now(timezone.utc) - timedelta(days=1)).isoformat():
                        state["lock"] = lock
                    _write_json(root, sync / "matches" / f"{mid}.json", state)
        cutoff, used = time.time() - ORPHAN_SECONDS, referenced()
        orphans = [b for b in (sync / "blobs").glob("*/*") if b.name not in used and b.stat().st_mtime < cutoff]
        used = referenced() if orphans else used    # 훑는 동안 저장된 판이 쓰는 파일은 남긴다
        for blob in orphans:
            if blob.name not in used:
                blob.unlink(missing_ok=True)
        for part in (sync / "incoming").glob("*.part"):
            if part.stat().st_mtime < cutoff:
                part.unlink(missing_ok=True)
    except OSError:
        pass


# ── 웹(서버 작업대)에서 이어받기 ─────────────────────────────────────────────
# 노트북 저장본은 코트사이드 공유 저장소에 있고 서버 작업대도 같은 저장소를 쓴다. 웹은 로그인 세션으로
# 같은 잠금을 쓴다(주인 ID "web:<사용자>", 이름표 "웹"). 풀기·저장본 만들기는 코트사이드 작업자가 한다
# (내부 주소 /api/internal/workbench-sync/*, 작업대가 판독 목록을 메모리에 들고 있기 때문).
from .auth import require_session_user  # noqa: E402
from .models import User  # noqa: E402

WEB_LABEL = "웹"


def _web_id(user: User) -> str:
    return f"web:{user.id}"


def _web_who(user: User) -> dict:
    return {"tokenId": _web_id(user), "person": user.name, "label": WEB_LABEL}


async def _worker(action: str, key: str) -> dict:
    import httpx
    from urllib.parse import urlsplit
    from .courtside_bridge import check_store, client_options, config

    store_root, base = config()
    async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5), follow_redirects=False, trust_env=False,
                                 **client_options(store_root)) as client:
        try:
            await check_store(client, store_root, base)
            reply = await client.post(base + f"/api/internal/workbench-sync/{action}", json={"matchId": key},
                                      headers={"Host": urlsplit(base).netloc, "Origin": base})
            data = reply.json()
        except (httpx.HTTPError, OSError, ValueError):
            raise HTTPException(503, "코트사이드 작업 서버에 연결할 수 없습니다.") from None
    if reply.status_code != 200 or not isinstance(data, dict):
        detail = data.get("error") if isinstance(data, dict) else None
        raise HTTPException(reply.status_code if reply.status_code >= 400 else 502, detail or "서버 판독 자료를 처리하지 못했습니다.")
    return data


async def _save_web_work(root: Path, sync: Path, key: str, holder: str) -> None:
    """웹이 잡고 있던 경기: 서버 판독 자료를 저장본으로(잠금 주인이 그대로일 때만 확정)."""
    try:
        snap = await _worker("snapshot", key)
    except HTTPException as exc:
        if exc.status_code == 409:  # 서버에 이 경기 판독이 없다 = 저장할 웹 작업 없음
            return
        raise HTTPException(503, "웹에서 한 작업을 저장하지 못해 넘기지 않았습니다. 잠시 후 다시 시도하세요.") from None
    with _locked(sync, key):
        state = _state(sync, key)
        lock = state.get("lock") or {}
        if lock.get("tokenId") != holder:
            return
        if (state.get("backup") or {}).get("seq", 0) > (state.get("server") or {}).get("seq", 0):
            return  # 웹이 옛 상태 그대로면(받아 오기 전) 새 저장본으로 덮지 않는다
        seq = _commit(root, sync, key, state, snap, {k: lock.get(k) for k in ("tokenId", "person", "label")})
        state["server"] = {"seq": seq, "at": _now()}
        _save(root, sync, key, state)


# 받기·넘기기는 몇 분 걸릴 수 있는데 바깥 연결(CDN)은 30초면 끊긴다(12-24 112경기: 서버는 57초에 끝냈지만
# 화면에는 실패로 보였다). 뒤에서 돌리고 화면은 진행 상태를 묻는다. API 는 한 프로세스라 메모리에 둔다.
WEB_JOBS: dict[str, dict] = {}
WEB_JOB_ERRORS: dict[str, str] = {}
WEB_JOB_WAIT = 2.0


def _web_job_view(sync: Path, key: str) -> dict:
    job = WEB_JOBS.get(key)
    if not job:
        return {"job": None, "jobError": WEB_JOB_ERRORS.get(key)}
    seen = (_read(sync / "server" / f"{key}.progress.json") or {}) if job["kind"] == "restore" else {}
    fresh = job["kind"] == "restore" and _mtime(sync / "server" / f"{key}.progress.json") >= job["epoch"]
    return {"job": {"kind": job["kind"], "startedAt": job["at"], "done": seen.get("done", 0) if fresh else 0,
                    "total": seen.get("total", 0) if fresh else 0}, "jobError": None}


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


async def _web_job(key: str, kind: str, work) -> None:
    """뒤에서 돌린다. 금방 끝나면 결과(오류 포함)를 바로 돌려주고, 길면 기다리지 않는다."""
    if key in WEB_JOBS:
        work.close()
        return

    async def run():
        try:
            await work
        except HTTPException as exc:
            WEB_JOB_ERRORS[key] = str(exc.detail)
            raise
        except Exception:
            WEB_JOB_ERRORS[key] = "처리하지 못했습니다. 잠시 후 다시 누르세요."
            raise
        finally:
            WEB_JOBS.pop(key, None)

    WEB_JOB_ERRORS.pop(key, None)
    task = asyncio.create_task(run())
    WEB_JOBS[key] = {"kind": kind, "at": _now(), "epoch": int(time.time()), "task": task}
    done, _ = await asyncio.wait({task}, timeout=WEB_JOB_WAIT)
    if done:
        task.result()
    else:
        task.add_done_callback(lambda t: t.cancelled() or t.exception())   # 오류는 WEB_JOB_ERRORS 로 보여 준다


def _web_match(db: Session, mid: UUID, user: User, write: bool) -> Match:
    from .courtside_bridge import authorized_match

    return authorized_match(mid, db, user, write)


@router.get("/api/courtside/matches/{mid}/workbench-sync")
def web_sync_state(mid: UUID, response: Response, db: Session = Depends(get_db), user: User = Depends(require_session_user)):
    from .courtside_access import can_edit_courtside

    match = _web_match(db, mid, user, False)
    sync = _sync_root(data_root())
    state = _state(sync, str(mid))
    response.headers["Cache-Control"] = "private, no-store"
    return {**_view(state, _web_id(user), str(mid)), **_web_job_view(sync, str(mid)), "active": bool(state.get("lock") or state.get("backup")),
            "canEdit": can_edit_courtside(match, user, db)}


@router.post("/api/courtside/matches/{mid}/workbench-sync/takeover")
async def web_takeover(mid: UUID, request: Request, db: Session = Depends(get_db), user: User = Depends(require_session_user)):
    """웹에서 이어받기: 잠금을 웹으로 가져오고(남의 것이면 감사 기록), 저장본이 더 새로우면 서버 판독 자료로 푼다."""
    from .courtside_bridge import require_origin

    _web_match(db, mid, user, True)
    require_origin(request)
    root = data_root()
    sync = _sync_root(root)
    key, me, now = str(mid), _web_id(user), _now()
    if key in WEB_JOBS:   # 두 번 눌러도 한 번만 받는다
        return {**_view(_state(sync, key), me, key), **_web_job_view(sync, key)}
    with _locked(sync, key):
        state = _state(sync, key)
        lock = state.get("lock")
        mine = bool(lock and lock.get("tokenId") == me)
        if lock and not mine:
            state.setdefault("history", []).append({"event": "takeover", "at": now, "from": lock.get("person"),
                                                    "fromLabel": lock.get("label"), "by": user.name})
            _audit(db, user, "COURTSIDE_WORKBENCH_TAKEOVER", key,
                   {"via": "web", "from_person": lock.get("person"), "from_label": lock.get("label"), "from_since": lock.get("since"),
                    "backup_seq": (state.get("backup") or {}).get("seq")})
            db.commit()
        elif not lock:
            state.setdefault("history", []).append({"event": "start", "at": now, "by": user.name})
        state["lock"] = {**_web_who(user), "since": lock.get("since") if mine else now, "seenAt": now}
        _save(root, sync, key, state)
        behind = _view(state, me, key)["behind"]
    async def restore():
        result = await _worker("restore", key)
        with _locked(sync, key):
            state = _state(sync, key)
            if (state.get("lock") or {}).get("tokenId") == me:
                state["server"] = {"seq": int(result.get("seq", 0)), "at": _now()}
                _save(root, sync, key, state)

    if behind:
        await _web_job(key, "restore", restore())
    return {**_view(_state(sync, key), me, key), **_web_job_view(sync, key)}


@router.post("/api/courtside/matches/{mid}/workbench-sync/handover")
async def web_handover(mid: UUID, request: Request, db: Session = Depends(get_db), user: User = Depends(require_session_user)):
    """웹에서 넘기기: 웹 작업을 저장본으로 만든 뒤 잠금을 푼다 → 노트북이 열면 받아 간다."""
    from .courtside_bridge import require_origin

    _web_match(db, mid, user, True)
    require_origin(request)
    root = data_root()
    sync = _sync_root(root)
    key, me = str(mid), _web_id(user)
    if (_state(sync, key).get("lock") or {}).get("tokenId") != me:
        raise HTTPException(409, "웹에서 맡은 경기가 아닙니다.")
    if key in WEB_JOBS:
        if WEB_JOBS[key]["kind"] == "restore":
            raise HTTPException(409, "노트북 작업을 받아오는 중입니다. 끝난 뒤 넘기세요.")
        return {**_view(_state(sync, key), me, key), **_web_job_view(sync, key)}
    name = user.name

    async def handover():
        await _save_web_work(root, sync, key, me)
        with _locked(sync, key):
            state = _state(sync, key)
            if (state.get("lock") or {}).get("tokenId") == me:
                state["lock"] = None
                state.setdefault("history", []).append({"event": "handover", "at": _now(), "by": name})
                _save(root, sync, key, state)
        await run_in_threadpool(_sweep, root, sync)

    await _web_job(key, "handover", handover())
    return {**_view(_state(sync, key), me, key), **_web_job_view(sync, key)}


def web_write_guard(match_id, user: User) -> None:
    """웹 작업대 쓰기 직전(courtside_bridge). 노트북 작업대를 쓴 적 없는 경기는 그대로 둔다.
    노트북이 잡고 있으면 막고, 노트북 저장본이 더 새로우면 먼저 이어받게 하고, 비어 있으면 웹이 맡는다."""
    try:
        root = data_root()
    except HTTPException:
        return
    key = str(match_id)
    if not (root / SYNC_REL / "matches" / f"{key}.json").is_file():
        return
    sync = _sync_root(root)
    me, now = _web_id(user), _now()
    with _locked(sync, key):
        state = _state(sync, key)
        lock = state.get("lock")
        if not lock and not state.get("backup") and "lastSeq" in state:
            return  # 저장본이 보관 기간을 넘겨 지워진 경기 — 노트북을 쓴 적 없는 경기와 같다
        if lock and lock.get("tokenId") != me:
            raise HTTPException(409, f"{lock.get('person')}({lock.get('label')}) 님이 이 경기를 작업 중입니다. "
                                     "경기 화면 위쪽의 [이어받기]로 넘겨받을 수 있습니다.")
        if key in WEB_JOBS:
            raise HTTPException(409, "노트북 작업을 받아오는 중입니다. 다 받으면 고칠 수 있습니다." if WEB_JOBS[key]["kind"] == "restore"
                                else "노트북으로 넘기는 중입니다.")
        if _view(state, me, key)["behind"]:
            raise HTTPException(409, "노트북에서 한 작업이 서버 저장본에 더 새로 있습니다. 경기 화면 위쪽의 [이어받기]를 누른 뒤 고치세요.")
        if lock:
            lock["seenAt"] = now
        else:
            state["lock"] = {**_web_who(user), "since": now, "seenAt": now}
            state.setdefault("history", []).append({"event": "start", "at": now, "by": user.name})
        _save(root, sync, key, state)
