"""FinePlay lab action evidence and score rules from the v2 verification replay."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
import json
import math
from pathlib import Path

from ..fpa import DEFENSE_RETENTION, DEFENSE_RETENTION_DEFAULT, FIELD_H, FIELD_W, _epv_state_value
from ..xfp_score import raw_to_percentile, shot_outcome_shape
from .fw5 import attacking_duel
from .fw6 import (ACQUISITION_EPV_EFFECT, ATTACK_TRANSITION_BASIS, ATTACK_TRANSITIONS,
                  PRESS_REGION_EFFECT, SECURED_TRANSITIONS, front_context)
from .model_math import ACTION_HALF_WIDTH as HALF_WIDTH, block_defense_threat, combine_defense_epv_ranks, score_at_rank


TARGETS_PATH = Path(__file__).with_name("xfp-v2-target-means.json")
CHANCE_BASES = {"xa", "reception_xg"}
SHOT_OUTCOMES = {"goal": "Goal", "on_target": "Shot On Target", "off_target": "Shot", "blocked": "Blocked Shot"}
TRANSFERS = {"Pass", "Cross"}
CARRIES = {"Dribble", "Breakthrough"}
OFFENSIVE_MOVE = TRANSFERS | CARRIES
PC_MAINTENANCE_TOLERANCE = 0.01
PC_UNAVAILABLE_REASONS = {
    "scene_shared": "SHARED_FRAME_SOURCE", "shared_frames": "SHARED_FRAME_SOURCE",
    "shared_scene_state": "SHARED_FRAME_SOURCE", "insufficient_tags": "INSUFFICIENT_PC_TAGS",
    "missing_before": "MISSING_PC_FRAMES", "missing_after": "MISSING_PC_FRAMES", "missing_frames": "MISSING_PC_FRAMES",
    "unverified_event_alignment": "EVENT_ATTRIBUTION_UNVERIFIED",
}
RECOVERY = {"Tackle", "Intercept", "Acquisition", "Duel", "Press", "Catching", "Save"}
LOOSE_SUPPORT = {"Block", "Cutout", "Clear", "Punching"}
D_EPV = {"Tackle", "Intercept", "Clear", "Cutout", "Duel", "Press"}
DENIED_PROGRESSION = "opponent_epv_gain_denied"
KEYS = {"Be Fouled": "BE_FOULED", "Catching": "CATCH", "Punching": "PUNCH"}
BASIS_FAMILY = {
    "xg": "goal", "shot_xgot": "goal", "xa": "goal", "reception_xg": "goal", "linked_shot_xg": "goal",
    "epv": "progression", "opponent_epv_drop": "progression", "restart_epv": "progression",
    DENIED_PROGRESSION: "progression",
    "opponent_epv_at_stop": "defense",
    ATTACK_TRANSITION_BASIS: "defense",
    "legacy_defense_epv": "defense", "claim_epv": "gk_claim", "save_xgot": "save_xgot", "pc": "possession",
}
MODEL = {basis: "EPV" for basis in BASIS_FAMILY}
MODEL.update({basis: "xG" for basis in ("xg", "shot_xgot", "xa", "reception_xg", "linked_shot_xg", "save_xgot")})
MODEL["pc"] = "PC"


def positive(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return value > 0 and math.isfinite(value)
    except OverflowError:
        return False


def event_key(event):
    return event["match_id"], event["event_id"]


def event_links(events):
    by_id = {}
    for event in events:
        key = event_key(event)
        if key in by_id:
            raise ValueError(f"Duplicate event {key!r}")
        by_id[key] = event
    return by_id


def linked_event(event, by_id, field):
    linked_id = event.get(field)
    if event.get("cause_verified") is not True or not linked_id:
        return None
    linked = by_id.get((event["match_id"], linked_id))
    if linked is None or linked_id == event["event_id"]:
        return None
    if event.get("team") is not None and linked.get("team") is not None and event["team"] != linked["team"]:
        return None
    if event.get("actor_id") is not None and event.get("actor_id") == linked.get("actor_id"):
        return None
    return linked


def measured_pc(event):
    """Return actor-relative before PC and delta from two adequately tagged frames."""
    tags = event.get("pc_min_tags")
    if (type(tags) is not int or tags < 3 or event.get("pc_state") in PC_UNAVAILABLE_REASONS
            or event.get("pc_event_aligned") is False):
        return None, None
    before, after = event.get("pc_before"), event.get("pc_after")
    if before is not None or after is not None:
        if all(isinstance(pc, (int, float)) and not isinstance(pc, bool) and -1 <= pc <= 1
               for pc in (before, after)):
            return before, after - before
        return None, None
    delta = event.get("pc_delta")
    return (None, delta) if isinstance(delta, (int, float)) and not isinstance(delta, bool) and -2 <= delta <= 2 else (None, None)


def _verified_regional_press_pc(event):
    tags = event.get("pc_min_tags")
    value = event.get("press_pc_delta")
    if (event["event_type"] == "Press" and event.get("outcome") != "failure"
            and event.get("press_pc_region_verified") is True and event.get("pc_state") == "independent_frames"
            and event.get("pc_event_aligned") is True and type(tags) is int and tags >= 3
            and type(value) in (int, float) and -2 <= value <= 2):
        return value
    return None


def regional_press_pc(event):
    """Read positive measured PC for a Press region, without assigning it to a player."""
    value = _verified_regional_press_pc(event)
    return value if positive(value) else None


def opponent_epv_loss(event):
    measured = event.get("opponent_epv_drop")
    if type(measured) in (int, float) and -1 <= measured <= 1:
        return measured
    before, after = event.get("opponent_epv_before"), event.get("opponent_epv_after")
    if before is not None or after is not None:
        if all(isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1
               for value in (before, after)):
            return before - after
        return None
    return None


def attack_transition(event):
    """Value the attacking state created at the intervention, with a loose-ball control factor."""
    kind = event["event_type"]
    if kind not in ATTACK_TRANSITIONS or event.get("outcome") != "success" or not event.get("actor_id"):
        return None
    tags = {tag.strip().lower() for tag in ((event.get("provenance") or {}).get("tags") or ())}
    possession = event.get("possession_outcome")
    if tags & {"fail", "failure", "ball out", "possession lost", "lost"} or possession in {"out", "lost", "opponent_controlled"}:
        return None
    x, y = event.get("intervention_x_adj"), event.get("intervention_y")
    if type(x) not in (int, float) or type(y) not in (int, float) or not (0 <= x <= FIELD_W and 0 <= y <= FIELD_H):
        return None
    own_epv = _epv_state_value(x, y)
    if kind in SECURED_TRANSITIONS:
        if "loose ball" in tags or possession in {"loose", "loose_ball"}:
            return None
        return own_epv, 1.0, "secured"
    _, delta = measured_pc(event)
    if (delta is not None and event.get("pc_state") == "independent_frames" and event.get("pc_same_point") is True
            and (after := event.get("pc_after")) is not None):
        return own_epv, (after + 1) / 2, "same_point_pc"
    return own_epv, DEFENSE_RETENTION.get(kind, DEFENSE_RETENTION_DEFAULT), "loose_ball_prior"


def derive_actions(event, by_id, *, nonpositive_models=None):
    """Produce at most one action per effect on an event, using observed evidence only."""
    event_type, outcome = event["event_type"], event.get("outcome")
    tags = (event.get("provenance") or {}).get("tags") or ()
    failure = outcome == "failure" or any(tag.strip().lower() in {"fail", "failure"} for tag in tags)
    if event_type in CARRIES and failure:
        return []
    actions = []
    before_pc, pc_delta = measured_pc(event)
    # Escape is based on PC, so a historical tag cannot substitute for the before value.
    axis_context = set(event.get("axis_context") or ()) - {"press_escape", "attacking_duel", "front_press", "front_intervention"}
    if context := front_context(event):
        axis_context.add(context)
    if event_type in OFFENSIVE_MOVE and outcome == "success":
        axis_context.add("controlled_play")
    possession = event.get("possession_outcome")
    if possession == "actor_controlled":
        axis_context.add("actor_controlled")
    if attacking_duel(event):
        axis_context.add("attacking_duel")
    if event_type in OFFENSIVE_MOVE and before_pc is not None and before_pc < 0 and positive(pc_delta):
        axis_context.add("press_escape")

    def emit(effect, basis, raw, *, evidence=None, link=None, denied_gain=None):
        if not positive(raw):
            if nonpositive_models is not None and type(raw) in (int, float) and (raw == 0 or positive(-raw)):
                nonpositive_models.add(MODEL[basis])
            return
        context = axis_context
        if event_type == "Press" and effect == "S" and event.get("press_pc_region_verified") is True:
            context = axis_context - {"front_press"}
        actions.append({
            "match_id": event["match_id"], "event_id": event["event_id"],
            "code": f"{effect}-{KEYS.get(event_type, event_type.upper())}",
            "basis": basis, "raw": raw, "outcome": outcome,
            "evidence": evidence or basis, "linked_event_id": link and link["event_id"],
            "legacy_score": event.get("legacy_score"), "xg": event.get("xg"),
            "axis_context": sorted(context),
            **({"chance_tag": True} if basis in CHANCE_BASES else {}),
            **({DENIED_PROGRESSION: denied_gain} if denied_gain is not None else {}),
        })

    def emit_defensive_epv(basis, raw):
        denied = event.get(DENIED_PROGRESSION)
        eligible = event_type in {"Tackle", "Intercept", "Clear", "Cutout", "Catching", "Punching"} or (
            event_type == "Block" and event.get("incoming_type") in {"delivery", "pass", "cross"}
        )
        if eligible and outcome != "failure" and positive(denied) and denied <= 1:
            if not positive(raw):
                emit("D", DENIED_PROGRESSION, denied)
            else:
                emit("D", basis, raw, denied_gain=denied)
        else:
            emit("D", basis, raw)

    if event_type in OFFENSIVE_MOVE and not failure:
        emit("P", "epv", event.get("epv_delta"))
        if (actions and event_type in CARRIES and outcome == "success"
                and possession in {None, "actor_controlled"}
                and event.get("pc_state") == "independent_frames" and event.get("pc_event_aligned") is True
                and before_pc is not None):
            # Compare at the same precision as the PC model's frame estimates.
            observed_change = round(pc_delta, 4)
            if abs(observed_change) <= PC_MAINTENANCE_TOLERANCE:
                actions[0]["carry_pc_evidence"] = "maintained"
            elif observed_change > PC_MAINTENANCE_TOLERANCE:
                actions[0]["carry_pc_evidence"] = "improved"
        emit("S", "pc", pc_delta)

    if event_type in TRANSFERS and not failure and event.get("chance_tag") is True:
        # xA and reception_xg can both carry the FPA destination estimate.
        # Require the chance tag before either field can give goal credit.
        basis = "xa" if positive(event.get("xa")) else "reception_xg"
        shot = linked_event(event, by_id, "linked_shot_id")
        emit("G", basis, event.get(basis), link=shot if shot and shot["event_type"] == "Shot" else None)

    if event_type == "Shot" and outcome in SHOT_OUTCOMES:
        if outcome in {"goal", "on_target"} and positive(event.get("xgot")) and positive(event.get("xg")):
            emit("G", "shot_xgot", event["xgot"])
        else:
            emit("G", "xg", event.get("xg"))

    if event_type == "Penetration":
        direct = event.get("epv_delta")
        space = event.get("space_epv_delta")
        if positive(space) and (not positive(direct) or space > direct):
            teammate = linked_event(event, by_id, "linked_progression_id")
            emit("P", "epv", space, evidence="off_ball_progression", link=teammate)
        else:
            emit("P", "epv", direct, evidence="direct_reception" if event.get("direct_reception_verified") else "off_ball_progression")
        if event.get("pc_same_point") is True:
            emit("S", "pc", pc_delta, evidence="off_ball_control")

    if event_type == "Be Fouled":
        emit("P", "restart_epv", event.get("restart_epv_delta"))

    if transition := attack_transition(event):
        own_epv, control, control_source = transition
        available_epv = round(own_epv * control, 6)
        if positive(available_epv):
            emit("P", ATTACK_TRANSITION_BASIS, available_epv)
            actions[-1].update(own_epv_at_intervention=own_epv, transition_control=control,
                               transition_control_source=control_source)

    if event_type in D_EPV or event_type == "Block":
        stopped_shot = event.get("opponent_shot_xg")
        prevented_epv = opponent_epv_loss(event)
        if event_type == "Block" and event.get("incoming_type") in (None, "", "shot") and positive(stopped_shot):
            evidence = "legacy_shot_block_xg" if event.get("legacy_shot_block_xg") is True else "shot_block"
            emit("D", "xg", stopped_shot, evidence=evidence)
        elif event_type == "Block" and event.get("incoming_type") == "unknown":
            pass
        elif prevented_epv is not None:
            emit_defensive_epv("opponent_epv_drop", prevented_epv)
        elif positive(event.get("opponent_epv_at_stop")) and event["opponent_epv_at_stop"] <= 1:
            emit_defensive_epv("opponent_epv_at_stop", event["opponent_epv_at_stop"])
        else:
            emit_defensive_epv("legacy_defense_epv", event.get("legacy_defense_epv"))
    if event_type == "Save":
        emit("D", "save_xgot", event.get("xgot"))
    if event_type in {"Catching", "Punching"}:
        emit_defensive_epv("claim_epv", event.get("claim_epv"))

    regional_pc = _verified_regional_press_pc(event)
    if regional_pc is not None and not failure:
        emit("S", "pc", regional_pc, evidence="press_region_control")
    if not positive(regional_pc) and event_type in RECOVERY | LOOSE_SUPPORT and event.get("pc_same_point") is True and not failure:
        evidence = "direct_control" if possession == "actor_controlled" else "opponent_control_reduced"
        if event_type not in LOOSE_SUPPORT:
            emit("S", "pc", pc_delta, evidence=evidence)
        elif possession != "out" and not {"Fail", "Ball Out"}.intersection((event.get("provenance") or {}).get("tags") or ()):
            emit("S", "pc", pc_delta, evidence="loose_ball_position")
    return actions


def load_config(path=TARGETS_PATH):
    config = json.loads(path.read_text(encoding="utf-8"))
    for code, center in (config["means"] | config["shot_outcomes"]).items():
        if not positive(center) or not 60 <= center <= 90:
            raise ValueError(f"{code}: score center must be between 60 and 90")
    if set(config["shot_outcomes"]) != set(SHOT_OUTCOMES):
        raise ValueError("Missing or unknown shot outcome")
    if not config["means"]["D-BLOCK"] + HALF_WIDTH <= config["verified_shot_block_cap"] <= 100:
        raise ValueError("Shot block cap must cover the base interval and stay within 100")
    return config


def reference_key(action):
    outcome = action.get("outcome") if action["code"] == "G-SHOT" else None
    return action["code"], action["basis"], outcome


def score_action(action, config, reference):
    code, basis, raw = action["code"], action["basis"], action["raw"]
    if not positive(raw):
        raise ValueError(f"{code}: scoring requires a positive measured value")
    values = reference.get(reference_key(action))
    if values:
        rank = (bisect_left(values, raw) + bisect_right(values, raw)) / (2 * len(values))
        rank_source = "frozen_reference"
    else:
        rank = raw_to_percentile("", raw, BASIS_FAMILY[basis])
        if basis == "shot_xgot":
            shot_type = SHOT_OUTCOMES[action["outcome"]]
            rank = shot_outcome_shape({"action": shot_type, "xg": action["xg"], "xgot": raw})
        if rank is None:
            raise ValueError(f"{code}: missing rank for {basis}")
        rank_source = "existing_anchor"
    if DENIED_PROGRESSION in action:
        denied_rank = raw_to_percentile("", action[DENIED_PROGRESSION], "progression")
        rank = combine_defense_epv_ranks(rank, denied_rank)
    center = config["means"][code]
    if code == "G-SHOT":
        center = config["shot_outcomes"][action["outcome"]]
    base = score_at_rank(center, rank)
    effect_score = base
    if code == "D-BLOCK" and action.get("evidence") == "shot_block":
        threat = block_defense_threat(raw)
        if threat is not None:
            effect_score += threat * (config["verified_shot_block_cap"] - base)
    return {**action, "rank": rank, "rank_source": rank_source, "center": center,
            "base_score": base, "effect_score": effect_score}


def score_front_supplement(event, config):
    """Score optional native quantities that use an existing FW6 action weight."""
    context = front_context(event)
    if context == "front_intervention" and event["event_type"] == "Acquisition":
        # Do not infer prior opponent control for a loose-ball pickup.
        drop = opponent_epv_loss(event)
        basis, raw = ("opponent_epv_drop", drop) if drop is not None else (
            "opponent_epv_at_stop", event.get("opponent_epv_at_stop"))
        code, alias, limit = "S-ACQUISITION", ACQUISITION_EPV_EFFECT, 1
    elif context == "front_press" and (region := regional_press_pc(event)) is not None:
        basis, raw = "pc", region
        code, alias, limit = "S-PRESS", PRESS_REGION_EFFECT, 2
    else:
        return None
    if not positive(raw) or raw > limit or not event.get("clip_id"):
        return None
    result = score_action({"code": code, "basis": basis, "raw": raw}, config, {})
    return {**result, "match_id": event["match_id"], "event_id": event["event_id"], "clip_id": event["clip_id"],
            "actor_id": event["actor_id"], "code": alias, "axis_context": [context],
            "outcome": event.get("outcome"), "evidence": basis}


def choose_event_scores(actions, original_events):
    """Compare scored effects without summing their full base values."""
    groups = defaultdict(list)
    linked_support = defaultdict(list)
    for action in actions:
        groups[event_key(action)].append(action)
        if action["evidence"] in {"recovery_support", "space_created"}:
            linked_support[(action["match_id"], action["linked_event_id"], action["code"][0])].append(action)
    support_credit = {}
    for related in linked_support.values():
        strength = [0.65 + 0.85 * action["rank"] for action in related]
        scale = min(1, 3 / sum(strength))
        support_credit.update({(event_key(action), action["code"]): value * scale
                               for action, value in zip(related, strength)})
    events = []
    for key, scored in groups.items():
        if len({row["code"][0] for row in scored}) != len(scored):
            raise ValueError(f"Duplicate event/effect {key!r}")
        ranked = sorted(scored, key=lambda row: (-row["effect_score"], row["code"]))
        first = ranked[0]
        others = ranked[1:]
        first_is_support = (key, first["code"]) in support_credit
        per_model = {MODEL[first["basis"]]: 0.0}
        for other in others:
            model = MODEL[other["basis"]]
            if model != MODEL[first["basis"]]:
                per_model.setdefault(model, support_credit.get((key, other["code"]), 0.65 + 0.85 * other["rank"]))
        event = original_events[key]
        _, pc = measured_pc(event)
        maintained = (event["event_type"] in TRANSFERS and first["code"].startswith("P-")
                      and event.get("pc_preservation_verified") is True
                      and pc is not None
                      and abs(pc) <= PC_MAINTENANCE_TOLERANCE and "PC" not in per_model)
        if maintained:
            per_model["PC"] = 0.65
        base = round(first["effect_score"])
        bonus = min(3, 100 - base, round(sum(per_model.values())))
        events.append({"match_id": key[0], "event_id": key[1], "primary": first["code"],
                       "secondary": [row["code"] for row in others], "pc_preserved": maintained,
                       "base_score": base, "bonus": bonus, "score": base + bonus,
                       "primary_is_linked_support": first_is_support,
                       "linked_support_credit": {row["code"]: support_credit[(key, row["code"])] for row in scored
                                                 if (key, row["code"]) in support_credit}})
    return events
