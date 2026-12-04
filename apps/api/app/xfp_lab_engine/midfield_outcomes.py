"""Same-event outcome evidence for the optional midfield improvement."""

from math import isfinite

from .actions import CARRIES, KEYS, TRANSFERS, measured_pc, positive
from .fw5 import RETAINED_OUTCOMES


MIDFIELD_WEIGHTS = {
    "MF2": {
        "S-PASS": 25, "P-PASS": 25, "G-PASS": 7, "MF_COMPLETE_PASS": 25,
        "MF_KEEP_CARRY": 10, "S-DRIBBLE": 4, "S-BREAKTHROUGH": 4,
    },
    "MF3": {
        "S-DRIBBLE": 16, "S-BREAKTHROUGH": 15, "P-BREAKTHROUGH": 7, "P-DRIBBLE": 5,
        "S-PASS": 5, "S-CROSS": 2, "MF_DRIBBLE_ESCAPE": 20, "MF_BREAKTHROUGH_ESCAPE": 24,
        "MF_PRESSURE_RELEASE": 6,
    },
    "MF5": {
        "S-TACKLE": 10, "S-INTERCEPT": 10, "S-ACQUISITION": 10, "S-DUEL": 5,
        "MF_REGAINED_BALL": 30, "MF_DISRUPT_ATTACK": 25, "MF_VERIFIED_PRESS": 10,
    },
}

MIDFIELD_LABELS = {
    "MF_COMPLETE_PASS": "완료한 패스·크로스",
    "MF_KEEP_CARRY": "공을 지킨 드리블·돌파",
    "MF_DRIBBLE_ESCAPE": "성공한 드리블",
    "MF_BREAKTHROUGH_ESCAPE": "성공한 돌파",
    "MF_PRESSURE_RELEASE": "경합 상태에서 통제를 높인 연결",
    "MF_REGAINED_BALL": "아군 소유를 확보한 수비",
    "MF_DISRUPT_ATTACK": "상대 소유를 끊은 수비",
    "MF_VERIFIED_PRESS": "행위자가 확인된 압박",
}

_FAILED_TAGS = {"fail", "failure", "lost", "possession lost"}
_FAILED_POSSESSION = {"lost", "opponent_controlled"}
_LOOSE_POSSESSION = {"loose", "loose_ball"}
_KEEPER_EVENTS = {"Catching", "Punching", "Save"}
_DISRUPTION_BASE = {
    "Tackle": 60, "Intercept": 60, "Acquisition": 57, "Duel": 56,
    "Clear": 56, "Cutout": 58, "Block": 58, "Catching": 58, "Punching": 56, "Save": 57,
}
_OFFENSIVE_BASE = {"Pass": 59, "Cross": 57, "Dribble": 57, "Breakthrough": 60}


def _own_event_scores(event, effects):
    suffix = KEYS.get(event["event_type"], event["event_type"].upper())
    scores = {}
    for effect in effects:
        code = effect.get("code", "")
        if (code[2:] != suffix or effect.get("match_id") != event["match_id"]
                or effect.get("event_id") != event["event_id"]
                or effect.get("actor_id", event["actor_id"]) != event["actor_id"]
                or effect.get("outcome") == "failure"
                or effect.get("evidence") in {"recovery_support", "space_created", "legacy_shot_block_xg"}):
            continue
        score = effect.get("effect_score")
        if type(score) in (float, int) and isfinite(score) and 50 < score <= 100:
            scores[code[0]] = max(score, scores.get(code[0], 50))
    return scores


def _independent_pc(event):
    if event.get("pc_state") != "independent_frames" or event.get("pc_event_aligned") is not True:
        return None, None
    return measured_pc(event)


def _possession_quality(event, scores, before, change):
    kind = event["event_type"]
    base = _OFFENSIVE_BASE[kind]
    measured = max((value for family, value in scores.items() if family in {"S", "P", "G"}), default=base)
    quality = base + min(6, .35 * max(0, measured - base))
    if (kind in TRANSFERS and event.get("pass_receiver_verified") is True and before is not None
            and before + change > 0):
        quality += 4 * (before + change)
    return quality


def _escape_evidence(event, scores, before, change):
    kind = event["event_type"]
    if kind in TRANSFERS:
        if before is not None and before <= .10 and round(change, 4) >= .02:
            return "MF_PRESSURE_RELEASE", 60 + min(8, 20 * change)
        return None

    code, quality = ("MF_DRIBBLE_ESCAPE", 57) if kind == "Dribble" else ("MF_BREAKTHROUGH_ESCAPE", 61)
    if before is not None and before < 0 and change > 0:
        quality += 6 + min(5, 20 * change)
    elif before is not None and before <= .10 and round(change, 4) >= .02:
        quality += 3 + min(3, 10 * change)
    if (positive(epv := event.get("epv_delta")) and epv <= 1 and "P" in scores
            and (change is None or round(change, 4) >= -.01)):
        quality += min(4, .2 * max(0, scores["P"] - 60))
    return code, quality


def _recovery_evidence(event, scores, possession, loose, out):
    kind = event["event_type"]
    measured = max((score for family, score in scores.items() if family in {"D", "S", "P"}), default=None)
    success = event.get("outcome") == "success"
    if kind == "Press":
        if event.get("press_actor_verified") is not True or not (success or measured is not None):
            return None
        if not loose and not out and possession in RETAINED_OUTCOMES:
            return "MF_REGAINED_BALL", max(69, measured or 69)
        return "MF_VERIFIED_PRESS", 54 + min(8, .3 * ((measured or 54) - 50))
    if kind not in _DISRUPTION_BASE or (kind in _KEEPER_EVENTS and measured is None):
        return None
    if not success and measured is None:
        return None
    if not loose and not out and (possession in RETAINED_OUTCOMES or (kind == "Acquisition" and success)):
        return "MF_REGAINED_BALL", max(69, measured or 69)
    # A successful clearance, an open ball and a recovery with unknown possession
    # support the disruption slot. Reserve the stronger grade for actual possession.
    base = _DISRUPTION_BASE[kind] - 2 * int(loose or out)
    return "MF_DISRUPT_ATTACK", min(68, base + .4 * max(0, (measured or base) - base))


def midfield_outcome_effects(event, scored_effects):
    """Produce at most one candidate effect for each relevant midfield axis."""
    identity = {field: event.get(field) for field in ("match_id", "event_id", "clip_id", "actor_id")}
    if not all(identity.values()):
        return []
    tags = {tag.strip().casefold() for tag in (event.get("provenance") or {}).get("tags", ())}
    possession = event.get("possession_outcome")
    if event.get("outcome") == "failure" or tags & _FAILED_TAGS or possession in _FAILED_POSSESSION:
        return []
    loose = possession in _LOOSE_POSSESSION or "loose ball" in tags
    out = possession == "out" or "ball out" in tags
    kind = event["event_type"]
    scores = _own_event_scores(event, scored_effects)
    evidence = []
    if kind in TRANSFERS | CARRIES and event.get("outcome") == "success" and not loose and not out:
        before, change = _independent_pc(event)
        code = "MF_COMPLETE_PASS" if kind in TRANSFERS else "MF_KEEP_CARRY"
        evidence.append((code, _possession_quality(event, scores, before, change)))
        if (escape := _escape_evidence(event, scores, before, change)) is not None:
            evidence.append(escape)
    elif (recovery := _recovery_evidence(event, scores, possession, loose, out)) is not None:
        evidence.append(recovery)
    return [{**identity, "code": code, "effect_score": round(score, 2), "evidence": code,
             "outcome": event.get("outcome"), "axis_context": list(event.get("axis_context") or ())}
            for code, score in evidence]
