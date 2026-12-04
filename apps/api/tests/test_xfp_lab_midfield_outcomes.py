from unittest import TestCase

from app.xfp_lab_engine.midfield_outcomes import MIDFIELD_LABELS, MIDFIELD_WEIGHTS, midfield_outcome_effects


def event(kind, **fields):
    return {"event_type": kind, "event_id": "event", "clip_id": "clip", "match_id": "match",
            "actor_id": "midfielder", "outcome": "success"} | fields


def effect(code, score, **fields):
    return {"code": code, "effect_score": score, "event_id": "event", "match_id": "match"} | fields


def pc(before, after, **fields):
    return {"pc_before": before, "pc_after": after, "pc_min_tags": 3,
            "pc_state": "independent_frames", "pc_event_aligned": True} | fields


def scores(row, *effects):
    return {item["code"]: item["effect_score"] for item in midfield_outcome_effects(row, effects)}


class MidfieldOutcomesTest(TestCase):
    def test_axis_weights_sum_to_one_hundred_and_cover_all_outcome_codes(self):
        self.assertEqual(set(MIDFIELD_WEIGHTS), {"MF2", "MF3", "MF5"})
        for weights in MIDFIELD_WEIGHTS.values():
            self.assertEqual(sum(weights.values()), 100)
        self.assertEqual({code for weights in MIDFIELD_WEIGHTS.values() for code in weights if code.startswith("MF_")},
                         set(MIDFIELD_LABELS))

    def test_completed_pass_has_its_own_evidence_without_pc_or_epv(self):
        row = event("Pass")
        effects = midfield_outcome_effects(row, [])
        self.assertEqual(effects, [{
            "match_id": "match", "event_id": "event", "clip_id": "clip", "actor_id": "midfielder",
            "code": "MF_COMPLETE_PASS", "evidence": "MF_COMPLETE_PASS", "effect_score": 59,
            "outcome": "success", "axis_context": [],
        }])
        self.assertEqual(scores(row | {"outcome": None}, effect("P-PASS", 90)), {})
        self.assertEqual(scores(row, effect("G-PASS", 90, event_id="other")), {"MF_COMPLETE_PASS": 59})
        self.assertEqual(scores(row, effect("P-PASS", 90, actor_id="another")), {"MF_COMPLETE_PASS": 59})
        self.assertGreater(scores(row, effect("P-PASS", 75), effect("G-PASS", 92))["MF_COMPLETE_PASS"], 59)

    def test_arrival_pc_only_bonuses_an_explicitly_verified_receiver_and_frame(self):
        row = event("Cross", pass_receiver_verified=True, **pc(.2, .8))
        self.assertGreater(scores(row)["MF_COMPLETE_PASS"], scores(event("Cross"))["MF_COMPLETE_PASS"])
        for fields in ({"pass_receiver_verified": False}, {"pc_state": "shared_frames"},
                       {"pc_event_aligned": False}, {"pc_min_tags": 2}, {"pc_after": -.1}):
            with self.subTest(fields=fields):
                self.assertEqual(scores(row | fields), {"MF_COMPLETE_PASS": 57})

    def test_successful_carries_grade_breakthrough_and_observed_pressure_differently(self):
        self.assertEqual(scores(event("Dribble")), {"MF_KEEP_CARRY": 57, "MF_DRIBBLE_ESCAPE": 57})
        self.assertEqual(scores(event("Breakthrough")), {"MF_KEEP_CARRY": 60, "MF_BREAKTHROUGH_ESCAPE": 61})
        row = event("Dribble", epv_delta=.03, **pc(-.3, .2))
        pressured = scores(row, effect("P-DRIBBLE", 75))["MF_DRIBBLE_ESCAPE"]
        shared = scores(row | {"pc_state": "shared_frames"}, effect("P-DRIBBLE", 75))["MF_DRIBBLE_ESCAPE"]
        plain = scores(row | {"pc_state": "shared_frames", "epv_delta": None}, effect("P-DRIBBLE", 75))["MF_DRIBBLE_ESCAPE"]
        self.assertGreater(pressured, shared)
        self.assertGreater(shared, plain)

    def test_pressure_release_requires_bound_independent_contested_pc_gain(self):
        for kind in ("Pass", "Cross"):
            row = event(kind, **pc(.10, .12))
            with self.subTest(kind=kind):
                self.assertIn("MF_PRESSURE_RELEASE", scores(row))
                for fields in ({"pc_before": .101, "pc_after": .16}, {"pc_after": .119},
                               {"pc_state": "shared_frames"}, {"pc_event_aligned": False},
                               {"pc_min_tags": 2}, {"possession_outcome": "loose_ball"}):
                    self.assertNotIn("MF_PRESSURE_RELEASE", scores(row | fields))

    def test_lost_or_loose_offensive_outcomes_do_not_supply_evidence(self):
        row = event("Dribble", **pc(-.1, .5))
        for fields in ({"outcome": "failure"}, {"provenance": {"tags": ["Success", "Failure"]}},
                       {"possession_outcome": "lost"}, {"possession_outcome": "out"},
                       {"possession_outcome": "opponent_controlled"}, {"possession_outcome": "loose_ball"},
                       {"provenance": {"tags": ["Loose Ball"]}}):
            with self.subTest(fields=fields):
                self.assertEqual(scores(row | fields, effect("P-DRIBBLE", 91)), {})

    def test_defensive_classes_and_grade_of_control_are_kept_separate(self):
        regained = scores(event("Tackle", possession_outcome="team_controlled"), effect("S-TACKLE", 80))
        loose = scores(event("Tackle", possession_outcome="loose_ball"), effect("S-TACKLE", 80))
        self.assertGreater(regained["MF_REGAINED_BALL"], loose["MF_DISRUPT_ATTACK"])
        self.assertIn("MF_REGAINED_BALL", scores(event("Acquisition")))
        for kind in ("Tackle", "Intercept", "Duel", "Clear", "Cutout", "Block"):
            with self.subTest(kind=kind):
                self.assertEqual(set(scores(event(kind))), {"MF_DISRUPT_ATTACK"})
                self.assertEqual(scores(event(kind, outcome="failure"), effect(f"D-{kind.upper()}", 85)), {})
                self.assertEqual(scores(event(kind, possession_outcome="opponent_controlled")), {})
        self.assertEqual(scores(event("Clear", outcome=None)), {})
        self.assertIn("MF_DISRUPT_ATTACK", scores(event("Clear", outcome=None), effect("D-CLEAR", 75)))

    def test_keeper_actions_require_a_scored_defensive_effect_and_press_requires_identity(self):
        for kind, code in (("Catching", "D-CATCH"), ("Punching", "D-PUNCH"), ("Save", "D-SAVE")):
            with self.subTest(kind=kind):
                self.assertEqual(scores(event(kind)), {})
                self.assertIn("MF_DISRUPT_ATTACK", scores(event(kind), effect(code, 75)))
        self.assertEqual(scores(event("Press"), effect("D-PRESS", 90)), {})
        self.assertIn("MF_VERIFIED_PRESS", scores(event("Press", press_actor_verified=True), effect("D-PRESS", 90)))
        self.assertEqual(scores(event("Press", actor_id=None, press_actor_verified=True), effect("D-PRESS", 90)), {})
