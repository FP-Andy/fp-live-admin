"""Lab credentials require a live administrator session and grant only MCP access."""

from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import patch

import test_match_write_access  # noqa: F401  (isolated DB configuration and SQLite JSONB support)
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import auth, xfp_lab_mcp_auth as mcp
from app.auth_security import fingerprint
from app.db import Base
from app.models import AdminAccount, AuditLog, AuthSession, OperatorAccessPolicy, User

ISSUE = "/api/fpa/xfp-lab/mcp-token"
CHECK = "/test-lab-mcp"
ADMIN_SESSION = "v2_synthetic-admin-session"
OPERATOR_SESSION = "v2_synthetic-operator-session"


class XfpLabMcpAuthTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"FPC_XFP_LAB_SIGNING_KEY": "lab-mcp-auth-test-only-key"}))
        app = FastAPI()
        app.include_router(auth.router)
        app.include_router(mcp.router)

        @app.get(CHECK)
        def check(user: User = Depends(mcp.require_lab_mcp_user)):
            return {"id": user.id}

        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(
            self.engine, tables=[model.__table__ for model in (User, AdminAccount, OperatorAccessPolicy, AuthSession, AuditLog)],
        )

        def session():
            with Session(self.engine) as db:
                yield db

        app.dependency_overrides[mcp.get_db] = session
        self.admin = self.enterContext(TestClient(app))
        self.admin.cookies.set(auth.COOKIE_NAME, ADMIN_SESSION)
        self.operator = self.enterContext(TestClient(app))
        self.operator.cookies.set(auth.COOKIE_NAME, OPERATOR_SESSION)
        self.tool = self.enterContext(TestClient(app))
        self.session_expiry = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) + timedelta(hours=1)
        with Session(self.engine) as db:
            db.add_all([User(id="admin", name="QA Admin", role="SUPERADMIN"), User(id="operator", name="QA Operator", role="OPERATOR")])
            db.flush()
            db.add(AdminAccount(login="admin", user_id="admin", password_hash="admin-credential-version", active=True))
            db.add(OperatorAccessPolicy(id="operator", code_hash="operator-code-version", version="operator-version"))
            db.add_all([
                AuthSession(token_hash=fingerprint(ADMIN_SESSION), user_id="admin", role="SUPERADMIN",
                            credential_version=fingerprint("admin-credential-version"), expires_at=self.session_expiry),
                AuthSession(token_hash=fingerprint(OPERATOR_SESSION), user_id="operator", role="OPERATOR",
                            credential_version="operator-version", expires_at=self.session_expiry),
            ])
            db.commit()

    def issue(self):
        result = self.admin.post(ISSUE, json={})
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        token = result.json()["token"]
        self.assertNotIn(ADMIN_SESSION, token)
        self.assertEqual(datetime.fromisoformat(result.json()["expiresAt"]), self.session_expiry.replace(tzinfo=timezone.utc))
        return token

    def authenticate(self, token):
        return self.tool.get(CHECK, headers={"Authorization": f"Bearer {token}"})

    def test_admin_cookie_issues_audited_lab_only_token(self):
        self.assertEqual(self.tool.post(ISSUE, json={}).status_code, 401)
        self.assertEqual(self.operator.post(ISSUE, json={}).status_code, 403)
        self.assertEqual(self.admin.post(ISSUE, json={}, headers={"Sec-Fetch-Site": "same-site"}).status_code, 403)
        self.assertEqual(self.admin.post(ISSUE, json={}, headers={"Origin": "https://external.example"}).status_code, 403)
        self.assertEqual(self.admin.get(CHECK).status_code, 401)
        self.assertEqual(self.authenticate("existing-read-token").status_code, 401)
        token = self.issue()
        self.assertEqual(self.authenticate(token).json(), {"id": "admin"})
        self.assertEqual(self.tool.get("/api/session/me", headers={"Authorization": f"Bearer {token}"}).status_code, 401)
        self.assertEqual(self.tool.post(ISSUE, json={}, headers={"Authorization": f"Bearer {token}"}).status_code, 401)
        with Session(self.engine) as db:
            row = db.scalar(select(AuditLog).where(AuditLog.action == "XFP_LAB_MCP_TOKEN_ISSUED"))
            self.assertEqual(row.actor_id, "admin")
            self.assertNotIn(token, str(row.details))

    def test_tamper_expiry_and_logout_invalidate_token(self):
        token = self.issue()
        self.assertEqual(self.authenticate(token[:-1] + ("0" if token[-1] != "0" else "1")).status_code, 401)
        with patch.object(mcp, "time", wraps=mcp.time) as clock:
            clock.time.return_value = self.session_expiry.replace(tzinfo=timezone.utc).timestamp()
            self.assertEqual(self.authenticate(token).status_code, 401)
        self.assertEqual(self.admin.post("/api/session/logout").status_code, 200)
        self.assertEqual(self.authenticate(token).status_code, 401)

    def test_account_changes_invalidate_the_same_credential(self):
        token = self.issue()
        with Session(self.engine) as db:
            db.get(AdminAccount, "admin").password_hash = "rotated"
            db.commit()
        self.assertEqual(self.authenticate(token).status_code, 401)


if __name__ == "__main__":
    unittest.main()
