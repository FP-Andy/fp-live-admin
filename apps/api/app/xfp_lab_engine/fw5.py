"""Event-local outcome evidence for the FW5 possession slots."""

LINK_EFFECTS = {"LINK-PASS-COMPLETED": ("S-PASS", 58), "LINK-DUEL-RETAINED": ("S-DUEL", 62)}
LOST_TAGS = {"fail", "failure", "lost", "possession lost", "loose ball", "ball out"}
RETAINED_OUTCOMES = {"actor_controlled", "team_controlled"}


def _tags(event):
    return {tag.strip().lower() for tag in ((event.get("provenance") or {}).get("tags") or ())}


def _lost_control(event, tags):
    return (event.get("outcome") == "failure" or bool(tags & LOST_TAGS)
            or event.get("possession_outcome") in {"lost", "out", "opponent_controlled", "loose", "loose_ball"})


def attacking_duel(event):
    if event["event_type"] != "Duel" or event.get("outcome") != "success":
        return False
    x = event.get("duel_stop_x_adj")
    return type(x) in (int, float) and 52.5 < x <= 105 and not _lost_control(event, _tags(event))


def link_effect(event):
    """Return a conservative FW5-only score without manufacturing a PC measurement."""
    if not all(event.get(key) for key in ("match_id", "event_id", "clip_id", "actor_id")):
        return None
    if (event["event_type"] == "Pass" and event.get("outcome") == "success"
            and event.get("pass_receiver_verified") is True and not _lost_control(event, _tags(event))):
        code = "LINK-PASS-COMPLETED"
        context = []
    elif attacking_duel(event) and ("possession retained" in _tags(event)
                                   or event.get("possession_outcome") in RETAINED_OUTCOMES):
        code = "LINK-DUEL-RETAINED"
        context = ["attacking_duel"]
    else:
        return None
    return {"match_id": event["match_id"], "event_id": event["event_id"], "clip_id": event["clip_id"],
            "actor_id": event["actor_id"], "code": code, "effect_score": LINK_EFFECTS[code][1],
            "evidence": code, "outcome": "success", "axis_context": context}


def with_link_outcomes(effects):
    """Use the stronger measurement or completed outcome under a single FW5 weight."""
    outcome_codes = effects.keys() & LINK_EFFECTS.keys()
    if not outcome_codes:
        return effects
    combined = effects.copy()
    for link_code in outcome_codes:
        code = LINK_EFFECTS[link_code][0]
        observed = effects[link_code]
        measured = effects.get(code)
        if measured is None or observed["effect_score"] > measured["effect_score"]:
            combined[code] = {**observed, "code": code}
    return combined
