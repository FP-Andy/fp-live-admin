"""Display-only Lab calibration from frozen provisional axis references."""

from .axes import CEILING, observed_display_score


def provisional_axis_references(settings):
    if settings is None:
        return {}
    mean, sigma = settings["targetMean"], settings["targetSigma"]
    limit = settings["maxSpreadMultiplier"]
    references = {}
    for axis_id, reference in settings["references"].items():
        preserve = reference.get("preserveSpread", False)
        info = {
            "state": "PROVISIONAL_REFERENCE",
            "referencePlayers": reference["players"],
            "referenceMean": reference["mean"],
            "referenceStdev": reference["stdev"],
            "targetMean": mean,
            "targetSigma": sigma,
            "appliedMultiplier": 1.0 if preserve else min(limit, sigma / reference["stdev"]),
        }
        if preserve:
            info["preserveSpread"] = True
        references[axis_id] = info
    return references


def apply_axis_display_reference(axis, reference):
    """Preserve evidence, raw scores and ordering before rounding to the display scale."""
    if reference is None or not axis["direct_evidence"]:
        return False
    mapped = reference["targetMean"] + (
        axis["score"] - reference["referenceMean"]
    ) * reference["appliedMultiplier"]
    axis["pre_calibration_display_score"] = axis["display_score"]
    axis["display_score"] = observed_display_score(min(CEILING, mapped))
    axis["display_score_basis"] = "CALIBRATED"
    return True
