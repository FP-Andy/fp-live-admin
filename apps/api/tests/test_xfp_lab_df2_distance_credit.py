import unittest

from app.xfp_lab_engine.verified_coverage import cooperating_defenders


class Df2DistanceCreditTest(unittest.TestCase):
    def setUp(self):
        self.event = {
            "event_id": "clear", "match_id": "match", "clip_id": "clip", "actor_id": "A",
            "outcome": "success", "profile_bound": True, "candidate_cooperative_defenders": ["B"],
            "candidate_df2_teammate_distances": [
                {"actor_id": "A", "distance_m": 0},
                {"actor_id": "B", "distance_m": 0},
                {"actor_id": "C", "distance_m": 8},
                {"actor_id": "D", "distance_m": 8.1},
            ],
        }
        self.settings = {"radiusMeters": 8, "maxFactor": .9, "minFactor": .3, "maxTeammates": 2}
        self.effects = [{"basis": "pc", "effect_score": 80},
                        {"basis": "opponent_epv_drop", "effect_score": 74}]

    def test_owner_full_and_support_is_linear_between_near_and_radius(self):
        scores = cooperating_defenders(self.event, self.effects, self.settings)
        self.assertEqual([(s["actor_id"], s["credit_factor"], s["effect_score"]) for s in scores],
                         [("A", 1, 80), ("B", .9, 77), ("C", .3, 59)])
        self.assertTrue(all(s["source_actor_id"] == "A" and s["event_id"] == "clear" for s in scores))
        smaller = cooperating_defenders(self.event, self.effects, self.settings | {"radiusMeters": 6})
        self.assertEqual([score["actor_id"] for score in smaller], ["A", "B"])

    def test_nearest_unique_teammates_and_evidence_required(self):
        self.event["candidate_df2_teammate_distances"] += [
            {"actor_id": "B", "distance_m": 2},
            {"actor_id": "D", "distance_m": 4},
        ]
        scores = cooperating_defenders(self.event, self.effects, self.settings)
        self.assertEqual([(s["actor_id"], s["credit_factor"]) for s in scores],
                         [("A", 1), ("B", .9), ("D", .6)])
        legacy = [{"basis": "xg", "evidence": "legacy_shot_block_xg", "effect_score": 96}]
        self.assertEqual(cooperating_defenders(self.event, legacy, self.settings), [])
        verified = [{"basis": "xg", "evidence": "shot_block", "effect_score": 96}]
        self.assertEqual(cooperating_defenders(self.event, verified, self.settings)[0]["effect_score"], 96)

    def test_unconfigured_version_uses_existing_attribution(self):
        scores = cooperating_defenders(self.event, self.effects)
        self.assertEqual([(s["actor_id"], s["effect_score"]) for s in scores], [("B", 63.5)])
        zero = self.settings | {"minFactor": 0, "maxFactor": 0}
        self.assertEqual(cooperating_defenders(self.event, self.effects, zero), [])
