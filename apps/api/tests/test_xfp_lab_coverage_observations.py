from unittest import TestCase

from app.xfp_lab_engine.coverage_observations import coverage_observations


def original(kind="Pass", *, start=(20, 32), end=(30, 32), direction="right", **fields):
    return {"match_id": "match", "clip_id": "clip", "event_id": "event", "actor_id": "actor",
            "profile_bound": True, "outcome": "success", "event_type": kind,
            "observation": {"start_xy": start, "end_xy": end, "attack_direction": direction,
                            "direction_source": "fpa_row"}, **fields}


def completed_pass(**fields):
    return original(pass_receiver_verified=True, receiver_actor_id="receiver", **fields)


def model(code, score, **fields):
    return {"match_id": "match", "event_id": "event", "actor_id": "actor", "code": code,
            "effect_score": score, **fields}


def grades(event, position, underlying=()):
    return {effect["code"]: effect["effect_score"] for effect in coverage_observations(event, position, underlying)}


class CoverageObservationsTest(TestCase):
    def test_verified_link_uses_original_geometry_and_never_legacy_score(self):
        event = completed_pass(start=(85, 32), end=(75, 31), direction="left",
                               candidate_coverage_path_verified=True, legacy_score=99)
        self.assertEqual(grades(event, "DF"), {"DF5_BUILDOUT_LINK": 58})
        reliable = model("P-PASS", 80)
        wrong_actor = model("P-PASS", 100, actor_id="receiver")
        self.assertEqual(grades(event, "DF", [reliable, wrong_actor]), {"DF5_BUILDOUT_LINK": 63.5})
        self.assertEqual(grades(event, "MF", [reliable]), {})
        self.assertEqual(grades({**event, "observation": {**event["observation"], "attack_direction": "right"}}, "DF"),
                         {"DF5_BUILDOUT_LINK": 58})
        for fields in ({"candidate_coverage_path_verified": False}, {"profile_bound": False},
                       {"candidate_coverage_geometry_conflict": True}, {"receiver_actor_id": "actor"},
                       {"receiver_actor_id": None}, {"pass_receiver_verified": False},
                       {"outcome": "failure"}, {"possession_outcome": "loose_ball"},
                       {"provenance": {"tags": ["Possession Lost"]}}):
            with self.subTest(fields=fields):
                self.assertEqual(grades({**event, **fields}, "DF"), {})

    def test_completion_rejects_measured_loss_but_accepts_neutral_or_missing_pc(self):
        event = completed_pass(candidate_coverage_path_verified=True, pc_before=.2, pc_min_tags=4,
                               pc_state="independent_frames", pc_event_aligned=True)
        self.assertEqual(grades({**event, "pc_after": .05}, "DF"), {})
        self.assertEqual(grades({**event, "pc_before": -.2, "pc_after": -.1}, "DF"), {})
        self.assertEqual(grades({**event, "pc_before": 0, "pc_after": 0}, "DF"), {"DF5_BUILDOUT_LINK": 58})
        self.assertEqual(grades({**event, "pc_after": -.2, "pc_state": "shared_frames"}, "DF"),
                         {"DF5_BUILDOUT_LINK": 58})

    def test_completed_defender_pass_can_link_play_anywhere_on_the_pitch(self):
        event = completed_pass(start=(35, 32), end=(27, 32), direction="left", epv_delta=.005,
                               candidate_coverage_path_verified=True)
        self.assertEqual(grades(event, "DF"), {"DF5_BUILDOUT_LINK": 58})
        self.assertEqual(grades(event, "GK"), {})
        self.assertEqual(grades({**event, "epv_delta": 0}, "DF"), {"DF5_BUILDOUT_LINK": 58})
        self.assertEqual(grades({**event, "observation": {**event["observation"], "end_xy": (36, 32)}}, "DF"),
                         {"DF5_BUILDOUT_LINK": 58})
        self.assertEqual(grades({**event, "observation": {**event["observation"], "start_xy": (34, 32),
                                                         "end_xy": (23, 32)}}, "DF"), {"DF5_BUILDOUT_LINK": 58})

    def test_keeper_link_uses_distance_between_original_endpoints_and_separate_axes(self):
        short = completed_pass(start=(10, 32), end=(39.9, 32), candidate_coverage_path_verified=True)
        long = completed_pass(start=(10, 32), end=(40, 32), candidate_coverage_path_verified=True, pass_distance_m=4)
        self.assertEqual(grades(short, "GK"), {"GK4_SHORT_LINK": 58})
        self.assertEqual(grades(long, "GK"), {"GK5_LONG_LINK": 60})
        self.assertEqual(grades({**long, "observation": {**long["observation"], "end_xy": None}}, "GK"), {})
        self.assertEqual(grades({**short, "observation": {**short["observation"], "direction_source": "estimate"}}, "GK"), {})

    def test_only_contact_proven_disruptions_count_for_contest_and_only_recovery_counts_for_stability(self):
        cutout = original("Cutout", intervention_x_adj=25, intervention_y=32, possession_outcome="loose_ball")
        self.assertEqual(grades(cutout, "DF", [model("D-CUTOUT", 80)]), {})
        self.assertEqual(grades({**cutout, "candidate_contact_contest_verified": True}, "DF",
                                [model("D-CUTOUT", 80)]), {"DF3_VERIFIED_CONTEST": 62})
        self.assertEqual(grades({**cutout, "provenance": {"tags": ["Physical Contact"]}}, "DF"), {})
        tackle = {**cutout, "event_type": "Tackle", "possession_outcome": "actor_controlled",
                  "candidate_contact_contest_verified": True}
        self.assertEqual(grades(tackle, "DF"), {"DF3_VERIFIED_CONTEST": 60, "DF4_CONTROLLED_RECOVERY": 60})
        self.assertEqual(grades({**tackle, "intervention_x_adj": 77}, "DF"), {"DF3_VERIFIED_CONTEST": 60})
        self.assertEqual(grades({**tackle, "possession_outcome": "lost"}, "DF"), {})

    def test_keeper_stability_distinguishes_a_claim_or_same_event_catch_from_a_parry(self):
        save = original("Save", provenance={"tags": ["Catch"]})
        self.assertEqual(grades(save, "GK"), {"GK6_SECURED_SAVE": 62})
        self.assertEqual(grades({**save, "provenance": {"tags": ["Catch", "Punch"]}}, "GK"), {})
        self.assertEqual(grades({**save, "possession_outcome": "loose_ball"}, "GK"), {})
        self.assertEqual(grades(original("Catching", possession_outcome="actor_controlled"), "GK"),
                         {"GK6_SECURED_SAVE": 62})
        self.assertEqual(grades(original("Save"), "GK", [model("D-SAVE", 85)]), {})

    def test_advanced_claim_needs_incoming_geometry_and_real_claim_score(self):
        claim = original("Catching", start=(25, 30), end=(12, 32), candidate_coverage_claim_path_verified=True)
        effect = model("D-CATCH", 82)
        self.assertEqual(grades(claim, "GK", [effect]), {"GK3_ADVANCED_CLAIM": 67})
        self.assertEqual(grades(claim, "GK"), {})
        self.assertEqual(grades({**claim, "candidate_coverage_claim_path_verified": False}, "GK", [effect]), {})
        self.assertEqual(grades({**claim, "observation": {**claim["observation"], "end_xy": (6, 32)}}, "GK", [effect]), {})
        self.assertEqual(grades({**claim, "event_type": "Clear"}, "GK", [model("D-CLEAR", 82)]), {})
