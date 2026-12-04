"""Issue a session-bound bearer credential scoped to the xFP Lab MCP."""

import hmac
import re
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from .auth import COOKIE_NAME, audit, require_admin, user_from_session_hash
from .auth_security import fingerprint
from .db import get_db
from .models import AuthSession, User
from .xfp_lab_api import _signing_key

router = APIRouter()
TOKEN_PREFIX = "xfplab_v1"
TOKEN_TTL_SECONDS = 8 * 60 * 60
TOKEN_FORMAT = re.compile(r"xfplab_v1\.([0-9a-f]{64})\.([0-9]{1,12})\.([0-9a-f]{64})")


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _unauthorized() -> HTTPException:
    return HTTPException(
        401, "FPC xFP Lab에서 유효한 MCP 연결 키를 발급해 주세요.",
        headers={"WWW-Authenticate": 'Bearer realm="fpc-xfp-lab"'},
    )


def _signature(payload: str) -> str:
    key = hmac.digest(_signing_key(), b"fpc:xfp-lab:mcp:bearer:v1", "sha256")
    return hmac.digest(key, payload.encode("ascii"), "sha256").hex()


def require_lab_mcp_user(
    authorization: str = Header(default=""), db: Session = Depends(get_db),
) -> User:
    scheme, _, token = authorization.partition(" ")
    match = TOKEN_FORMAT.fullmatch(token) if scheme.lower() == "bearer" else None
    if not match:
        raise _unauthorized()
    session_hash, expires, provided_signature = match.groups()
    if int(expires) <= time.time() or not hmac.compare_digest(provided_signature, _signature(token.rsplit(".", 1)[0])):
        raise _unauthorized()
    user = user_from_session_hash(db, session_hash)
    if user is None or user.role != "SUPERADMIN":
        raise _unauthorized()
    return user


@router.post("/api/fpa/xfp-lab/mcp-token", status_code=201)
def issue_lab_mcp_token(
    _body: TokenRequest, request: Request, response: Response,
    user: User = Depends(require_admin), db: Session = Depends(get_db),
    session_cookie: str | None = Cookie(default=None, alias=COOKIE_NAME),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if (site and site != "same-origin") or (not site and origin and origin != str(request.base_url).rstrip("/")):
        raise HTTPException(403, "FPC xFP Lab 화면에서 연결 키를 발급해 주세요.")
    if session_cookie is None:
        raise _unauthorized()
    session_hash = fingerprint(session_cookie)
    session = db.get(AuthSession, session_hash)
    if session is None or session.user_id != user.id:
        raise _unauthorized()
    now = int(time.time())
    session_expiry = int(session.expires_at.replace(tzinfo=timezone.utc).timestamp())
    expires = min(now + TOKEN_TTL_SECONDS, session_expiry)
    if expires <= now:
        raise _unauthorized()
    payload = f"{TOKEN_PREFIX}.{session_hash}.{expires}"
    token = f"{payload}.{_signature(payload)}"
    audit(db, user, "XFP_LAB_MCP_TOKEN_ISSUED")
    db.commit()
    return {"token": token, "expiresAt": datetime.fromtimestamp(expires, timezone.utc).isoformat()}
