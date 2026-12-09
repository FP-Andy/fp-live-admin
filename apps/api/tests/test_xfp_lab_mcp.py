"""Run the native version API and Lab MCP against one isolated database."""

from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import test_match_write_access  # noqa: F401  (isolated DB configuration)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import xfp_lab_api, xfp_lab_mcp, xfp_lab_mcp_auth
from app.auth import COOKIE_NAME
from app.auth_security import fingerprint
from app.models import AdminAccount, AuditLog, AuthSession, User, XfpLabCanonicalRevision, XfpLabMcpPreview, XfpLabRelease, XfpLabVersion
from app.xfp_lab_engine import compare
from app.xfp_lab_engine.catalog import definitions_for_draft
from test_xfp_lab_engine import event, profile


class XfpLabMcpTest(TestCase):
    def setUp(self):
        db = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(db.dispose)
        self.db = db
        for model in (User, AdminAccount, AuthSession, AuditLog, XfpLabVersion, XfpLabMcpPreview,
                      XfpLabRelease, XfpLabCanonicalRevision):
            model.__table__.create(db)
        browser_session = "v2_test_session"
        with Session(db) as session:
            session.add(User(id="andy", name="이용근", role="SUPERADMIN"))
            session.flush()
            session.add(AdminAccount(login="andy", user_id="andy", password_hash="unit-password", active=True))
            session.add(AuthSession(token_hash=fingerprint(browser_session), user_id="andy", role="SUPERADMIN",
                                    credential_version=fingerprint("unit-password"),
                                    expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)))
            session.commit()

        def get_session():
            with Session(db) as session:
                yield session

        app = FastAPI()
        for router in (xfp_lab_api.router, xfp_lab_mcp.router, xfp_lab_mcp_auth.router):
            app.include_router(router)
        app.dependency_overrides[xfp_lab_api.get_db] = get_session
        app.dependency_overrides[xfp_lab_api.get_fetcher] = lambda: lambda targets: {}
        app.dependency_overrides[xfp_lab_api.get_lab_context_fetcher] = lambda: lambda targets: {}
        self.client = TestClient(app, cookies={COOKIE_NAME: browser_session})
        self.addCleanup(self.client.close)
        self.source = {
            "events": [event(epv_delta=.025, pc_delta=.09, start_xy=(30, 30), end_xy=(50, 35))],
            "profiles": [profile()], "requests": [{"requestId": 496, "publishedStatus": "FOUND"}],
            "summary": {"requestCount": 1, "replayEventCount": 1, "profileCount": 1},
        }
        self.load = self.enterContext(patch.object(xfp_lab_mcp, "load_lab_source", return_value=self.source))
        self.enterContext(patch.dict("os.environ", {"FPC_XFP_LAB_SIGNING_KEY": "test-signing-key"}))
        token_response = self.client.post("/api/fpa/xfp-lab/mcp-token", json={})
        self.assertEqual(token_response.status_code, 201, token_response.text)
        self.token = {"Authorization": "Bearer " + token_response.json()["token"]}

    def tool(self, name, arguments=None, expect_error=False):
        response = self.client.post("/api/mcp/xfp-lab", headers=self.token, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertEqual(result["isError"], expect_error, result)
        return result["structuredContent"]

    def test_manual_base_preview_and_save_open_the_exact_settings_in_native_lab(self):
        base_changes = {"actionMeans": {"P-PASS": 72, "S-PASS": 65}, "axisCoveragePilot": True}
        base = self.client.post("/api/fpa/xfp-lab/versions", json={
            "name": "수동 개선본", "scope": "selected", "requestIds": [496], "changes": base_changes,
        }).json()
        self.assertEqual(self.tool("list_xfp_lab_versions")["versions"], [base])
        loaded = self.tool("get_xfp_lab_context", {"versionId": base["id"]})
        self.assertEqual(loaded["version"]["changes"], base_changes)
        preview = self.tool("preview_xfp_lab_draft", {"baseVersionId": base["id"], "axisIds": ["GK1"], "changes": {
            "actionMeans": {"P-PASS": 74},
        }})
        self.load.assert_called_once()
        self.assertEqual(self.load.call_args.args[1], [496])
        self.assertTrue(self.load.call_args.kwargs["fresh_published"])
        self.assertEqual(preview["comparisonPolicy"], "candidate-to-candidate")
        self.assertEqual(preview["requestIds"], [496])
        self.assertEqual(len(preview["snapshotId"]), 64)
        self.assertEqual(self.tool("list_xfp_lab_versions")["versions"], [base])
        after_changes = {"actionMeans": {"P-PASS": 74, "S-PASS": 65}, "axisCoveragePilot": True}
        before = compare(self.source, base_changes)["candidate"]
        after = compare(self.source, after_changes)["candidate"]
        distributions = preview["comparison"]["actions"]["P-PASS"]
        self.assertGreater(distributions["before"]["count"], 0)
        self.assertEqual(distributions["before"]["mean"], before["distributions"]["actions"]["P-PASS"]["mean"])
        self.assertEqual(distributions["after"]["mean"], after["distributions"]["actions"]["P-PASS"]["mean"])
        self.assertGreater(distributions["after"]["mean"], distributions["before"]["mean"])
        self.assertNotIn("density", distributions["after"])
        self.assertEqual(preview["comparison"]["axes"]["GK1"]["before"], preview["comparison"]["axes"]["GK1"]["after"])

        save_args = {"previewId": preview["previewId"], "name": "MCP 패스 검증"}
        saved = self.tool("save_xfp_lab_draft", save_args)
        self.assertFalse(saved["publishedScoresChanged"])
        self.assertEqual(self.tool("save_xfp_lab_draft", save_args), saved)
        saved_id = saved["version"]["id"]
        self.assertEqual(saved["labPath"], f"/admin/fpa/xfp-lab?version={saved_id}")
        self.assertEqual(self.client.get(f"/api/fpa/xfp-lab/versions/{saved_id}").json()["changes"], after_changes)
        self.assertEqual(self.client.get(f"/api/fpa/xfp-lab/versions/{base['id']}").json()["changes"], base_changes)
        with Session(self.db) as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(XfpLabVersion)), 2)

    def test_validation_rejects_unknown_policy_and_wrong_total_before_match_read(self):
        for changes in ({"appScore": 90}, {"axisWeights": {"FW2": {"P-PASS": 80}}}):
            with self.subTest(changes=changes):
                self.tool("preview_xfp_lab_draft", {"requestIds": [496], "changes": changes}, expect_error=True)
        self.tool("preview_xfp_lab_draft", {"requestIds": [496], "scope": "all"}, expect_error=True)
        self.load.assert_not_called()

    def test_midfield_outcome_option_replays_and_reopens_as_a_lab_version(self):
        self.source.update(events=[event(kind="Dribble")], profiles=[profile(position="MF")])
        stored = self.client.post("/api/fpa/xfp-lab/versions", json={
            "name": "이전 소유 설정", "scope": "selected", "requestIds": [496],
            "changes": {"axisWeights": {"MF2": {"P-PASS": 100}}},
        }).json()
        preview = self.tool("preview_xfp_lab_draft", {
            "baseVersionId": stored["id"], "changes": {"midfieldOutcomeEvidence": True},
            "resetOverrides": {"axisWeights": ["MF2"]}, "axisIds": ["MF2", "MF3"],
        })
        self.load.assert_called_once()
        self.assertEqual(preview["settingsDiff"]["midfieldOutcomeEvidence"], {"before": False, "after": True})
        for axis_id in ("MF2", "MF3"):
            result = preview["comparison"]["axes"][axis_id]
            self.assertEqual((result["before"]["observedCount"], result["after"]["observedCount"]), (0, 1))
        saved = self.tool("save_xfp_lab_draft", {"previewId": preview["previewId"], "name": "미드필더 검증"})
        self.assertFalse(saved["publishedScoresChanged"])
        version = self.tool("get_xfp_lab_context", {"versionId": saved["version"]["id"]})["version"]
        self.assertEqual(version["changes"], {"axisWeights": {}, "midfieldOutcomeEvidence": True})

    def test_verified_coverage_preview_and_save_preserve_the_experiment(self):
        preview = self.tool("preview_xfp_lab_draft", {"requestIds": [496],
                            "changes": {"verifiedCoverageEvidence": True}, "axisIds": ["FW3"]})
        self.assertEqual(preview["settingsDiff"]["verifiedCoverageEvidence"], {"before": False, "after": True})
        self.assertFalse(preview["publishedScoresChanged"])
        saved = self.tool("save_xfp_lab_draft", {"previewId": preview["previewId"], "name": "경기 근거 검증"})
        request = self.client.get(f"/api/fpa/xfp-lab/versions/{saved['version']['id']}")
        self.assertEqual(request.json()["changes"], {"verifiedCoverageEvidence": True})

    def test_axis_conditions_can_be_saved_reopened_and_reset_with_mcp(self):
        axis = "FW2"
        conditions = {axis: {"P-PASS": {"enabled": False}}}
        preview = self.tool("preview_xfp_lab_draft", {"requestIds": [496], "changes": {
            "axisConditions": conditions, "gkLongDistributionMinMeters": 20,
        }})
        self.assertEqual(preview["settingsDiff"]["axisConditions"][axis]["after"], conditions[axis])
        self.assertEqual(preview["settingsDiff"]["gkLongDistributionMinMeters"], {"before": None, "after": 20})
        self.assertTrue({"GK4", "GK5"} <= preview["comparison"]["axes"].keys())
        before_after = preview["comparison"]["axes"][axis]
        self.assertEqual((before_after["before"]["observedCount"], before_after["after"]["observedCount"]), (1, 0))
        saved = self.tool("save_xfp_lab_draft", {"previewId": preview["previewId"], "name": "축 반영 조건 검증"})
        version = self.tool("get_xfp_lab_context", {"versionId": saved["version"]["id"]})["version"]
        self.assertEqual(version["changes"]["axisConditions"], conditions)
        self.assertEqual(version["changes"]["gkLongDistributionMinMeters"], 20)
        reset = self.tool("preview_xfp_lab_draft", {
            "baseVersionId": version["id"], "resetOverrides": {"axisConditions": [axis]},
            "changes": {"gkLongDistributionMinMeters": None},
        })
        self.assertEqual(reset["settingsDiff"]["gkLongDistributionMinMeters"], {"before": 20, "after": None})
        before_after = reset["comparison"]["axes"][axis]
        self.assertEqual((before_after["before"]["observedCount"], before_after["after"]["observedCount"]), (0, 1))
        self.assertFalse(reset["publishedScoresChanged"])

    def test_df2_teammate_credit_can_be_saved_partially_changed_and_reset(self):
        setting = "df2TeammateCredit"
        baseline = {"verifiedCoverageEvidence": True}
        self.assertIsNone(definitions_for_draft(baseline)[1][setting])
        base = self.client.post("/api/fpa/xfp-lab/versions", json={
            "name": "기존 버전", "scope": "selected", "requestIds": [496], "changes": baseline,
        }).json()
        preview = self.tool("preview_xfp_lab_draft", {
            "baseVersionId": base["id"], "changes": {setting: {}},
        })
        effective = {"radiusMeters": 10, "maxFactor": 0.9, "minFactor": 0.3, "maxTeammates": 2}
        self.assertEqual(preview["settingsDiff"][setting], {"before": None, "after": effective})
        self.assertIn("DF2", preview["comparison"]["axes"])
        saved = self.tool("save_xfp_lab_draft", {"previewId": preview["previewId"], "name": "협력 수비 검증"})
        context = self.tool("get_xfp_lab_context", {"versionId": saved["version"]["id"], "includeCatalog": True})
        self.assertEqual(context["version"]["changes"][setting], effective)
        self.assertEqual(definitions_for_draft(context["version"]["changes"])[1][setting], effective)
        self.assertEqual(context["catalog"][setting]["defaults"], effective)
        partial = self.tool("preview_xfp_lab_draft", {
            "baseVersionId": saved["version"]["id"], "changes": {setting: {"minFactor": 0.4}},
        })
        self.assertEqual(partial["settingsDiff"][setting]["after"], {**effective, "minFactor": 0.4})
        explicit_radius = self.tool("preview_xfp_lab_draft", {
            "baseVersionId": saved["version"]["id"], "changes": {setting: {"radiusMeters": 8}},
        })
        self.assertEqual(explicit_radius["settingsDiff"][setting]["after"], {**effective, "radiusMeters": 8})
        reset = self.tool("preview_xfp_lab_draft", {
            "baseVersionId": saved["version"]["id"], "changes": {setting: None},
        })
        self.assertEqual(reset["settingsDiff"][setting], {"before": effective, "after": None})
        self.assertIn("DF2", reset["comparison"]["axes"])
        self.assertFalse(reset["publishedScoresChanged"])
        self.assertEqual(self.tool("get_xfp_lab_context", {"versionId": base["id"]})["version"]["changes"], baseline)

    def test_df2_teammate_credit_rejects_invalid_values_before_match_reads(self):
        invalid = ({"radiusMeters": 31}, {"minFactor": 0.8, "maxFactor": 0.5}, {"maxTeammates": 1.5}, {"unknown": 1})
        for setting in invalid:
            with self.subTest(setting=setting):
                self.tool("preview_xfp_lab_draft", {"requestIds": [496], "changes": {
                    "verifiedCoverageEvidence": True, "df2TeammateCredit": setting,
                }}, expect_error=True)
        self.tool("preview_xfp_lab_draft", {"requestIds": [496], "changes": {"df2TeammateCredit": {}}}, expect_error=True)
        self.load.assert_not_called()

    def test_axis_calibration_can_be_saved_partially_changed_and_reset(self):
        setting = "axisCalibration"
        self.assertIsNone(definitions_for_draft({})[1][setting])
        references = {"FW2": {"mean": 64, "stdev": 6, "players": 14},
                      "MF4": {"mean": 70, "stdev": 4, "players": 5}}
        preview = self.tool("preview_xfp_lab_draft", {"requestIds": [496], "changes": {setting: {"references": references}}})
        defaults = {"targetMean": 75, "targetSigma": 8, "maxSpreadMultiplier": 1.5}
        effective = {**defaults, "references": references}
        self.assertEqual(preview["settingsDiff"][setting], {"before": None, "after": effective})
        self.assertTrue(references.keys() <= preview["comparison"]["axes"].keys())
        saved = self.tool("save_xfp_lab_draft", {"previewId": preview["previewId"], "name": "축 점수 보정 실험"})
        version_id = saved["version"]["id"]
        context = self.tool("get_xfp_lab_context", {"versionId": version_id, "includeCatalog": True})
        self.assertEqual(context["version"]["changes"][setting], effective)
        self.assertEqual(context["catalog"][setting]["defaults"], defaults)
        self.assertEqual(context["catalog"][setting]["referenceStatus"], "provisional")
        self.assertTrue(context["catalog"][setting]["supportsPreserveSpread"])
        self.assertEqual(definitions_for_draft(context["version"]["changes"])[1][setting], effective)
        unchanged = self.tool("preview_xfp_lab_draft", {"baseVersionId": version_id})
        self.assertNotIn(setting, unchanged["settingsDiff"])
        self.assertTrue(references.keys() <= unchanged["comparison"]["axes"].keys())
        replacement = {"mean": 61, "stdev": 9, "players": 16, "preserveSpread": True}
        partial = self.tool("preview_xfp_lab_draft", {"baseVersionId": version_id, "changes": {
            setting: {"targetSigma": 9, "references": {"FW2": replacement}},
        }})
        self.assertEqual(partial["settingsDiff"][setting]["after"], {
            **effective, "targetSigma": 9, "references": {**references, "FW2": replacement},
        })
        metadata = partial["comparison"]["axes"]["FW2"]["after"]["calibration"]
        self.assertTrue(metadata["preserveSpread"])
        self.assertEqual(metadata["appliedMultiplier"], 1)
        updated = self.tool("save_xfp_lab_draft", {"previewId": partial["previewId"], "name": "평균만 보정"})
        reopened = self.tool("get_xfp_lab_context", {"versionId": updated["version"]["id"]})
        self.assertEqual(reopened["version"]["changes"][setting]["references"]["FW2"], replacement)
        reset = self.tool("preview_xfp_lab_draft", {"baseVersionId": version_id, "changes": {setting: None}})
        self.assertEqual(reset["settingsDiff"][setting], {"before": effective, "after": None})
        self.assertTrue(references.keys() <= reset["comparison"]["axes"].keys())
        self.assertFalse(reset["publishedScoresChanged"])

    def test_axis_calibration_rejects_invalid_references_before_match_reads(self):
        valid = {"mean": 68, "stdev": 7, "players": 2}
        invalid = ({"targetMean": 91, "references": {"MF4": valid}}, {"references": {}},
                   {"references": {"MF7": valid}}, {"references": {"MF4": {**valid, "stdev": 0}}},
                   {"references": {"MF4": {**valid, "stdev": 26}}}, {"references": {"MF4": {**valid, "players": 1}}},
                   {"references": {"MF4": {**valid, "players": True}}}, {"references": {"MF4": {**valid, "mean": 49}}},
                   {"references": {"MF4": {"mean": 68, "players": 2}}},
                   {"references": {"MF4": {**valid, "preserveSpread": "true"}}})
        for setting in invalid:
            with self.subTest(setting=setting):
                self.tool("preview_xfp_lab_draft", {"requestIds": [496], "changes": {"axisCalibration": setting}},
                          expect_error=True)
                with self.assertRaises(ValueError):
                    definitions_for_draft({"axisCalibration": setting})
        self.load.assert_not_called()

    def test_axis_calibration_summary_retains_compact_unmapped_distribution(self):
        metadata = {"state": "PROVISIONAL_REFERENCE", "referencePlayers": 2, "targetMean": 75}
        summary = xfp_lab_mcp._axis_summary({
            "calibration": metadata, "observed": {"mean": 75, "density": [1]},
            "rawObserved": {"mean": 64, "density": [1]}, "playerCoverage": {"profiledPlayers": 2, "scoredPlayers": 2},
        })
        self.assertEqual(summary["calibration"], metadata)
        self.assertEqual(summary["observed"], {"mean": 75})
        self.assertEqual(summary["rawObserved"], {"mean": 64})

    def test_protocol_discovery_and_reset_are_independent_of_match_io(self):
        list_tools = self.client.post("/api/mcp/xfp-lab", headers=self.token, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/list",
        })
        advertised = {row["name"]: row for row in list_tools.json()["result"]["tools"]}
        self.assertEqual(len(advertised), 5)
        self.assertTrue(advertised["get_xfp_lab_release_manifest"]["annotations"]["readOnlyHint"])
        notification = self.client.post("/api/mcp/xfp-lab", headers=self.token, json={
            "jsonrpc": "2.0", "method": "notifications/initialized",
        })
        self.assertEqual(notification.status_code, 202)
        before = {"axisWeights": {"FW2": {"P-PASS": 100}, "FW4": {"P-DRIBBLE": 100}},
                  "eventDefinitions": {"pass": None}, "axisCoveragePilot": True}
        changed = xfp_lab_mcp._apply_patch(before, {"axisWeights": {"FW2": {"P-CROSS": 100}}},
                                           {"eventDefinitions": ["pass"]})
        self.assertEqual(changed["axisWeights"], {"FW2": {"P-CROSS": 100}, "FW4": {"P-DRIBBLE": 100}})
        self.assertEqual(changed["eventDefinitions"], {})
        self.assertTrue(changed["axisCoveragePilot"])
        self.assertIn("pass", before["eventDefinitions"])
        self.load.assert_not_called()
