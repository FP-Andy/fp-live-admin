"""Same-event evidence for the experimental midfield axis coverage."""

from unittest import TestCase

from app.xfp_lab_engine.axis_coverage import related_axis_evidence


def event(kind, **fields):
    return {"event_type": kind, "event_id": "event", "clip_id": "clip", "match_id": "match",
            "actor_id": "midfielder", "outcome": "success", **fields}


def effects(**scores):
    return [{"event_id": "event", "match_id": "match", "code": code, "effect_score": score}
            for code, score in scores.items()]


def pc(before, after, **fields):
    return {"pc_before": before, "pc_after": after, "pc_min_tags": 3,
            "pc_state": "independent_frames", "pc_event_aligned": True} | fields


class MidfieldCoverageTest(TestCase):
    def test_contested_pc_escape_uses_all_eligible_on_ball_movements(self):
        for kind in ("Pass", "Cross", "Dribble", "Breakthrough"):
            with self.subTest(kind=kind):
                action_scores = effects(**{f"S-{kind.upper()}": 77})
                observed = event(kind, **pc(.08, .14))
                self.assertEqual(related_axis_evidence("MF3", [observed], action_scores),
                                 [("event", "clip", "LOW_CONTROL_PC_GAIN", 77, .55)])
                for changes in ({"pc_state": "shared_frames"}, {"pc_min_tags": 2}, {"pc_event_aligned": False},
                                {"pc_before": .13}, {"pc_after": .09}, {"possession_outcome": "loose"}):
                    self.assertFalse(related_axis_evidence("MF3", [observed | changes], action_scores))

    def test_progressive_carry_is_modest_support_when_pc_is_unknown_or_maintained(self):
        advance = {"attack_direction": "left", "start_xy": [54, 35], "end_xy": [44, 33]}
        for kind in ("Dribble", "Breakthrough"):
            with self.subTest(kind=kind):
                action_scores = effects(**{f"P-{kind.upper()}": 80})
                observed = event(kind, epv_delta=.02, observation=advance)
                expected = [("event", "clip", "PROGRESSIVE_PRESSURE_ESCAPE", 80, .25)]
                self.assertEqual(related_axis_evidence("MF3", [observed], action_scores), expected)
                self.assertEqual(related_axis_evidence("MF3", [observed | pc(.5, .496)], action_scores), expected)
                for changes in (pc(.5, .47), {"outcome": "failure"}, {"possession_outcome": "loose"},
                                {"observation": advance | {"attack_direction": "right"}}):
                    self.assertFalse(related_axis_evidence("MF3", [observed | changes], action_scores))
        plain_pass = event("Pass", epv_delta=.02, observation=advance)
        self.assertFalse(related_axis_evidence("MF3", [plain_pass], effects(**{"P-PASS": 80})))

    def test_low_pc_retained_pass_keeps_existing_rule(self):
        retained = event("Pass", pass_receiver_verified=True, **pc(-.3, -.306))
        self.assertEqual(related_axis_evidence("MF3", [retained], []),
                         [("event", "clip", "PASS_UNDER_PRESSURE", 58, .45)])

    def test_ball_wins_and_loose_ball_disruptions_remain_distinct(self):
        win = event("Intercept", possession_outcome="actor_controlled")
        self.assertEqual(related_axis_evidence("MF5", [win], effects(**{"S-INTERCEPT": 81})),
                         [("event", "clip", "VERIFIED_BALL_WIN", 81, .45)])
        self.assertFalse(related_axis_evidence("MF5", [win | {"possession_outcome": "loose"}],
                                               effects(**{"S-INTERCEPT": 81})))
        cutout = event("Cutout", possession_outcome="loose", opponent_epv_gain_denied=.03)
        self.assertEqual(related_axis_evidence("MF5", [cutout], effects(**{"D-CUTOUT": 70})),
                         [("event", "clip", "LOOSE_BALL_DISRUPTION", 70, .25)])
        clear = event("Clear", possession_outcome="loose", **pc(-.4, -.27, pc_same_point=True))
        self.assertEqual(related_axis_evidence("MF5", [clear], effects(**{"S-CLEAR": 75})),
                         [("event", "clip", "LOOSE_BALL_DISRUPTION", 75, .25)])
        self.assertFalse(related_axis_evidence("MF5", [clear | {"pc_same_point": False}],
                                               effects(**{"S-CLEAR": 75})))
        generic_threat = event("Cutout", opponent_epv_at_stop=.24)
        self.assertFalse(related_axis_evidence("MF5", [generic_threat], effects(**{"D-CUTOUT": 90})))
        block = event("Block", incoming_type="shot", opponent_shot_xg=.2)
        self.assertEqual(related_axis_evidence("MF5", [block], effects(**{"D-BLOCK": 85})),
                         [("event", "clip", "LOOSE_BALL_DISRUPTION", 85, .25)])
        self.assertFalse(related_axis_evidence("MF5", [block | {"legacy_shot_block_xg": True}],
                                               effects(**{"D-BLOCK": 85})))

    def test_pressure_coverage_requires_active_or_measured_central_disruption(self):
        observed = event("Intercept", intervention_x_adj=48, opponent_epv_gain_denied=.03)
        action_scores = effects(**{"D-INTERCEPT": 77})
        self.assertEqual(related_axis_evidence("MF6", [observed], action_scores),
                         [("event", "clip", "MIDFIELD_MEASURED_DISRUPTION", 77, .25)])
        passive = observed | {"intervention_x_adj": 16, "opponent_epv_gain_denied": None}
        self.assertFalse(related_axis_evidence("MF6", [passive], action_scores))
        approaching = passive | {"candidate_axis_context": ["press_sequence"]}
        self.assertEqual(related_axis_evidence("MF6", [approaching], action_scores),
                         [("event", "clip", "ACTIVE_PRESS_RECOVERY", 77, .55)])
        unrelated_shot_block = event("Block", intervention_x_adj=48, incoming_type="shot", opponent_shot_xg=.3)
        self.assertFalse(related_axis_evidence("MF6", [unrelated_shot_block], effects(**{"D-BLOCK": 88})))
