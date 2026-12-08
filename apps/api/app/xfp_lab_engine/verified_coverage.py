"""Optional axis weights for event-local evidence already present in the football record."""

from math import isfinite

from .actions import opponent_epv_loss
from .fw6 import OPPONENT_EPV_BASES, front_context


# A confirmed outcome or movement adds a modest slot. Existing measured
# evidence can still win the event's single contribution to an axis.
VERIFIED_WEIGHTS = {
    "FW3": {"P-PENETRATION": 35, "S-PENETRATION": 20, "S-PRESS": 10,
            "RECEPTION_POSITION": 15, "SHOT_POSITION": 10, "OFF_BALL_RUN_POSITION": 10},
    "FW6": {"D-PRESS": 31, "S-PRESS": 27, "S-INTERCEPT": 12, "S-TACKLE": 10,
            "S-ACQUISITION": 8, "D-CUTOUT": 5, "VERIFIED_PRESS_APPROACH": 7},
    "MF4": {"G-PASS": 26, "G-SHOT": 23, "G-CROSS": 15, "P-PENETRATION": 7, "P-BREAKTHROUGH": 10,
            "P-BE_FOULED": 3, "P-DRIBBLE": 4, "OFF_BALL_RUN_POSITION": 4, "MF4_ATTACK_ENTRY": 8},
    "MF6": {"D-PRESS": 36, "S-PRESS": 29, "S-CUTOUT": 10, "D-CUTOUT": 8, "S-TACKLE": 5,
            "S-INTERCEPT": 5, "VERIFIED_PRESS_APPROACH": 7},
    "DF1": {"D-TACKLE": 18, "D-INTERCEPT": 18, "D-BLOCK": 16, "D-CUTOUT": 11, "D-CLEAR": 8,
            "S-TACKLE": 7, "S-INTERCEPT": 6, "S-CUTOUT": 5, "S-BLOCK": 4, "S-CLEAR": 4, "S-ACQUISITION": 3},
    "DF2": {"S-PRESS": 23, "D-PRESS": 18, "S-CUTOUT": 14, "S-BLOCK": 11, "S-CLEAR": 11,
            "S-DUEL": 9, "D-CUTOUT": 6, "DF2_COVERING_TEAMMATE": 8},
    "DF3": {"D-DUEL": 45, "S-DUEL": 45, "DF3_VERIFIED_CONTEST": 10},
    "DF4": {"S-PASS": 36, "S-DRIBBLE": 27, "S-BREAKTHROUGH": 14, "S-ACQUISITION": 13,
            "DF4_CONTROLLED_RECOVERY": 10},
    "DF5": {"P-PASS": 38, "P-DRIBBLE": 21, "P-BREAKTHROUGH": 13, "S-PASS": 13, "DF5_BUILDOUT_LINK": 15},
    "DF6": {"P-CROSS": 24, "G-CROSS": 24, "G-PASS": 19, "P-PENETRATION": 14, "P-BREAKTHROUGH": 10,
            "P-PASS": 5, "OFF_BALL_RUN_POSITION": 4},
    "GK3": {"D-INTERCEPT": 32, "D-CUTOUT": 22, "S-ACQUISITION": 13, "D-TACKLE": 14, "D-CLEAR": 9,
            "GK3_ADVANCED_CLAIM": 10},
    "GK4": {"P-PASS": 34, "P-DRIBBLE": 21, "S-PASS": 17, "P-BREAKTHROUGH": 13, "GK4_SHORT_LINK": 15},
    "GK5": {"P-PASS": 45, "P-CROSS": 20, "G-PASS": 8, "G-CROSS": 7, "GK5_LONG_LINK": 20},
    "GK6": {"S-PASS": 23, "S-CATCH": 18, "S-SAVE": 13, "D-CATCH": 18, "S-DRIBBLE": 9,
            "S-ACQUISITION": 9, "GK6_SECURED_SAVE": 10},
}

DIRECT_CONTROL_CODES = {"S-CUTOUT", "S-BLOCK", "S-CLEAR", "S-ACQUISITION"}
BUILDOUT_MODEL_CODES = {"P-PASS", "P-DRIBBLE", "P-BREAKTHROUGH", "S-PASS"}
VERIFIED_GATES = {
    "FW6": {"VERIFIED_PRESS_APPROACH": "front_press"},
    "MF4": {"P-DRIBBLE": "verified_attacking_carry", "OFF_BALL_RUN_POSITION": "attacking_move"},
    "MF6": dict.fromkeys(("S-PRESS", "D-PRESS"), "verified_individual_press"),
    "DF1": dict.fromkeys(DIRECT_CONTROL_CODES, "verified_direct_control"),
    "DF2": dict.fromkeys(set(VERIFIED_WEIGHTS["DF2"]) - {"DF2_COVERING_TEAMMATE"}, "cooperative_defence"),
    "DF5": dict.fromkeys(BUILDOUT_MODEL_CODES, "verified_buildout"),
    "DF6": {"OFF_BALL_RUN_POSITION": "attacking_move"},
}

LABELS = {
    "OFF_BALL_RUN_POSITION": "확인된 침투의 위치 가치",
    "MF4_ATTACK_ENTRY": "위협적인 공격 구역에서 확인된 연결",
    "VERIFIED_PRESS_APPROACH": "개인이 확인된 압박 접근",
    "DF2_COVERING_TEAMMATE": "같은 개입에서 확인된 협력 수비",
    "DF3_VERIFIED_CONTEST": "접촉 근거가 있는 경합",
    "DF4_CONTROLLED_RECOVERY": "후방에서 공을 확보한 수비",
    "DF5_BUILDOUT_LINK": "동료에게 완료한 빌드업 연결",
    "GK3_ADVANCED_CLAIM": "골문에서 나와 선제 처리한 공중볼",
    "GK4_SHORT_LINK": "수신을 확인한 짧은 배급",
    "GK4_COMPLETED_PASS": "수신을 확인한 골키퍼 패스",
    "GK5_LONG_LINK": "수신을 확인한 긴 배급",
    "GK6_SECURED_SAVE": "공을 잡아 끝낸 선방",
}

REASONS = {
    "OFF_BALL_RUN_POSITION": "침투자의 출발·도착과 공격 방향으로 확인된 공격 위치의 개선을 평가합니다.",
    "MF4_ATTACK_ENTRY": "성공한 전달 또는 수신으로 높은 위협 위치에서 직접 공격에 관여한 장면을 반영합니다.",
    "VERIFIED_PRESS_APPROACH": "공 경로에 실제로 접근한 선수가 확인되고 상대 위협이 늘지 않은 압박을 반영합니다.",
    "DF2_COVERING_TEAMMATE": "동료와 동시에 공 경로에 접근해 같은 개입의 통제 또는 위협 차단을 도왔습니다.",
    "DF3_VERIFIED_CONTEST": "상대와 직접 경합한 근거가 있는 성공 태클·차단을 반영합니다.",
    "DF4_CONTROLLED_RECOVERY": "자기 진영에서 해당 이벤트로 공을 안정적으로 확보한 수비를 반영합니다.",
    "DF5_BUILDOUT_LINK": "출발 구역에 관계없이 동료에게 성공한 연결을 반영합니다. 통제 악화가 확인된 장면은 제외합니다.",
    "GK3_ADVANCED_CLAIM": "골키퍼가 골문에서 나와 실제 배급 경로를 선제적으로 끊은 위치를 반영합니다.",
    "GK4_SHORT_LINK": "자기 진영의 짧은 배급이 동료에게 연결됐는지 확인합니다.",
    "GK4_COMPLETED_PASS": "출발 위치와 거리에 관계없이 골키퍼의 패스가 동료에게 연결된 근거를 반영합니다.",
    "GK5_LONG_LINK": "실측 거리가 긴 배급이 동료에게 연결됐는지 확인합니다.",
    "GK6_SECURED_SAVE": "선방한 공을 같은 이벤트에서 잡아 소유까지 확보한 기여를 반영합니다.",
}

AXIS_REASONS = {
    "FW3": {"RECEPTION_POSITION": "성공한 연결의 실제 수신 위치를 확인하고 그 위치의 공격 가치를 평가합니다."},
    "MF4": {"P-DRIBBLE": "확인된 공격 구역의 성공 드리블이 전진 위협을 높인 정도를 반영합니다."},
    "DF1": {
        "S-CUTOUT": "차단 직후 아군이 공을 통제하기 유리해진 정도를 반영합니다.",
        "S-BLOCK": "블락 직후 아군이 공을 통제하기 유리해진 정도를 반영합니다.",
        "S-CLEAR": "클리어로 위험 장면의 공 통제 여건을 개선한 정도를 반영합니다.",
        "S-ACQUISITION": "직접 공을 확보하고 아군 통제 여건을 개선한 정도를 반영합니다.",
    },
    "DF5": {
        "P-PASS": "성공한 패스로 공격 전개의 위협을 얼마나 높였는지 평가합니다.",
        "P-DRIBBLE": "성공한 드리블로 공을 운반해 전개 위협을 높인 정도를 평가합니다.",
        "P-BREAKTHROUGH": "성공한 돌파로 앞선 라인을 넘어 위협을 높인 정도를 평가합니다.",
        "S-PASS": "성공한 패스로 공의 통제 여건을 개선하며 전개를 이어간 가치를 평가합니다.",
    },
}


def _effect(event, actor, code, score, context):
    return {key: event[key] for key in ("event_id", "clip_id", "match_id")} | {
        "actor_id": actor, "code": code, "effect_score": round(score, 2), "evidence": code,
        "outcome": event.get("outcome"), "axis_context": context,
    }


def individual_pressure(event):
    """Value observed approach at a low ceiling even when pressure mainly holds territory."""
    attribution = event.get("candidate_press_attribution") or {}
    distance = attribution.get("closed_m")
    threat_drop = opponent_epv_loss(event)
    tags = {tag.casefold() for tag in (event.get("provenance") or {}).get("tags", ())}
    if (event.get("event_type") != "Press" or event.get("outcome") == "failure" or tags & {"failure", "fail"}
            or event.get("press_actor_verified") is not True
            or attribution.get("basis") != "event_bound_ball_path_closure"
            or type(distance) not in (int, float) or not isfinite(distance) or distance < 2
            or threat_drop is None or threat_drop < 0
            or not all(event.get(key) for key in ("event_id", "clip_id", "match_id", "actor_id"))):
        return None
    context = [flag for flag in (front_context(event), "verified_individual_press") if flag]
    return _effect(event, event["actor_id"], "VERIFIED_PRESS_APPROACH", min(64, 55 + distance), context)


def _distance_credit(event, effects, settings):
    value = max((effect["effect_score"] for effect in effects
                 if effect.get("basis") in OPPONENT_EPV_BASES | {"pc"}
                 or effect.get("evidence") == "shot_block"), default=50)
    if value <= 50:
        return []
    owner = event["actor_id"]
    radius = settings["radiusMeters"]
    minimum, maximum = settings["minFactor"], settings["maxFactor"]
    nearby = {}
    for candidate in event.get("candidate_df2_teammate_distances", ()):
        actor, distance = candidate.get("actor_id"), candidate.get("distance_m")
        if (actor and actor != owner and type(distance) in (int, float)
                and 0 <= distance <= radius):
            nearby[actor] = min(distance, nearby.get(actor, distance))
    if not nearby:
        return []

    def credit(actor, factor, distance):
        effect = _effect(event, actor, "DF2_COVERING_TEAMMATE", 50 + (value - 50) * factor,
                         ["cooperative_defence"])
        return {**effect, "source_actor_id": owner, "credit_factor": round(factor, 4),
                "credit_distance_m": distance, "source_effect_score": value}

    closest = sorted(nearby.items(), key=lambda candidate: (candidate[1], candidate[0]))
    recipients = [(actor, maximum - (maximum - minimum) * distance / radius, distance)
                  for actor, distance in closest[:settings["maxTeammates"]]]
    assists = [credit(*recipient) for recipient in recipients if recipient[1] > 0]
    return [credit(owner, 1, 0), *assists] if assists else []


def cooperating_defenders(event, effects, settings=None):
    """Credit only named companions with a measured positive shared intervention."""
    if (event.get("profile_bound") is not True or event.get("outcome") != "success"
            or not all(event.get(key) for key in ("event_id", "clip_id", "match_id", "actor_id"))):
        return []
    if settings is not None:
        return _distance_credit(event, effects, settings)
    companions = event.get("candidate_cooperative_defenders", ())
    if not companions:
        return []
    value = max((effect["effect_score"] for effect in effects
                 if effect.get("basis") in OPPONENT_EPV_BASES | {"pc"}), default=50)
    return [_effect(event, actor, "DF2_COVERING_TEAMMATE", min(69, 50 + (value - 50) * .45),
                    ["cooperative_defence"])
            for actor in sorted(set(companions)) if actor and actor != event["actor_id"] and value > 50]
