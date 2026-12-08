import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from app.xfp_lab_engine.replay import compare
from app.xfp_lab_release_fixture import MAX_BYTES, _score_outputs, freeze_release_fixture


def source_for_fixture():
    match = "private-match-123"
    clip = "private-clip-123"
    player = "private-account-passer"
    receiver = "private-account-scorer"
    pass_id = "private-pass-123"
    shot_id = "private-shot-456"
    common = {"match_id": match, "clip_id": clip, "request_id": 9876, "team": "home", "profile_bound": True}
    return {
        "requests": [{"match_id": match, "requestId": 9876, "physical_match_key": "private-fixture-key"}],
        "profiles": [
            {"match_id": match, "actor_id": account, "player_key": account, "position": "FW",
             "lineup_position": "CENTRAL_FORWARD", "label": "private-player-name", "request_id": 9876}
            for account in (player, receiver)
        ],
        "events": [
            {**common, "event_id": pass_id, "actor_id": player, "receiver_actor_id": receiver,
             "event_type": "Pass", "outcome": "success", "epv_delta": .06, "event_order": 1,
             "chance_tag": True, "pass_receiver_verified": True, "xa": .2, "linked_shot_id": shot_id,
             "cause_verified": True,
             "observation": {"start_xy": [32, 40], "end_xy": [57, 30], "attack_direction": "right",
                             "direction_source": "fpa_row", "frames": [{"private-player-name": [32, 40]}]},
             "provenance": {"tags": ["Success", "private-player-name"], "input": "private-source-input"},
             "video": {"consoleUrl": "https://example.com/private-video"}},
            {**common, "event_id": shot_id, "actor_id": receiver, "event_type": "Shot", "outcome": "goal",
             "event_order": 2, "xg": .3, "video": {"consoleUrl": "https://example.com/private-video"}},
        ],
        "published": {"events": [{"private-credential": "secret"}]},
    }


class ReleaseFixtureTest(unittest.TestCase):
    def test_preserves_linked_scoring_and_redacts_non_scoring_source(self):
        source = source_for_fixture()
        original = deepcopy(source)
        fixture = freeze_release_fixture(source, {})
        self.assertIsNotNone(fixture)
        self.assertEqual(source, original)
        self.assertEqual(fixture, freeze_release_fixture(source, {}))
        encoded = json.dumps(fixture, separators=(",", ":"))
        self.assertLessEqual(len(encoded.encode()), MAX_BYTES)
        self.assertNotRegex(encoded, r"private-|https:|9876|frames|request")
        normalized = fixture["source"]
        passing, shooting = normalized["events"]
        self.assertEqual(passing["linked_shot_id"], shooting["event_id"])
        self.assertEqual(passing["receiver_actor_id"], shooting["actor_id"])
        self.assertEqual(set(normalized), {"events", "profiles", "candidate_axis_only_events"})
        replay = compare(normalized)
        self.assertEqual(fixture["expected"]["candidate"], _score_outputs(replay["candidate"]))
        self.assertEqual(fixture["expected"]["baseline"]["scoredEventCount"], 2)

    def test_optional_when_the_fixture_is_too_large_or_player_has_no_score(self):
        source = source_for_fixture()
        with patch("app.xfp_lab_release_fixture.MAX_BYTES", 24):
            self.assertIsNone(freeze_release_fixture(source, {}))
        self.assertIsNone(freeze_release_fixture({**source, "profiles": []}, {}))
        for event in source["events"]:
            event["actor_id"] = None
            event.pop("receiver_actor_id", None)
        self.assertIsNone(freeze_release_fixture(source, {}))

    def test_does_not_export_when_sanitizing_changes_replay_evidence(self):
        source = source_for_fixture()
        source["events"][0]["axis_context"] = ["private-unsupported-context"]
        self.assertIsNone(freeze_release_fixture(source, {}))


if __name__ == "__main__":
    unittest.main()
