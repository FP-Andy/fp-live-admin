"""Football rationale for the direct inputs listed in the Lab axis catalog."""

REASONS = {
    "FW1": {
        "G-SHOT": "같은 슈팅 기회에서 더 좋은 결과를 만든 마무리를 평가합니다.",
    },
    "FW2": {
        "G-PASS G-CROSS": "동료에게 슈팅 기회를 만든 마지막 공급을 평가합니다.",
        "P-PASS P-CROSS": "공을 위협적인 위치로 보내 팀의 공격 선택지를 넓힌 정도를 평가합니다.",
        "P-DRIBBLE P-BREAKTHROUGH": "공을 가진 채 더 위협적인 위치에 도달해 팀의 공격 기회를 늘린 정도를 평가합니다.",
    },
    "FW3": {
        "P-PENETRATION": "공 없이 움직여 더 위협적인 전진 경로를 만든 정도를 평가합니다.",
        "S-PENETRATION": "공 없이 움직여 동료가 공을 연결하거나 유지할 공간을 만든 정도를 평가합니다.",
        "S-PRESS": "공이 없는 수비 상황에서 직접 접근해 공의 통제 여건을 바꾼 정도를 평가합니다.",
        "RECEPTION_POSITION": "확인된 수신 위치가 제공한 공격 가치를 평가합니다.",
        "SHOT_POSITION": "슈팅에 앞선 무볼 움직임으로 확보한 슈팅 위치의 가치를 평가합니다.",
    },
    "FW4": {
        "P-BREAKTHROUGH P-DRIBBLE": "공을 몰고 상대를 지나며 전진한 위협 가치를 평가합니다.",
        "S-BREAKTHROUGH S-DRIBBLE": "공을 몰고 상대를 지나며 공을 통제할 여건을 확보한 정도를 평가합니다.",
    },
    "FW5": {
        "S-PASS S-CROSS": "공을 지키면서 동료에게 연결한 가치를 평가합니다.",
        "S-DRIBBLE S-BREAKTHROUGH": "연계를 이어갈 수 있도록 직접 공을 지킨 정도를 평가합니다.",
        "S-DUEL": "공격 진영에서 경합을 버텨 팀 공격을 이어갈 수 있게 한 정도를 평가합니다.",
        "P-PASS P-CROSS": "동료에게 연결하며 공격을 전진시킨 정도를 평가합니다.",
        "G-PASS G-CROSS": "동료와의 연결을 슈팅 기회로 이어간 가치를 평가합니다.",
    },
    "FW6": {
        "D-PRESS": "높은 위치에서 상대가 진행하던 공격을 줄인 정도를 평가합니다.",
        "S-PRESS": "높은 위치에서 압박으로 우리 팀의 통제 여건을 바꾼 정도를 평가합니다.",
        "S-INTERCEPT S-TACKLE S-ACQUISITION D-CUTOUT": "전방에서 직접 공의 흐름을 끊어 회수나 공격 전환을 만들 기여를 평가합니다.",
    },
    "MF1": {
        "P-PASS P-CROSS": "동료에게 공을 보내 공격을 더 위협적인 쪽으로 전개한 정도를 평가합니다.",
        "P-DRIBBLE P-BREAKTHROUGH": "공을 직접 운반해 공격을 전개한 정도를 평가합니다.",
        "P-PENETRATION": "위협적인 방향으로 침투해 팀의 전진을 도운 정도를 평가합니다.",
    },
    "MF2": {
        "S-PASS S-CROSS": "동료에게 연결해 팀의 공 통제 여건을 개선한 정도를 평가합니다.",
        "P-PASS P-CROSS": "동료에게 성공적으로 연결하면서 팀의 전개 가치를 높인 정도를 평가합니다.",
        "G-PASS G-CROSS": "동료에게 연결해 슈팅 기회까지 만든 가치를 함께 봅니다.",
        "S-DRIBBLE S-BREAKTHROUGH": "직접 공을 운반하면서 공 통제 여건을 개선한 정도를 평가합니다.",
    },
    "MF3": {
        "S-DRIBBLE S-BREAKTHROUGH": "불리한 통제 상황에서 운반으로 공을 지킬 여건을 회복한 정도를 평가합니다.",
        "P-DRIBBLE P-BREAKTHROUGH": "불리한 통제 상황을 벗어나며 전진까지 이룬 공 운반을 평가합니다.",
        "S-PASS S-CROSS": "공을 동료에게 내줘 상대의 압박을 벗어난 정도를 평가합니다.",
    },
    "MF4": {
        "G-PASS G-CROSS": "동료에게 직접 슈팅 기회를 만든 가치를 평가합니다.",
        "G-SHOT": "직접 슈팅을 만들고 마무리한 가치를 평가합니다.",
        "P-PENETRATION P-BREAKTHROUGH": "침투나 돌파로 공격 위협을 직접 높인 정도를 평가합니다.",
        "P-BE_FOULED": "공격을 전개하며 유리한 위치에서 파울을 얻은 가치를 평가합니다.",
    },
    "MF5": {
        "S-TACKLE S-INTERCEPT S-ACQUISITION": "상대 소유를 끊어 우리 팀이 공을 통제할 여건을 얻은 정도를 평가합니다.",
        "S-DUEL": "경합 과정에서 실제로 공을 확보한 기여를 평가합니다.",
        "D-TACKLE D-INTERCEPT": "공을 탈취하면서 줄인 상대 공격 위협을 평가합니다.",
        "S-PRESS": "압박이 직접적인 공 확보로 이어진 장면을 평가합니다.",
    },
    "MF6": {
        "D-PRESS": "압박으로 상대가 진행하던 공격 위협을 줄인 정도를 평가합니다.",
        "S-PRESS": "상대의 선택지를 좁혀 우리 팀의 공 통제 여건을 개선한 정도를 평가합니다.",
        "S-CUTOUT D-CUTOUT S-TACKLE S-INTERCEPT": "압박에 이은 가로막기나 회수가 만든 실제 효과를 평가합니다.",
    },
    "DF1": {
        "D-TACKLE D-INTERCEPT D-BLOCK D-CUTOUT D-CLEAR": "직접 개입해 상대 공격의 위협을 줄인 정도를 평가합니다.",
        "S-TACKLE S-INTERCEPT": "직접 개입으로 우리 팀의 통제권을 되찾은 정도를 평가합니다.",
    },
    "DF2": {
        "S-PRESS D-PRESS": "동료와 접근해 공 통제에 유리한 여건을 만들거나 상대 위협을 줄인 정도를 평가합니다.",
        "S-CUTOUT S-BLOCK S-CLEAR": "위험한 공을 끊어 우리 쪽으로 통제 여건을 옮긴 정도를 평가합니다.",
        "S-DUEL": "협력 수비 중 경합에 직접 관여해 통제 여건을 개선한 정도를 평가합니다.",
        "D-CUTOUT": "동료와 접근한 장면에서 공의 진행 경로를 끊은 가치를 평가합니다.",
    },
    "DF3": {
        "D-DUEL": "기록된 경합으로 상대 공격 위협을 줄인 정도를 평가합니다.",
        "S-DUEL": "기록된 경합에서 우리 팀 공 통제 여건을 확보한 정도를 평가합니다.",
    },
    "DF4": {
        "S-PASS": "자기 진영에서 공을 지키며 연결해 위험을 키우지 않은 정도를 평가합니다.",
        "S-DRIBBLE S-BREAKTHROUGH": "자기 진영에서 공을 직접 운반하며 통제한 정도를 평가합니다.",
        "S-ACQUISITION": "자기 진영에서 볼을 확보해 위험을 줄인 정도를 평가합니다.",
    },
    "DF5": {
        "P-PASS": "후방에서 동료에게 전진 패스를 보내 공격을 시작한 정도를 평가합니다.",
        "P-DRIBBLE P-BREAKTHROUGH": "후방에서 공을 직접 운반하며 공격을 전개한 정도를 평가합니다.",
        "S-PASS": "후방에서 공을 지키면서 다음 전개의 연결점을 만든 정도를 평가합니다.",
    },
    "DF6": {
        "P-CROSS": "수비수가 공을 전방의 위협적인 위치에 공급한 정도를 평가합니다.",
        "G-CROSS G-PASS": "수비수가 직접 슈팅 기회를 공급한 정도를 평가합니다.",
        "P-PENETRATION P-BREAKTHROUGH": "공격 가담 중 직접 위협적인 위치를 확보한 정도를 평가합니다.",
        "P-PASS": "공격 가담 중 공을 전진시켜 위협을 더한 정도를 평가합니다.",
    },
    "GK1": {
        "D-SAVE": "선방으로 막아낸 슈팅 위협을 평가합니다.",
    },
    "GK2": {
        "D-CATCH D-PUNCH": "공을 잡거나 쳐내며 상대 슈팅·크로스 위협을 없앤 정도를 평가합니다.",
        "D-DUEL": "공중 경합에 직접 참여해 상대 공격 위협을 줄인 정도를 평가합니다.",
        "S-CATCH": "공을 잡아 확실히 통제한 가치를 평가합니다.",
    },
    "GK3": {
        "D-INTERCEPT D-CUTOUT D-TACKLE D-CLEAR": "페널티 구역 밖까지 나와 먼저 개입한 위치의 가치를 평가합니다.",
        "S-ACQUISITION": "페널티 구역 밖에서 먼저 공을 확보할 수 있는 위치를 잡은 가치를 평가합니다.",
    },
    "GK4": {
        "P-PASS": "짧은 후방 패스로 전진 전개를 시작한 정도를 평가합니다.",
        "S-PASS": "짧은 후방 패스로 공을 안정적으로 이어 준 정도를 평가합니다.",
        "P-DRIBBLE P-BREAKTHROUGH": "후방에서 직접 공을 운반해 전개를 시작한 정도를 평가합니다.",
    },
    "GK5": {
        "P-PASS P-CROSS": "긴 배급으로 공을 전방의 위협적인 위치로 운반한 정도를 평가합니다.",
        "G-PASS G-CROSS": "긴 배급으로 동료에게 슈팅 기회까지 만든 정도를 평가합니다.",
    },
    "GK6": {
        "S-PASS S-DRIBBLE": "후방에서 공을 안정적으로 관리하며 공격을 이어가는 가치를 평가합니다.",
        "S-ACQUISITION S-CATCH": "공을 확보해 위험을 끝내고 우리 팀 소유를 만들 수 있는 능력을 평가합니다.",
        "S-SAVE": "선방 뒤 같은 이벤트에서 공을 확보한 가치를 평가합니다.",
        "D-CATCH": "공을 잡아 상대 공격 위협을 줄인 정도를 평가합니다.",
    },
}

GATE_REASONS = {
    "actor_controlled": "같은 이벤트에서 해당 선수가 공을 확보한 근거가 필요합니다.",
    "aerial_duel": "공중 경합이 확인된 장면을 사용합니다.",
    "attacking_duel": "공격 진영에서 일어난 경합을 사용합니다.",
    "attacking_move": "공격 가담 위치 또는 이동이 확인된 장면을 사용합니다.",
    "controlled_play": "볼을 다룬 근거가 있고 실패 결과가 없는 장면을 사용합니다.",
    "cooperative_defence": "같은 수비 이벤트에서 동료와 함께 공의 경로에 접근한 근거가 필요합니다.",
    "front_intervention": "구역과 개입이 확인된 전방 장면을 사용합니다.",
    "front_press": "공격 방향 기준 전방 압박이 확인된 장면을 사용합니다.",
    "gk_long_distribution": "시작·도착 좌표 간 거리가 {distance}m 이상이어야 합니다.",
    "gk_short_buildup": "후방 빌드업과 {distance}m 미만의 유효 이동 거리가 확인되어야 합니다.",
    "gk_sweep": "자기 진영의 페널티 구역 밖에서 골키퍼가 개입한 장면을 사용합니다.",
    "midfield_controlled_outcome": "같은 이벤트의 성공과 소유 유지 근거를 사용합니다.",
    "midfield_measured_escape": "같은 이벤트에서 성공과 소유 유지를 확인하고, 낮은 시작 PC가 상승해야 합니다.",
    "midfield_recovery_outcome": "같은 이벤트의 성공과 공 확보 근거를 사용합니다.",
    "midfield_defensive_outcome": "같은 이벤트에서 확인된 공 확보, 공격 차단 또는 개인 압박을 사용합니다.",
    "own_buildup": "자기 진영의 후방 빌드업 시작 위치가 확인되어야 합니다.",
    "own_half": "자기 진영에서 시작한 장면을 사용합니다.",
    "press_escape": "같은 이벤트의 전후 프레임에서 시작 PC가 0 미만이고 PC가 상승해야 합니다.",
    "press_sequence": "같은 이벤트에서 압박 접근과 선수의 개입이 함께 확인되어야 합니다.",
    "verified_individual_press": "원본 프레임에서 확인된 개인 압박을 사용합니다.",
    "verified_attacking_carry": "원본 공격 방향·이동 위치와 양의 EPV가 확인된 드리블을 사용합니다.",
    "verified_buildout": "실제 행위자와 성공 결과, 원본 이동이 확인된 장면을 출발 구역과 무관하게 사용합니다.",
    "verified_direct_control": "본인의 확인된 수비 개입에서 같은 위치의 통제 개선을 사용합니다.",
}

SPECIAL_CONDITIONS = {
    "G-PASS": "어시스트·키패스 태그로 확인된 수신 위치의 xG만 사용합니다.",
    "G-CROSS": "어시스트·키패스 태그로 확인된 수신 위치의 xG만 사용합니다.",
}


def direct_weight_reasons(axis, weights, long_distance, extra_reasons=None):
    reasons = {code: reason for group, reason in REASONS[axis["id"]].items() for code in group.split()}
    reasons.update(extra_reasons or {})
    result = {}
    for code in weights:
        gate = axis["gates"].get(code)
        conditions = [SPECIAL_CONDITIONS[code]] if code in SPECIAL_CONDITIONS else []
        if gate is not None:
            conditions.append(GATE_REASONS[gate].format(distance=long_distance))
        result[code] = {"reason": reasons.get(code, "이 개선본이 직접 근거로 지정한 항목입니다."),
                        "condition": " ".join(conditions)}
    return result
