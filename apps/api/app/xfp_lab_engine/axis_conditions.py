"""Versioned Lab criteria on verified facts of an axis contribution's source event."""

from math import dist

from ..fpa import FIELD_W
from ..xfp_lab_axis_evidence import _attacking_x, _coordinate
from .actions import measured_pc
from .fw5 import RETAINED_OUTCOMES, _lost_control, _tags


RANGES = {
    "startX": {"name": "출발 x (m)", "min": 0, "max": 105},
    "endX": {"name": "도착 x (m)", "min": 0, "max": 105},
    "interventionX": {"name": "수비 개입 x (m)", "min": 0, "max": 105},
    "distanceM": {"name": "이동 거리 (m)", "min": 0, "max": 126},
    "pcDelta": {"name": "전후 PC 변화", "min": -2, "max": 2},
    "epvDelta": {"name": "이벤트 EPV 변화", "min": -1, "max": 1},
    "xg": {"name": "슈팅 위치 xG", "min": 0, "max": 1},
}
CONDITION_OPTIONS = {"useDefaultGate": True, "excludeGoalsConceded": True}
FLAGS = {"enabled", "requireReceiver", "requireRetention", *CONDITION_OPTIONS}
OUTCOMES = ("success", "failure", "goal", "on_target", "off_target", "blocked")
CONCEDED_TAGS = {"conceded", "goal conceded", "conceded goal", "own goal", "실점", "자책골"}
KEEPER_STOPS = {"Save", "Catching", "Punching"}


def _bounded_number(value, lower, upper):
    return type(value) in (int, float) and lower <= value <= upper


def _rule(value, label):
    if not isinstance(value, dict) or set(value) - (RANGES.keys() | FLAGS | {"outcome"}):
        raise ValueError(f"{label}: 알 수 없는 축 반영 조건")
    result = {}
    for key, setting in value.items():
        if key in FLAGS:
            if type(setting) is not bool:
                raise ValueError(f"{label} {key}: 참 또는 거짓이어야 합니다.")
            result[key] = setting
        elif key == "outcome":
            if setting not in OUTCOMES:
                raise ValueError(f"{label} outcome: 지원하는 이벤트 결과를 선택해 주세요.")
            result[key] = setting
        else:
            limit = RANGES[key]
            if (not isinstance(setting, list) or len(setting) != 2 or setting == [None, None]
                    or any(v is not None and not _bounded_number(v, limit["min"], limit["max"]) for v in setting)
                    or setting[0] is not None and setting[1] is not None and setting[0] > setting[1]):
                raise ValueError(f"{label} {key}: {limit['min']}~{limit['max']} 범위의 최솟값·최댓값을 확인해 주세요.")
            result[key] = setting
    return result


def bind_axis_conditions(axes, changes):
    """Validate overrides against the final, positively weighted direct evidence."""
    if not isinstance(changes, dict) or set(changes) - axes.keys():
        raise ValueError("axisConditions: 정의된 축을 선택해 주세요.")
    for axis_id, requested in changes.items():
        axis = axes[axis_id]
        active = axis["core"] | axis["major"] | axis.get("position_evidence", {})
        if not isinstance(requested, dict) or set(requested) - active.keys():
            raise ValueError(f"{axis_id}: 직접 반영 가중치가 있는 항목에만 조건을 설정할 수 있습니다.")
        conditions = {code: _rule(value, f"{axis_id} {code}") for code, value in requested.items()}
        axes[axis_id] = {**axis, "conditions": {code: value for code, value in conditions.items() if value}}


def event_facts(event):
    """Use only same-event measurements in the signed FPA replay source."""
    observation = event.get("observation") or {}
    direction = observation.get("attack_direction")
    geometry_ok = (direction in {"left", "right"}
                   and observation.get("direction_source") in {"fpa_row", "bound_fpa_log"}
                   and event.get("candidate_coverage_geometry_conflict") is not True
                   and observation.get("axis_end_conflict") is not True)
    start = _coordinate(observation.get("start_xy")) if geometry_ok else None
    end = _coordinate(observation.get("end_xy")) if geometry_ok else None
    relative_x = event.get("intervention_x_adj") if geometry_ok else None
    tags = _tags(event)
    goal_tags = {tag.replace("_", " ").replace("-", " ") for tag in tags}
    retained = not _lost_control(event, tags)
    receiver = event.get("receiver_actor_id")
    verified_receiver = bool(retained and event.get("outcome") == "success"
                             and event.get("pass_receiver_verified") is True
                             and receiver and receiver != event.get("actor_id"))
    _, pc_delta = (measured_pc(event) if event.get("pc_state") == "independent_frames"
                   and event.get("pc_event_aligned") is True else (None, None))
    return {
        "startX": _attacking_x(start[0], direction) if start else None,
        "endX": _attacking_x(end[0], direction) if end else None,
        "interventionX": relative_x if _bounded_number(relative_x, 0, FIELD_W) else None,
        "distanceM": dist(start, end) if start and end else None,
        "pcDelta": round(pc_delta, 4) if pc_delta is not None else None,
        "epvDelta": event.get("epv_delta"), "xg": event.get("xg"), "outcome": event.get("outcome"),
        "goalConceded": (event.get("event_type") == "Own Goal" or bool(goal_tags & CONCEDED_TAGS)
                         or (event.get("event_type") in KEEPER_STOPS
                             and ("goal" in tags or event.get("outcome") == "goal"))),
        "requireReceiver": verified_receiver,
        "requireRetention": retained and (verified_receiver or event.get("possession_outcome") in RETAINED_OUTCOMES
                                           or "possession retained" in tags),
    }


def matches_axis_condition(rule, facts):
    if rule.get("enabled") is False:
        return False
    if rule.get("excludeGoalsConceded") and facts.get("goalConceded") is not False:
        return False
    if "outcome" in rule and rule["outcome"] != facts.get("outcome"):
        return False
    if any(rule.get(key) and not facts.get(key) for key in ("requireReceiver", "requireRetention")):
        return False
    for key in rule.keys() & RANGES.keys():
        limit = RANGES[key]
        lower, upper = rule[key]
        if not _bounded_number(facts.get(key), limit["min"] if lower is None else lower,
                              limit["max"] if upper is None else upper):
            return False
    return True
