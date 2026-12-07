"""Position evidence from the original FPA event, independent of ball effects."""

from collections import defaultdict
from math import dist

from ..fpa import FIELD_H, FIELD_W, _epv_state_value
from .actions import TRANSFERS, event_key, measured_pc, positive
from .axis_coverage import _movement_coordinates, _tags
from .fw3 import position_effects


RUN_POSITION = "OFF_BALL_RUN_POSITION"
RECEIVING_POSITION = "RECEPTION_POSITION"
ATTACK_ENTRY = "MF4_ATTACK_ENTRY"
_FAILED_TAGS = {"fail", "failure", "lost", "possession lost"}
_UNCONTROLLED_TAGS = {"loose ball", "ball out"}
_UNCONTROLLED_RESULTS = {"lost", "opponent_controlled", "loose", "loose_ball", "out"}
_MIN_RUN_DISTANCE_M = 4
_MIN_RUN_EPV_GAIN = .005
_FINAL_THIRD = 2 * FIELD_W / 3
_MIN_ENTRY_DISTANCE_M = 6
_MIN_ENTRY_EPV_GAIN = .0025
_MAX_DELIVERY_PC_DROP = .03


def _position_effect(event, actor, code, basis, value, score, origin):
    return {"match_id": event["match_id"], "clip_id": event["clip_id"], "event_id": origin,
            "source_event_id": event["event_id"], "actor_id": actor, "code": code,
            "basis": basis, "raw": round(value, 4), "effect_score": round(score, 2),
            "axis_context": ["attacking_move"]}


def attacking_position_effects(events):
    """Add verified off-ball positions and direct entries into dangerous territory."""
    consistent_events = [event for event in events if event.get("candidate_coverage_geometry_conflict") is not True]
    observed = position_effects(consistent_events)
    existing_receipts = {(effect["match_id"], effect["source_event_id"], effect["actor_id"])
                         for effect in observed if effect["code"] == RECEIVING_POSITION}
    runs_by_delivery = defaultdict(list)
    for event in consistent_events:
        if event["event_type"] != "Penetration" or not event.get("actor_id"):
            continue
        reception = (event.get("provenance") or {}).get("direct_reception") or {}
        if delivery := reception.get("pass_event_id"):
            runs_by_delivery[event["match_id"], delivery, event.get("clip_id"),
                             event.get("team"), event["actor_id"]].append(event["event_id"])

    for event in consistent_events:
        kind, actor = event["event_type"], event.get("actor_id")
        verification = ("attacking_position_geometry_verified" if kind == "Penetration"
                        else "candidate_coverage_path_verified")
        if (kind not in TRANSFERS | {"Penetration"} or not actor or not event.get("clip_id")
                or event.get("team") not in {"home", "away"}
                or event.get(verification) is not True
                or event.get("outcome") != "success"):
            continue
        tags = _tags(event)
        if tags & _FAILED_TAGS:
            continue
        positions = _movement_coordinates(event)
        if positions is None:
            continue
        start, end = positions
        if start == end:
            continue
        terminal = _epv_state_value(*end)
        gain = round(terminal - _epv_state_value(*start), 4)

        if kind == "Penetration":
            distance = dist(start, end)
            if "off-ball run" not in tags or distance < _MIN_RUN_DISTANCE_M or end[0] <= FIELD_W / 2:
                continue
            if gain > _MIN_RUN_EPV_GAIN:
                score = 59 + 10 * min(1.0, gain / .05)
                observed.append(_position_effect(event, actor, RUN_POSITION, "runner_position_epv_gain",
                                                 gain, score, event["event_id"]))
            elif (start[0] < _FINAL_THIRD <= end[0] and distance >= _MIN_ENTRY_DISTANCE_M
                  and gain >= _MIN_ENTRY_EPV_GAIN):
                score = 56 + 3 * min(1.0, gain / _MIN_RUN_EPV_GAIN)
                observed.append(_position_effect(event, actor, RUN_POSITION, "runner_final_third_entry",
                                                 gain, score, event["event_id"]))
            continue

        receiver = event.get("receiver_actor_id")
        if (not receiver or receiver == actor or event.get("pass_receiver_verified") is not True
                or event.get("possession_outcome") in _UNCONTROLLED_RESULTS
                or tags & _UNCONTROLLED_TAGS):
            continue
        recorded_gain = event.get("epv_delta")
        recorded_progress = positive(recorded_gain) and recorded_gain <= 1
        runs = runs_by_delivery[(*event_key(event), event["clip_id"], event["team"], receiver)]
        origin = runs[0] if len(runs) == 1 else event["event_id"]
        attacking_half = end[0] > FIELD_W / 2
        near_halfway = 50 <= end[0] <= FIELD_W / 2 and recorded_progress and gain >= .010
        if (attacking_half or near_halfway) and (*event_key(event), receiver) not in existing_receipts:
            score = 58 + 12 * min(1.0, terminal / .075) if attacking_half else 58 + min(2, 100 * gain)
            basis = "receipt_position_epv" if attacking_half else "receipt_progress_near_halfway"
            value = terminal if attacking_half else gain
            observed.append(_position_effect(event, receiver, RECEIVING_POSITION, basis, value, score, origin))

        if end[0] < _FINAL_THIRD or terminal < .030:
            continue
        if (end[0] >= .75 * FIELD_W or FIELD_H / 4 <= end[1] <= 3 * FIELD_H / 4) and gain >= .005:
            score = 59 + 7 * min(1.0, terminal / .065)
            observed.append(_position_effect(event, receiver, ATTACK_ENTRY, "received_attacking_entry",
                                             terminal, score, origin))
        _, pc_change = measured_pc(event)
        if (start[0] < _FINAL_THIRD and gain >= .010 and recorded_progress and recorded_gain >= .010
                and (pc_change is None or round(pc_change, 4) >= -_MAX_DELIVERY_PC_DROP)):
            score = 60 + 8 * min(1.0, gain / .035)
            observed.append(_position_effect(event, actor, ATTACK_ENTRY, "delivered_attacking_entry",
                                             gain, score, event["event_id"]))
    return observed
