"""Prepare and read immutable FPC Lab handoffs without writing FinePlay scores."""

import hashlib
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import xfp_lab_api, xfp_validation
from .auth import require_admin
from .db import get_db
from .models import AuditLog, User, XfpLabRelease, XfpLabVersion
from .xfp_lab_canonical import current_canonical, resolve_canonical_policy
from .xfp_lab_engine import catalog, compare
from .xfp_lab_release_artifact import build_release_artifact
from .xfp_lab_release_fixture import freeze_release_fixture
from .xfp_lab_source import load_lab_source
from .xfp_validation_api import get_fetcher

router = APIRouter(prefix="/api/fpa/xfp-lab")
DETAIL_SAMPLE = 12


class PrepareReleaseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requestIds: list[Annotated[int, Field(strict=True, ge=1, le=999999999999999)]] | None = Field(
        default=None, min_length=1, max_length=xfp_lab_api.MAX_REQUESTS,
    )


def _version(db, version_id):
    row = db.get(XfpLabVersion, version_id)
    if row is None:
        raise HTTPException(404, "저장한 개선본을 찾을 수 없습니다.")
    return row


def _summary(version, artifact):
    verification = artifact["verification"]
    return {
        "versionId": version.id, "version": xfp_lab_api._version_info(version),
        "labPath": f"/admin/fpa/xfp-lab?version={version.id}",
        "changes": version.settings["changes"],
        **{key: artifact[key] for key in ("formatVersion", "engine", "policyHash")},
        "catalogVersions": {
            "axis": artifact["enginePolicy"]["catalog"]["version"],
            "action": artifact["enginePolicy"]["catalog"]["actionVersion"],
            "role": artifact["enginePolicy"]["catalog"]["roleVersion"],
        },
        "policy": artifact["enginePolicy"]["runtime"],
        "hasFixture": artifact.get("fixture") is not None,
        "verification": {key: value for key, value in verification.items() if key != "expected"},
    }


def read_release(db, version_id, section="summary"):
    version = _version(db, version_id)
    row = db.get(XfpLabRelease, version_id)
    if row is None:
        raise HTTPException(404, "이 개선본의 인수 자료가 아직 없습니다. FPC에서 실경기 검증을 실행해 주세요.")
    artifact = row.artifact
    result = _summary(version, artifact)
    canonical = current_canonical(db)
    result["canonicalRevision"] = canonical.revision if canonical else 0
    result["isCanonical"] = canonical is not None and canonical.version_id == version_id
    if section == "policy":
        result["enginePolicy"] = artifact["enginePolicy"]
    elif section == "verification":
        result["verification"] = artifact["verification"]
    elif section == "fixture":
        result["fixture"] = artifact.get("fixture")
    return result


@router.get("/versions/{version_id}/release")
def get_release(
    version_id: int, response: Response, db: Session = Depends(get_db), _: User = Depends(require_admin),
):
    response.headers["Cache-Control"] = "no-store"
    return read_release(db, version_id)


@router.post("/versions/{version_id}/release")
def prepare_release(
    version_id: int, body: PrepareReleaseRequest, response: Response, db: Session = Depends(get_db),
    user: User = Depends(require_admin), fetcher: xfp_validation.PublishedFetcher = Depends(get_fetcher),
    context_fetcher=Depends(xfp_lab_api.get_lab_context_fetcher),
):
    response.headers["Cache-Control"] = "no-store"
    version = _version(db, version_id)
    if db.get(XfpLabRelease, version_id) is not None:
        return read_release(db, version_id)

    scope = "selected" if body.requestIds is not None else version.settings["scope"]
    ids = sorted(set(body.requestIds if body.requestIds is not None else version.settings["requestIds"]))
    settings = xfp_lab_api.validated_version_settings(
        xfp_lab_api.VersionSettings(scope=scope, requestIds=ids, changes=version.settings["changes"]), catalog(),
    )
    canonical = current_canonical(db)
    try:
        baseline_policy = resolve_canonical_policy(db, canonical)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        # A new release can be verified even when the previous engine cannot run.
        baseline_policy = None
    try:
        key = xfp_lab_api._signing_key()
        source = load_lab_source(
            db, ids if scope == "selected" else None, fetcher=fetcher, context_fetcher=context_fetcher,
            actor_key=lambda actor: xfp_lab_api._actor_key(key, actor), fresh_published=True,
        )
        if (not source["events"] and not source.get("candidate_axis_only_events")) or not source["profiles"]:
            raise HTTPException(409, "검증할 수 있는 이벤트와 선수 표본이 있는 경기를 선택해 주세요.")
        payload = xfp_lab_api._snapshot_payload(source, all_available=scope == "all")
        replay = compare(source, settings["changes"], detail_limit=DETAIL_SAMPLE, baseline_policy=baseline_policy)
        verification = {
            "scope": scope, "requestIds": ids, "snapshotId": hashlib.sha256(payload).hexdigest(),
            "dataRequestIds": sorted({row["requestId"] for row in source["requests"] if row.get("requestId")}),
            "summary": source["summary"], "detailLimit": DETAIL_SAMPLE,
            "baselineRevision": canonical.revision if canonical else 0,
            "baselineVersionId": canonical.version_id if baseline_policy is not None else None,
            "baselineSource": "canonical" if baseline_policy is not None else "builtin",
            "activeVersionId": canonical.version_id if canonical else None,
            "verifiedAt": datetime.now(timezone.utc).isoformat(),
        }
        artifact = build_release_artifact(settings["changes"], verification, replay)
        artifact["fixture"] = freeze_release_fixture(source, settings["changes"], baseline_policy=baseline_policy)
    except (xfp_validation.ValidationInputError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None

    db.add(XfpLabRelease(version_id=version_id, artifact=artifact))
    db.add(AuditLog(actor_id=user.id, actor_name=user.name, actor_role=user.role,
                    action="XFP_LAB_RELEASE_PREPARED", target_type="xfp_lab_version", target_id=str(version_id),
                    details={"snapshotId": verification["snapshotId"], "policyHash": artifact["policyHash"]}))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.get(XfpLabRelease, version_id) is None:
            raise
    return read_release(db, version_id)
