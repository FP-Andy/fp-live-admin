"""Persist a Lab comparison for later promotion to a named Lab version."""

from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import AuditLog, User, XfpLabMcpPreview, XfpLabVersion
from .xfp_lab_api import VersionName, VersionSettings, _version_info, new_version, validated_version_settings
from .xfp_lab_engine import catalog


PREVIEW_TTL = timedelta(hours=24)
_name_adapter = TypeAdapter(VersionName)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def store_preview(
    db: Session, user: User, *, base_version_id: int | None, snapshot_id: str,
    scope: Literal["all", "selected"], request_ids: list[int], changes: dict,
) -> str:
    """Store the exact compared settings and snapshot digest without materializing a Lab version."""
    try:
        body = VersionSettings(scope=scope, requestIds=request_ids, changes=changes)
    except ValidationError:
        raise HTTPException(422, "경기 범위 또는 개선본 설정을 확인해 주세요.") from None
    current = catalog()
    settings = validated_version_settings(body, current)
    now = _now()
    db.execute(delete(XfpLabMcpPreview).where(
        XfpLabMcpPreview.expires_at <= now, XfpLabMcpPreview.result_version_id.is_(None),
    ))
    preview_id = uuid4().hex
    db.add(XfpLabMcpPreview(
        id=preview_id, owner_id=user.id, base_version_id=base_version_id, snapshot_id=snapshot_id,
        catalog_version=current["version"], action_version=current["actionVersion"],
        settings=settings, expires_at=now + PREVIEW_TTL,
    ))
    db.commit()
    return preview_id


def save_preview(db: Session, user: User, *, preview_id: str, name: str) -> dict:
    try:
        name = _name_adapter.validate_python(name)
    except ValidationError:
        raise HTTPException(422, "개선본 이름은 제어 문자 없이 1~80자로 입력해 주세요.") from None

    # Serialize competing saves for this preview. The version, its origin and
    # the audit record commit together, including when a caller loses the reply.
    preview = db.scalar(select(XfpLabMcpPreview).where(
        XfpLabMcpPreview.id == preview_id, XfpLabMcpPreview.owner_id == user.id,
    ).with_for_update())
    if preview is None:
        raise HTTPException(404, "저장할 미리보기를 찾을 수 없습니다.")
    if preview.result_version_id is not None:
        result = db.get(XfpLabVersion, preview.result_version_id)
        if result.name != name:
            raise HTTPException(409, "이 미리보기는 이미 다른 이름으로 저장했습니다.")
        return _version_info(result)
    if preview.expires_at <= _now():
        raise HTTPException(410, "미리보기 저장 기간이 지났습니다. 같은 경기로 다시 비교해 주세요.")

    current = catalog()
    if (preview.catalog_version, preview.action_version) != (current["version"], current["actionVersion"]):
        raise HTTPException(409, "Lab 정의 버전이 바뀌었습니다. 같은 경기로 다시 비교해 주세요.")

    origin = {"previewId": preview.id, "baseVersionId": preview.base_version_id, "snapshotId": preview.snapshot_id}
    row = new_version(name, user, current, {**preview.settings, "mcp": origin})
    db.add(row)
    db.flush()
    preview.result_version_id = row.id
    db.add(AuditLog(
        actor_id=user.id, actor_name=user.name, actor_role=user.role, action="XFP_LAB_MCP_VERSION_SAVED",
        target_type="xfp_lab_version", target_id=str(row.id), details=origin,
    ))
    result = _version_info(row)
    db.commit()
    return result
