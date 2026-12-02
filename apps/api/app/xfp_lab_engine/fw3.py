"""Score verified receiving and shooting positions for FW3 without changing FPA event types."""

from collections import defaultdict

from .actions import TRANSFERS, event_key, positive, raw_to_percentile, score_at_rank


POSITION_TARGETS = {"RECEPTION_POSITION": 72, "SHOT_POSITION": 73}


def position_effects(events):
    # Keep the runner's EPV and the receiving position on the same observation.
    runs_by_delivery = defaultdict(list)
    runs = {}
    for event in events:
        if event["event_type"] != "Penetration" or not event.get("actor_id"):
            continue
        runs[event_key(event)] = event
        reception = (event.get("provenance") or {}).get("direct_reception") or {}
        delivery = reception.get("pass_event_id")
        if delivery:
            runs_by_delivery[event["match_id"], delivery].append(event)

    observed = {}
    reception_origins = {}

    def add(event, actor, code, value, origin):
        if not actor or not event.get("clip_id") or not positive(value) or value > 1:
            return
        rank = raw_to_percentile("", value, "goal")
        key = event["match_id"], origin, actor, code
        score = score_at_rank(POSITION_TARGETS[code], rank)
        if key not in observed or score > observed[key]["effect_score"]:
            observed[key] = {"match_id": event["match_id"], "clip_id": event["clip_id"],
                             "event_id": origin, "source_event_id": event["event_id"], "actor_id": actor,
                             "code": code, "basis": "xg", "raw": value, "effect_score": score}

    for event in events:
        if event["event_type"] not in TRANSFERS or event.get("outcome") != "success":
            continue
        receiver, sender = event.get("receiver_actor_id"), event.get("actor_id")
        value = event.get("verified_reception_position_xg")
        if not sender or not receiver or receiver == sender or not positive(value) or value > 1:
            continue
        matched = [run for run in runs_by_delivery.get(event_key(event), ())
                   if run["actor_id"] == receiver and run.get("clip_id") == event.get("clip_id")]
        origin = matched[0]["event_id"] if len(matched) == 1 else event["event_id"]
        add(event, receiver, "RECEPTION_POSITION", value, origin)
        reception_origins[event["match_id"], event.get("clip_id"), receiver, event["event_id"]] = origin

    for event in events:
        if event["event_type"] != "Shot" or event.get("off_ball_shot_position_verified") is not True:
            continue
        actor = event.get("actor_id")
        receiving_event = event.get("off_ball_reception_event_id")
        origin = reception_origins.get((event["match_id"], event.get("clip_id"), actor, receiving_event))
        if receiving_event and origin is None:
            continue
        if run_id := event.get("off_ball_run_event_id"):
            run = runs.get((event["match_id"], run_id))
            if (run is None or run["actor_id"] != actor or run.get("clip_id") != event.get("clip_id")
                    or (origin is not None and origin != run_id)):
                continue
            origin = run_id
        add(event, actor, "SHOT_POSITION", event.get("xg"), origin or event["event_id"])
    return list(observed.values())
