"""Small normalized match fixtures for the isolated Lab stages."""

from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from app.xfp_lab_engine import catalog, compare
from app.xfp_lab_engine.axis_coverage import related_axis_evidence
from app.xfp_lab_engine.axes import FIXED_TOTAL_WEIGHT, OBSERVED_WEIGHT, calculate_radar, load_catalog
from app.xfp_lab_engine.distributions import _distribution
from app.xfp_lab_engine.replay import _role_scores


def event(identifier="pass", kind="Pass", actor="attacker", match="match", **values):
    return {"event_id": identifier, "event_type": kind, "actor_id": actor, "match_id": match,
            "clip_id": "clip", "team": "home", "outcome": "success", **values}


def profile(actor="attacker", match="match", player="verified-player", **values):
    return {"actor_id": actor, "match_id": match, "player_key": player,
            "position": "FW", "lineup_position": "CENTRAL_FORWARD", **values}


class XfpLabEngineTest(TestCase):
    def test_verified_coverage_restores_own_evidence_without_changing_action_scores(self):
        geometry = {"start_xy": [22, 29], "end_xy": [35, 29],
                    "attack_direction": "right", "direction_source": "fpa_row"}
        source = {"events": [
            event("buildout", actor="defender", profile_bound=True, axis_context=["own_half", "own_buildup"],
                  observation=geometry, candidate_coverage_path_verified=True,
                  pass_receiver_verified=True, receiver_actor_id="teammate"),
            event("unverified", actor="unverified", profile_bound=True, axis_context=["own_half", "own_buildup"],
                  observation=geometry, pass_receiver_verified=True, receiver_actor_id="teammate"),
            event("receipt", actor="teammate", profile_bound=True, candidate_coverage_path_verified=True,
                  observation={**geometry, "end_xy": [88, 34]}, chance_tag=False,
                  pass_receiver_verified=True, receiver_actor_id="forward"),
            event("carry", "Dribble", actor="midfielder", profile_bound=True, epv_delta=.035,
                  candidate_axis_context=["attacking_move", "verified_attacking_carry"]),
            event("loose", "Cutout", actor="defender", profile_bound=True, possession_outcome="loose",
                  pc_before=-.3, pc_after=.4, pc_state="independent_frames", pc_event_aligned=True,
                  pc_min_tags=3, pc_same_point=True),
        ], "profiles": [profile("defender", player="d", position="DF"),
                        profile("unverified", player="u", position="DF"),
                        profile("forward", player="f"), profile("midfielder", player="m", position="MF")],
            "published": {"events": [], "profiles": [{"source": "production_request_radar"}]}}
        settings = {"midfieldOutcomeEvidence": True}
        before = compare(source, settings)
        after = compare(source, settings | {"verifiedCoverageEvidence": True})
        self.assertEqual(before["baseline"], after["baseline"])
        self.assertEqual(before["published"], after["published"])
        self.assertEqual(before["candidate"]["distributions"]["actions"], after["candidate"]["distributions"]["actions"])
        self.assertEqual(before["candidate"]["scoredEventCount"], after["candidate"]["scoredEventCount"])

        def counts(result):
            return {(row["actorId"], axis["id"]): axis["evidenceCount"]
                    for row in result["candidate"]["profiles"] for axis in row["axes"]}

        previous, current = counts(before), counts(after)
        for key in (("defender", "DF1"), ("defender", "DF5"), ("forward", "FW3"), ("midfielder", "MF4")):
            self.assertEqual((previous[key], current[key]), (0, 1), key)
        self.assertEqual((previous["defender", "DF2"], current["defender", "DF2"]), (1, 0))
        self.assertEqual(current["unverified", "DF5"], 0)

    def test_verified_coverage_keeps_gates_after_weight_edit(self):
        row = event("run", "Penetration", profile_bound=True, attacking_position_geometry_verified=True,
                    provenance={"tags": ["Off-ball Run", "Success"]},
                    observation={"start_xy": [54, 30], "end_xy": [92, 34], "attack_direction": "right"})
        source = {"events": [row], "profiles": [profile(position="MF")]}
        settings = {"verifiedCoverageEvidence": True,
                    "axisWeights": {"MF4": {"G-SHOT": 90, "OFF_BALL_RUN_POSITION": 10}}}
        self.assertEqual(compare(source, settings)["candidate"]["distributions"]["axes"]["MF4"]["observedCount"], 1)
        with self.assertRaisesRegex(ValueError, "unknown weight key"):
            compare(source, {"axisWeights": settings["axisWeights"]})

    def test_verified_buildout_uses_completed_forward_actions_without_a_zone_gate(self):
        geometry = {"start_xy": [76, 30], "end_xy": [88, 32],
                    "attack_direction": "right", "direction_source": "fpa_row"}
        source = {"events": [
            event("pass", actor="passer", profile_bound=True, observation=geometry,
                  epv_delta=.03, candidate_coverage_path_verified=True,
                  pass_receiver_verified=True, receiver_actor_id="teammate"),
            event("carry", "Dribble", actor="carrier", profile_bound=True, observation=geometry, epv_delta=.045),
            event("conflict", actor="conflict", profile_bound=True, observation=geometry, epv_delta=.035,
                  candidate_coverage_geometry_conflict=True),
            event("lost", actor="lost", profile_bound=True, observation=geometry, epv_delta=.035,
                  possession_outcome="opponent_controlled"),
        ], "profiles": [profile(actor, player=actor, position="DF")
                        for actor in ("passer", "carrier", "conflict", "lost")]}
        original = compare(source)["candidate"]
        revised = compare(source, {"verifiedCoverageEvidence": True})["candidate"]
        self.assertEqual(original["distributions"]["actions"], revised["distributions"]["actions"])
        self.assertEqual(original["distributions"]["axes"]["DF5"]["observedCount"], 0)
        buildout = [next(a for a in p["axes"] if a["id"] == "DF5") for p in revised["profiles"]]
        self.assertEqual([axis["evidenceCount"] for axis in buildout], [1, 1, 0, 0])
        self.assertGreater(buildout[0]["displayScore"], 58)

    def test_midfield_outcomes_use_the_own_event_and_scope_only_three_axes(self):
        source = {
            "events": [event("complete", "Pass", actor="passer"),
                       event("dribble", "Dribble", actor="carrier"),
                       event("cutout", "Cutout", actor="defender", possession_outcome="loose"),
                       event("failed", "Tackle", actor="failed", outcome="failure", opponent_epv_before=.2,
                             opponent_epv_after=.01)],
            "profiles": [profile(actor, player=actor, position="MF")
                         for actor in ("passer", "carrier", "defender", "failed")],
        }
        default = compare(source)
        result = compare(source, {"midfieldOutcomeEvidence": True})
        baseline, candidate = default["candidate"], result["candidate"]
        self.assertEqual(default["baseline"], result["baseline"])
        self.assertEqual(default["published"], result["published"])
        self.assertEqual(baseline["distributions"]["actions"], candidate["distributions"]["actions"])
        self.assertEqual(baseline["scoredEventCount"], candidate["scoredEventCount"])
        self.assertTrue(candidate["midfieldOutcomeEvidence"])
        rows = {row["actorId"]: {axis["id"]: axis for axis in row["axes"]} for row in candidate["profiles"]}
        for player, axis in (("passer", "MF2"), ("carrier", "MF2"), ("carrier", "MF3"), ("defender", "MF5")):
            self.assertEqual(rows[player][axis]["evidenceCount"], 1)
            self.assertIsNotNone(rows[player][axis]["displayScore"])
        self.assertEqual(rows["failed"]["MF5"]["evidenceCount"], 0)
        self.assertIsNone(rows["passer"]["MF3"]["displayScore"])
        for before, after in zip(baseline["profiles"], candidate["profiles"], strict=True):
            for previous, current in zip(before["axes"], after["axes"], strict=True):
                if previous["id"] in {"MF1", "MF4", "MF6"}:
                    self.assertEqual(previous, current)

    def test_midfield_outcome_weights_are_available_only_when_enabled(self):
        supported = {axis["id"]: axis for axis in catalog()["midfieldOutcomeAxes"]}
        self.assertEqual(set(supported), {"MF2", "MF3", "MF5"})
        for axis in supported.values():
            self.assertEqual(sum(axis["weights"].values()), 100)
            self.assertEqual(set(axis["weights"]), set(axis["directWeightReasons"]))
        source = {"events": [event(kind="Dribble")], "profiles": [profile(position="MF")]}
        changes = {"axisWeights": {"MF2": {"S-PASS": 70, "MF_COMPLETE_PASS": 30}}}
        with self.assertRaisesRegex(ValueError, "unknown weight key"):
            compare(source, changes)
        candidate = compare(source, {**changes, "midfieldOutcomeEvidence": True})["candidate"]
        self.assertTrue(candidate["midfieldOutcomeEvidence"])
        self.assertEqual(candidate["distributions"]["axes"]["MF2"]["observedCount"], 0)
        self.assertEqual(candidate["distributions"]["axes"]["MF3"]["observedCount"], 1)

    def test_midfield_experiment_rejects_lost_carry_and_failed_defense_despite_model_scores(self):
        source = {
            "events": [event("carry", "Dribble", actor="carrier", possession_outcome="lost",
                             provenance={"tags": ["Success", "Possession Lost"]}, epv_delta=.03,
                             pc_before=-.30, pc_after=.25, pc_min_tags=3,
                             pc_state="independent_frames", pc_event_aligned=True),
                       event("clear", "Clear", actor="defender", outcome="failure",
                             opponent_epv_before=.2, opponent_epv_after=.01)],
            "profiles": [profile(actor, player=actor, position="MF") for actor in ("carrier", "defender")],
        }
        settings = {"midfieldOutcomeEvidence": True, "axisWeights": {"MF5": {"D-CLEAR": 100}}}
        candidate = compare(source, settings)["candidate"]
        actions = candidate["distributions"]["actions"]
        self.assertEqual(actions["S-DRIBBLE"]["count"], 1)
        self.assertEqual(actions["D-CLEAR"]["count"], 1)
        for axis in ("MF2", "MF3", "MF5"):
            self.assertEqual(candidate["distributions"]["axes"][axis]["observedCount"], 0)

    def test_coverage_pilot_fills_missing_axis_with_capped_related_evidence_only(self):
        source = {"events": [
            event("duel", "Duel", actor="mixed", match="first", opponent_epv_at_stop=.02),
            event("tackle-only", "Tackle", actor="mixed", match="second"),
            event("tackle-weak", "Tackle", actor="related"),
            event("tackle-strong", "Tackle", actor="related"),
            event("tackle-other", "Tackle", actor="related", clip_id="other"),
        ], "profiles": [
            profile("mixed", match="first", player="mixed-player", position="DF"),
            profile("mixed", match="second", player="mixed-player", position="DF"),
            profile("related", player="related-player", position="DF"),
            profile("missing", player="missing-player", position="DF"),
        ]}

        def simulated_rules(axis, events, effects):
            if axis != "DF3":
                return []
            scores = {"tackle-only": 100, "tackle-weak": 70, "tackle-strong": 90, "tackle-other": 54}
            return [(row["event_id"], row["clip_id"], "D-TACKLE", scores[row["event_id"]], 0.5)
                    for row in events if row["event_id"] in scores]

        previous = compare(source)
        with patch("app.xfp_lab_engine.replay.related_axis_evidence", side_effect=simulated_rules):
            result = compare(source, {"axisCoveragePilot": True})
            compact = compare(source, {"axisCoveragePilot": True}, detail_limit=1)
        self.assertEqual(result["baseline"], previous["baseline"])
        updated, original = result["candidate"], previous["candidate"]
        self.assertEqual(updated["events"], original["events"])
        self.assertEqual(updated["benchmark"], original["benchmark"])
        self.assertEqual(updated["profiles"][0], original["profiles"][0])
        self.assertEqual(updated["distributions"]["positions"], original["distributions"]["positions"])
        self.assertEqual([row["ovr"] for row in updated["profiles"]], [row["ovr"] for row in original["profiles"]])
        only, combined, missing = [row["axes"][2] for row in updated["profiles"][1:]]
        self.assertEqual(only["displayScore"], 70)
        self.assertEqual(combined["displayScore"], 61)
        self.assertEqual(combined["relatedEvidenceCount"], 2)
        self.assertEqual({row["eventId"] for row in combined["relatedEvidence"]}, {"tackle-strong", "tackle-other"})
        self.assertEqual(combined["scoreBasis"], "RELATED")
        self.assertEqual(combined["evidenceCount"], 0)
        self.assertTrue(combined["provisional"])
        self.assertFalse(combined["benchmarkEligible"])
        self.assertIsNone(missing["displayScore"])
        stats = updated["distributions"]["axes"]["DF3"]
        self.assertEqual(stats["observed"], original["distributions"]["axes"]["DF3"]["observed"])
        self.assertEqual(stats, compact["candidate"]["distributions"]["axes"]["DF3"])
        self.assertEqual((stats["observedCount"], stats["relatedOnlyCount"], stats["scorableCount"]), (1, 2, 3))
        self.assertEqual(stats["playerCoverage"], {"profiledPlayers": 3, "scoredPlayers": 1, "unscoredPlayers": 2,
                                                   "relatedOnlyPlayers": 1, "scorablePlayers": 2, "remainingUnscoredPlayers": 1})

    def test_coverage_pilot_must_be_explicit_boolean(self):
        source = {"events": [], "profiles": []}
        for invalid in (1, "false", None, {}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "axisCoveragePilot"):
                compare(source, {"axisCoveragePilot": invalid})
        self.assertEqual(compare(source), compare(source, {"axisCoveragePilot": False}))

    def test_catalog_returns_versioned_detached_definitions(self):
        definitions = catalog()
        documented = definitions["events"]
        self.assertTrue(all(row["source"] == "NOTION" for row in documented))
        self.assertEqual([row["id"] for row in documented], [str(i) for i in range(1, 23)])
        self.assertEqual([row["eventType"] for row in definitions["runtimeEvents"]], ["Be Fouled", "Sprint"])
        cutout = next(row for row in documented if row["eventType"] == "Cutout")
        self.assertEqual((cutout["id"], cutout["documentedCode"], cutout["taggingCodes"]), ("9", "w", ["ww"]))
        self.assertEqual([len(definitions[key]) for key in ("actions", "axes", "roles", "valueModels")], [39, 24, 30, 3])
        for row in definitions["axes"] + definitions["roles"]:
            self.assertEqual(sum(row["weights"].values()), 100)
        cutout["tags"].clear()
        self.assertIn("Success", catalog()["events"][8]["tags"])

    def test_drawn_foul_links_to_formal_foul_but_scores_only_for_be_fouled(self):
        definitions = catalog()
        action = next(row for row in definitions["actions"] if row["id"] == "P-BE_FOULED")
        foul = next(row for row in definitions["events"] if row["id"] == action["eventId"])
        self.assertEqual((foul["id"], foul["eventType"], foul["taggingCodes"]), ("20", "Foul", ["f", "ff"]))
        self.assertEqual(foul["actionIds"], [action["id"]])
        self.assertEqual(action["eventType"], "Be Fouled")
        source = {"events": [event("f", "Foul", restart_epv_delta=.015),
                             event("ff", "Be Fouled", restart_epv_delta=.015)], "profiles": [profile()]}
        committed, earned = compare(source)["baseline"]["events"]
        self.assertIsNone(committed["score"])
        self.assertEqual(earned["primary"], "P-BE_FOULED")

    def test_event_definition_changes_are_candidate_only_and_exclude_runtime_aliases(self):
        saved = catalog()["events"][0]
        edited_pass = {key: saved[key] for key in ("name", "eventType", "documentedCode", "tags", "description")}
        edited_pass["name"] = "후보 패스"
        new_event = {"name": "별도 기록", "eventType": "New Observation", "documentedCode": "test",
                     "tags": ["Success"], "description": "초안의 신규 정의"}
        source = {"events": [event("pass", epv_delta=.020), event("foul", "Be Fouled", restart_epv_delta=.015),
                             event("throw", "ThrowIn")], "profiles": [profile()]}
        before = deepcopy(source)
        result = compare(source, {"eventDefinitions": {"1": edited_pass, "20": None, "22": None,
                                                       "draft-new-event": new_event}})
        old, new = result["baseline"], result["candidate"]
        self.assertEqual(old["eventDefinitions"][0]["name"], saved["name"])
        self.assertEqual(new["eventDefinitions"][0]["name"], edited_pass["name"])
        self.assertEqual(new["eventDefinitions"][-1]["id"], "draft-new-event")
        self.assertEqual(new["eventDefinitions"][-1]["actionIds"], [])
        self.assertFalse({"20", "22"} & {row["id"] for row in new["eventDefinitions"]})
        self.assertEqual(old["events"][0]["score"], new["events"][0]["score"])
        self.assertEqual(old["events"][1]["primary"], "P-BE_FOULED")
        self.assertEqual([row["catalogStatus"] for row in new["events"][1:]], ["EXCLUDED_BY_DRAFT"] * 2)
        self.assertTrue(all(row["score"] is None for row in new["events"][1:]))
        self.assertEqual(new["distributions"]["actions"]["P-BE_FOULED"]["count"], 0)
        self.assertEqual(source, before)

    def test_event_definition_rejects_runtime_duplicates_and_fixed_type_changes(self):
        fields = {"name": "테스트", "eventType": "Throw In", "documentedCode": "", "tags": [], "description": ""}
        source = {"events": [], "profiles": []}
        for event_id, invalid in (("draft-conflict", fields), ("10", fields), ("FPC-Sprint", None),
                                  ("draft-duplicate", {**fields, "eventType": "Interception"})):
            with self.subTest(event_id=event_id), self.assertRaises(ValueError):
                compare(source, {"eventDefinitions": {event_id: invalid}})

    def test_event_shows_all_evidenced_models_and_matched_published_value(self):
        passed = event(epv_delta=.020, pc_min_tags=4, pc_before=-.1, pc_after=.2,
                       chance_tag=True, reception_xg=.2, video={"consoleUrl": "/admin/clip"})
        published = {"event_id": "pass", "match_id": "match", "clip_id": "clip", "actor_id": "attacker",
                     "join": "matched", "requestId": 7, "published": {"actionCode": "P2", "xfpScore": 76}}
        source = {"events": [passed], "profiles": [profile()], "published": {"events": [published]}}
        original = deepcopy(source)
        result = compare(source, {"actionMeans": {"P-PASS": 90}})
        old, new = (result[side]["events"][0] for side in ("baseline", "candidate"))
        self.assertEqual({row["modelId"] for row in old["effects"]}, {"PC", "EPV", "xG"})
        self.assertFalse(old["missingEvidence"])
        self.assertEqual(new["primary"], "P-PASS")
        self.assertLessEqual(len(new["secondary"]), 2)
        self.assertEqual(new["published"], published["published"])
        self.assertEqual(new["requestId"], 7)
        self.assertEqual(new["video"], passed["video"])
        new["published"]["xfpScore"] = 10
        new["video"]["consoleUrl"] = "edited"
        self.assertEqual(source, original)

    def test_observed_weight_uses_the_one_scored_action_and_retains_provisional_status(self):
        source = {"events": [event(epv_delta=.015), event("touch", "Touch")], "profiles": [profile()]}
        changes = {"axisWeights": {"FW2": {"P-PASS": 1, "G-PASS": 99}}}
        result = compare(source, changes)["candidate"]
        fixed = compare(source, changes, candidate_axis_aggregation=FIXED_TOTAL_WEIGHT)["candidate"]["profiles"][0]["axes"][1]
        axis = result["profiles"][0]["axes"][1]
        pass_score = result["events"][0]["effects"][0]["score"]
        self.assertEqual(result["axisAggregation"], OBSERVED_WEIGHT)
        self.assertEqual(axis["evidenceCount"], 1)
        self.assertAlmostEqual(axis["coverage"], .01)
        self.assertEqual(axis["directScore"], round(pass_score, 2))
        self.assertEqual(axis["displayScore"], round(pass_score))
        self.assertEqual(fixed["displayScore"], 51)
        self.assertTrue(axis["provisional"])
        self.assertFalse(axis["benchmarkEligible"])
        self.assertIsNone(result["profiles"][0]["axes"][0]["displayScore"])
        self.assertIsNone(result["events"][1]["score"])
        self.assertIn({"modelId": "PC", "reason": "INSUFFICIENT_PC_TAGS"}, result["events"][0]["missingEvidence"])

    def test_observed_weight_keeps_per_action_means_original_coverage_and_one_winner_per_event(self):
        def effect(name, code, score):
            return {"event_id": name, "actor_id": "forward", "match_id": "m", "clip_id": "clip",
                    "code": code, "effect_score": score}

        rows = [effect("a", "P-PASS", 70), effect("b", "P-PASS", 90),
                effect("c", "P-PASS", 98), effect("c", "G-PASS", 83)]
        catalog_axes = load_catalog()
        previous = calculate_radar("FW", rows, catalog_axes, display_confidence=True)[1]
        candidate = calculate_radar("FW", rows, catalog_axes, display_confidence=True, aggregation=OBSERVED_WEIGHT)[1]
        self.assertEqual((previous["direct_score"], candidate["direct_score"]), (66.05, 82.1))
        self.assertEqual((previous["display_score"], candidate["display_score"]), (66, 82))
        for axis in (previous, candidate):
            self.assertEqual((axis["direct_evidence"], axis["direct_coverage"]), (3, .5))
            self.assertEqual(axis["status"], "NEEDS_EVIDENCE")
            self.assertEqual(axis["display_confidence_multiplier"], 1.0)

    def test_weighting_and_new_source_evidence_have_independent_ab_modes(self):
        movement = event("sweep", "Tackle", actor="keeper", opponent_epv_at_stop=.18,
                         candidate_axis_context=["gk_sweep"])
        source = {"events": [movement], "profiles": [profile("keeper", position="GK")]}
        original = deepcopy(source)
        comparison = compare(source)
        legacy = comparison["baseline"]
        evidence_only = compare(source, candidate_axis_aggregation=FIXED_TOTAL_WEIGHT)["candidate"]
        aggregation_only = compare(source, candidate_axis_context=False)["candidate"]
        combined = comparison["candidate"]
        self.assertEqual((legacy["axisAggregation"], legacy["axisEvidenceVersion"]), (FIXED_TOTAL_WEIGHT, "legacy"))
        self.assertEqual((combined["axisAggregation"], combined["axisEvidenceVersion"]), (OBSERVED_WEIGHT, "event-local-v1"))
        def sweep(variant):
            return variant["profiles"][0]["axes"][2]
        self.assertIsNone(sweep(legacy)["displayScore"])
        self.assertIsNone(sweep(aggregation_only)["displayScore"])
        self.assertEqual((sweep(evidence_only)["evidenceCount"], sweep(combined)["evidenceCount"]), (1, 1))
        self.assertEqual(sweep(evidence_only)["coverage"], sweep(combined)["coverage"])
        self.assertGreater(sweep(combined)["displayScore"], sweep(evidence_only)["displayScore"])
        self.assertFalse(sweep(combined)["benchmarkEligible"])
        self.assertEqual(legacy["events"], combined["events"])
        self.assertEqual(source, original)

    def test_attributed_team_press_is_candidate_axis_evidence_only(self):
        team_press = event("team-press", "Press", actor=None, pc_min_tags=4, pc_state="independent_frames",
                           pc_event_aligned=True, press_pc_region_verified=True, press_pc_delta=.12,
                           pc_same_point=False)
        attributed = {**team_press, "actor_id": "midfielder", "candidate_press_attribution": "verified_geometry",
                      "candidate_axis_context": ["verified_individual_press"]}
        source = {"events": [team_press], "candidate_axis_only_events": [attributed],
                  "profiles": [profile("midfielder", position="MF")]}
        comparison = compare(source)
        previous, candidate = (comparison[side] for side in ("baseline", "candidate"))
        self.assertIsNone(previous["profiles"][0]["axes"][5]["displayScore"])
        axis = candidate["profiles"][0]["axes"][5]
        self.assertEqual((axis["evidenceCount"], axis["coverage"], axis["provisional"]), (1, .32, True))
        self.assertEqual(candidate["axisOnlyPressObservationCount"], 1)
        self.assertEqual(candidate["distributions"]["actions"], previous["distributions"]["actions"])
        self.assertEqual(candidate["events"][0]["primary"], previous["events"][0]["primary"])
        self.assertEqual(candidate["events"][0]["axisOnlyEffects"][0]["actionId"], "S-PRESS")
        self.assertEqual(previous["events"][0]["axisOnlyEffects"], [])
        excluded = compare(source, {"eventDefinitions": {"19": None}})["candidate"]
        self.assertEqual(excluded["axisOnlyPressObservationCount"], 0)
        self.assertIsNone(excluded["profiles"][0]["axes"][5]["displayScore"])

    def test_defender_stability_uses_verified_own_half_completion_only_in_candidate(self):
        passed = event(pass_receiver_verified=True, axis_context=["own_half"])
        source = {"events": [passed], "profiles": [profile(position="DF")],
                  "published": {"events": [{"event_id": "pass", "published": {"xfpScore": 73}}]}}
        original = deepcopy(source)
        comparison = compare(source)
        legacy, candidate = (comparison[mode] for mode in ("baseline", "candidate"))
        before = legacy["profiles"][0]["axes"]
        after = candidate["profiles"][0]["axes"]
        self.assertIsNone(before[3]["displayScore"])
        self.assertEqual((after[3]["displayScore"], after[3]["evidenceCount"], after[3]["coverage"]), (58, 1, .4))
        self.assertTrue(after[3]["provisional"])
        self.assertEqual(after[:3] + after[4:], before[:3] + before[4:])
        self.assertEqual(legacy["distributions"]["actions"], candidate["distributions"]["actions"])
        self.assertEqual(legacy["events"][0]["axisOnlyEffects"], [])
        evidence = candidate["events"][0]["axisOnlyEffects"][0]
        self.assertEqual((evidence["actionId"], evidence["modelId"], evidence["raw"]),
                         ("LINK-PASS-COMPLETED", None, None))
        self.assertIsNone(candidate["events"][0]["score"])
        self.assertEqual(comparison["published"], original["published"])
        disabled = compare(source, candidate_axis_context=False)["candidate"]
        self.assertIsNone(disabled["profiles"][0]["axes"][3]["displayScore"])
        removed = compare(source, {"eventDefinitions": {"1": None}})["candidate"]
        self.assertIsNone(removed["profiles"][0]["axes"][3]["displayScore"])
        self.assertEqual(source, original)

    def test_defender_stability_completion_respects_models_and_possession(self):
        pair = {"pc_min_tags": 3, "pc_event_aligned": True, "pc_state": "independent_frames"}
        cases = [
            ("unknown half", {"axis_context": []}, False, 0),
            ("unverified receiver", {"pass_receiver_verified": False}, False, 0),
            ("lost ball", {"possession_outcome": "lost"}, False, 0),
            ("failure", {"outcome": "failure"}, False, 0),
            ("nonpositive end PC", {**pair, "pc_before": -.01, "pc_after": 0}, False, 1),
            ("PC drop beyond tolerance", {**pair, "pc_before": .2, "pc_after": .18}, False, 0),
            ("PC drop at tolerance", {**pair, "pc_before": .2, "pc_after": .19}, True, 1),
            ("valid PC and completion share one slot", {**pair, "pc_before": .2, "pc_after": .31}, True, 1),
        ]
        for name, overrides, present, count in cases:
            with self.subTest(name=name):
                values = {"pass_receiver_verified": True, "axis_context": ["own_half"], **overrides}
                source = {"events": [event(**values)], "profiles": [profile(position="DF")]}
                candidate = compare(source)["candidate"]
                self.assertEqual(bool(candidate["events"][0]["axisOnlyEffects"]), present)
                self.assertEqual(candidate["profiles"][0]["axes"][3]["evidenceCount"], count)

    def test_missing_measurements_are_separated_from_eligible_nonpositive_values(self):
        zero = event("zero", epv_delta=0, pc_before=.1, pc_after=.1, pc_min_tags=3, chance_tag=True, reception_xg=0)
        missing = event("empty", chance_tag=True, pc_min_tags=3)
        neutral_press = event("neutral", "Press", pc_min_tags=4, pc_event_aligned=True,
                              pc_state="independent_frames", press_pc_region_verified=True, press_pc_delta=-.1)
        variants = compare({"events": [zero, missing, neutral_press], "profiles": [profile()]})
        first, absent, press = variants["candidate"]["events"]
        self.assertIsNone(first["score"])
        self.assertEqual({row["reason"] for row in first["missingEvidence"]}, {"NO_POSITIVE_VALUE"})
        self.assertTrue(all(row["reason"] != "NO_POSITIVE_VALUE" for row in absent["missingEvidence"]))
        self.assertIn({"modelId": "PC", "reason": "NO_POSITIVE_VALUE"}, press["missingEvidence"])
        self.assertTrue(all(row["reason"] != "NO_POSITIVE_VALUE"
                            for row in variants["baseline"]["events"][0]["missingEvidence"]
                            if row["modelId"] != "PC"))

    def test_distributions_score_all_rows_and_preserve_the_unobserved_axis_count(self):
        source = {"events": [event("first", epv_delta=.02), event("second", actor="winger", epv_delta=.03)],
                  "profiles": [profile(), profile("winger"), profile("unobserved")]}
        changed = {"actionMeans": {"P-PASS": 75}}
        full = compare(source, changed)
        compact = compare(source, changed, detail_limit=1)
        for name in ("baseline", "candidate"):
            variant = compact[name]
            self.assertTrue(variant["detailLimited"])
            self.assertEqual((variant["eventCount"], variant["scoredEventCount"], variant["profileCount"]), (2, 2, 3))
            self.assertEqual((len(variant["events"]), len(variant["profiles"])), (1, 1))
            self.assertEqual(variant["distributions"], full[name]["distributions"])
            self.assertEqual(variant["evidenceCoverage"], full[name]["evidenceCoverage"])
            distributions = variant["distributions"]
            self.assertEqual(distributions["densityScores"], [50 + i / 2 for i in range(101)])
            self.assertEqual(distributions["densityBandwidth"], 2)
            self.assertEqual(distributions["densityMethod"], "reflected_gaussian")
            fw2 = distributions["axes"]["FW2"]
            self.assertEqual((fw2["observedCount"], fw2["unobservedCount"], fw2["provisionalCount"]), (2, 1, 2))
            self.assertEqual(fw2["withUnobservedAs50"]["count"], 3)
            self.assertLess(fw2["withUnobservedAs50"]["mean"], fw2["observed"]["mean"])
            self.assertGreater(fw2["withUnobservedAs50"]["density"][0], fw2["observed"]["density"][0])
            self.assertEqual(fw2["observed"]["matchCount"], 1)
            position = distributions["positions"]["FW"]
            self.assertEqual((position["playerMatchCount"], position["matchCount"], position["ovrCount"]), (3, 1, 2))
            complete_profiles = full[name]["profiles"]
            self.assertAlmostEqual(position["sixAxisMean"], sum(axis["displayScore"] or 50 for row in complete_profiles
                                                                 for axis in row["axes"]) / 18, places=4)
            self.assertEqual(position["ovrMean"], sum(row["ovr"] for row in complete_profiles if row["ovr"] is not None) / 2)
            self.assertIsNone(distributions["positions"]["GK"]["sixAxisMean"])
        actions = compact["candidate"]["distributions"]["actions"]
        self.assertEqual((actions["P-PASS"]["targetMean"], actions["P-PASS"]["count"]), (75, 2))
        self.assertIsNone(actions["G-SHOT"]["mean"])

    def test_shot_results_keep_all_four_outcomes_and_count_matching_scopes_once(self):
        outcomes = ("blocked", "off_target", "on_target", "goal", "goal")
        match_ids = ("first", "left", "right", "left", "right")
        source = {
            "events": [event(f"shot-{index}", "Shot", match=match_id, outcome=outcome, xg=.08 + index / 100)
                       for index, (match_id, outcome) in enumerate(zip(match_ids, outcomes))],
            "profiles": [],
            "requests": [{"match_id": "left", "fpc_match_id": "fpc-record", "physical_match_key": "match-key"},
                         {"match_id": "right", "fpc_match_id": "fpc-record"}],
        }
        distributions = compare(source, detail_limit=1)["candidate"]["distributions"]
        self.assertEqual(distributions["actionCalibrationBinEdges"], list(range(50, 101, 2)))
        charts = distributions["actions"]["G-SHOT"]
        self.assertEqual((charts["count"], charts["matchCount"]), (5, 2))
        self.assertEqual((len(charts["calibrationBins"]), sum(charts["calibrationBins"])), (25, 5))
        for outcome in set(outcomes):
            item = charts["byOutcome"][outcome]
            self.assertEqual((item["count"], item["matchCount"]), (outcomes.count(outcome), 1))
            self.assertEqual(sum(item["calibrationBins"]), outcomes.count(outcome))
        self.assertEqual(catalog()["benchmark"]["sigma"], 8)

    def test_axis_player_coverage_deduplicates_across_matches_before_detail_limit(self):
        source = {
            "events": [event("first", actor="first", match="a", epv_delta=.02),
                       event("second", actor="second", match="b", epv_delta=.02),
                       event("anonymous", actor="anonymous", match="d", epv_delta=.02)],
            "profiles": [profile("first", "a", "forward"), profile("second", "b", "forward"),
                         profile("quiet", "c", "quiet"), profile("anonymous", "d", None),
                         profile("position-switch", "e", "forward", position="MF")],
        }
        variants = compare(source, detail_limit=0)
        for variant in (variants["baseline"], variants["candidate"]):
            self.assertEqual(variant["profiles"], [])
            axes = variant["distributions"]["axes"]
            self.assertEqual(axes["FW2"]["observedCount"], 3)
            self.assertEqual(axes["FW2"]["playerCoverage"], {"profiledPlayers": 2, "scoredPlayers": 1,
                                                            "unscoredPlayers": 1})
            self.assertEqual(axes["MF6"]["playerCoverage"], {"profiledPlayers": 1, "scoredPlayers": 0,
                                                            "unscoredPlayers": 1})
            self.assertEqual(axes["GK1"]["playerCoverage"], {"profiledPlayers": 0, "scoredPlayers": 0,
                                                            "unscoredPlayers": 0})

    def test_coverage_separates_models_positions_and_qualified_axes_over_the_full_scope(self):
        neutral = event("neutral", epv_delta=.02, pc_min_tags=4, pc_before=-.1, pc_after=-.1,
                        pc_preservation_verified=True, pc_state="independent_frames", pc_event_aligned=True)
        tackle = event("tackle", "Tackle", actor="defender", opponent_epv_drop=.02,
                       opponent_epv_gain_denied=.01, pc_min_tags=4, pc_before=-.1, pc_after=.2,
                       pc_state="independent_frames", pc_event_aligned=True, pc_same_point=True)
        cutout = event("cutout", "Cutout", actor="defender", opponent_epv_at_stop=.025)
        save = event("save", "Save", actor="keeper", xgot=.3)
        regional = event("press", "Press", actor="team", pc_min_tags=4, pc_state="independent_frames",
                         pc_event_aligned=True, press_pc_region_verified=True, press_pc_delta=.11, pc_same_point=False)
        source = {"events": [neutral, tackle, cutout, save, regional], "profiles": [profile(),
                  profile("midfielder", position="MF"), profile("defender", position="DF"),
                  profile("keeper", position="GK")]}
        variant = compare(source, detail_limit=0)["baseline"]
        self.assertEqual(set(variant["distributions"]["axes"]), {f"{p}{i}" for p in ("FW", "MF", "DF", "GK") for i in range(1, 7)})
        coverage = variant["evidenceCoverage"]
        cohorts = coverage["byPosition"]
        for position in ("FW", "MF", "DF", "GK"):
            row = cohorts[position]
            self.assertEqual(row["profileCount"], 1)
            self.assertEqual(row["axisIds"], [f"{position}{i}" for i in range(1, 7)])
            self.assertEqual(row["observedAxisCount"] + row["unobservedAxisCount"], 6)
        self.assertEqual(cohorts["MF"]["unobservedAxisCount"], 6)
        self.assertEqual(cohorts["FW"]["models"]["PC"]["preservedEventCount"], 1)
        self.assertEqual(cohorts["FW"]["models"]["PC"]["scoredEventCount"], 0)
        self.assertEqual(cohorts["DF"]["models"]["EPV"]["scoredEventCount"], 2)
        self.assertEqual(cohorts["DF"]["models"]["EPV"]["basisCounts"], {"opponent_epv_drop": 1,
                         "opponent_epv_at_stop": 1, "opponent_epv_gain_denied": 1})
        self.assertEqual(cohorts["UNASSIGNED"]["models"]["PC"]["scoredEventCount"], 1)
        self.assertEqual(coverage["byEventType"]["Press"]["models"]["PC"]["primaryEventCount"], 1)
        self.assertEqual(cohorts["GK"]["models"]["xG"]["basisCounts"], {"save_xgot": 1})

    def test_shared_pc_and_failed_movement_do_not_score_and_press_needs_verified_region(self):
        pc = {"pc_min_tags": 4, "pc_before": -.2, "pc_after": .3}
        shared = event("shared", epv_delta=.02, pc_state="shared_frames", **pc)
        failed = event("failed", outcome="failure", epv_delta=.02, pc_state="independent_frames", **pc)
        press = event("press", "Press", pc_min_tags=4, pc_state="independent_frames", pc_event_aligned=True,
                      press_pc_region_verified=True, press_pc_delta=.12, pc_same_point=False)
        unaligned = {**press, "event_id": "unaligned", "pc_event_aligned": False}
        source = {"events": [shared, failed, press, unaligned], "profiles": [profile()]}
        result = compare(source)["baseline"]
        self.assertEqual([row["primary"] for row in result["events"]], ["P-PASS", None, "S-PRESS", None])
        self.assertEqual(result["events"][2]["effects"][0]["evidence"], "press_region_control")
        self.assertEqual(result["profiles"][0]["axes"][5]["evidenceCount"], 0)
        passed = result["evidenceCoverage"]["byEventType"]["Pass"]["models"]["PC"]
        self.assertEqual(passed["unscoredReasons"], {"SHARED_FRAME_SOURCE": 1, "OUTCOME_OR_MODEL_INPUT_INELIGIBLE": 1})

    def test_score_bins_and_shape_preserve_boundaries(self):
        chart = _distribution([50, 54.999, 55, 59.999, 100], missing_at_floor=1)
        self.assertEqual(chart["bins"], [3, 2, 0, 0, 0, 0, 0, 0, 0, 1])
        self.assertEqual(chart["median"], 54.9995)
        self.assertEqual((chart["min"], chart["max"]), (50, 100))
        self.assertEqual((_distribution([])["min"], _distribution([])["max"]), (None, None))
        self.assertEqual((_distribution([61.123456])["min"], _distribution([61.123456])["max"]), (61.123456, 61.123456))
        self.assertIsNone(chart["skew"])
        symmetric = _distribution([65, 85] * 10)
        self.assertEqual((symmetric["mean"], symmetric["median"], symmetric["stdev"]), (75, 75, 10))
        self.assertEqual((symmetric["skew"], symmetric["kurtosis"]), (0, 1))

    def test_density_uses_exact_scores_inside_histogram_bins(self):
        lower = _distribution([66, 66])
        upper = _distribution([69, 69])
        self.assertEqual(lower["bins"], upper["bins"])
        for stats, expected_index in ((lower, 32), (upper, 38)):
            points = stats["density"]
            self.assertEqual(points.index(max(points)), expected_index)
            self.assertAlmostEqual(sum((left + right) / 4 for left, right in zip(points, points[1:])), 1, places=6)

    def test_density_reflects_boundaries_and_keeps_empty_samples_empty(self):
        floor = _distribution([], missing_at_floor=3)["density"]
        ceiling = _distribution([100])["density"]
        self.assertEqual(floor, ceiling[::-1])
        self.assertEqual(floor[0], max(floor))
        self.assertAlmostEqual(sum((left + right) / 4 for left, right in zip(floor, floor[1:])), 1, places=6)
        self.assertEqual(_distribution([])["density"], [])

    def test_axis_edit_adds_known_action_and_role_edit_uses_new_weight(self):
        source = {"events": [event(epv_delta=.020)], "profiles": [profile()]}
        central_role = "FW-complete-forward"
        changes = {"axisWeights": {"FW1": {"P-PASS": 100}}, "roleWeights": {central_role: {"FW1": 100}}}
        result = compare(source, changes)
        old, new = (result[side]["profiles"][0] for side in ("baseline", "candidate"))
        self.assertIsNone(old["axes"][0]["displayScore"])
        self.assertGreater(new["axes"][0]["displayScore"], 51)
        self.assertEqual(new["ovrRole"]["id"], central_role)
        self.assertEqual(new["ovr"], new["axes"][0]["displayScore"])

    def test_role_definition_edits_are_candidate_only_and_keep_role_identity(self):
        source = {"events": [event("shot", "Shot", outcome="goal", xg=.15)], "profiles": [profile()]}
        original = compare(source)["baseline"]["profiles"][0]
        original_role = original["representativeRole"]
        role_id = original_role["id"]
        updates = {"name": "  개선본 공격수  ", "description": "  공격수 역할 설명  "}
        result = compare(source, {"roleDefinitions": {role_id: updates}})
        old = result["baseline"]["profiles"][0]
        new = result["candidate"]["profiles"][0]
        self.assertEqual(old, original)
        self.assertEqual((new["representativeRole"]["id"], new["role"]), (role_id, "개선본 공격수"))
        self.assertEqual(new["representativeRole"]["description"], "공격수 역할 설명")
        self.assertEqual((new["axes"], new["ovr"], new["ovrRole"]["id"]), (old["axes"], old["ovr"], old["ovrRole"]["id"]))
        official = next(role for role in result["baseline"]["roleDefinitions"] if role["id"] == role_id)
        candidate = next(role for role in result["candidate"]["roleDefinitions"] if role["id"] == role_id)
        self.assertEqual(candidate, {**official, "name": "개선본 공격수", "description": "공격수 역할 설명"})
        self.assertEqual(next(role for role in catalog()["roles"] if role["id"] == role_id), official)
        for bad in ({"made-up-role": updates}, {role_id: {**updates, "position": "MF"}},
                    {role_id: {**updates, "name": " "}}, {role_id: {**updates, "description": "a" * 1201}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compare(source, {"roleDefinitions": bad})

    def test_draft_rejects_unknown_and_invalid_settings(self):
        source = {"events": [], "profiles": []}
        for change in (None, {}, {"axisWeights": {"FW2": catalog()["axes"][1]["weights"]}}):
            result = compare(source, change, candidate_axis_aggregation=FIXED_TOTAL_WEIGHT, candidate_axis_context=False)
            self.assertEqual(result["baseline"], result["candidate"])
        for change in ({"actionMeans": {"G-SHOT": 74}}, {"actionMeans": {"P-PASS": True}},
                       {"axisWeights": {"FW2": {"P-PASS": 99}}}, {"axisWeights": {"FW2": {"imaginary": 100}}},
                       {"roleWeights": {"FW-complete-forward": {"MF1": 100}}}, {"axisWeight": {}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compare(source, change)

    def test_fw1_orders_shots_and_can_change_means(self):
        shot = event("shot", "Shot", outcome="on_target", xg=.12, xgot=.18)
        source = {"events": [shot], "profiles": [profile()]}
        result = compare(source, {"actionMeans": {"G-SHOT": 69}})
        base, draft = (result[variant]["profiles"][0]["axes"][0] for variant in ("baseline", "candidate"))
        self.assertEqual(base["evidenceCount"], 1)
        self.assertEqual(base["displayScore"], round(base["rawScore"]))
        self.assertEqual(base["displayScore"] - draft["displayScore"], 4)

    def test_benchmark_threshold_counts_stable_players_once(self):
        profiles = [profile(actor=f"actor-{i}", player=f"player-{min(i, 18)}") for i in range(20)]
        shots = [event(f"shot-{i}-{j}", "Shot", actor=f"actor-{i}", outcome="on_target", xg=.1)
                 for i in range(20) for j in range(5)]
        source = {"events": shots, "profiles": profiles}
        first = compare(source)["baseline"]
        self.assertEqual(first["benchmark"]["FW1"], {"qualifiedPlayers": 19, "distinctQualifiedScores": 1,
                                                      "readyToFit": False, "referenceApplied": False})
        self.assertTrue(first["profiles"][0]["axes"][0]["benchmarkEligible"])
        profiles[-1]["player_key"] = "player-19"
        flat = compare(source)["baseline"]["benchmark"]["FW1"]
        self.assertFalse(flat["readyToFit"])
        for shot in shots[-5:]:
            shot["xg"] = .40
        second = compare(source)["baseline"]["benchmark"]["FW1"]
        self.assertEqual(second, {"qualifiedPlayers": 20, "distinctQualifiedScores": 2,
                                  "readyToFit": True, "referenceApplied": False})

    def test_representative_can_differ_from_ovr_and_respects_lineup(self):
        axes = [{"axis_id": "FW1", "direct_score": 68.91, "direct_coverage": .61},
                {"axis_id": "FW2", "direct_score": 62.0, "direct_coverage": .8}]
        roles = [{"id": "A", "name": "A", "position": "FW", "weights": {"FW1": 100},
                  "lineupPositions": ["CENTRAL_FORWARD"]},
                 {"id": "B", "name": "B", "position": "FW", "weights": {"FW2": 100},
                  "lineupPositions": ["WIDE_FORWARD"]}]
        representative, ovr, _ = _role_scores(axes, roles, "FW", None)
        self.assertEqual((representative["id"], ovr["id"]), ("B", "A"))
        representative, ovr, _ = _role_scores(axes, roles, "FW", "CENTRAL_FORWARD")
        self.assertEqual((representative["id"], ovr["id"]), ("A", "A"))

        revised = [{**axes[0], "direct_score": 81, "fixed_total_direct_score": axes[0]["direct_score"]}, axes[1]]
        representative, ovr, _ = _role_scores(revised, roles, "FW", None)
        self.assertEqual((representative["id"], ovr["id"], ovr["ovrScore"]), ("B", "A", 81))

    def test_related_ground_contest_requires_a_same_event_scored_successful_tackle(self):
        tackle = event("tackle", "Tackle", intervention_x_adj=50)
        effect = {"match_id": "match", "event_id": "tackle", "code": "D-TACKLE", "effect_score": 83}
        self.assertEqual(related_axis_evidence("DF3", [tackle], [effect]),
                         [("tackle", "clip", "TACKLE_CONTEST", 83, .55)])
        self.assertEqual(related_axis_evidence("MF6", [tackle], [effect])[0][2], "MIDFIELD_PRESSURE_CHALLENGE")
        self.assertEqual(related_axis_evidence("MF6", [{**tackle, "intervention_x_adj": 10}], [effect]), [])
        for changed in ({"outcome": "failure"}, {"event_type": "Block"}, {"match_id": "different"}):
            self.assertEqual(related_axis_evidence("DF3", [{**tackle, **changed}], [effect]), [])
        self.assertTrue(related_axis_evidence("DF3", [{**tackle, "possession_outcome": "loose_ball"}], [effect]))
        self.assertEqual(related_axis_evidence("MF5", [{**tackle, "possession_outcome": "loose_ball"}], [effect]), [])

    def test_related_off_ball_and_reception_require_the_original_direction_and_recipient(self):
        original = {"attack_direction": "right", "start_xy": [51, 37], "end_xy": [80, 30]}
        run = event("run", "Penetration", observation=original, provenance={"tags": ["Off-ball Run"]})
        candidate = related_axis_evidence("FW3", [run], [])[0]
        self.assertEqual(candidate[:3], ("run", "clip", "OFF_BALL_RUN_POSITION"))
        self.assertEqual(candidate[4], .35)
        self.assertEqual(related_axis_evidence("FW3", [{**run, "observation": {**original, "attack_direction": "left"}}], []), [])
        passed = event("pass", pass_receiver_verified=True, observation=original, epv_delta=.04)
        self.assertEqual(related_axis_evidence("FW3", [passed], []), [])
        reception = {**passed, "coverage_verified_receiver": True}
        self.assertEqual(related_axis_evidence("FW3", [reception], [])[0][2], "ADVANCED_RECEPTION")
        self.assertEqual(related_axis_evidence("MF2", [{**reception, "possession_outcome": "loose_ball"}], []), [])
        self.assertEqual(related_axis_evidence("MF2", [reception], []), [("pass", "clip", "SECURE_RECEPTION", 58, .35)])

    def test_related_pressure_retention_and_caught_save_reject_unproven_or_conflicting_sources(self):
        passed = event("pressure", pass_receiver_verified=True, pc_before=-.17, pc_after=-.17, pc_min_tags=3,
                       pc_state="independent_frames", pc_event_aligned=True)
        self.assertEqual(related_axis_evidence("MF3", [passed], [])[0][2], "PASS_UNDER_PRESSURE")
        self.assertEqual(related_axis_evidence("MF3", [{**passed, "pc_state": "shared_frames"}], []), [])
        self.assertEqual(related_axis_evidence("MF3", [{**passed, "pc_after": -.24}], []), [])
        save = event("save", "Save", provenance={"tags": ["Catch"]})
        effect = {"match_id": "match", "event_id": "save", "code": "D-SAVE", "effect_score": 82}
        self.assertEqual(related_axis_evidence("GK6", [save], [effect]), [("save", "clip", "CAUGHT_SAVE", 82, .55)])
        self.assertEqual(related_axis_evidence("GK6", [{**save, "provenance": {"tags": ["Catch", "Punch"]}}], [effect]), [])
        self.assertEqual(related_axis_evidence("GK2", [save], [effect]), [])
