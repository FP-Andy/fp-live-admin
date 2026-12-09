"""Isolated xFP Lab versions, read-only source snapshots, and replays."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from collections import OrderedDict
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import xfp_validation
from .auth import require_admin
from .db import get_db
from .fineplay_client import FinePlayClient
from .models import User, XfpLabCanonicalRevision, XfpLabRelease, XfpLabVersion
from .xfp_lab_canonical import current_canonical, promote_canonical, resolve_canonical_policy
from .xfp_lab_engine import catalog, compare
from .xfp_lab_engine.catalog import definitions_for_draft, events_for_draft
from .xfp_lab_source import load_lab_published, load_lab_source
from .xfp_validation_api import get_fetcher

router = APIRouter(prefix="/api/fpa/xfp-lab")
log = logging.getLogger(__name__)
MAX_REQUESTS = 25
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_ALL_SNAPSHOT_BYTES = 48 * 1024 * 1024
ALL_DETAIL_LIMIT = 80
SNAPSHOT_CACHE_BYTES = 64 * 1024 * 1024
SNAPSHOT_CACHE_TTL = 5 * 60


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_signature: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot: dict[str, Any] | None = None
    scope: Literal["all"] | None = None
    changes: dict[str, Any] = Field(default_factory=dict)


VersionName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80,
                                               pattern=r"^[^\x00-\x1f\x7f]+$")]


class VersionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scope: Literal["all", "selected"]
    requestIds: list[Annotated[int, Field(strict=True, ge=1, le=999999999999999)]] = Field(
        default_factory=list, max_length=MAX_REQUESTS,
    )
    changes: dict[str, Any] = Field(default_factory=dict)


class VersionRequest(VersionSettings):
    name: VersionName


class CanonicalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    versionId: Annotated[int, Field(strict=True, ge=1, le=2147483647)] | None
    expectedRevision: int = Field(strict=True, ge=0, le=2147483647)


def _version_info(row: XfpLabVersion) -> dict:
    return {
        "id": row.id, "name": row.name, "authorName": row.author_name,
        "createdAt": row.created_at.replace(tzinfo=timezone.utc).isoformat(),
        "catalogVersion": row.catalog_version, "actionVersion": row.action_version,
        "scope": row.settings["scope"], "requestIds": row.settings["requestIds"],
    }


def validated_version_settings(body: VersionSettings, current: dict) -> dict:
    if (body.scope == "selected") != bool(body.requestIds):
        raise HTTPException(422, "전체 경기 또는 신청 번호를 선택해 주세요.")
    try:
        definitions_for_draft(body.changes)
        events_for_draft(current, body.changes)
        # PostgreSQL JSONB rejects null characters in JSON strings.
        encoded = json.dumps(body.changes, ensure_ascii=False, allow_nan=False)
        if "\\u0000" in encoded.replace("\\\\", ""):
            raise ValueError("설정에 저장할 수 없는 문자가 있습니다.")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"scope": body.scope, "requestIds": sorted(set(body.requestIds)), "changes": body.changes}


def new_version(name: str, user: User, current: dict, settings: dict) -> XfpLabVersion:
    return XfpLabVersion(
        name=name, author_name=user.name, catalog_version=current["version"], action_version=current["actionVersion"],
        settings=settings, created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )


def _signing_key() -> bytes:
    secret = (
        os.getenv("FPC_XFP_LAB_SIGNING_KEY", "").strip()
        or os.getenv("FINEPLAY_API_TOKEN", "").strip()
    )
    if not secret:
        raise HTTPException(503, "실경기 조회에 필요한 FPC 연동 설정이 없습니다.")
    return hmac.digest(secret.encode(), b"fpc:xfp-lab:signing:v1", "sha256")


def _browser_numbers(value: Any) -> Any:
    # JavaScript serializes 1.0 and -0.0 as 1 and 0 when it sends a snapshot back.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _browser_numbers(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_browser_numbers(item) for item in value]
    return value


def _snapshot_payload(snapshot: dict[str, Any], *, all_available: bool = False) -> bytes:
    encoded = json.dumps(_browser_numbers(snapshot), sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode()
    limit = MAX_ALL_SNAPSHOT_BYTES if all_available else MAX_SNAPSHOT_BYTES
    if len(encoded) > limit:
        raise HTTPException(413, f"스냅샷 크기 {len(encoded):,}바이트가 조회 한도 {limit:,}바이트를 초과했습니다.")
    return encoded


def _snapshot_id(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(_snapshot_payload(snapshot)).hexdigest()


def _signature(key: bytes, principal: str, snapshot_id: str, *, all_available: bool = False) -> str:
    message = json.dumps([principal, snapshot_id, "all"] if all_available else [principal, snapshot_id],
                         separators=(",", ":")).encode()
    return hmac.digest(key, message, "sha256").hex()


class _SnapshotCache:
    """A fast path only. Any worker can reconstruct a signed snapshot and check its digest."""

    def __init__(self) -> None:
        self.items: OrderedDict[tuple[str, str], tuple[float, bytes]] = OrderedDict()
        self.lock = threading.Lock()
        self.size = 0

    def _drop(self, key: tuple[str, str]) -> None:
        saved = self.items.pop(key, None)
        if saved is not None:
            self.size -= len(saved[1])

    def get(self, principal: str, snapshot_id: str) -> bytes | None:
        key = principal, snapshot_id
        with self.lock:
            saved = self.items.get(key)
            if saved is None or saved[0] <= time.monotonic():
                self._drop(key)
                return None
            self.items.move_to_end(key)
            return saved[1]

    def store(self, principal: str, snapshot_id: str, payload: bytes) -> None:
        key = principal, snapshot_id
        now = time.monotonic()
        with self.lock:
            self._drop(key)
            for expired in [item for item, saved in self.items.items() if saved[0] <= now]:
                self._drop(expired)
            while self.items and self.size + len(payload) > SNAPSHOT_CACHE_BYTES:
                self._drop(next(iter(self.items)))
            if len(payload) <= SNAPSHOT_CACHE_BYTES:
                self.items[key] = now + SNAPSHOT_CACHE_TTL, payload
                self.size += len(payload)


_all_snapshots = _SnapshotCache()


def _actor_key(key: bytes, source_id: str) -> str:
    return "lab-" + hmac.digest(key, f"actor:{source_id}".encode(), "sha256").hex()[:24]


def _request_ids(raw_ids: str) -> list[int]:
    parts = [part.strip() for part in raw_ids.split(",")]
    if len(parts) > MAX_REQUESTS or not all(re.fullmatch(r"[1-9][0-9]{0,14}", part) for part in parts):
        raise HTTPException(422, f"신청 ID를 쉼표로 구분해 1~{MAX_REQUESTS}개 입력해 주세요.")
    return sorted(set(map(int, parts)))


def get_lab_context_fetcher() -> Callable[[list[str]], dict[str, dict]]:
    client = FinePlayClient(timeout=15.0)

    def fetch(targets: list[str]) -> dict[str, dict]:
        try:
            body = client.get_validation_lab_context(targets)
        except Exception as exc:
            log.warning("Lab 운영 라인업·레이더 조회 실패 (%s)", type(exc).__name__)
            return {}
        return {
            str(row["target"]).upper(): row for row in (body.get("results") or [])
            if isinstance(row, dict) and row.get("target")
        }

    return fetch


def get_lab_published_inventory() -> Callable[[], list[int] | None]:
    client = FinePlayClient(timeout=15.0)

    def read() -> list[int] | None:
        ids: list[int] = []
        after = 0
        try:
            while True:
                page = client.get_validation_published_targets(after)
                rows = page.get("requestIds")
                if (not isinstance(rows, list) or any(type(row) is not int or row <= after for row in rows)
                        or rows != sorted(set(rows))):
                    raise ValueError("Invalid published request page")
                ids.extend(rows)
                cursor = page.get("nextAfter")
                if cursor is None:
                    return ids
                if not rows or type(cursor) is not int or cursor != rows[-1]:
                    raise ValueError("Invalid published request cursor")
                after = cursor
        except Exception as exc:
            log.warning("Lab 운영 저장본 전체 목록 조회 실패 (%s)", type(exc).__name__)
            return None

    return read


@router.get("/catalog")
def get_catalog(response: Response, _: User = Depends(require_admin)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return catalog()


@router.get("/versions")
def list_versions(
    response: Response, before: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db), _: User = Depends(require_admin),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    page_size = 30
    query = select(XfpLabVersion).order_by(XfpLabVersion.id.desc()).limit(page_size + 1)
    if before is not None:
        query = query.where(XfpLabVersion.id < before)
    rows = db.scalars(query).all()
    return {"versions": [_version_info(row) for row in rows[:page_size]],
            "nextBefore": rows[page_size - 1].id if len(rows) > page_size else None}


@router.get("/versions/{version_id}")
def get_version(
    version_id: int, response: Response, db: Session = Depends(get_db), _: User = Depends(require_admin),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    row = db.get(XfpLabVersion, version_id)
    if row is None:
        raise HTTPException(404, "저장한 개선본을 찾을 수 없습니다.")
    return {**_version_info(row), "changes": row.settings["changes"]}


def canonical_context(db: Session, revision: XfpLabCanonicalRevision | None) -> dict:
    version_id = revision.version_id if revision is not None else None
    version = db.get(XfpLabVersion, version_id) if version_id is not None else None
    release = db.get(XfpLabRelease, version_id) if version_id is not None else None
    return {
        "versionId": version_id, "revision": revision.revision if revision is not None else 0,
        "version": {**_version_info(version), "changes": version.settings["changes"]} if version is not None else None,
        "catalog": release.artifact["catalog"] if release is not None else None,
        "previousVersionId": revision.previous_version_id if revision is not None else None,
    }


@router.get("/canonical")
def get_canonical(response: Response, db: Session = Depends(get_db), _: User = Depends(require_admin)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return canonical_context(db, current_canonical(db))


@router.put("/canonical")
def put_canonical(body: CanonicalRequest, response: Response, db: Session = Depends(get_db),
                  user: User = Depends(require_admin)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    revision = promote_canonical(db, user, version_id=body.versionId, expected_revision=body.expectedRevision)
    return canonical_context(db, revision)


@router.post("/versions", status_code=201)
def save_version(
    body: VersionRequest, response: Response, db: Session = Depends(get_db), user: User = Depends(require_admin),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    current = catalog()
    row = new_version(body.name, user, current, validated_version_settings(body, current))
    db.add(row)
    db.commit()
    db.refresh(row)
    return _version_info(row)


@router.get("/fixtures")
def list_fixtures(
    response: Response,
    cursor: str | None = None,
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
    fetcher: xfp_validation.PublishedFetcher = Depends(get_fetcher),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return xfp_validation.list_matches(db, {}, fetcher, cursor=cursor, limit=limit)
    except xfp_validation.ValidationInputError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/source")
def get_source(
    response: Response,
    request_ids: str | None = Query(default=None, min_length=1, max_length=MAX_REQUESTS * 16),
    scope: Literal["all"] | None = None,
    include_frames: bool = False,
    fresh: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
    fetcher: xfp_validation.PublishedFetcher = Depends(get_fetcher),
    context_fetcher: Callable[[list[str]], dict[str, dict]] = Depends(get_lab_context_fetcher),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    if (request_ids is None) == (scope is None):
        raise HTTPException(422, "전체 경기 또는 조회할 신청 ID 중 하나를 지정해 주세요.")
    ids = _request_ids(request_ids) if request_ids is not None else None
    all_available = scope == "all"
    if all_available and include_frames:
        raise HTTPException(422, "전후 프레임을 포함하려면 조회할 신청을 지정해 주세요.")
    key = _signing_key()
    try:
        source = load_lab_source(
            db, ids, fetcher=fetcher, actor_key=lambda actor: _actor_key(key, actor),
            context_fetcher=context_fetcher, include_frames=include_frames, fresh_published=fresh,
        )
        payload = _snapshot_payload(source, all_available=all_available)
        snapshot_id = hashlib.sha256(payload).hexdigest()
    except xfp_validation.ValidationInputError as exc:
        raise HTTPException(422, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    xfp_validation.audit_read(
        db, principal=f"admin:{user.id}", principal_name=user.name, tool="load_xfp_lab_source",
        scope={"scope": "all"} if all_available else {"requestIds": ids},
        result={"events": len(source["events"]), "profiles": len(source["profiles"])},
    )
    signed = {"snapshot_id": snapshot_id, "snapshot_signature": _signature(key, user.id, snapshot_id, all_available=all_available)}
    if all_available:
        _all_snapshots.store(user.id, snapshot_id, payload)
        return {**signed, "scope": "all", "summary": source["summary"]}
    return {**signed, "snapshot": source}


@router.get("/published")
def get_published(
    response: Response,
    request_ids: str | None = Query(default=None, min_length=1, max_length=MAX_REQUESTS * 16),
    limit: int = Query(50, ge=0, le=200),
    cursor: str | None = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
    fetcher: xfp_validation.PublishedFetcher = Depends(get_fetcher),
    inventory: Callable[[], list[int] | None] = Depends(get_lab_published_inventory),
) -> dict:
    """Read the operational ledger separately from fixed Lab snapshots."""
    response.headers["Cache-Control"] = "no-store"
    ids = _request_ids(request_ids) if request_ids is not None else None
    try:
        result = load_lab_published(
            db, ids, fetcher=fetcher, backend_request_ids=inventory() if ids is None else ids,
            limit=limit, cursor=cursor,
        )
    except xfp_validation.ValidationInputError as exc:
        raise HTTPException(422, str(exc)) from None
    return {**result, "dataMode": "live", "capturedAt": datetime.now(timezone.utc).isoformat()}


@router.post("/replay")
def run_replay(
    body: ReplayRequest,
    response: Response,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    fetcher: xfp_validation.PublishedFetcher = Depends(get_fetcher),
    context_fetcher: Callable[[list[str]], dict[str, dict]] = Depends(get_lab_context_fetcher),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    all_available = body.scope == "all"
    if all_available == (body.snapshot is not None):
        raise HTTPException(422, "전체 경기 참조 또는 선택한 경기 스냅샷 중 하나를 보내 주세요.")
    key = _signing_key()
    expected = _signature(key, user.id, body.snapshot_id, all_available=all_available)
    if not hmac.compare_digest(body.snapshot_signature, expected):
        raise HTTPException(409, "이 세션에서 사용할 수 없는 스냅샷입니다. 경기를 다시 불러와 주세요.")
    canonical = current_canonical(db)
    baseline_policy = resolve_canonical_policy(db, canonical)
    try:
        if all_available:
            payload = _all_snapshots.get(user.id, body.snapshot_id)
            if payload is None:
                source = load_lab_source(db, None, fetcher=fetcher, actor_key=lambda actor: _actor_key(key, actor),
                                         context_fetcher=context_fetcher)
                payload = _snapshot_payload(source, all_available=True)
                if hashlib.sha256(payload).hexdigest() != body.snapshot_id:
                    raise HTTPException(409, "전체 경기의 원본이 바뀌었습니다. 전체 경기를 다시 불러와 주세요.")
                _all_snapshots.store(user.id, body.snapshot_id, payload)
            result = compare(json.loads(payload), body.changes, detail_limit=ALL_DETAIL_LIMIT, baseline_policy=baseline_policy)
        elif _snapshot_id(body.snapshot) != body.snapshot_id:
            raise HTTPException(409, "스냅샷의 원본이 바뀌었습니다. 경기를 다시 불러와 주세요.")
        else:
            result = compare(body.snapshot, body.changes, baseline_policy=baseline_policy)
        return {**result, "snapshot_id": body.snapshot_id,
                "canonicalVersionId": canonical.version_id if canonical is not None else None,
                "canonicalRevision": canonical.revision if canonical is not None else 0}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
