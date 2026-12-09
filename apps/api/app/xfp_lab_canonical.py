"""Append-only selection of a pinned xFP Lab comparison baseline."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import AuditLog, User, XfpLabCanonicalRevision, XfpLabRelease, XfpLabVersion


def current_canonical(db: Session) -> XfpLabCanonicalRevision | None:
    return db.scalar(select(XfpLabCanonicalRevision).order_by(XfpLabCanonicalRevision.revision.desc()).limit(1))


def _compatible_policy(release: XfpLabRelease) -> dict:
    from .xfp_lab_release_artifact import engine_fingerprint

    engine = release.artifact.get("engine")
    policy = release.artifact.get("enginePolicy")
    if not isinstance(engine, dict) or engine.get("fingerprint") != engine_fingerprint() or not isinstance(policy, dict):
        raise HTTPException(409, "현재 서버와 정본의 계산 엔진이 다릅니다. 현재 엔진에서 검증한 버전을 선택해 주세요.")
    return policy


def resolve_canonical_policy(db: Session, revision: XfpLabCanonicalRevision | None) -> dict | None:
    if revision is None or revision.version_id is None:
        return None
    release = db.get(XfpLabRelease, revision.version_id)
    if release is None:
        raise HTTPException(409, "정본의 배포 기준 설정을 찾을 수 없습니다.")
    return _compatible_policy(release)


def _revision_conflict() -> HTTPException:
    return HTTPException(409, "Lab 정본이 바뀌었습니다. 현재 정본을 다시 불러와 주세요.")


def promote_canonical(db: Session, user: User, *, version_id: int | None,
                      expected_revision: int) -> XfpLabCanonicalRevision | None:
    current = current_canonical(db)
    revision = current.revision if current is not None else 0
    previous_id = current.version_id if current is not None else None
    if revision != expected_revision:
        raise _revision_conflict()

    release = None
    if version_id is not None:
        release = db.get(XfpLabRelease, version_id)
        if release is None:
            if db.get(XfpLabVersion, version_id) is None:
                raise HTTPException(404, "저장한 개선본을 찾을 수 없습니다.")
            raise HTTPException(409, "검증하고 고정한 개선본만 Lab 정본으로 지정할 수 있습니다.")
        _compatible_policy(release)

    if version_id == previous_id:
        return current

    row = XfpLabCanonicalRevision(revision=revision + 1, version_id=version_id, previous_version_id=previous_id,
                                  actor_id=user.id, created_at=datetime.now(timezone.utc).replace(tzinfo=None))
    db.add(row)
    try:
        # The revision primary key arbitrates concurrent writes, including the first transition.
        db.flush()
    except IntegrityError as error:
        db.rollback()
        winner = current_canonical(db)
        if winner is not None and winner.revision > revision:
            raise _revision_conflict() from error
        raise

    db.add(AuditLog(
        actor_id=user.id, actor_name=user.name, actor_role=user.role, action="XFP_LAB_CANONICAL_CHANGED",
        target_type="xfp_lab_canonical", target_id=str(row.revision),
        details={"revision": row.revision, "previousVersionId": previous_id, "versionId": version_id,
                 "policyHash": release.artifact.get("policyHash") if release is not None else None},
    ))
    db.commit()
    return row
