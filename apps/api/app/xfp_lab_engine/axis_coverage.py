"""Event-local related evidence for the optional Lab axis coverage trial."""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from ..fpa import FIELD_H, FIELD_W, _epv_state_value
from .actions import (
    DENIED_PROGRESSION, PC_MAINTENANCE_TOLERANCE, load_config, measured_pc,
    opponent_epv_loss, positive, raw_to_percentile, score_at_rank,
)
from .axes import load_catalog
from .fw5 import LINK_EFFECTS, COMPLETED_PASS_EFFECT, RETAINED_OUTCOMES, link_effect


@dataclass(frozen=True)
class Rule:
    code: str
    label: str
    weight: float
    events: tuple[str, ...]
    score: Callable[[dict, dict], float | None]
    receiver_only: bool = False
    companion_only: bool = False
    reason: str = ""


def _tags(event):
    return {tag.strip().casefold() for tag in (event.get("provenance") or {}).get("tags", ())}


def _contexts(event):
    return set(event.get("axis_context") or ()) | set(event.get("candidate_axis_context") or ())


def _effect(scores, *codes):
    return max((scores[code] for code in codes if code in scores), default=None)


def _independent_pc(event):
    if event.get("pc_state") != "independent_frames" or event.get("pc_event_aligned") is not True:
        return None, None
    return measured_pc(event)


def _maintains_pc(event):
    before, change = _independent_pc(event)
    return before is not None and round(change, 4) >= -PC_MAINTENANCE_TOLERANCE


def _verified_pass(event, _):
    before, change = measured_pc(event)
    if before is not None and (event["pc_after"] <= 0 or round(change, 4) < -PC_MAINTENANCE_TOLERANCE):
        return None
    secured = link_effect(event)
    return secured["effect_score"] if secured else None


def _possession_carry(event, scores):
    if event.get("possession_outcome") not in RETAINED_OUTCOMES and not _maintains_pc(event):
        return None
    return _effect(scores, "P-DRIBBLE", "P-BREAKTHROUGH", "S-DRIBBLE", "S-BREAKTHROUGH")


def _movement_coordinates(event):
    original = event.get("observation") or {}
    direction = original.get("attack_direction")
    if direction not in {"left", "right"}:
        return None
    points = []
    for part in ("start_xy", "end_xy"):
        point = original.get(part)
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            return None
        x, y = point
        if (type(x) not in (float, int) or type(y) not in (float, int)
                or not 0 <= x <= FIELD_W or not 0 <= y <= FIELD_H):
            return None
        points.append((FIELD_W - x if direction == "left" else x, y))
    return points


@lru_cache(maxsize=1)
def _penetration_target():
    return load_config()["means"]["P-PENETRATION"]


@lru_cache(maxsize=1)
def _long_distribution_min():
    return load_catalog()["gkLongDistributionMinMeters"]


def _position_progression_score(gain):
    return score_at_rank(_penetration_target(), raw_to_percentile("", gain, "progression"))


def _off_ball_run(event, _):
    if "off-ball run" not in _tags(event):
        return None
    points = _movement_coordinates(event)
    if points is not None:
        start, stop = points
        if stop[0] > FIELD_W / 2 and stop[0] - start[0] >= 4:
            gain = _epv_state_value(*stop) - _epv_state_value(*start)
            if gain > .005:
                return _position_progression_score(gain)
    return None


def _advanced_reception(event, _):
    points = _movement_coordinates(event)
    if not points or event.get("pass_receiver_verified") is not True or event.get("possession_outcome") in {"loose", "loose_ball"}:
        return None
    start, stop = points
    if stop[0] <= FIELD_W / 2 or stop[0] <= start[0]:
        return None
    gain = _epv_state_value(*stop) - _epv_state_value(*start)
    return _position_progression_score(gain) if gain > .005 else None


def _secure_reception(event, _):
    if _movement_coordinates(event) is None or event.get("pass_receiver_verified") is not True:
        return None
    if event.get("possession_outcome") in {"loose", "loose_ball"}:
        return None
    before, _ = _independent_pc(event)
    if before is not None:
        if event["pc_after"] <= 0:
            return None
    elif not positive(event.get("epv_delta")) or event["epv_delta"] < .005:
        return None
    return LINK_EFFECTS[COMPLETED_PASS_EFFECT][1]


def _finishing_preparation(event, scores):
    before, after = event.get("shot_location_before"), event.get("shot_location_after")
    if not positive(after) or type(before) not in (float, int) or not 0 <= before < after <= 1 or after - before < .015:
        return None
    return _effect(scores, "P-DRIBBLE", "P-BREAKTHROUGH")


def _pressured_release(event, _):
    before, change = _independent_pc(event)
    if before is None or before >= 0 or round(change, 4) < -PC_MAINTENANCE_TOLERANCE:
        return None
    # This is verified retention under pressure, even if PC itself remains negative.
    secured = link_effect(event)
    return secured["effect_score"] if secured else None


def _loose_ball(event):
    return event.get("possession_outcome") in {"loose", "loose_ball"} or "loose ball" in _tags(event)


def _escapes_contested_pc(event, scores):
    before, change = _independent_pc(event)
    if before is None or before > .10 or round(change, 4) < .02:
        return None
    if _loose_ball(event):
        return None
    return _effect(scores, f"S-{event['event_type'].upper()}")


def _progressive_pressure_escape(event, scores):
    if _loose_ball(event):
        return None
    before, change = _independent_pc(event)
    if before is not None and round(change, 4) < -PC_MAINTENANCE_TOLERANCE:
        return None
    if (points := _movement_coordinates(event)) is None or points[1][0] <= points[0][0]:
        return None
    if not positive(gain := event.get("epv_delta")) or not .005 <= gain <= 1:
        return None
    return _effect(scores, f"P-{event['event_type'].upper()}")


def _ball_win(event, scores):
    codes = {
        "Tackle": ("S-TACKLE", "D-TACKLE"),
        "Intercept": ("S-INTERCEPT", "D-INTERCEPT"),
        "Acquisition": ("S-ACQUISITION",),
        "Duel": ("S-DUEL", "D-DUEL"),
    }
    possession = event.get("possession_outcome")
    if _loose_ball(event):
        return None
    if event["event_type"] == "Duel" and possession not in RETAINED_OUTCOMES:
        return None
    return _effect(scores, *codes[event["event_type"]])


def _measured_disruption(event, scores):
    kind = event["event_type"].upper()
    before, change = _independent_pc(event)
    if before is not None and event.get("pc_same_point") is True and round(change, 4) >= .02:
        pc = scores.get(f"S-{kind}")
    else:
        pc = None
    epv = any(positive(value) and .002 <= value <= 1 for value in (
        opponent_epv_loss(event), event.get(DENIED_PROGRESSION),
    ))
    shot = (
        kind == "BLOCK" and event.get("incoming_type") == "shot"
        and event.get("legacy_shot_block_xg") is not True
        and positive(stopped_xg := event.get("opponent_shot_xg")) and stopped_xg <= 1
    )
    if kind == "BLOCK" and event.get("incoming_type") not in {"delivery", "pass", "cross"}:
        epv = False
    defense = scores.get(f"D-{kind}") if epv or shot else None
    return max((score for score in (pc, defense) if score is not None), default=None)


def _midfield_challenge(event, scores):
    x = event.get("intervention_x_adj")
    if type(x) not in (float, int) or not FIELD_W / 3 <= x <= FIELD_W * 2 / 3:
        return None
    return _effect(scores, "D-TACKLE", "S-TACKLE")


def _active_press_recovery(event, scores):
    kind = event["event_type"].upper()
    contexts = _contexts(event)
    if "press_sequence" not in contexts and not (kind == "DUEL" and "cooperative_defence" in contexts):
        return None
    return _effect(scores, f"D-{kind}", f"S-{kind}")


def _midfield_disruption(event, scores):
    x = event.get("intervention_x_adj")
    if event["event_type"] == "Duel":
        x = event.get("duel_stop_x_adj")
    if type(x) not in (float, int) or not FIELD_W / 4 <= x <= FIELD_W * 3 / 4:
        return None
    return _measured_disruption(event, scores)


def _cooperative_recovery(event, scores):
    return _ball_win(event, scores) if "cooperative_defence" in _contexts(event) else None


def _verified_defensive_companion(event, _):
    return event.get("coverage_cooperative_score")


def _tackle_contest(event, scores):
    if "lost" in _tags(event):
        return None
    return _effect(scores, "D-TACKLE", "S-TACKLE")


def _cutout_contest(event, scores):
    if "lost" in _tags(event):
        return None
    return _effect(scores, "D-CUTOUT", "S-CUTOUT")


def _own_half_carry(event, scores):
    return _possession_carry(event, scores) if "own_half" in _contexts(event) else None


def _defensive_intervention(event, scores):
    tags = _tags(event)
    possession = event.get("possession_outcome")
    if tags & {"lost", "loose ball"} or possession in {"loose", "loose_ball"}:
        return None
    codes = {
        "Tackle": ("D-TACKLE", "S-TACKLE"),
        "Intercept": ("D-INTERCEPT", "S-INTERCEPT"),
        "Acquisition": ("S-ACQUISITION",),
    }
    if event["event_type"] == "Acquisition" and possession not in RETAINED_OUTCOMES:
        before, change = _independent_pc(event)
        if before is None or event["pc_after"] <= 0 or round(change, 4) < -PC_MAINTENANCE_TOLERANCE:
            return None
    return _effect(scores, *codes[event["event_type"]])


def _own_half_intervention(event, scores):
    x = event.get("intervention_x_adj")
    if "own_half" not in _contexts(event) and not (type(x) in (int, float) and 0 <= x <= FIELD_W / 2):
        return None
    return _defensive_intervention(event, scores)


def _safe_buildout(event, scores):
    return _verified_pass(event, scores) if "own_buildup" in _contexts(event) else None


def _verified_defender_link(event, scores):
    receiver = event.get("receiver_actor_id")
    if not receiver or receiver == event.get("actor_id"):
        return None
    _, change = measured_pc(event)
    if change is not None and round(change, 4) < -PC_MAINTENANCE_TOLERANCE:
        return None
    return _verified_pass(event, scores)


def _safe_defender_buildout(event, scores):
    return _verified_defender_link(event, scores) if "own_buildup" in _contexts(event) else None


def _progressive_defender_delivery(event, scores):
    if _verified_defender_link(event, scores) is None or (points := _movement_coordinates(event)) is None:
        return None
    start, stop = points
    if not (start[0] <= FIELD_W * 2 / 3 and stop[0] - start[0] >= 8):
        return None
    if not positive(event.get("epv_delta")) or event["epv_delta"] < .005:
        return None
    return _effect(scores, "P-PASS")


def _attacking_carry(event, scores):
    return _effect(scores, "P-DRIBBLE") if "attacking_move" in _contexts(event) else None


def _claim_away_from_goal(event, scores):
    points = _movement_coordinates(event)
    if not points:
        return None
    start, stop = points
    # An original claim arrow records the opposing delivery and the keeper's
    # intervention. Only sufficiently advanced, legal in-box claims qualify.
    if (8 <= stop[0] <= 16.5 and abs(stop[1] - FIELD_H / 2) <= 20.16
            and start[0] >= stop[0] + 4):
        return _effect(scores, "D-CATCH", "D-PUNCH")
    return None


def _short_keeper_pass(event, scores, long_distribution_min=None):
    distance = event.get("pass_distance_m")
    threshold = _long_distribution_min() if long_distribution_min is None else long_distribution_min
    if positive(distance) and distance < threshold:
        return _safe_buildout(event, scores)
    return None


def _long_keeper_pass(event, scores, long_distribution_min=None):
    distance = event.get("pass_distance_m")
    threshold = _long_distribution_min() if long_distribution_min is None else long_distribution_min
    if positive(distance) and distance >= threshold:
        if _verified_pass(event, scores) is not None:
            return _effect(scores, "P-PASS") or LINK_EFFECTS[COMPLETED_PASS_EFFECT][1]
    return None


def _caught_save(event, scores):
    tags = _tags(event)
    if "catch" in tags and "punch" not in tags:
        return _effect(scores, "D-SAVE")
    return None


RULES = {
    "FW1": (Rule("CARRY_INTO_SHOT_POSITION", "득점 위치를 개선한 드리블·돌파", .30,
                 ("Dribble", "Breakthrough"), _finishing_preparation,
                 reason="직접 공을 운반해 슈팅하기 좋은 위치를 확보한 장면을 마무리 준비의 근거로 봅니다."),),
    "FW3": (
        Rule("OFF_BALL_RUN_POSITION", "침투 위치의 위협", .35, ("Penetration",), _off_ball_run,
             reason="태그로 확인한 침투가 공격 진영에서 더 위협적인 위치에 도달했으면 오프더볼 움직임을 뒷받침합니다."),
        Rule("ADVANCED_RECEPTION", "공격 진영에서 수신한 전진 패스", .30,
             ("Pass", "Cross"), _advanced_reception, receiver_only=True,
             reason="수신자가 확인된 위협적인 전진 연결은 공 없이 좋은 위치를 잡았다는 보조 근거입니다."),
    ),
    "MF2": (
        Rule("VERIFIED_COMPLETED_PASS", "수신자를 확인한 성공 패스", .50, ("Pass",), _verified_pass,
             reason="동료에게 안전하게 연결한 패스는 팀의 소유를 유지한 근거입니다."),
        Rule("CONTROLLED_CARRY", "공을 지킨 드리블·돌파", .40, ("Dribble", "Breakthrough"), _possession_carry,
             reason="팀 소유를 지켰거나 PC를 유지한 운반은 공을 통제하면서 플레이를 이어간 근거입니다."),
        Rule("SECURE_RECEPTION", "확인된 수신으로 이어간 소유", .35,
             ("Pass", "Cross"), _secure_reception, receiver_only=True,
             reason="수신자와 실제 연결을 확인하고 PC 또는 전진 가치가 뒷받침하는 장면을 반영합니다."),
    ),
    "MF3": (
        Rule("PASS_UNDER_PRESSURE", "낮은 PC에서 공을 지킨 연결", .45, ("Pass",), _pressured_release,
             reason="우리 팀 PC가 음수인 상황에서도 수신자를 확인한 패스를 연결하면 공을 뺏기지 않고 전개를 이어간 근거가 된다."),
        Rule("LOW_CONTROL_PC_GAIN", "경합 상태에서 PC를 높인 패스·크로스·운반", .55,
             ("Pass", "Cross", "Dribble", "Breakthrough"), _escapes_contested_pc,
             reason="같은 이벤트의 독립 전후 프레임에서 시작 PC가 +0.10 이하이고 +0.02 이상 개선되면 공을 다루기 쉬운 상태를 만든 근거가 된다."),
        Rule("PROGRESSIVE_PRESSURE_ESCAPE", "위협을 높인 전진 드리블·돌파", .25,
             ("Dribble", "Breakthrough"), _progressive_pressure_escape,
             reason="성공적으로 공을 몰아 전진해 EPV를 0.005 이상 높인 장면은 탈압박의 보조 근거가 된다. EPV만으로 상대 압박을 확인할 수 없어 낮은 비중을 적용한다."),
    ),
    "MF5": (
        Rule("VERIFIED_BALL_WIN", "공을 따낸 성공 수비", .45,
             ("Tackle", "Intercept", "Acquisition", "Duel"), _ball_win,
             reason="상대 공을 따내는 태클·인터셉트·회수와 우리 팀 소유를 확보한 경합은 볼 탈취의 직접적인 단서다."),
        Rule("LOOSE_BALL_DISRUPTION", "상대 소유를 끊은 루즈볼 수비", .25,
             ("Clear", "Cutout", "Block"), _measured_disruption,
             reason="클리어·컷아웃·블락으로 같은 지점의 PC를 높이거나 상대 공격 위협을 막으면 상대 소유를 무너뜨린 보조 근거가 된다. 우리 팀의 소유 확보 여부는 별도로 판단한다."),
    ),
    "MF6": (
        Rule("ACTIVE_PRESS_RECOVERY", "압박 가담자가 수비까지 연결", .55,
             ("Tackle", "Intercept", "Cutout", "Duel"), _active_press_recovery,
             reason="실측 태깅으로 볼에 접근한 선수가 같은 이벤트에서 차단이나 경합까지 이어갔으면 개인 압박의 강한 근거가 된다."),
        Rule("MIDFIELD_PRESSURE_CHALLENGE", "중앙 구역의 성공한 직접 태클", .30, ("Tackle",), _midfield_challenge,
             reason="중앙 3분의 1에서 직접 태클로 상대의 다음 플레이를 제한하는 것은 압박 능력의 보조 근거다."),
        Rule("MIDFIELD_MEASURED_DISRUPTION", "중앙에서 상대 선택을 차단한 수비", .25,
             ("Intercept", "Cutout", "Duel"), _midfield_disruption,
             reason="중앙 절반에서 경합하거나 패스 길을 끊어 PC 또는 상대 EPV 개선을 만든 장면은 선택지를 제한한 근거가 된다. 직접 접근 여부를 확인한 압박보다 낮은 비중을 적용한다."),
    ),
    "DF2": (
        Rule("COOPERATIVE_RECOVERY", "두 선수가 함께 접근해 끊은 수비", .35,
             ("Tackle", "Intercept"), _cooperative_recovery,
             reason="두 선수가 상대 공의 경로로 접근했고 본인이 태클·인터셉트로 공을 끊었다면 함께 수비에 관여한 근거로 봅니다."),
        Rule("VERIFIED_DEFENSIVE_COMPANION", "같은 수비 장면에서 공의 경로에 함께 접근", .35,
             ("Tackle", "Intercept", "Cutout"), _verified_defensive_companion, companion_only=True,
             reason="같은 이벤트의 전후 프레임에서 동료와 함께 상대 공의 경로에 접근했고, 동료의 수비에서 PC 개선이나 상대 EPV 차단이 확인되면 협력 수비의 보조 근거로 봅니다."),
    ),
    "DF3": (
        Rule("TACKLE_CONTEST", "상대와 맞붙어 성공한 태클", .55, ("Tackle",), _tackle_contest,
             reason="상대가 다루는 공을 직접 건드려 끊은 장면의 통제 또는 위협 감소 가치를 반영합니다."),
        Rule("CUTOUT_CONTEST", "경합 상황에서 끊어낸 차단", .45, ("Cutout",), _cutout_contest,
             reason="볼에 먼저 개입해 상대의 플레이를 끊은 가치를 반영합니다. 루즈볼 이후 소유 결과는 요구하지 않습니다."),
    ),
    "DF4": (
        Rule("OWN_HALF_CONTROLLED_CARRY", "자기 진영에서 공을 지킨 드리블·돌파", .35, ("Dribble", "Breakthrough"), _own_half_carry,
             reason="드리블로 압박을 받아도 공을 지켰거나 통제 여건을 유지한 장면은 후방 안정성의 근거가 됩니다."),
        Rule("OWN_HALF_SUCCESSFUL_INTERVENTION", "자기 진영에서 성공한 태클·인터셉트·회수", .45,
             ("Tackle", "Intercept", "Acquisition"), _own_half_intervention,
             reason="자기 진영에서 공을 끊거나 확보한 선수 본인의 행동을 평가합니다. 해당 수비의 소유 또는 위협 감소 값을 사용합니다."),
        Rule("SUCCESSFUL_DEFENSIVE_INTERVENTION", "성공한 태클·인터셉트·회수", .25,
             ("Tackle", "Intercept", "Acquisition"), _defensive_intervention,
             reason="기록이 확인된 선수 본인의 성공 개입을 약하게 반영합니다. 팀 전체의 실수율이나 실점 여부는 포함하지 않습니다."),
        Rule("STABLE_COMPLETED_PASS", "수신자가 확인된 성공 패스", .25, ("Pass",), _verified_defender_link,
             reason="선수 본인의 패스가 동료에게 안전하게 연결된 장면은 안정성의 근거가 됩니다. PC가 뚜렷하게 악화된 패스는 제외합니다."),
    ),
    "DF5": (
        Rule("SAFE_BUILDOUT_PASS", "후방에서 수신자를 확인한 성공 패스", .35, ("Pass",), _safe_defender_buildout,
             reason="후방에서 공을 잃지 않고 동료에게 연결한 패스는 안정적인 공격 전개의 근거가 됩니다."),
        Rule("PROGRESSIVE_DEFENDER_DELIVERY", "후방·중앙에서 연결한 전진 패스", .35, ("Pass",), _progressive_defender_delivery,
             reason="후방 또는 중앙에서 8m 이상 전진하고 EPV가 증가한 성공 패스는 공격 전개에 직접 기여합니다."),
        Rule("DEFENDER_COMPLETED_LINK", "수신자가 확인된 일반 연결 패스", .25, ("Pass",), _verified_defender_link,
             reason="동료에게 확인된 연결을 약하게 반영합니다. 패스 위치나 전진 효과가 확인되면 더 높은 기준을 적용합니다."),
    ),
    "DF6": (Rule("ATTACKING_DRIBBLE", "공격 진영으로 위협을 높인 드리블", .40, ("Dribble",), _attacking_carry,
                 reason="공격 가담 위치에서 공을 직접 운반해 위협을 높인 정도를 평가합니다."),),
    "GK3": (Rule("ADVANCED_CLAIM", "골문에서 나와 앞쪽에서 끊은 공중볼", .30,
                 ("Catching", "Punching"), _claim_away_from_goal,
                 reason="골문보다 앞에서 공중볼을 먼저 처리한 위치의 가치를 평가합니다."),),
    "GK4": (Rule("VERIFIED_SHORT_DISTRIBUTION", "후방에서 동료에게 연결한 짧은 배급", .40, ("Pass",), _short_keeper_pass,
                 reason="후방에서 동료와 짧게 연결해 다음 전개를 시작한 배급을 평가합니다."),),
    "GK5": (Rule("VERIFIED_LONG_DISTRIBUTION", "동료에게 연결한 긴 배급", .45, ("Pass",), _long_keeper_pass,
                 reason="긴 거리의 배급을 동료에게 실제로 연결한 가치를 평가합니다."),),
    "GK6": (Rule("CAUGHT_SAVE", "공을 잡아 소유까지 확보한 선방", .55, ("Save",), _caught_save,
                 reason="선방한 공을 같은 이벤트에서 붙잡아 우리 팀 소유로 만든 가치를 평가합니다."),),
}

AXIS_RELATED_RULES = {
    axis: [{"code": rule.code, "label": rule.label, "weight": rule.weight, "events": rule.events, "reason": rule.reason}
           for rule in rules]
    for axis, rules in RULES.items()
}


def related_axis_evidence(axis_id, events, effects, *, long_distribution_min=None):
    """Return qualifying event ID, clip ID, evidence code, score and coefficient."""
    if not (rules := RULES.get(axis_id)):
        return []
    scores = defaultdict(dict)
    for effect in effects:
        if effect.get("evidence") in {"recovery_support", "space_created"}:
            continue
        key = effect["match_id"], effect["event_id"]
        if (value := effect.get("effect_score")) is not None:
            scores[key][effect["code"]] = value

    result = []
    for event in events:
        if event.get("outcome") != "success" or not event.get("clip_id"):
            continue
        event_is_reception = event.get("coverage_verified_receiver") is True
        event_is_companion = event.get("coverage_cooperative_score") is not None
        tags = _tags(event)
        if tags & {"failure", "fail", "ball out", "possession lost"} or event.get("possession_outcome") in {
            "out", "lost", "opponent_controlled",
        }:
            continue
        key = event["match_id"], event["event_id"]
        for rule in rules:
            if (event["event_type"] not in rule.events or event_is_reception != rule.receiver_only
                    or event_is_companion != rule.companion_only):
                continue
            measured = {} if event_is_reception else scores.get(key, {})
            if axis_id in {"GK4", "GK5"}:
                score = rule.score(event, measured, long_distribution_min)
            else:
                score = rule.score(event, measured)
            if score is not None:
                result.append((event["event_id"], event["clip_id"], rule.code, score, rule.weight))
    return result
