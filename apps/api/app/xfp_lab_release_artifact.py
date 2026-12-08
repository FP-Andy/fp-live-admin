"""Freeze the scoring policy and the expected replay for a Lab release."""

import hashlib
import json
import os
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from .xfp_lab_engine.axes import OBSERVED_WEIGHT
from .xfp_lab_engine.catalog import (
    COVERAGE_AXIS_REASONS, COVERAGE_REASONS, _public_axis, catalog,
    definitions_for_draft, event_type_key, events_for_draft,
)


@lru_cache(maxsize=1)
def engine_fingerprint():
    """An engine change invalidates prior verification even when catalog IDs stay the same."""
    root = Path(__file__).parent
    engine = root / "xfp_lab_engine"
    files = [*engine.glob("*.py"), *engine.glob("*.json"), root / "fpa.py", root / "xfp_lab_source.py"]
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(str(path.relative_to(root)).encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _ordered_set(value):
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"Cannot store {type(value).__name__} in a release policy")


def _policy_hash(policy):
    encoded = json.dumps(policy, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _display_catalog(public, definitions, events, excluded, verified_coverage):
    config, axes, roles = definitions
    display = deepcopy(public)
    display["events"] = events
    display["runtimeEvents"] = [row for row in display["runtimeEvents"] if event_type_key(row["eventType"]) not in excluded]
    for action in display["actions"]:
        action["targetMean"] = config["means"][action["id"]]
        if action["id"] == "G-SHOT":
            action["outcomeMeans"] = config["shot_outcomes"]
    distance = axes["gkLongDistributionMinMeters"]
    display["gkLongDistribution"]["defaultMeters"] = distance
    axis_reasons = COVERAGE_AXIS_REASONS if verified_coverage else {}
    display["axes"] = [
        _public_axis(axis, distance, COVERAGE_REASONS | axis_reasons.get(axis["id"], {}) if verified_coverage else None)
        for axis in axes["axes"]
    ]
    display["roles"] = roles
    return display


def _select(value, keys):
    return {key: value[key] for key in keys if key in value}


def _distribution(value):
    stats = _select(value, ("count", "mean", "median", "stdev", "min", "max", "matchCount", "skewness", "kurtosis"))
    if "byOutcome" in value:
        stats["byOutcome"] = {key: _distribution(row) for key, row in value["byOutcome"].items()}
    return stats


def _expected(variant):
    distributions = variant["distributions"]
    return {
        **_select(variant, ("axisAggregation", "axisEvidenceVersion", "scoredEventCount", "profileCount")),
        "actions": {key: _distribution(row) for key, row in distributions["actions"].items()},
        "axes": {
            key: {**_select(row, ("targetMean", "observedCount", "qualifiedCount", "playerCoverage", "calibration")),
                  **{stat: _distribution(row[stat]) for stat in ("observed", "rawObserved", "withRelated") if stat in row}}
            for key, row in distributions["axes"].items()
        },
        "positions": distributions["positions"],
        "events": [_select(event, ("eventId", "matchId", "clipId", "actorId", "eventType", "requestId", "outcome",
                                   "primary", "secondary", "baseScore", "bonus", "score", "effects", "axisOnlyEffects",
                                   "missingEvidence")) for event in variant["events"]],
        "profiles": [_select(profile, ("matchId", "actorId", "requestId", "position", "lineupPosition", "role",
                                       "representativeRole", "ovr", "ovrRole", "axes")) for profile in variant["profiles"]],
    }


def build_release_artifact(changes, verification, replay):
    public = catalog()
    definitions = definitions_for_draft(changes)
    events, excluded = events_for_draft(public, changes)
    action, axes, roles = definitions
    runtime = {"axisAggregation": OBSERVED_WEIGHT, "extendedEvidence": True,
               **{key: changes.get(key, False) for key in (
                   "axisCoveragePilot", "midfieldOutcomeEvidence", "verifiedCoverageEvidence",
               )}}
    policy = json.loads(json.dumps({
        "definitions": {"action": action, "axes": axes, "roles": roles},
        "catalog": public, "events": events, "excludedEventTypes": sorted(excluded), "runtime": runtime,
    }, ensure_ascii=False, allow_nan=False, default=_ordered_set))
    commit = os.getenv("FPC_RELEASE_SHA", "")
    return {
        "formatVersion": 1,
        "engine": {"fingerprint": engine_fingerprint(), "commit": commit if re.fullmatch(r"[a-f0-9]{40}", commit) else None},
        "policyHash": _policy_hash(policy),
        "enginePolicy": policy,
        "catalog": _display_catalog(public, definitions, events, excluded, runtime["verifiedCoverageEvidence"]),
        "verification": {**verification, "expected": {key: _expected(replay[key]) for key in ("baseline", "candidate")}},
    }
