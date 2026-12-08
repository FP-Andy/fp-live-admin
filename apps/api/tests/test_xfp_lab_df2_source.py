"""Verified original-frame distances for the DF2 Lab experiment."""
from copy import deepcopy
from math import hypot
import unittest
from unittest.mock import patch

from app import xfp_lab_source as lab
from app import xfp_validation as validation
from test_xfp_lab_source import compact_dual, material, pressure_scene


LINEUP = [
    {"playerId": "901", "jerseyNumber": 9, "positionSlot": "CM"},
    {"playerId": "902", "jerseyNumber": 8, "positionSlot": "CB"},
    {"playerId": "903", "jerseyNumber": 7, "positionSlot": "RB"},
    {"playerId": "904", "jerseyNumber": 5, "positionSlot": "CM"},
]
DISTANCES = "candidate_df2_teammate_distances"


def load(scenes, *, context=None):
    with patch.object(validation, "collect", return_value=material(scenes, roster=LINEUP)):
        return lab.load_lab_source(
            None, [470], fetcher=lambda _: {}, actor_key=lambda value: f"player-{int(value) - 900}",
            context_fetcher=(lambda _: {"470": context}) if context else None,
        )["events"]


class DF2SourceTest(unittest.TestCase):
    def test_aligned_geometry_is_independent_of_pc_minimum_and_closing(self):
        scene = pressure_scene("Clear", "9")
        for name in ("beforeDots", "afterDots"):
            scene[name] = [dot for dot in scene[name] if dot["teamSide"] == "home" or dot["number"] == "9"]
        marker, = load([scene])
        scene["rows"][0].update(PcEventAligned=False, DualState=compact_dual(scene))
        explicit, = load([scene])
        expected = [
            {"actor_id": "player-2", "distance_m": hypot(1, 3)},
            {"actor_id": "player-3", "distance_m": hypot(17, 2)},
        ]
        for event in (marker, explicit):
            self.assertEqual(event["pc_state"], "insufficient_tags")
            self.assertEqual(event[DISTANCES], expected)
            self.assertNotIn("candidate_cooperative_defenders", event)

    def test_skips_unaligned_conflicted_failed_and_reused_before_frames(self):
        valid = pressure_scene("Tackle", "9")
        unaligned = deepcopy(valid)
        unaligned["rows"][0]["PcEventAligned"] = False
        conflicted = deepcopy(valid)
        conflicted["rows"][0]["DualState"] = compact_dual(conflicted)
        conflicted["beforeDots"][1]["meter_x"] += 1
        failed = deepcopy(valid)
        failed["rows"][0]["Tags"] = "Failure"
        same_pair = deepcopy(valid)
        same_before = deepcopy(valid)
        same_before["afterDots"][1]["meter_x"] += 1
        for scenes in ([unaligned], [conflicted], [failed], [valid, same_pair], [valid, same_before]):
            with self.subTest(scenes=len(scenes), tags=scenes[0]["rows"][0]["Tags"]):
                self.assertTrue(all(DISTANCES not in event for event in load(scenes)))

    def test_skips_ambiguous_teammates_and_actor_aliases(self):
        scene = pressure_scene("Cutout", "9")
        home_8 = scene["beforeDots"][1]
        scene["beforeDots"] += [
            {**home_8, "id": "alias-8", "number": "18", "meter_x": 37, "needsCheck": True},
            {**home_8, "id": "alias-9", "number": "19", "meter_x": 38},
        ]
        mappings = [{"playerId": row["playerId"], "sourceJersey": row["jerseyNumber"], "status": "CONFIRMED"}
                    for row in LINEUP]
        mappings += [{"playerId": "902", "sourceJersey": 18, "status": "CONFIRMED"},
                     {"playerId": "901", "sourceJersey": 19, "status": "CONFIRMED"}]
        official = {"status": "FOUND", "resolvedRequestId": 470, "teamSide": "home", "lineup": LINEUP,
                    "mappings": mappings}
        event, = load([scene], context=official)
        self.assertNotIn(DISTANCES, event)
        scene["beforeDots"].pop()
        event, = load([scene], context=official)
        self.assertEqual(event[DISTANCES], [{"actor_id": "player-3", "distance_m": hypot(17, 2)}])
        scene["beforeDots"][0]["ghost"] = True
        event, = load([scene], context=official)
        self.assertNotIn(DISTANCES, event)
