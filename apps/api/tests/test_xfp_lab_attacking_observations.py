"""Direct position evidence uses the recorded event only."""

import unittest

from app.xfp_lab_engine.actions import derive_actions
from app.xfp_lab_engine.attacking_observations import (
    ATTACK_ENTRY, RECEIVING_POSITION, RUN_POSITION, attacking_position_effects,
)


def movement(kind, start, end, **changes):
    event = {"match_id": "m1", "clip_id": "c1", "event_id": "e1", "actor_id": "actor", "team": "home",
             "event_type": kind, "outcome": "success",
             "observation": {"start_xy": start, "end_xy": end, "attack_direction": "right"}}
    if kind == "Penetration":
        event.update(attacking_position_geometry_verified=True, provenance={"tags": ["Success", "Off-ball Run"]})
    else:
        event.update(candidate_coverage_path_verified=True, pass_receiver_verified=True, receiver_actor_id="receiver")
    return event | changes


class AttackingObservationsTest(unittest.TestCase):
    def test_near_halfway_receipt_requires_both_geometric_and_recorded_progress(self):
        event = movement("Pass", (4.1, 31.1), (51.6, 40.3), epv_delta=.011)
        effect, = attacking_position_effects([event])
        self.assertEqual((effect["code"], effect["basis"], effect["actor_id"], effect["raw"]),
                         (RECEIVING_POSITION, "receipt_progress_near_halfway", "receiver", .0114))
        self.assertLessEqual(effect["effect_score"], 60)
        self.assertEqual([item["code"] for item in derive_actions(event, {})], ["P-PASS"])
        self.assertEqual(attacking_position_effects([event | {"epv_delta": 0}]), [])
        self.assertEqual(attacking_position_effects([movement("Pass", (45, 34), (51.6, 40.3), epv_delta=.011)]), [])

    def test_final_third_run_can_attest_location_without_claiming_ball_progress(self):
        event = movement("Penetration", (67.3, 9.6), (70.6, 15.7))
        effect, = attacking_position_effects([event])
        self.assertEqual((effect["code"], effect["basis"], effect["raw"]), (RUN_POSITION, "runner_final_third_entry", .0028))
        self.assertLessEqual(effect["effect_score"], 59)
        self.assertEqual(derive_actions(event, {}), [])
        self.assertEqual(attacking_position_effects([movement("Penetration", (68, 34), (70, 34))]), [])
        self.assertEqual(attacking_position_effects([movement("Penetration", (65, 9.6), (69, 15.7))]), [])

    def test_attacking_entry_values_distinct_delivery_and_receiving_evidence(self):
        event = movement("Pass", (50.1, 11.1), (91.6, 10.9), epv_delta=.017,
                         pc_state="independent_frames", pc_event_aligned=True, pc_min_tags=3,
                         pc_before=.1871, pc_after=.1641)
        effects = [row for row in attacking_position_effects([event]) if row["code"] == ATTACK_ENTRY]
        self.assertEqual({(row["actor_id"], row["basis"]) for row in effects}, {
            ("actor", "delivered_attacking_entry"), ("receiver", "received_attacking_entry"),
        })
        self.assertEqual({row["event_id"] for row in effects}, {"e1"})
        poorer_control = event | {"pc_after": .12}
        receiving, = [row for row in attacking_position_effects([poorer_control]) if row["code"] == ATTACK_ENTRY]
        self.assertEqual(receiving["basis"], "received_attacking_entry")
        for blocked in ({"pass_receiver_verified": False}, {"outcome": "failure"}, {"possession_outcome": "lost"},
                        {"candidate_coverage_geometry_conflict": True}):
            self.assertEqual(attacking_position_effects([event | blocked]), [])

    def test_final_third_receipt_separate_from_existing_xa(self):
        event = movement("Cross", (51, 34), (76, 34), epv_delta=.026, chance_tag=True,
                         reception_xg=.08, verified_reception_position_xg=.08)
        effects = attacking_position_effects([event])
        self.assertEqual([row["basis"] for row in effects if row["code"] == RECEIVING_POSITION], ["xg"])
        self.assertEqual({row["basis"] for row in effects if row["code"] == ATTACK_ENTRY},
                         {"received_attacking_entry", "delivered_attacking_entry"})
        self.assertEqual({effect["code"] for effect in derive_actions(event, {})}, {"G-CROSS", "P-CROSS"})
