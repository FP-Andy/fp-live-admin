"""FW1 candidate replay. Production action scores and the other axes use their existing rules."""

from bisect import bisect_left, bisect_right
from collections import defaultdict

from .actions import SHOT_OUTCOMES, event_key, positive, raw_to_percentile, score_at_rank
from ..xfp_score import shot_placement_quality
from .model_math import shot_preview_score
from .axes import CEILING, FIXED_TOTAL_WEIGHT, calculate_radar, observed_display_score


CARRIES = {"Dribble", "Breakthrough"}
MAX_PREPARATION = 2.0


def finishing_shot_score(outcome, xg, xgot, baseline, config, *, goal_reference=None):
    """Value actual goals by difficulty and other on-target shots by their execution."""
    if outcome not in {"goal", "on_target"} or not positive(xg) or xg > 1:
        return baseline
    xg_rank = raw_to_percentile("", xg, "goal")
    if xg_rank is None:
        return baseline
    difficulty = 1.0 - xg_rank
    if outcome == "goal":
        rank = difficulty
        if goal_reference:
            midrank = (bisect_left(goal_reference, xg) + bisect_right(goal_reference, xg)) / (2 * len(goal_reference))
            rank = 1.0 - midrank
    elif positive(xgot) and xgot <= 1:
        quality = shot_placement_quality({"action": "Shot On Target", "xg": xg, "xgot": xgot})
        rank = quality + 0.35 * difficulty * quality * (1.0 - quality)
    else:
        rank = 0.5
    return score_at_rank(config["shot_outcomes"][outcome], rank)


def _preparation_value(before, after, cap):
    if not all(type(value) in (float, int) and 0 <= value <= 1 for value in (before, after)):
        return 0.0
    gain = round(after - before, 4)
    if gain <= 0.01:
        return 0.0
    return cap * min(1.0, gain / 0.06)


def preparation_for_player(events, actor_id):
    """Credit own location gains. A returned pass needs an explicit, same-possession link."""
    if not actor_id:
        raise ValueError("Finishing preparation requires a player identifier")
    by_event = {event_key(event): event for event in events}
    candidates = []
    for event in by_event.values():
        if event.get("outcome") != "success" or not event.get("clip_id"):
            continue
        kind = event["event_type"]
        if kind in CARRIES and event.get("actor_id") == actor_id:
            value = _preparation_value(event.get("shot_location_before"), event.get("shot_location_after"), 1.5)
            keys = [event_key(event)]
        elif kind == "Pass" and event.get("receiver_actor_id") == actor_id and event.get("return_for_event_id"):
            outgoing_key = event["match_id"], event["return_for_event_id"]
            outgoing = by_event.get(outgoing_key)
            if (
                not outgoing or outgoing_key == event_key(event) or event.get("actor_id") in (None, actor_id)
                or outgoing["event_type"] != "Pass" or outgoing.get("outcome") != "success"
                or outgoing.get("actor_id") != actor_id or outgoing.get("receiver_actor_id") != event["actor_id"]
                or not event.get("team") or outgoing.get("team") != event["team"]
                or not event.get("possession_id") or outgoing.get("possession_id") != event["possession_id"]
                or outgoing.get("clip_id") != event["clip_id"]
                or type(event.get("event_order")) is not int or type(outgoing.get("event_order")) is not int
                or outgoing["event_order"] >= event["event_order"]
            ):
                continue
            value = _preparation_value(outgoing.get("shot_location_before"), event.get("shot_location_after"), 0.75)
            keys = [outgoing_key, event_key(event)]
            kind = "Return Pass"
        else:
            continue
        if value > 0:
            candidates.append({"kind": kind, "clip_key": (event["match_id"], event["clip_id"]),
                               "event_keys": keys, "points": round(value, 4)})
    return candidates


def _fpc_shot(effect, event, config, *, ordered):
    raw_xg = event.get("xg")
    if effect["outcome"] not in SHOT_OUTCOMES or not positive(raw_xg):
        return effect
    row = {"action": SHOT_OUTCOMES[effect["outcome"]], "xg": raw_xg, "xgot": event.get("xgot")}
    score = shot_preview_score(row, config["shot_outcomes"][effect["outcome"]], ordered=ordered)
    return {**effect, "effect_score": round(score)} if score is not None else effect


def replay_fw1(effects, events, actor_id, catalog, config, *, goal_reference=None, use_ordered_shots=False,
               aggregation=FIXED_TOTAL_WEIGHT, condition_facts=None):
    """Compare FW1 for one player with the same tagged shots and the same evidence rules."""
    effects = [effect for effect in effects if effect.get("actor_id") == actor_id]
    by_event = {event_key(event): event for event in events}
    baseline_effects = effects
    if use_ordered_shots:
        baseline_effects = [_fpc_shot(effect, by_event.get(event_key(effect), {}), config, ordered=False)
                            if effect["code"] == "G-SHOT" else effect for effect in effects]
    baseline = calculate_radar("FW", baseline_effects, catalog, display_confidence=True,
                               condition_facts=condition_facts)[0]
    preparation = preparation_for_player(events, actor_id)
    by_clip = defaultdict(float)
    credited = set()
    for evidence in preparation:
        clip = evidence["clip_key"]
        by_clip[clip] = max(by_clip[clip], evidence["points"])
        credited.update(evidence["event_keys"])

    candidate_effects = []
    for effect in effects:
        source = by_event.get(event_key(effect), {})
        if effect["code"] == "G-SHOT":
            if use_ordered_shots:
                candidate_effects.append(_fpc_shot(effect, source, config, ordered=True))
            else:
                score = finishing_shot_score(effect["outcome"], source.get("xg"), source.get("xgot"),
                                             effect["effect_score"], config, goal_reference=goal_reference)
                candidate_effects.append({**effect, "effect_score": score})
        elif event_key(effect) not in credited:
            candidate_effects.append(effect)
    result = calculate_radar("FW", candidate_effects, catalog, aggregation=aggregation,
                             condition_facts=condition_facts)[0]
    setup = min(MAX_PREPARATION, sum(by_clip.values()), catalog["generalCap"] - result["general_lift"])
    generic = result["general_lift"]
    if baseline["general_lift"] > generic + setup:
        setup = 0.0
        result["general_lift"] = baseline["general_lift"]
    result["finish_preparation_lift"] = round(setup, 2)
    result["score"] = round(min(CEILING, result["score"] - generic + result["general_lift"] + setup), 2)
    if result["direct_evidence"]:
        result["display_score"] = observed_display_score(result["score"])
    elif setup > 0:
        result["status"] = "NEEDS_EVIDENCE"
    return {"before": baseline, "after": result, "preparation": preparation}
