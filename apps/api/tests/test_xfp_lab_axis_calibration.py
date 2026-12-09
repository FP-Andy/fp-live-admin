"""Regression coverage for opt-in display calibration on a fixed reference."""

from unittest import TestCase

from app.xfp_lab_engine import compare
from app.xfp_lab_engine.axis_calibration import apply_axis_display_reference, provisional_axis_references
from test_xfp_lab_engine import event, profile


class XfpLabAxisCalibrationTest(TestCase):
    def setUp(self):
        self.settings = {
            "targetMean": 75, "targetSigma": 8, "maxSpreadMultiplier": 1.5,
            "references": {"FW4": {"mean": 65, "stdev": 2, "players": 18}},
        }

    def test_capped_affine_display_preserves_order_and_unobserved_default(self):
        ref = provisional_axis_references(self.settings)["FW4"]
        self.assertEqual(ref["appliedMultiplier"], 1.5)
        previous = []
        for raw in (50, 55, 60, 65, 66, 80, 100):
            row = {"direct_evidence": 1, "score": raw, "display_score": max(51, raw)}
            self.assertTrue(apply_axis_display_reference(row, ref))
            self.assertEqual(row["score"], raw)
            self.assertEqual(row["direct_evidence"], 1)
            previous.append(row["display_score"])
        self.assertEqual(previous, [53, 60, 68, 75, 77, 98, 100])
        unobserved = {"direct_evidence": 0, "score": 50}
        self.assertFalse(apply_axis_display_reference(unobserved, ref))
        self.assertEqual(unobserved, {"direct_evidence": 0, "score": 50})

    def test_replay_maps_only_the_configured_axis_display(self):
        source = {
            "events": [event("carry", "Dribble", profile_bound=True, epv_delta=.03)],
            "profiles": [profile(), profile("unobserved", player="unobserved")],
            "published": {"events": [], "profiles": [{"source": "production_request_radar"}]},
        }
        original = compare(source)
        mapped = compare(source, {"axisCalibration": self.settings})
        self.assertEqual(original["published"], mapped["published"])
        self.assertEqual(original["baseline"], mapped["baseline"])
        before, after = original["candidate"], mapped["candidate"]
        self.assertEqual(before["events"], after["events"])
        for current, next_profile in zip(before["profiles"], after["profiles"]):
            self.assertEqual(current["ovr"], next_profile["ovr"])
            for old_axis, new_axis in zip(current["axes"], next_profile["axes"]):
                if new_axis["id"] != "FW4" or not old_axis["evidenceCount"]:
                    self.assertEqual(new_axis, old_axis)
                    continue
                self.assertEqual(new_axis["status"], old_axis["status"])
                self.assertEqual(new_axis["rawScore"], old_axis["rawScore"])
                self.assertEqual(new_axis["preCalibrationDisplayScore"], old_axis["displayScore"])
                self.assertNotEqual(new_axis["displayScore"], old_axis["displayScore"])
        axes_before = before["distributions"]["axes"]
        axes_after = after["distributions"]["axes"]
        self.assertEqual(axes_before["FW4"]["playerCoverage"], axes_after["FW4"]["playerCoverage"])
        self.assertEqual(axes_before["FW4"]["rawObserved"], axes_after["FW4"]["rawObserved"])
        self.assertEqual(axes_after["FW4"]["calibration"]["state"], "PROVISIONAL_REFERENCE")
        self.assertEqual(axes_after["FW4"]["calibration"]["referencePlayers"], 18)
        self.assertTrue(after["benchmark"]["FW4"]["referenceApplied"])
        self.assertFalse(after["benchmark"]["FW4"]["readyToFit"])

    def test_mean_only_reference_preserves_gaps_and_inherits_the_configured_target(self):
        self.settings["references"]["FW4"].update(stdev=10, preserveSpread=True)
        self.settings["references"]["FW2"] = {"mean": 68, "stdev": 10, "players": 10}
        references = provisional_axis_references(self.settings)
        self.assertEqual(references["FW2"]["appliedMultiplier"], 0.8)
        ref = references["FW4"]
        self.assertTrue(ref["preserveSpread"])
        self.assertEqual(ref["appliedMultiplier"], 1)
        scores = []
        for score in (60, 65, 70):
            axis = {"direct_evidence": 1, "score": score, "display_score": score}
            self.assertTrue(apply_axis_display_reference(axis, ref))
            scores.append(axis["display_score"])
        self.assertEqual(scores, [70, 75, 80])
