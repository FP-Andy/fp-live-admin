"""MCP comparison receipts stay isolated from published xFP results."""

from datetime import timedelta
import unittest
from unittest.mock import patch

import test_match_write_access  # noqa: F401  (isolated DB configuration and SQLite JSONB type)
from fastapi import HTTPException, Response
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app import xfp_lab_mcp_versions as versions
from app.models import AuditLog, User, XfpLabMcpPreview, XfpLabVersion
from app.xfp_lab_api import VersionRequest, get_version, save_version


class XfpLabMcpVersionsTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        User.metadata.create_all(self.engine, tables=[model.__table__ for model in (
            User, XfpLabVersion, XfpLabMcpPreview, AuditLog,
        )])
        with Session(self.engine) as db:
            db.add_all([
                User(id="andy", name="이용근", role="SUPERADMIN"),
                User(id="other", name="Other Admin", role="SUPERADMIN"),
            ])
            db.commit()
        with Session(self.engine) as db:
            self.base = save_version(VersionRequest(
                name="기준 개선본", scope="selected", requestIds=[474], changes={"actionMeans": {"P-PASS": 71}},
            ), Response(), db, db.get(User, "andy"))
        self.changes = {"actionMeans": {"P-PASS": 73}}
        self.digest = "a" * 64

    def store(self, **overrides):
        with Session(self.engine) as db:
            return versions.store_preview(db, db.get(User, "andy"), **{
                "base_version_id": self.base["id"], "snapshot_id": self.digest, "scope": "selected",
                "request_ids": [474, 470, 474], "changes": self.changes, **overrides,
            })

    def save(self, preview_id, name="패스 기준 조정", owner="andy"):
        with Session(self.engine) as db:
            return versions.save_preview(db, db.get(User, owner), preview_id=preview_id, name=name)

    def assert_http_error(self, code, call, *args, **kwargs):
        with self.assertRaises(HTTPException) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.status_code, code)

    def test_new_version_is_visible_in_existing_lab_and_retries_do_not_duplicate_it(self):
        preview = self.store()
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(XfpLabVersion)), 1)
        saved = self.save(preview, name="  패스 기준 조정  ")
        self.assertEqual(self.save(preview), saved)
        self.assert_http_error(409, self.save, preview, name="다른 이름")
        self.assertEqual(saved["requestIds"], [470, 474])
        self.assertEqual(saved["authorName"], "이용근")
        with Session(self.engine) as db:
            user = db.get(User, "other")
            self.assertEqual(get_version(saved["id"], Response(), db, user), {**saved, "changes": self.changes})
            self.assertEqual(get_version(self.base["id"], Response(), db, user)["changes"], {"actionMeans": {"P-PASS": 71}})
            self.assertEqual(db.scalar(select(func.count()).select_from(XfpLabVersion)), 2)
            audit = db.scalars(select(AuditLog)).one()
            origin = {"previewId": preview, "baseVersionId": self.base["id"], "snapshotId": self.digest}
            self.assertEqual(audit.actor_id, "andy")
            self.assertEqual(audit.details, origin)
            self.assertEqual(db.get(XfpLabVersion, saved["id"]).settings["mcp"], origin)

    def test_preview_is_a_private_save_reference_and_name_is_validated(self):
        preview = self.store()
        self.assert_http_error(404, self.save, preview, owner="other")
        self.assert_http_error(404, self.save, "f" * 32)
        self.assert_http_error(422, self.save, preview, name="test\x00name")
        self.assertEqual(self.save(preview)["authorName"], "이용근")
        self.assert_http_error(404, self.save, preview, owner="other")

    def test_expired_or_stale_preview_cannot_create_a_version(self):
        old = self.store()
        fresh = self.store()
        now = versions._now()
        with Session(self.engine) as db:
            db.get(XfpLabMcpPreview, old).expires_at = now - timedelta(seconds=1)
            db.commit()
        self.assert_http_error(410, self.save, old)
        current = versions.catalog()
        with patch.object(versions, "catalog", return_value={**current, "actionVersion": "test-new-catalog"}):
            self.assert_http_error(409, self.save, fresh)
        saved = self.save(fresh)
        with patch.object(versions, "_now", return_value=now + timedelta(days=2)):
            self.assertEqual(self.save(fresh), saved)

    def test_invalid_draft_configuration_does_not_leave_a_preview(self):
        self.assert_http_error(422, self.store, changes={"actionMeans": {"P-PASS": 101}})
        self.assert_http_error(422, self.store, request_ids=[True])
        self.assert_http_error(422, self.store, scope="all")
        with Session(self.engine) as db:
            self.assertIsNone(db.scalar(select(XfpLabMcpPreview)))

    def test_failed_save_rolls_back_before_retry(self):
        preview = self.store()
        with Session(self.engine) as db, patch.object(db, "commit", side_effect=RuntimeError("test commit failure")):
            with self.assertRaisesRegex(RuntimeError, "test commit failure"):
                versions.save_preview(db, db.get(User, "andy"), preview_id=preview, name="패스 기준 조정")
        with Session(self.engine) as db:
            self.assertIsNone(db.get(XfpLabMcpPreview, preview).result_version_id)
            self.assertEqual(db.scalar(select(func.count()).select_from(XfpLabVersion)), 1)
            self.assertIsNone(db.scalar(select(AuditLog)))
        self.assertEqual(self.save(preview)["name"], "패스 기준 조정")
