"""Exercise pinned Lab replay and canonical revision transactions on isolated data."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

import test_match_write_access  # noqa: F401  (isolated DB configuration)
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import xfp_lab_api as api, xfp_lab_canonical as canonical, xfp_lab_release_artifact
from app.auth import require_session_user
from app.models import AuditLog, User, XfpLabCanonicalRevision, XfpLabRelease, XfpLabVersion
from app.xfp_lab_engine import catalog, compare
from app.xfp_lab_engine import replay
from app.xfp_lab_engine.replay import compare_drafts
from test_xfp_lab_engine import event, profile


ROUTE = "/api/fpa/xfp-lab/canonical"


class XfpLabCanonicalTest(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.db = create_engine(f"sqlite:///{Path(directory) / 'canonical.sqlite'}")
        self.addCleanup(self.db.dispose)
        for model in (User, AuditLog, XfpLabVersion, XfpLabRelease, XfpLabCanonicalRevision):
            model.__table__.create(self.db)
        self.user = User(id="admin", name="Admin", role="SUPERADMIN")
        with Session(self.db) as db:
            db.add(self.user)
            db.commit()
            db.refresh(self.user)

        def session():
            with Session(self.db) as db:
                yield db

        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides.update({
            api.get_db: session, require_session_user: lambda: self.user,
            api.get_fetcher: lambda: lambda _: {}, api.get_lab_context_fetcher: lambda: lambda _: {},
        })
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch.dict("os.environ", {"FPC_XFP_LAB_SIGNING_KEY": "canonical-test-only"}))
        self.source = {"events": [event(epv_delta=0.03), event("shot", "Shot", xg=0.2, outcome="on_target")],
                       "profiles": [profile()], "published": {"events": [], "profiles": []}}

    def seed_version(self, name, changes, *, pinned=True):
        with Session(self.db) as db:
            row = api.new_version(name, self.user, catalog(), {"scope": "selected", "requestIds": [496], "changes": changes})
            db.add(row)
            db.flush()
            version_id = row.id
            if pinned:
                artifact = xfp_lab_release_artifact.build_release_artifact(changes, {}, compare(self.source, changes))
                db.add(XfpLabRelease(version_id=version_id, artifact=artifact))
            db.commit()
        return version_id

    def select_version(self, version_id, revision):
        return self.client.put(ROUTE, json={"versionId": version_id, "expectedRevision": revision})

    def test_canonical_history_is_audited_and_rolls_back_to_prior_release_or_builtin(self):
        self.assertEqual(self.client.get(ROUTE).json(), {
            "revision": 0, "versionId": None, "version": None, "catalog": None, "previousVersionId": None,
        })
        unpinned = self.seed_version("Unpinned", {}, pinned=False)
        first = self.seed_version("Forward baseline", {"actionMeans": {"P-PASS": 77}})
        second = self.seed_version("Second baseline", {})
        self.assertEqual(self.select_version(second + 1, 0).status_code, 404)
        self.assertEqual(self.select_version(unpinned, 0).status_code, 409)
        response = self.select_version(first, 0)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["version"]["changes"], {"actionMeans": {"P-PASS": 77}})
        self.assertEqual(next(row for row in response.json()["catalog"]["actions"] if row["id"] == "P-PASS")["targetMean"], 77)
        self.assertEqual(self.select_version(first, 1).json(), response.json())
        self.assertEqual(self.select_version(second, 0).status_code, 409)
        self.assertEqual(self.select_version(second, 1).json()["previousVersionId"], first)
        self.assertEqual(self.select_version(first, 2).json()["previousVersionId"], second)
        reset = self.select_version(None, 3).json()
        self.assertEqual(reset, {"revision": 4, "versionId": None, "version": None,
                                 "catalog": None, "previousVersionId": first})
        with Session(self.db) as db:
            self.assertEqual([row.version_id for row in db.scalars(select(XfpLabCanonicalRevision).order_by(
                XfpLabCanonicalRevision.revision))], [first, second, first, None])
            audit = list(db.scalars(select(AuditLog).order_by(AuditLog.target_id)))
            self.assertEqual([row.details["revision"] for row in audit], [1, 2, 3, 4])
            self.assertTrue(all(row.action == "XFP_LAB_CANONICAL_CHANGED" for row in audit))

    def test_browser_replay_matches_frozen_candidate_and_stale_version_can_be_cleared(self):
        current_catalog = catalog()
        shot_id = next(row["id"] for row in current_catalog["events"] if row["eventType"] == "Shot")
        forward_role = next(row["id"] for row in current_catalog["roles"] if row["position"] == "FW")
        role = {"name": "Pinned attacking role", "description": "A label from the pinned role definition."}
        changes = {"actionMeans": {"P-PASS": 78}, "axisWeights": {"FW2": {"P-PASS": 100}},
                   "eventDefinitions": {shot_id: None}, "verifiedCoverageEvidence": True,
                   "midfieldOutcomeEvidence": True, "axisCoveragePilot": True,
                   "roleDefinitions": {forward_role: role},
                   "axisCalibration": {"references": {"FW2": {"mean": 66, "stdev": 8, "players": 8}}}}
        version_id = self.seed_version("Promoted", changes)
        self.assertEqual(self.select_version(version_id, 0).status_code, 200)
        snapshot = api._snapshot_id(self.source)
        body = {"snapshot_id": snapshot, "snapshot_signature": api._signature(api._signing_key(), self.user.id, snapshot),
                "snapshot": self.source}
        response = self.client.post("/api/fpa/xfp-lab/replay", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        actual = response.json()
        self.assertEqual((actual["canonicalVersionId"], actual["canonicalRevision"]), (version_id, 1))
        self.assertEqual(actual["baseline"], compare(self.source, changes)["candidate"])
        self.assertEqual(actual["baseline"]["scoredEventCount"], 1)
        self.assertEqual(next(row for row in actual["baseline"]["roleDefinitions"] if row["id"] == forward_role)["name"], role["name"])
        self.assertEqual(actual["candidate"], compare(self.source)["candidate"])
        self.assertEqual(actual["published"], self.source["published"])
        original, _ = compare_drafts(self.source, changes, changes, detail_limit=1)
        self.assertEqual(len(original["events"]), 1)
        self.assertEqual(original["distributions"], actual["baseline"]["distributions"])

        live_catalog = deepcopy(current_catalog)
        live_catalog["benchmark"]["mean"] = 81
        with patch.object(replay, "catalog", return_value=live_catalog):
            shifted = self.client.post("/api/fpa/xfp-lab/replay", json=body).json()
        self.assertEqual(shifted["baseline"]["distributions"]["axes"]["FW1"]["targetMean"], current_catalog["benchmark"]["mean"])
        self.assertEqual(shifted["candidate"]["distributions"]["axes"]["FW1"]["targetMean"], 81)

        with patch.object(xfp_lab_release_artifact, "engine_fingerprint", return_value="new-engine"):
            self.assertEqual(self.client.post("/api/fpa/xfp-lab/replay", json=body).status_code, 409)
            self.assertEqual(self.client.get(ROUTE).json()["versionId"], version_id)
            self.assertEqual(self.select_version(None, 1).status_code, 200)
            restored = self.client.post("/api/fpa/xfp-lab/replay", json=body)
            self.assertEqual(restored.status_code, 200, restored.text)
            self.assertEqual(restored.json()["baseline"], compare(self.source)["baseline"])
            self.assertEqual(self.select_version(version_id, 2).status_code, 409)

    def test_concurrent_initial_promotions_commit_only_one_transition(self):
        versions = [self.seed_version(f"Rival {number}", {}) for number in range(2)]
        barrier = Barrier(2, timeout=5)
        read = canonical.current_canonical

        def wait_at_initial_read(db):
            revision = read(db)
            if revision is None:
                barrier.wait()
            return revision

        def promote(version_id):
            with Session(self.db) as db:
                try:
                    return canonical.promote_canonical(db, self.user, version_id=version_id, expected_revision=0).revision
                except HTTPException as error:
                    return error.status_code

        with patch.object(canonical, "current_canonical", side_effect=wait_at_initial_read), ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(promote, versions)), [1, 409])
        with Session(self.db) as db:
            self.assertIn(read(db).version_id, versions)
            self.assertEqual(len(list(db.scalars(select(XfpLabCanonicalRevision)))), 1)
            self.assertEqual(len(list(db.scalars(select(AuditLog)))), 1)
