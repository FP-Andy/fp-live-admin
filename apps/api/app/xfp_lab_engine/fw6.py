"""Event-local evidence and shared action weights for forward pressing."""

SECURED_TRANSITIONS = {"Intercept", "Tackle"}
LOOSE_TRANSITIONS = {"Cutout", "Block"}
ATTACK_TRANSITIONS = SECURED_TRANSITIONS | LOOSE_TRANSITIONS
FRONT_INTERVENTIONS = ATTACK_TRANSITIONS | {"Acquisition"}
ACQUISITION_EPV_EFFECT = "FW6-ACQUISITION-EPV"
PRESS_REGION_EFFECT = "FW6-PRESS-REGION-PC"
OPPONENT_EPV_BASES = {"opponent_epv_drop", "opponent_epv_at_stop", "opponent_epv_gain_denied"}
ATTACK_TRANSITION_BASIS = "own_epv_at_intervention"
INTERVENTION_MODELS = {
    "S-INTERCEPT": (("S-INTERCEPT", "D-INTERCEPT", "P-INTERCEPT"),),
    "S-TACKLE": (("S-TACKLE", "D-TACKLE", "P-TACKLE"),),
    "S-ACQUISITION": (("S-ACQUISITION", ACQUISITION_EPV_EFFECT, None),),
    "D-CUTOUT": (("S-CUTOUT", "D-CUTOUT", "P-CUTOUT"), ("S-BLOCK", "D-BLOCK", "P-BLOCK")),
}


def front_context(event):
    """Use the actor's attacking direction and the spot of this intervention."""
    tags = (event.get("provenance") or {}).get("tags") or ()
    if (not event.get("actor_id") or event.get("outcome") == "failure"
            or any(tag.strip().lower() in {"fail", "failure"} for tag in tags)):
        return None
    if event["event_type"] == "Press" and event.get("press_actor_verified") is True:
        flag, x = "front_press", event.get("press_x_adj")
    elif event["event_type"] in FRONT_INTERVENTIONS and event.get("outcome") == "success":
        flag, x = "front_intervention", event.get("intervention_x_adj")
    else:
        return None
    return flag if type(x) in (int, float) and 52.5 < x <= 105 else None


def with_front_interventions(effects):
    """Give each intervention one slot, with bounded support from other observed effects."""
    combined = effects.copy()
    if region := effects.get(PRESS_REGION_EFFECT):
        combined["S-PRESS"] = {**region, "code": "S-PRESS"}
    for slot, alternatives in INTERVENTION_MODELS.items():
        for pc_code, epv_code, attack_code in alternatives:
            defense_bases = OPPONENT_EPV_BASES | ({"xg"} if epv_code == "D-BLOCK" else set())
            candidates = []
            for code, bases in ((pc_code, {"pc"}), (epv_code, defense_bases), (attack_code, {ATTACK_TRANSITION_BASIS})):
                effect = effects.get(code)
                if (effect is not None and effect.get("basis") in bases and effect.get("outcome") == "success"
                        and "front_intervention" in (effect.get("axis_context") or ())):
                    candidates.append(effect)
            if candidates:
                primary = max(candidates, key=lambda effect: effect["effect_score"])
                combined[slot] = {**primary, "code": slot,
                                  "effect_score": min(100, primary["effect_score"] + len(candidates) - 1)}
    return combined
