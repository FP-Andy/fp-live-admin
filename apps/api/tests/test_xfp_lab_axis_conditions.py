from unittest import TestCase

from app.xfp_lab_engine import compare
from app.xfp_lab_engine.axis_coverage import related_axis_evidence


VERIFIED = {"verifiedCoverageEvidence": True}


def observation(start, end, *, left=False):
    return {"start_xy": (start, 30), "end_xy": (end, 30),
            "attack_direction": "left" if left else "right", "direction_source": "fpa_row"}


def event(identifier, actor, **fields):
    return {"event_id": identifier, "actor_id": actor, "match_id": "match", "clip_id": "clip",
            "team": "home", "event_type": "Pass", "outcome": "success", "profile_bound": True, **fields}


def profile(actor, position):
    return {"actor_id": actor, "position": position, "match_id": "match", "player_key": actor}


def counts(result, axis_id):
    return {p["actorId"]: axis["evidenceCount"] for p in result["candidate"]["profiles"]
            for axis in p["axes"] if axis["id"] == axis_id}


class XfpLabAxisConditionsTests(TestCase):
    def test_df5_region_can_be_edited_and_removed_without_changing_actions(self):
        source = {"events": [
            event("right", "right", epv_delta=.02, observation=observation(70, 85)),
            event("left", "left", epv_delta=.02, observation=observation(35, 20, left=True)),
            event("deep", "deep", epv_delta=.02, observation=observation(35, 50)),
            event("completed", "completed", observation=observation(82, 81), candidate_coverage_path_verified=True,
                  receiver_actor_id="next", pass_receiver_verified=True),
        ], "profiles": [profile(actor, "DF") for actor in ("right", "left", "deep", "completed")]}
        regional = {code: {"startX": [None, 52.5]} for code in ("P-PASS", "DF5_BUILDOUT_LINK")}
        baseline = compare(source, VERIFIED)
        draft = compare(source, VERIFIED | {"axisConditions": {"DF5": regional}})
        cleared = compare(source, VERIFIED | {"axisConditions": {"DF5": {}}})
        self.assertEqual(counts(baseline, "DF5"), {"right": 1, "left": 1, "deep": 1, "completed": 1})
        self.assertEqual(counts(draft, "DF5"), {"right": 0, "left": 0, "deep": 1, "completed": 0})
        self.assertEqual(counts(cleared, "DF5"), counts(baseline, "DF5"))
        self.assertEqual(baseline["baseline"], draft["baseline"])
        self.assertEqual(baseline["candidate"]["distributions"]["actions"], draft["candidate"]["distributions"]["actions"])
        for axis_id, distribution in baseline["candidate"]["distributions"]["axes"].items():
            if axis_id != "DF5":
                self.assertEqual(distribution, draft["candidate"]["distributions"]["axes"][axis_id])

    def test_zero_pc_meets_a_neutral_filter_but_unverified_pc_does_not(self):
        pc = {"pc_before": .25, "pc_after": .25, "pc_min_tags": 4, "pc_event_aligned": True}
        source = {"events": [
            event("neutral", "neutral", epv_delta=.02, observation=observation(30, 40),
                  pc_state="independent_frames", **pc),
            event("shared", "shared", epv_delta=.02, observation=observation(30, 40), pc_state="shared_frames", **pc),
        ], "profiles": [profile(actor, "DF") for actor in ("neutral", "shared")]}
        result = compare(source, VERIFIED | {"axisConditions": {"DF5": {"P-PASS": {"pcDelta": [0, None]}}}})
        self.assertEqual(counts(result, "DF5"), {"neutral": 1, "shared": 0})

    def test_condition_uses_source_pass_for_receiving_effect(self):
        source = {"events": [
            event("link", "sender", epv_delta=.022, pass_receiver_verified=True, receiver_actor_id="forward",
                  candidate_coverage_path_verified=True, observation=observation(60, 88)),
        ], "profiles": [profile("forward", "FW")]}
        checked = compare(source, VERIFIED | {"axisConditions": {"FW3": {
            "RECEPTION_POSITION": {"startX": [50, 70], "endX": [85, None], "requireReceiver": True,
                                   "requireRetention": True, "outcome": "success", "distanceM": [25, 30]},
        }}})
        excluded = compare(source, VERIFIED | {"axisConditions": {"FW3": {"RECEPTION_POSITION": {"enabled": False}}}})
        self.assertEqual(counts(checked, "FW3"), {"forward": 1})
        self.assertEqual(counts(excluded, "FW3"), {"forward": 0})

    def test_shot_conditions_survive_the_finishing_replay(self):
        source = {"events": [event("shot", "forward", event_type="Shot", outcome="goal", xg=.12)],
                  "profiles": [profile("forward", "FW")]}
        at_limit = compare(source, {"axisConditions": {"FW1": {"G-SHOT": {"xg": [.12, .12], "outcome": "goal"}}}})
        excluded = compare(source, {"axisConditions": {"FW1": {"G-SHOT": {"xg": [.13, None]}}}})
        self.assertEqual(counts(at_limit, "FW1"), {"forward": 1})
        self.assertEqual(counts(excluded, "FW1"), {"forward": 0})

    def test_conditions_validate_against_active_weights_and_bounded_fields(self):
        source = {"events": [], "profiles": []}
        for condition in ({"startX": [-.1, None]}, {"distanceM": [60, 40]}, {"pcDelta": [None, None]},
                          {"xg": [False, 1]}, {"enabled": "false"}, {"outcome": "press"}, {"exec": "anything"}):
            with self.subTest(condition=condition), self.assertRaises(ValueError):
                compare(source, {"axisConditions": {"DF5": {"P-PASS": condition}}})
        for code in ("G-SHOT", "DF5_BUILDOUT_LINK"):
            with self.assertRaisesRegex(ValueError, "직접 반영"):
                compare(source, {"axisConditions": {"DF5": {code: {"enabled": False}}}})

    def test_additional_condition_cannot_bypass_existing_evidence_gate(self):
        source = {"events": [event("pass", "defender", epv_delta=.022, observation=observation(70, 80))],
                  "profiles": [profile("defender", "DF")]}
        result = compare(source, {"axisConditions": {"DF5": {"P-PASS": {"startX": [65, 75]}}}})
        self.assertEqual(counts(result, "DF5"), {"defender": 0})
        overridden = compare(source, {"axisConditions": {
            "DF5": {"P-PASS": {"useDefaultGate": False, "startX": [65, 75]}},
        }})
        self.assertEqual(counts(overridden, "DF5"), {"defender": 1})

    def test_keeper_position_keeps_box_interventions_and_excludes_goals_conceded(self):
        source = {"events": [
            event("clearance", "keeper", event_type="Clear", intervention_x_adj=15, intervention_y=34,
                  opponent_epv_at_stop=.05),
            event("goal", "conceded", event_type="Save", xgot=.6, provenance={"tags": ["Goal conceded"]}),
            event("shot", "scorer", event_type="Shot", outcome="goal", xg=.12),
        ], "profiles": [profile(actor, "GK") for actor in ("keeper", "conceded", "scorer")]}
        draft = VERIFIED | {"axisWeights": {"GK3": {"D-CLEAR": 30, "D-SAVE": 40, "G-SHOT": 30}},
                            "axisConditions": {"GK3": {
                                "D-CLEAR": {"useDefaultGate": False, "excludeGoalsConceded": True},
                                "D-SAVE": {"excludeGoalsConceded": True},
                                "G-SHOT": {"excludeGoalsConceded": True},
                            }}}
        result = compare(source, draft)
        self.assertEqual(counts(result, "GK3"), {"keeper": 1, "conceded": 0, "scorer": 1})
        self.assertEqual(counts(result, "GK1")["conceded"], 1)

    def test_keeper_build_up_includes_long_passes_and_long_distance_is_inclusive(self):
        linked = {"candidate_coverage_path_verified": True, "pass_receiver_verified": True,
                  "receiver_actor_id": "teammate"}
        source = {"events": [
            event("short", "short", pass_distance_m=19.9, observation=observation(10, 29.9), **linked),
            event("boundary", "boundary", pass_distance_m=20, observation=observation(10, 30), **linked),
            event("long", "long", epv_delta=.02, pass_distance_m=40, observation=observation(15, 55)),
        ], "profiles": [profile(actor, "GK") for actor in ("short", "boundary", "long")]}
        draft = VERIFIED | {"gkLongDistributionMinMeters": 20,
                            "axisWeights": {"GK4": {"P-PASS": 75, "GK4_COMPLETED_PASS": 25}},
                            "axisConditions": {"GK4": {"P-PASS": {"useDefaultGate": False}}}}
        result = compare(source, draft)
        self.assertEqual(counts(result, "GK4"), {"short": 1, "boundary": 1, "long": 1})
        self.assertEqual(counts(result, "GK5"), {"short": 0, "boundary": 1, "long": 1})
        reset = compare(source, {key: value for key, value in draft.items() if key != "gkLongDistributionMinMeters"})
        self.assertEqual(counts(reset, "GK5"), {"short": 0, "boundary": 0, "long": 1})
        related_pass = {**source["events"][1], "axis_context": ["own_buildup"]}
        self.assertTrue(related_axis_evidence("GK4", [related_pass], []))
        self.assertFalse(related_axis_evidence("GK4", [related_pass], [], long_distribution_min=20))
        self.assertTrue(related_axis_evidence("GK5", [related_pass], [], long_distribution_min=20))
        for distance in (0, 106, True, "20"):
            with self.subTest(distance=distance), self.assertRaises(ValueError):
                compare(source, VERIFIED | {"gkLongDistributionMinMeters": distance})
