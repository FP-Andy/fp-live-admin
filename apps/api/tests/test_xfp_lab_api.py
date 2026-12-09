"""Lab source integrity and administrator access. Tests use fabricated source data."""

from copy import deepcopy
import os
import unittest
from unittest.mock import patch

import test_match_write_access  # noqa: F401  (isolated DB configuration)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import xfp_lab_api as api
from app.auth import require_session_user
from app.models import User, XfpLabVersion


class XfpLabApiTest(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(api.router)
        self.app = app
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.source = {
            "profiles": [{"actor_id": "lab-player", "match_id": "474", "position": "FW"}],
            "events": [{"event_id": "event-1", "epv_delta": 0.0}],
            "summary": {"scope": "all", "fpcMatchCount": 122, "replayEventCount": 1},
        }
        self.actor = None
        app.dependency_overrides.update({
            require_session_user: self.current_user,
            api.get_db: object,
            api.get_fetcher: lambda: lambda targets: {},
            api.get_lab_context_fetcher: lambda: lambda targets: {},
            api.get_lab_published_inventory: lambda: lambda: [470, 474, 728],
        })
        self.enterContext(patch.dict(os.environ, {"FPC_XFP_LAB_SIGNING_KEY": "lab-test-only-secret"}))
        self.load_source = self.enterContext(patch.object(api, "load_lab_source", return_value=self.source))
        self.enterContext(patch.object(api, "_all_snapshots", api._SnapshotCache()))
        self.enterContext(patch.object(api.xfp_validation, "audit_read"))
        self.enterContext(patch.object(api, "current_canonical", return_value=None))
        self.replay = self.enterContext(patch.object(api, "compare", return_value={"candidate": {"events": []}}))

    def current_user(self):
        if self.actor is None:
            from fastapi import HTTPException
            raise HTTPException(status_code=401)
        return self.actor

    def open_source(self):
        res = self.client.get("/api/fpa/xfp-lab/source", params={"request_ids": "474,470,474"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        return res.json()

    def test_admin_required_and_bad_appointment_rejected(self):
        self.assertEqual(self.client.get("/api/fpa/xfp-lab/catalog").status_code, 401)
        self.actor = User(id="operator", name="Operator", role="OPERATOR")
        self.assertEqual(self.client.get("/api/fpa/xfp-lab/catalog").status_code, 403)
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        self.assertEqual(self.client.get("/api/fpa/xfp-lab/source?request_ids=474,-1").status_code, 422)
        self.load_source.assert_not_called()

    def test_catalog_explains_direct_weights_and_pilot_rules(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        response = self.client.get("/api/fpa/xfp-lab/catalog")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        for axis in data["axes"]:
            self.assertEqual(set(axis["directWeightReasons"]), set(axis["weights"]), axis["id"])
            for code, explanation in axis["directWeightReasons"].items():
                self.assertTrue(explanation["reason"])
                if code in axis["gates"]:
                    self.assertTrue(explanation["condition"])
        df3 = data["axisCoverageRules"]["DF3"]
        self.assertEqual({rule["code"]: rule["events"] for rule in df3}, {
            "TACKLE_CONTEST": ["Tackle"], "CUTOUT_CONTEST": ["Cutout"],
        })
        self.assertTrue(all(rule["reason"] for rules in data["axisCoverageRules"].values() for rule in rules))

    def test_version_can_be_saved_and_loaded_by_lab_administrators_only(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        XfpLabVersion.__table__.create(engine)

        def session():
            with Session(engine) as db:
                yield db

        self.app.dependency_overrides[api.get_db] = session
        route = "/api/fpa/xfp-lab/versions"
        settings = {"scope": "selected", "requestIds": [474, 470, 474], "changes": {"actionMeans": {"P-PASS": 78}}}
        request = {"name": "  패스 실험 1  ", **settings}
        self.assertEqual(self.client.get(route).status_code, 401)
        self.actor = User(id="operator", name="Operator", role="OPERATOR")
        self.assertEqual(self.client.post(route, json=request).status_code, 403)
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        self.assertEqual(self.client.post(route, json={**request, "scope": "all"}).status_code, 422)
        self.assertEqual(self.client.post(route, json={**request, "requestIds": [True]}).status_code, 422)
        self.assertEqual(self.client.post(route, json={**request, "changes": {"actionMeans": {"P-PASS": 101}}}).status_code, 422)
        self.assertEqual(self.client.post(route, json={**request, "snapshot": self.source}).status_code, 422)
        saved = self.client.post(route, json=request)
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertEqual(saved.headers["Cache-Control"], "no-store")
        metadata = saved.json()
        self.assertEqual(metadata["name"], "패스 실험 1")
        self.assertEqual(metadata["requestIds"], [470, 474])
        self.assertEqual(metadata["authorName"], "Admin")
        self.assertNotIn("changes", metadata)
        self.actor = User(id="other-admin", name="Other", role="SUPERADMIN")
        self.assertEqual(self.client.get(route).json(), {"versions": [metadata], "nextBefore": None})
        self.assertEqual(self.client.get(f"{route}/{metadata['id']}").json(), {**metadata, "changes": settings["changes"]})
        self.assertEqual(self.client.get(f"{route}/{metadata['id'] + 1}").status_code, 404)
        self.load_source.assert_not_called()
        self.replay.assert_not_called()

    def test_signed_snapshot_replays_without_reloading_and_handles_browser_numbers(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        body = self.open_source()
        self.assertEqual(self.load_source.call_args.args[1], [470, 474])
        body["snapshot"]["events"][0]["epv_delta"] = 0
        body["changes"] = {"actionMeans": {"P-PASS": 78}}
        reply = self.client.post("/api/fpa/xfp-lab/replay", json=body)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()["snapshot_id"], body["snapshot_id"])
        self.assertEqual(reply.headers["Cache-Control"], "no-store")
        self.replay.assert_called_once_with(body["snapshot"], body["changes"], baseline_policy=None)
        self.load_source.assert_called_once()

    def test_snapshot_cannot_be_changed_or_used_by_another_admin(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        body = self.open_source()
        untrusted = deepcopy(body)
        untrusted["snapshot"]["events"][0]["epv_delta"] = 0.25
        self.assertEqual(self.client.post("/api/fpa/xfp-lab/replay", json=untrusted).status_code, 409)
        self.actor = User(id="admin2", name="Admin 2", role="SUPERADMIN")
        self.assertEqual(self.client.post("/api/fpa/xfp-lab/replay", json=body).status_code, 409)
        self.replay.assert_not_called()

    def test_invalid_weight_draft_returns_validation_message(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        body = self.open_source()
        self.replay.side_effect = ValueError("FW1 가중치 합계는 100점이어야 합니다.")
        reply = self.client.post("/api/fpa/xfp-lab/replay", json=body)
        self.assertEqual(reply.status_code, 422)
        self.assertIn("FW1", reply.json()["detail"])

    def open_all(self):
        response = self.client.get("/api/fpa/xfp-lab/source?scope=all")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        result = response.json()
        self.assertEqual(result.pop("summary"), self.source["summary"])
        self.assertNotIn("snapshot", result)
        return result

    def test_all_snapshot_keeps_raw_events_on_server_and_passes_draft(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        reference = self.open_all()
        self.assertIsNone(self.load_source.call_args.args[1])
        draft = {"eventChanges": {"Pass": {"label": "Build-up pass"}}}
        response = self.client.post("/api/fpa/xfp-lab/replay", json={**reference, "changes": draft})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["snapshot_id"], reference["snapshot_id"])
        self.replay.assert_called_once_with(self.source, draft, detail_limit=api.ALL_DETAIL_LIMIT, baseline_policy=None)
        self.load_source.assert_called_once()

    def test_all_snapshot_reconstructs_after_cache_loss_and_checks_original(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        reference = self.open_all()
        with patch.object(api, "_all_snapshots", api._SnapshotCache()):
            response = self.client.post("/api/fpa/xfp-lab/replay", json=reference)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.load_source.call_count, 2)
        self.assertEqual(self.replay.call_count, 1)
        self.source["events"][0]["epv_delta"] = 0.11
        with patch.object(api, "_all_snapshots", api._SnapshotCache()):
            response = self.client.post("/api/fpa/xfp-lab/replay", json=reference)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.load_source.call_count, 3)
        self.assertEqual(self.replay.call_count, 1)

    def test_all_reference_cannot_be_changed_to_inline_or_used_by_another_admin(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        reference = self.open_all()
        capsule = {key: value for key, value in reference.items() if key != "scope"}
        inline = self.client.post("/api/fpa/xfp-lab/replay", json={**capsule, "snapshot": self.source})
        self.assertEqual(inline.status_code, 409)
        self.actor = User(id="admin2", name="Admin 2", role="SUPERADMIN")
        self.assertEqual(self.client.post("/api/fpa/xfp-lab/replay", json=reference).status_code, 409)
        self.replay.assert_not_called()
        self.load_source.assert_called_once()

    def test_conflicting_source_queries_do_not_load_source(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        for query in ("", "?scope=all&request_ids=474", "?scope=all&include_frames=true"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(f"/api/fpa/xfp-lab/source{query}").status_code, 422)
        self.load_source.assert_not_called()

    def test_published_ledger_reads_inventory_without_pinning_or_recalculating(self):
        route = "/api/fpa/xfp-lab/published?limit=2"
        self.assertEqual(self.client.get(route).status_code, 401)
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        with patch.object(api, "load_lab_published", return_value={"summary": {"scoredActionCount": 12}}) as load:
            response = self.client.get(route)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json()["dataMode"], "live")
        self.assertTrue(response.json()["capturedAt"])
        self.assertEqual(load.call_args.kwargs["backend_request_ids"], [470, 474, 728])
        self.assertEqual(load.call_args.kwargs["limit"], 2)
        self.load_source.assert_not_called()
        self.replay.assert_not_called()

    def test_source_can_bypass_the_published_cache(self):
        self.actor = User(id="admin", name="Admin", role="SUPERADMIN")
        self.assertEqual(self.client.get("/api/fpa/xfp-lab/source?scope=all&fresh=true").status_code, 200)
        self.assertTrue(self.load_source.call_args.kwargs["fresh_published"])
