"""FinePlay lab six-axis aggregation from the v2 verification replay."""

from collections import defaultdict
import json
from math import floor, isfinite
from pathlib import Path
from statistics import mean

from .axis_conditions import matches_axis_condition
from .fw5 import LINK_EFFECTS, with_link_outcomes
from .fw6 import (ACQUISITION_EPV_EFFECT, ATTACK_TRANSITION_BASIS, INTERVENTION_MODELS, OPPONENT_EPV_BASES,
                           PRESS_REGION_EFFECT, with_front_interventions)


CATALOG_PATH = Path(__file__).with_name("xfp-v2-axis-catalog.json")
POSITIONS = ("FW", "MF", "DF", "GK")
FLOOR = 50
CEILING = 100
FIXED_TOTAL_WEIGHT = "fixed-total-weight"
OBSERVED_WEIGHT = "observed-weight"
SUPPORT = {"recovery_support", "space_created"}
RELATED_GATES = {"controlled_play", "unconfirmed_own_buildup", "unconfirmed_gk_short_buildup"}


def load_catalog(path=CATALOG_PATH):
    catalog = json.loads(path.read_text(encoding="utf-8"))
    valid_actions = set(catalog["actions"])
    if len(valid_actions) != len(catalog["actions"]):
        raise ValueError("Duplicate action codes in axis catalog")
    ids = {axis["id"] for axis in catalog["axes"]}
    if len(catalog["axes"]) != 24 or ids != {f"{position}{index}" for position in POSITIONS for index in range(1, 7)}:
        raise ValueError("The axis catalog must contain six axes for each of FW, MF, DF, and GK")
    for axis in catalog["axes"]:
        tiers = [set(axis[key]) for key in ("core", "major", "general")]
        position_evidence = axis.get("position_evidence", {})
        if set(position_evidence) & valid_actions:
            raise ValueError(f"{axis['id']}: position evidence must have a separate code")
        weights = list((axis["core"] | axis["major"] | position_evidence).values())
        if set.union(*tiers) != valid_actions or sum(map(len, tiers)) != len(valid_actions):
            raise ValueError(f"{axis['id']}: each action must have one tier")
        if axis["position"] != axis["id"][:2] or not axis["core"] or sum(weights) != 100:
            raise ValueError(f"{axis['id']}: invalid position or direct weights")
        if min(weights) <= 0 or not set(axis["gates"]) <= tiers[0] | tiers[1]:
            raise ValueError(f"{axis['id']}: invalid direct rule")
        related = axis.get("related", {})
        if related and (axis.get("related_gate") not in RELATED_GATES or not set(related) <= valid_actions
                        or any(type(weight) is not int or not 0 < weight < 100 for weight in related.values())):
            raise ValueError(f"{axis['id']}: invalid related rule")
    return catalog


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _group_observations(effects, known_codes):
    events = {}
    for effect in effects:
        score = effect.get("effect_score")
        if score is None:
            continue
        if not _number(score) or not FLOOR <= score <= CEILING or effect["code"] not in known_codes:
            raise ValueError("Unknown action code or invalid effect score")
        event_id = effect["match_id"], effect["event_id"]
        clip_id = effect["match_id"], effect["clip_id"]
        if any(value is None or value == "" for value in (*event_id, *clip_id)):
            raise ValueError("Scored effects require a match, clip, and original event identifier")
        event = events.setdefault(event_id, (clip_id, {}))
        if event[0] != clip_id:
            raise ValueError(f"Different clips for event {event_id!r}")
        previous = event[1].setdefault(effect["code"], effect)
        if previous != effect:
            raise ValueError(f"Conflicting observations for event {event_id!r} and {effect['code']}")
    return events


def _passes_gate(effect, gate, long_distance):
    if gate is None:
        return True
    context = effect.get("axis_context") or []
    distance = effect.get("pass_distance_m")
    if gate == "gk_short_buildup":
        return "own_buildup" in context and _number(distance) and 0 < distance < long_distance
    if gate == "gk_long_distribution":
        return _number(distance) and distance >= long_distance
    if gate == "controlled_play":
        return "controlled_play" in context and effect.get("outcome") != "failure"
    return gate in context


def _passes_related_gate(effect, gate, long_distance):
    context = effect.get("axis_context") or []
    if gate == "controlled_play":
        return gate in context
    if "opponent_half_origin" in context:
        return False
    if gate == "unconfirmed_gk_short_buildup":
        distance = effect.get("pass_distance_m")
        return distance is None or (_number(distance) and 0 < distance < long_distance)
    return gate == "unconfirmed_own_buildup" and "own_buildup" not in context


def _axis_result(axis, events, catalog, aggregation, condition_facts):
    weights = axis["core"] | axis["major"] | axis.get("position_evidence", {})
    general_codes = set(axis["general"])
    related_weights = axis.get("related", {})
    long_distance = catalog["gkLongDistributionMinMeters"]
    carry_axis = axis["id"] == "FW4"
    press_axis = axis["id"] == "FW6"
    direct_by_code = defaultdict(list)
    carry_pc_bonus_by_code = defaultdict(float)
    general_by_clip = defaultdict(float)
    related_by_clip = defaultdict(float)
    support_by_result = defaultdict(float)
    direct_count = support_count = related_count = 0
    conditions = axis.get("conditions", {})
    for (match, event_id), (clip, effects) in events.items():
        if axis["id"] in {"FW5", "DF4"}:
            effects = with_link_outcomes(effects, pass_only=axis["id"] == "DF4")
        if press_axis:
            effects = with_front_interventions(effects)
        if carry_axis and any(code in weights and effect.get("outcome") == "failure"
                              for code, effect in effects.items()):
            continue
        direct = []
        support = []
        strongest_general = strongest_related = 0
        for effect in effects.values():
            code = effect["code"]
            if code not in weights and code not in general_codes:
                continue
            rule = conditions.get(code)
            if rule:
                source_id = effect.get("source_event_id") or event_id
                if not matches_axis_condition(rule, condition_facts.get((match, source_id), {})):
                    continue
            gain = effect["effect_score"] - FLOOR
            gate = None if rule and rule.get("useDefaultGate") is False else axis["gates"].get(code)
            direct_match = code in weights and _passes_gate(effect, gate, long_distance)
            if press_axis and code in INTERVENTION_MODELS:
                direct_match = direct_match and effect.get("outcome") == "success" and (
                    effect.get("basis") in {"pc", ATTACK_TRANSITION_BASIS, "xg"} or effect.get("basis") in OPPONENT_EPV_BASES)
            if press_axis and code in {"D-PRESS", "S-PRESS"}:
                direct_match = direct_match and effect.get("outcome") != "failure" and (
                    effect.get("basis") == ("opponent_epv_drop" if code == "D-PRESS" else "pc"))
            is_support = effect.get("evidence") in SUPPORT
            if gain == 0 and (not direct_match or is_support):
                continue
            if is_support:
                linked = effect.get("linked_event_id")
                credit = effect.get("support_credit")
                if linked and _number(credit) and credit > 0:
                    allocated = min(catalog["indirectCap"], credit)
                    if direct_match:
                        support.append((allocated, linked))
                    else:
                        strongest_general = max(strongest_general, allocated)
            elif direct_match:
                direct.append((code, gain))
            elif code in related_weights and _passes_related_gate(effect, axis["related_gate"], long_distance):
                strongest_related = max(strongest_related, gain * related_weights[code] / 100)
            else:
                strongest_general = max(strongest_general, gain)
        if direct:
            if carry_axis:
                # An independently verified near-neutral PC is supporting evidence, not a second winner.
                maintained = {"S-" + code[2:] for code, _ in direct if code.startswith("P-")
                              and effects[code].get("outcome") == "success"
                              and effects[code].get("carry_pc_evidence") == "maintained"}
                direct = [(code, gain) for code, gain in direct if code not in maintained]
            code, gain = max(direct, key=lambda item: (item[1] * weights[item[0]], weights[item[0]], item[0]))
            direct_by_code[code].append(gain)
            direct_count += 1
            if carry_axis and code.startswith("P-") and effects[code].get("outcome") == "success":
                evidence = effects[code].get("carry_pc_evidence")
                if evidence == "maintained":
                    carry_pc_bonus_by_code[code] += 0.5
                elif evidence == "improved" and any(other == "S-" + code[2:] for other, _ in direct):
                    carry_pc_bonus_by_code[code] += 1
        elif support:
            credit, linked = max(support, key=lambda item: item[0])
            support_by_result[(match, linked)] += credit
            support_count += 1
        elif strongest_related:
            related_by_clip[clip] = max(related_by_clip[clip], strongest_related)
            related_count += 1
        elif strongest_general:
            general_by_clip[clip] += strongest_general / (CEILING - FLOOR)

    observed_weight = sum(weights[code] for code in direct_by_code)
    coverage = observed_weight / 100
    weighted_gains = [mean(gains) * weights[code] for code, gains in direct_by_code.items()]
    fixed_total_direct_score = FLOOR + sum(gain / 100 for gain in weighted_gains)
    direct_score = (FLOOR + sum(weighted_gains) / observed_weight
                    if aggregation == OBSERVED_WEIGHT and 0 < observed_weight < 100 else fixed_total_direct_score)
    carry_pc_bonus = sum(bonus * weights[code] / (100 * len(direct_by_code[code]))
                         for code, bonus in carry_pc_bonus_by_code.items())
    support_lift = min(catalog["indirectCap"], sum(support_by_result.values()))
    general_cap = catalog["generalCap"]
    related_lift = min(general_cap, sum(related_by_clip.values()))
    general_strength = sum(min(1, amount) for amount in general_by_clip.values())
    general_lift = min(general_cap - related_lift,
                       general_cap * general_strength / (catalog["generalSaturation"] + general_strength))
    if direct_count >= catalog["minEvidence"] and coverage >= catalog["minDirectCoverage"]:
        status = "OBSERVED"
    elif direct_count or support_count or related_by_clip or general_strength > 0:
        status = "NEEDS_EVIDENCE"
    else:
        status = "UNOBSERVED"
    return {
        "axis_id": axis["id"], "name": axis["name"],
        "score": round(min(CEILING, direct_score + support_lift + related_lift + general_lift + carry_pc_bonus), 2),
        "direct_score": round(direct_score, 2), "fixed_total_direct_score": round(fixed_total_direct_score, 2),
        "direct_evidence": direct_count, "direct_coverage": coverage,
        **({"carry_pc_bonus": round(carry_pc_bonus, 2)} if carry_axis else {}),
        "support_evidence": support_count, "support_lift": round(support_lift, 2), "general_lift": round(general_lift, 2),
        "related_events": related_count, "related_clips": len(related_by_clip), "related_lift": round(related_lift, 2),
        "status": status,
    }


def axis_reference_source(catalog, action_score_version):
    return f"{catalog['version']}:{action_score_version}"


def observed_display_score(base):
    """Round the score for an axis with direct evidence and retain its 51-point minimum."""
    return max(FLOOR + 1, floor(base + 0.5))


def calculate_radar(position, effects, catalog, *, calibration=None, display_confidence=False,
                    aggregation=FIXED_TOTAL_WEIGHT, condition_facts=None):
    """Return six axis values for one position and one mapped player."""
    if position not in POSITIONS:
        raise ValueError(f"Unknown position group {position!r}")
    if aggregation not in (FIXED_TOTAL_WEIGHT, OBSERVED_WEIGHT):
        raise ValueError(f"Unknown axis aggregation {aggregation!r}")
    actors = {effect["actor_id"] for effect in effects if effect.get("actor_id") is not None}
    if len(actors) > 1:
        raise ValueError("Provide effects for one player at a time")
    known_codes = set(catalog["actions"]) | LINK_EFFECTS.keys() | {ACQUISITION_EPV_EFFECT, PRESS_REGION_EFFECT} | {
        code for axis in catalog["axes"] for code in axis.get("position_evidence", {})
    }
    events = _group_observations(effects, known_codes)
    axes = sorted((axis for axis in catalog["axes"] if axis["position"] == position), key=lambda axis: axis["id"])
    results = [_axis_result(axis, events, catalog, aggregation, condition_facts or {}) for axis in axes]
    if calibration is not None:
        for row in results:
            score, status = calibration.evaluate(row["axis_id"], row["score"], row["direct_evidence"], row["direct_coverage"])
            row.update(calibrated_score=round(score, 2) if score is not None else None,
                       calibration_status=status, calibration_version=calibration.version)
    if display_confidence:
        for row in results:
            count = row["direct_evidence"]
            if count == 0:
                continue
            mapped = calibration.map_score(row["axis_id"], row["score"]) if calibration is not None else None
            base = row["score"] if mapped is None else mapped
            row.update(display_score=observed_display_score(base), display_evidence_count=count,
                       display_confidence_multiplier=1.0, display_score_basis="RAW" if mapped is None else "CALIBRATED")
    return results
