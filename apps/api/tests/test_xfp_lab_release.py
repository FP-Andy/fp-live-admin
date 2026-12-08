"""Prove release handoff is immutable and available through the real MCP route."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import test_xfp_lab_mcp as mcp_helpers

from app import xfp_lab_release_api
class XfpLabReleaseTest(TestCase):
    def setUp(self):
        local = mcp_helpers.XfpLabMcpTest()
        local.setUp()
        self.addCleanup(local.doCleanups)
        self.local = local
        self.client = local.client
        self.client.app.include_router(xfp_lab_release_api.router)
        self.load = self.enterContext(patch.object(xfp_lab_release_api, "load_lab_source", return_value=local.source))
        self.enterContext(patch.dict("os.environ", {"FPC_RELEASE_SHA": "a" * 40}))
        self.settings = {
            "name": "동일 표본 검증", "scope": "selected", "requestIds": [496],
            "changes": {"actionMeans": {"P-PASS": 74}, "axisWeights": {"FW2": {"P-PASS": 90, "D-INTERCEPT": 10}},
                        "verifiedCoverageEvidence": True},
        }
        version = self.client.post("/api/fpa/xfp-lab/versions", json=self.settings)
        self.assertEqual(version.status_code, 201, version.text)
        self.version_id = version.json()["id"]
        self.route = f"/api/fpa/xfp-lab/versions/{self.version_id}/release"

    def test_developers_can_read_the_exact_config_and_expected_output_after_preparation(self):
        self.assertEqual(self.client.get(self.route).status_code, 404)
        self.local.tool("get_xfp_lab_release_manifest", {"versionId": self.version_id}, expect_error=True)
        self.load.assert_not_called()
        release = self.client.post(self.route, json={})
        self.assertEqual(release.status_code, 200, release.text)
        self.assertEqual(release.headers["cache-control"], "no-store")
        summary = release.json()
        self.assertFalse(summary["isCanonical"])
        self.assertEqual(summary["canonicalRevision"], 0)
        self.assertEqual(summary["changes"], self.settings["changes"])
        self.assertEqual(summary["verification"]["baselineRevision"], 0)
        self.assertEqual(summary["verification"]["requestIds"], [496])
        self.assertEqual(summary["engine"]["commit"], "a" * 40)
        self.assertEqual(len(summary["engine"]["fingerprint"]), 64)
        self.assertEqual(len(summary["policyHash"]), 64)
        self.assertNotIn("expected", summary["verification"])
        self.load.assert_called_once()

        policy = self.local.tool("get_xfp_lab_release_manifest", {"versionId": self.version_id, "section": "policy"})
        self.assertEqual(policy["policyHash"], summary["policyHash"])
        config = policy["enginePolicy"]["definitions"]["action"]
        self.assertEqual(config["means"]["P-PASS"], 74)
        self.assertIn("S-PASS", config["means"])
        self.assertTrue(policy["enginePolicy"]["runtime"]["verifiedCoverageEvidence"])
        observed = self.local.tool("get_xfp_lab_release_manifest", {
            "versionId": self.version_id, "section": "verification",
        })["verification"]["expected"]
        self.assertEqual(observed["baseline"]["axisAggregation"], "fixed-total-weight")
        self.assertEqual(observed["candidate"]["axisAggregation"], "observed-weight")
        self.assertGreater(observed["candidate"]["actions"]["P-PASS"]["count"], 0)
        self.assertEqual(len(observed["candidate"]["axes"]), 24)
        self.assertNotIn("label", observed["candidate"]["profiles"][0])
        self.assertNotIn("video", observed["candidate"]["events"][0])

        self.load.return_value = deepcopy(self.local.source)
        self.load.return_value["events"][0]["epv_delta"] = 0
        self.assertEqual(self.client.post(self.route, json={"requestIds": [123]}).json(), summary)
        self.assertEqual(self.client.get(self.route).json(), summary)
        self.load.assert_called_once()
        self.assertEqual(self.client.get(f"/api/fpa/xfp-lab/versions/{self.version_id}").json()["changes"],
                         self.settings["changes"])
        activated = self.client.put("/api/fpa/xfp-lab/canonical", json={"versionId": self.version_id, "expectedRevision": 0})
        self.assertEqual(activated.status_code, 200, activated.text)
        self.assertTrue(self.client.get(self.route).json()["isCanonical"])
        pass_action = next(action for action in activated.json()["catalog"]["actions"] if action["id"] == "P-PASS")
        self.assertEqual(pass_action["targetMean"], 74)
        axis = next(axis for axis in activated.json()["catalog"]["axes"] if axis["id"] == "FW2")
        self.assertEqual(axis["weights"]["D-INTERCEPT"], 10)
        self.assertTrue(axis["directWeightReasons"]["D-INTERCEPT"]["reason"])
        next_draft = self.local.tool("preview_xfp_lab_draft", {"changes": {"actionMeans": {"P-PASS": 75}}})
        self.assertEqual(next_draft["baseVersionId"], self.version_id)
        self.assertEqual(next_draft["requestIds"], [496])
        self.assertFalse(next_draft["publishedScoresChanged"])

    def test_bad_or_empty_sample_cannot_pin_a_release(self):
        self.assertEqual(self.client.post(self.route, json={"requestIds": [True]}).status_code, 422)
        self.load.assert_not_called()
        self.load.return_value = {**self.local.source, "profiles": []}
        self.assertEqual(self.client.post(self.route, json={}).status_code, 409)
        self.assertEqual(self.client.get(self.route).status_code, 404)
