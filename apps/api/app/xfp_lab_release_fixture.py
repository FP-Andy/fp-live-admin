"""Build a bounded, anonymized one-match golden replay for a Lab handoff."""

import json
from collections import defaultdict
from math import isfinite

from .fpa import ACTION_CODES
from .xfp_lab_engine.actions import PC_UNAVAILABLE_REASONS
from .xfp_lab_engine.replay import compare


MAX_EVENTS = 32
MAX_PROFILES = 22
MAX_BYTES = 64 * 1024
MAX_ATTEMPTS = 4
MATCH = "match-1"
EVENT_TYPES = set(ACTION_CODES.values()) | {"Acquisition"}
LINEUP_POSITIONS = {"CENTRAL_FORWARD", "WIDE_FORWARD", "MIDFIELDER", "CENTRAL_DEFENDER", "WIDE_DEFENDER", "GOALKEEPER"}
CONTEXTS = {
    "actor_controlled", "aerial_duel", "attacking_duel", "attacking_move", "controlled_play", "cooperative_defence",
    "front_intervention", "front_press", "gk_sweep", "opponent_half_origin", "own_buildup", "own_half",
    "press_escape", "press_sequence", "verified_attacking_carry", "verified_individual_press",
}
TAGS = {
    "aerial", "assist", "ball out", "catch", "fail", "failure", "goal", "header", "in-box", "key pass",
    "loose ball", "lost", "off-ball run", "possession lost", "possession retained", "punch", "retained", "success",
}
CHOICES = {
    "event_type": EVENT_TYPES, "team": {"home", "away"},
    "outcome": {"blocked", "failure", "goal", "off_target", "on_target", "success"},
    "possession_outcome": {"actor_controlled", "team_controlled", "opponent_controlled", "loose", "loose_ball", "lost", "out"},
    "incoming_type": {"cross", "delivery", "pass", "shot", "unknown"},
    "pc_state": set(PC_UNAVAILABLE_REASONS) | {
        "independent_frames", "missing_model_coordinates", "pressure_region_unavailable",
    },
}
NUMERIC_FIELDS = (
    "claim_epv", "coverage_cooperative_score", "duel_stop_x_adj", "epv_delta", "event_order", "intervention_x_adj",
    "intervention_y", "legacy_defense_epv", "legacy_score", "opponent_epv_after", "opponent_epv_at_stop",
    "opponent_epv_before", "opponent_epv_drop", "opponent_epv_gain_denied", "opponent_shot_xg", "pass_distance_m",
    "pc_after", "pc_before", "pc_delta", "pc_min_tags", "press_pc_delta", "press_x_adj", "reception_xg",
    "restart_epv_delta", "shot_location_after", "shot_location_before", "space_epv_delta",
    "verified_reception_position_xg", "xa", "xg", "xgot",
)
BOOLEAN_FIELDS = (
    "attacking_position_geometry_verified", "candidate_contact_contest_verified",
    "candidate_coverage_claim_path_verified", "candidate_coverage_geometry_conflict", "candidate_coverage_path_verified",
    "cause_verified", "chance_tag", "coverage_verified_receiver", "direct_reception_verified", "legacy_shot_block_xg",
    "off_ball_shot_position_verified", "pass_receiver_verified", "pc_event_aligned", "pc_preservation_verified",
    "pc_same_point", "press_actor_verified", "press_pc_region_verified", "profile_bound",
)
LINK_FIELDS = (
    "linked_progression_id", "linked_shot_id", "off_ball_reception_event_id", "off_ball_run_event_id", "return_for_event_id",
)
EVENT_OUTPUT_FIELDS = (
    "eventType", "outcome", "primary", "secondary", "baseScore", "bonus", "score", "pcPreserved", "missingEvidence",
)
AXIS_OUTPUT_FIELDS = (
    "id", "rawScore", "directScore", "displayScore", "preCalibrationDisplayScore", "evidenceCount", "coverage",
    "status", "provisional", "benchmarkEligible", "relatedEvidenceCount", "relatedScore",
)


def _select(row, fields):
    return {key: row[key] for key in fields if key in row}


def _numbers(row, fields):
    return {key: row[key] for key in fields
            if type(row.get(key)) in (int, float) and abs(row[key]) <= 10_000 and isfinite(row[key])}


def _choices(row, fields):
    return {key: row[key] for key, choices in fields.items()
            if isinstance(row.get(key), str) and row[key] in choices}


def _alias_map(values, prefix):
    return {value: f"{prefix}-{index:03d}" for index, value in
            enumerate(sorted({value for value in values if value is not None}, key=str), 1)}


def _as_list(row, field):
    value = row.get(field)
    return value if isinstance(value, (list, tuple)) else ()


def _player_key(profile):
    return profile.get("player_id") or profile.get("player_key") or profile.get("stable_account")


class _Aliases:
    def __init__(self, source):
        events = source["events"] + source["candidate_axis_only_events"]
        self.actors = _alias_map(
            [row.get("actor_id") for row in events + source["profiles"]]
            + [row.get("receiver_actor_id") for row in events]
            + [_player_key(row) for row in source["profiles"]]
            + [actor for row in events for actor in _as_list(row, "candidate_cooperative_defenders")]
            + [mate.get("actor_id") for row in events for mate in _as_list(row, "candidate_df2_teammate_distances")],
            "player",
        )
        self.events = _alias_map([row["event_id"] for row in events], "event")
        self.clips = _alias_map([row.get("clip_id") for row in events], "clip")
        self.possessions = _alias_map([row.get("possession_id") for row in events], "possession")


def _observation(row):
    values = _choices(row, {"attack_direction": {"left", "right"}, "direction_source": {"fpa_row", "bound_fpa_log"}})
    for field in ("start_xy", "end_xy"):
        point = _as_list(row, field)
        if len(point) == 2 and all(type(v) in (float, int) and 0 <= v <= bound
                                   for v, bound in zip(point, (105, 68))):
            values[field] = list(point)
    if type(row.get("axis_end_conflict")) is bool:
        values["axis_end_conflict"] = row["axis_end_conflict"]
    return values


def _provenance(row, aliases):
    values = {}
    tags = [tag.strip() for tag in _as_list(row, "tags") if isinstance(tag, str) and tag.strip().casefold() in TAGS]
    if tags:
        values["tags"] = tags
    direct = row.get("direct_reception") or {}
    if delivery := aliases.events.get(direct.get("pass_event_id")):
        values["direct_reception"] = {"pass_event_id": delivery}
    return values


def _event(row, aliases):
    result = {
        "match_id": MATCH, "event_id": aliases.events[row["event_id"]],
        "actor_id": aliases.actors.get(row.get("actor_id")), "clip_id": aliases.clips.get(row.get("clip_id")),
        **_numbers(row, NUMERIC_FIELDS), **_choices(row, CHOICES),
        **{key: row[key] for key in BOOLEAN_FIELDS if type(row.get(key)) is bool},
    }
    if receiver := aliases.actors.get(row.get("receiver_actor_id")):
        result["receiver_actor_id"] = receiver
    if possession := aliases.possessions.get(row.get("possession_id")):
        result["possession_id"] = possession
    result.update({field: aliases.events[row[field]] for field in LINK_FIELDS if row.get(field) in aliases.events})
    for field in ("axis_context", "candidate_axis_context"):
        if context := [value for value in _as_list(row, field) if isinstance(value, str) and value in CONTEXTS]:
            result[field] = context
    if values := _observation(row.get("observation") or {}):
        result["observation"] = values
    if values := _provenance(row.get("provenance") or {}, aliases):
        result["provenance"] = values
    if companions := [aliases.actors[actor] for actor in _as_list(row, "candidate_cooperative_defenders")
                      if actor in aliases.actors]:
        result["candidate_cooperative_defenders"] = companions
    if nearby := [{"actor_id": aliases.actors[mate["actor_id"]], **_numbers(mate, ("distance_m",))}
                  for mate in _as_list(row, "candidate_df2_teammate_distances") if mate.get("actor_id") in aliases.actors]:
        result["candidate_df2_teammate_distances"] = nearby
    press = row.get("candidate_press_attribution") or {}
    if press.get("basis") == "event_bound_ball_path_closure":
        result["candidate_press_attribution"] = {
            "basis": "event_bound_ball_path_closure", **_numbers(press, ("closed_m", "closer_count")),
        }
    return result


def _sanitize(source, aliases):
    return {
        "events": [_event(row, aliases) for row in source["events"]],
        "candidate_axis_only_events": [_event(row, aliases) for row in source["candidate_axis_only_events"]],
        "profiles": [{"match_id": MATCH, "actor_id": aliases.actors[row["actor_id"]],
                      "player_key": aliases.actors.get(_player_key(row)),
                      **_choices(row, {"position": {"FW", "MF", "DF", "GK"}, "lineup_position": LINEUP_POSITIONS})}
                     for row in source["profiles"]],
    }


def _effect_output(row, event_id):
    return {
        **_select(row, ("actionId", "modelId", "basis", "raw", "score", "evidence", "rank", "rankSource", "center",
                        "context", "transitionControl")),
        **{key: event_id(row[key]) for key in ("linkedEventId", "sourceEventId") if row.get(key) is not None},
    }


def _score_outputs(variant, aliases=None):
    distributions = variant["distributions"]

    def identity(value):
        return value

    event_id = aliases.events.get if aliases is not None else identity
    clip_id = aliases.clips.get if aliases is not None else identity
    actor_id = aliases.actors.get if aliases is not None else identity
    return {
        "scoredEventCount": variant["scoredEventCount"],
        "playerCount": variant["profileCount"],
        "axes": {key: {"coverage": row["playerCoverage"],
                       "raw": _select(row["rawObserved"], ("count", "mean", "stdev")),
                       "display": _select(row["observed"], ("count", "mean", "stdev"))}
                 for key, row in distributions["axes"].items()},
        "events": [{
            "eventId": event_id(row["eventId"]), "clipId": clip_id(row.get("clipId")),
            "actorId": actor_id(row.get("actorId")), **_select(row, EVENT_OUTPUT_FIELDS),
            **{key: [_effect_output(effect, event_id) for effect in row[key]]
               for key in ("effects", "axisOnlyEffects")},
        } for row in variant["events"]],
        "profiles": [{
            "actorId": actor_id(row["actorId"]), **_select(row, ("position", "lineupPosition", "ovr")),
            **{key: (row.get(key) or {}).get("id") for key in ("representativeRole", "ovrRole")},
            "axes": [_select(axis, AXIS_OUTPUT_FIELDS) for axis in row["axes"]],
        } for row in variant["profiles"]],
    }


def _small_matches(source):
    grouped = defaultdict(lambda: {"events": [], "candidate_axis_only_events": [], "profiles": [], "requests": []})
    for key in ("events", "candidate_axis_only_events", "profiles", "requests"):
        for row in source.get(key, ()):
            if match := row.get("match_id"):
                grouped[match][key].append(row)
    eligible = (part for part in grouped.values()
                if 0 < len(part["events"]) <= MAX_EVENTS
                and len(part["events"]) + len(part["candidate_axis_only_events"]) <= MAX_EVENTS
                and 0 < len(part["profiles"]) <= MAX_PROFILES)
    return sorted(eligible, key=lambda part: (
        -len({row["event_type"] for row in part["events"] if row.get("profile_bound") is True}),
        len(part["events"]), len(part["profiles"]),
    ))[:MAX_ATTEMPTS]


def freeze_release_fixture(source, changes, *, baseline_policy=None):
    """Export one complete small replay when its anonymized scoring is equivalent."""
    for isolated in _small_matches(source):
        try:
            aliases = _Aliases(isolated)
            sample = _sanitize(isolated, aliases)
            if any("event_type" not in event for event in sample["events"] + sample["candidate_axis_only_events"]):
                continue
            scored = compare(isolated, changes, baseline_policy=baseline_policy)
            if not scored["candidate"]["scoredEventCount"] or not any(
                axis["evidenceCount"] for profile in scored["candidate"]["profiles"] for axis in profile["axes"]
            ):
                continue
            replay = compare(sample, changes, baseline_policy=baseline_policy)
            expected = {key: _score_outputs(replay[key]) for key in ("baseline", "candidate")}
            if expected != {key: _score_outputs(scored[key], aliases) for key in expected}:
                continue
            fixture = {
                "formatVersion": 1, "source": sample,
                "expected": {"baseline": _select(expected["baseline"], ("scoredEventCount", "playerCount", "axes")),
                             "candidate": expected["candidate"]},
            }
            if len(json.dumps(fixture, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()) <= MAX_BYTES:
                return fixture
        except (AttributeError, KeyError, TypeError, ValueError):
            # Optional golden data should not prevent delivery of the verified release policy.
            continue
    return None
