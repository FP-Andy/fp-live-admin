"""Direct axis evidence from verified outcomes of the same attributed event."""

from math import dist

from ..fpa import FIELD_W
from ..xfp_lab_axis_evidence import _attacking_x, _coordinate
from .actions import PC_MAINTENANCE_TOLERANCE, measured_pc
from .axis_coverage import _claim_away_from_goal
from .fw5 import LOST_TAGS, RETAINED_OUTCOMES, _lost_control, _tags, link_effect
from .midfield_outcomes import _own_event_scores


_DANGEROUS_OUTCOMES = {"lost", "out", "opponent_controlled"}
_LOOSE_OUTCOMES = {"loose", "loose_ball"}
_RECOVERIES = {"Tackle", "Intercept", "Acquisition"}
_DIRECTION_SOURCES = {"fpa_row", "bound_fpa_log"}


def _original_origin(observation):
    direction = observation.get("attack_direction")
    start = _coordinate(observation.get("start_xy"))
    if (start is None or direction not in {"left", "right"}
            or observation.get("direction_source") not in _DIRECTION_SOURCES
            or observation.get("axis_end_conflict") is True):
        return None
    return _attacking_x(start[0], direction)


def _quality(scores, families, base):
    measured = max((score for family, score in scores.items() if family in families), default=base)
    return round(base + min(8, .25 * max(0, measured - base)), 2)


def verified_buildout_action(event):
    """Admit a measured pass or carry when its successful movement is attributable."""
    if (event.get("event_type") not in {"Pass", "Dribble", "Breakthrough"}
            or event.get("profile_bound") is not True or event.get("outcome") != "success"
            or event.get("candidate_coverage_geometry_conflict") is True or _lost_control(event, _tags(event))):
        return False
    observation = event.get("observation") or {}
    start = _coordinate(observation.get("start_xy"))
    end = _coordinate(observation.get("end_xy"))
    return _original_origin(observation) is not None and end is not None and start != end


def _completed_links(event, position, observation, origin, scores, long_distribution_min,
                     include_gk_completed_pass):
    receiver = event.get("receiver_actor_id")
    if (event.get("candidate_coverage_path_verified") is not True or not receiver
            or receiver == event["actor_id"] or link_effect(event) is None):
        return []
    end = _coordinate(observation.get("end_xy"))
    if end is None or (distance := dist(observation["start_xy"], end)) == 0:
        return []
    before, change = measured_pc(event)
    worsened_control = ((change is not None and round(change, 4) < -PC_MAINTENANCE_TOLERANCE)
                        or (before is not None and event["pc_after"] < 0))
    links = []
    if position == "GK" and include_gk_completed_pass:
        completed_score = 54 if worsened_control else _quality(scores, {"G", "P", "S"}, 58)
        links.append(("GK4_COMPLETED_PASS", completed_score))
    if worsened_control:
        return links
    if position == "DF":
        links.append(("DF5_BUILDOUT_LINK", _quality(scores, {"P", "S"}, 58)))
    elif distance >= long_distribution_min:
        links.append(("GK5_LONG_LINK", _quality(scores, {"P", "S"}, 60)))
    elif origin <= FIELD_W / 2:
        links.append(("GK4_SHORT_LINK", _quality(scores, {"P", "S"}, 58)))
    return links


def _defensive_outcomes(event, kind, retained, loose, scores):
    x = event.get("intervention_x_adj")
    point = _coordinate((x, event.get("intervention_y")))
    if point is None:
        return []
    evidence = []
    if kind in {"Tackle", "Cutout"} and event.get("candidate_contact_contest_verified") is True:
        evidence.append(("DF3_VERIFIED_CONTEST", _quality(scores, {"D", "S"}, 56 if loose else 60)))
    if kind in _RECOVERIES and retained and point[0] <= FIELD_W / 2:
        evidence.append(("DF4_CONTROLLED_RECOVERY", _quality(scores, {"D", "S"}, 60)))
    return evidence


def _advanced_claim(event, kind, scores):
    if kind not in {"Catching", "Punching"} or event.get("candidate_coverage_claim_path_verified") is not True:
        return None
    action = "D-CATCH" if kind == "Catching" else "D-PUNCH"
    if _claim_away_from_goal(event, {action: scores.get("D")}) is None:
        return None
    return "GK3_ADVANCED_CLAIM", _quality(scores, {"D"}, 62 if kind == "Catching" else 58)


def coverage_observations(event, position, underlying=(), *, long_distribution_min=30,
                          include_gk_completed_pass=False):
    """Return axis-only scores for one attributed event without reusing a published score."""
    identity = {key: event.get(key) for key in ("match_id", "event_id", "clip_id", "actor_id")}
    if (position not in {"DF", "GK"} or not all(identity.values()) or event.get("profile_bound") is not True
            or event.get("outcome") != "success" or event.get("candidate_coverage_geometry_conflict") is True):
        return []
    tags = {tag.strip().casefold() for tag in (event.get("provenance") or {}).get("tags", ())}
    possession = event.get("possession_outcome")
    if tags & (LOST_TAGS - {"loose ball"}) or possession in _DANGEROUS_OUTCOMES:
        return []
    loose = "loose ball" in tags or possession in _LOOSE_OUTCOMES
    retained = not loose and (possession in RETAINED_OUTCOMES or "possession retained" in tags)
    observation = event.get("observation") or {}
    origin = _original_origin(observation)
    if origin is None:
        return []
    kind = event["event_type"]
    scores = _own_event_scores(event, underlying)
    evidence = []
    if kind == "Pass" and not loose:
        evidence = _completed_links(event, position, observation, origin, scores, long_distribution_min,
                                    include_gk_completed_pass)
    elif position == "DF":
        evidence = _defensive_outcomes(event, kind, retained, loose, scores)
    else:
        if claim := _advanced_claim(event, kind, scores):
            evidence.append(claim)
        if kind in {"Save", "Catching"} and not loose and "punch" not in tags and (retained or "catch" in tags):
            evidence.append(("GK6_SECURED_SAVE", _quality(scores, {"D", "S"}, 62)))
    return [{**identity, "code": code, "effect_score": score, "evidence": code,
             "outcome": "success", "axis_context": list(event.get("axis_context") or ())}
            for code, score in evidence]
