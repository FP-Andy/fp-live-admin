import unittest

from app.xfp_lab_engine.axis_coverage import related_axis_evidence


class DefenderAxisCoverageTest(unittest.TestCase):
    def test_duelling_credits_tackle_and_cutout_without_a_followup_recovery(self):
        contact = {"match_id": "match", "clip_id": "clip", "actor_id": "defender",
                   "outcome": "success", "possession_outcome": "loose_ball"}
        for kind, code, expected in [("Tackle", "D-TACKLE", ("TACKLE_CONTEST", 80, .55)),
                                     ("Cutout", "D-CUTOUT", ("CUTOUT_CONTEST", 80, .45)),
                                     ("Intercept", "D-INTERCEPT", None), ("Block", "D-BLOCK", None),
                                     ("Clear", "D-CLEAR", None)]:
            with self.subTest(kind=kind):
                event = {**contact, "event_id": kind, "event_type": kind}
                effect = {"match_id": "match", "event_id": kind, "code": code, "effect_score": 80}
                self.assertEqual(related_axis_evidence("DF3", [event], [effect]),
                                 [(kind, "clip", *expected)] if expected else [])
                self.assertEqual(related_axis_evidence("DF3", [{**event, "outcome": "failure"}], [effect]), [])
                self.assertEqual(related_axis_evidence("DF3", [{**event, "provenance": {"tags": ["Lost"]}}], [effect]), [])

    def test_stability_uses_a_defender_intervention_with_own_effect_and_location(self):
        event = {"match_id": "match", "event_id": "intercept", "clip_id": "clip", "actor_id": "defender",
                 "event_type": "Intercept", "outcome": "success", "intervention_x_adj": 26}
        effect = {"match_id": "match", "event_id": "intercept", "code": "D-INTERCEPT", "effect_score": 76}
        away = ("intercept", "clip", "SUCCESSFUL_DEFENSIVE_INTERVENTION", 76, .25)
        home = ("intercept", "clip", "OWN_HALF_SUCCESSFUL_INTERVENTION", 76, .45)
        self.assertEqual(related_axis_evidence("DF4", [event], [effect]), [home, away])
        self.assertEqual(related_axis_evidence("DF4", [{**event, "intervention_x_adj": 80}], [effect]), [away])
        self.assertEqual(related_axis_evidence("DF4", [{**event, "possession_outcome": "loose"}], [effect]), [])
        self.assertEqual(related_axis_evidence("DF4", [event], [{**effect, "event_id": "teammate"}]), [])

    def test_generic_pass_requires_verifiable_recipient_and_no_measured_control_loss(self):
        event = {"match_id": "match", "event_id": "pass", "clip_id": "clip", "actor_id": "defender",
                 "event_type": "Pass", "outcome": "success", "pass_receiver_verified": True,
                 "receiver_actor_id": "teammate"}
        for axis, expected in [("DF4", "STABLE_COMPLETED_PASS"), ("DF5", "DEFENDER_COMPLETED_LINK")]:
            with self.subTest(axis=axis):
                self.assertEqual(related_axis_evidence(axis, [event], []), [("pass", "clip", expected, 58, .25)])
                self.assertEqual(related_axis_evidence(axis, [{**event, "receiver_actor_id": "defender"}], []), [])
                self.assertEqual(related_axis_evidence(axis, [{**event, "receiver_actor_id": None}], []), [])
                self.assertEqual(related_axis_evidence(axis, [{**event, "pass_receiver_verified": False}], []), [])
                self.assertEqual(related_axis_evidence(axis, [{**event, "pc_min_tags": 4, "pc_delta": -.15}], []), [])

    def test_buildup_prioritizes_verified_directional_progression_over_generic_pass(self):
        event = {"match_id": "match", "event_id": "pass", "clip_id": "clip", "actor_id": "defender",
                 "event_type": "Pass", "outcome": "success", "axis_context": ["own_buildup"],
                 "pass_receiver_verified": True, "receiver_actor_id": "teammate", "epv_delta": .02,
                 "observation": {"attack_direction": "left", "start_xy": [80, 30], "end_xy": [55, 32]}}
        effect = {"match_id": "match", "event_id": "pass", "code": "P-PASS", "effect_score": 74}
        self.assertEqual(related_axis_evidence("DF5", [event], [effect]),
                         [("pass", "clip", "SAFE_BUILDOUT_PASS", 58, .35),
                          ("pass", "clip", "PROGRESSIVE_DEFENDER_DELIVERY", 74, .35),
                          ("pass", "clip", "DEFENDER_COMPLETED_LINK", 58, .25)])
        wrong_direction = {**event, "observation": {**event["observation"], "attack_direction": "right"}}
        self.assertFalse(any(row[2] == "PROGRESSIVE_DEFENDER_DELIVERY" for row in
                             related_axis_evidence("DF5", [wrong_direction], [effect])))
