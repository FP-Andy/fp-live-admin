"""Versioned definitions and validation of a browser draft's score settings."""

from copy import deepcopy
from functools import lru_cache
import json
from math import isclose, isfinite
from pathlib import Path
import re

from ..fpa import ACTION_CODES
from .actions import KEYS, load_config
from .axis_conditions import CONDITION_OPTIONS, RANGES, bind_axis_conditions
from .axes import load_catalog
from .axis_coverage import AXIS_RELATED_RULES
from .axis_weight_reasons import direct_weight_reasons
from .midfield_outcomes import MIDFIELD_LABELS, MIDFIELD_WEIGHTS
from .model_math import ACTION_HALF_WIDTH, ACTION_SIGMA
from .verified_coverage import (AXIS_REASONS as COVERAGE_AXIS_REASONS, LABELS as COVERAGE_LABELS,
                                REASONS as COVERAGE_REASONS, VERIFIED_GATES, VERIFIED_WEIGHTS)


ROLE_CATALOG_VERSION = "fineplay-role-weights-lineup-v1"
GK_DISTRIBUTION_DISTANCE = {"minMeters": 1, "maxMeters": 105}
DF2_TEAMMATE_CREDIT_SETTING = "df2TeammateCredit"
DF2_TEAMMATE_CREDIT_DEFAULTS = {"radiusMeters": 10.0, "maxFactor": 0.9, "minFactor": 0.3, "maxTeammates": 2}
DF2_TEAMMATE_CREDIT_LIMITS = {
    "radiusMeters": (1, 30), "maxFactor": (0, 1), "minFactor": (0, 1), "maxTeammates": (1, 2),
}
AXIS_CALIBRATION_SETTING = "axisCalibration"
AXIS_CALIBRATION_DEFAULTS = {"targetMean": 75, "targetSigma": 8, "maxSpreadMultiplier": 1.5}
AXIS_CALIBRATION_LIMITS = {"targetMean": (60, 90), "targetSigma": (1, 20), "maxSpreadMultiplier": (1, 3)}
AXIS_CALIBRATION_REFERENCE_RANGES = {
    "mean": {"min": 50, "max": 100}, "stdev": {"min": 0, "max": 25, "exclusiveMin": True}, "players": {"min": 2},
}
MODEL_DEFINITIONS = (
    {"id": "PC", "name": "Pitch Control", "description": "우리 팀의 볼 통제 여건을 전후 배치로 비교합니다."},
    {"id": "EPV", "name": "EPV", "description": "전진과 공격 전환이 더한 가치, 수비가 줄인 상대 위협을 계산합니다."},
    {"id": "xG", "name": "xG 계열", "description": "슈팅·수신 위치의 득점 기회와 선방의 위협을 계산합니다."},
)
ACTION_EFFECTS = {"G": "득점 기여", "P": "전진 기여", "S": "소유 기여", "D": "상대 위협 차단"}
POSITION_EVIDENCE = {
    "RECEPTION_POSITION": "검증된 수신 위치", "SHOT_POSITION": "검증된 무볼 슈팅 위치",
    **MIDFIELD_LABELS, **COVERAGE_LABELS,
}
MIDFIELD_REASONS = {
    "MF_COMPLETE_PASS": "성공한 패스·크로스가 소유를 이어간 사실을 반영합니다. 수신 지점의 통제가 확인되면 점수를 더합니다.",
    "MF_KEEP_CARRY": "공을 놓치지 않고 성공한 드리블·돌파를 소유 유지의 근거로 평가합니다.",
    "MF_DRIBBLE_ESCAPE": "성공 드리블은 낮은 기본점으로 반영하고, 같은 이벤트에서 압박 탈출을 확인하면 더 강하게 반영합니다.",
    "MF_BREAKTHROUGH_ESCAPE": "성공 돌파는 상대를 넘어 공을 운반한 근거로 드리블보다 강하게 반영합니다.",
    "MF_PRESSURE_RELEASE": "경합에 가까운 시작 상태에서 같은 이벤트의 전후 PC를 개선한 성공 연결을 평가합니다.",
    "MF_REGAINED_BALL": "성공한 수비 개입으로 아군이 공을 확보한 가치를 평가합니다.",
    "MF_DISRUPT_ATTACK": "루즈볼이나 차단으로 상대 소유와 공격 흐름을 끊은 정도를 공 확보보다 낮게 반영합니다.",
    "MF_VERIFIED_PRESS": "개인이 확인된 압박으로 상대 위협이나 볼 통제 여건을 바꾼 정도를 평가합니다.",
}
FPC_EVENTS = (
    {"id": "FPC-Be-Fouled", "eventType": "Be Fouled", "label": "파울 유도 (Be Fouled)",
     "description": "FPC는 얻어낸 파울을 별도 이벤트로 기록합니다.", "relatedEventId": "20"},
    {"id": "FPC-Sprint", "eventType": "Sprint", "label": "스프린트 (Sprint)",
     "description": "FPC에서 스프린트 위치를 기록합니다."},
)


@lru_cache(maxsize=1)
def _definitions():
    role_path = Path(__file__).with_name("roles.json")
    return load_config(), load_catalog(), json.loads(role_path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _documented_events():
    return json.loads(Path(__file__).with_name("events.json").read_text(encoding="utf-8"))


def expected_models(code):
    family = code[0]
    if family == "G" or code == "D-SAVE":
        return ("xG",)
    if family == "S":
        return ("PC",)
    if code == "D-BLOCK":
        return ("EPV", "xG")
    return ("EPV",)


def _mean_limits(code, config):
    if code == "G-SHOT":
        base = config["means"][code]
        centers = config["shot_outcomes"].values()
        return 60 + base - min(centers), 90 + base - max(centers)
    if code == "D-BLOCK":
        return 60, config["verified_shot_block_cap"] - ACTION_HALF_WIDTH
    return 60, 90


def direct_weights(axis):
    return axis["core"] | axis["major"] | axis.get("position_evidence", {})


def _position_evidence_ids(axis):
    return axis.get("position_evidence", {}).keys() | axis.get("available_position_evidence", set())


def _public_axis(axis, long_distance, extra_reasons=None):
    weights = direct_weights(axis)
    return {
        "id": axis["id"], "name": axis["name"], "description": axis["definition"],
        "position": axis["position"], "weights": weights, "gates": axis["gates"].copy(),
        "generalActions": axis["general"].copy(), "coreActions": list(axis["core"]),
        "positionEvidence": {key: POSITION_EVIDENCE[key] for key in sorted(_position_evidence_ids(axis))},
        "directWeightReasons": direct_weight_reasons(axis, weights, long_distance, MIDFIELD_REASONS | (extra_reasons or {})),
    }


def catalog():
    config, axes, roles = _definitions()
    events = {}
    runtime_events = []
    actions = []
    for row in (*_documented_events(), *FPC_EVENTS):
        name = row["label"]
        event_type = "Throw-in" if row["eventType"] == "Throw In" else row["eventType"]
        codes = [code for code in axes["actions"] if code[2:] == KEYS.get(event_type, event_type.upper())]
        event = {"documentedCode": None, "tags": [], **deepcopy(row), "name": name, "eventType": event_type,
                 "source": "NOTION" if row.get("url") else "FPC",
                 "taggingCodes": sorted(key for key, event in ACTION_CODES.items() if event == event_type),
                 "actionIds": codes}
        parent_id = row.get("relatedEventId")
        if event["source"] == "NOTION":
            events[row["id"]] = event
        else:
            runtime_events.append(event)
        if parent_id is not None:
            parent = events[parent_id]
            parent["taggingCodes"] = sorted(set(parent["taggingCodes"]) | set(event["taggingCodes"]))
            parent["actionIds"] = [*parent["actionIds"], *codes]
        for code in codes:
            effect = ACTION_EFFECTS[code[0]]
            minimum, maximum = _mean_limits(code, config)
            action = {"id": code, "name": f"{name} · {effect}", "description": f"{name}의 {effect}를 평가합니다.",
                      "eventId": parent_id or row["id"], "eventType": event_type,
                      "modelIds": list(expected_models(code)), "targetMean": config["means"][code],
                      "targetMeanMin": minimum, "targetMeanMax": maximum}
            if code == "G-SHOT":
                action["outcomeMeans"] = config["shot_outcomes"].copy()
            actions.append(action)
    distance = axes["gkLongDistributionMinMeters"]
    public_axes = [_public_axis(axis, distance) for axis in axes["axes"]]
    midfield_axes = [_public_axis(_midfield_axis(axis, set(axes["actions"])), distance)
                     for axis in axes["axes"] if axis["id"] in MIDFIELD_WEIGHTS]
    coverage_axes = [_public_axis(_verified_axis(axis, set(axes["actions"])), distance,
                                  COVERAGE_REASONS | COVERAGE_AXIS_REASONS.get(axis["id"], {}))
                     for axis in axes["axes"] if axis["id"] in VERIFIED_WEIGHTS]
    return {"version": axes["version"], "actionVersion": config["version"], "roleVersion": ROLE_CATALOG_VERSION,
            "events": list(events.values()), "runtimeEvents": runtime_events, "actions": actions,
            "axes": public_axes, "roles": deepcopy(roles),
            "midfieldOutcomeAxes": midfield_axes,
            "verifiedCoverageAxes": coverage_axes,
            "axisConditionRanges": deepcopy(RANGES),
            "axisConditionOptions": CONDITION_OPTIONS.copy(),
            "gkLongDistribution": {"defaultMeters": distance, **GK_DISTRIBUTION_DISTANCE},
            DF2_TEAMMATE_CREDIT_SETTING: {
                "defaults": DF2_TEAMMATE_CREDIT_DEFAULTS.copy(),
                "ranges": {key: {"min": low, "max": high} for key, (low, high) in DF2_TEAMMATE_CREDIT_LIMITS.items()},
            },
            AXIS_CALIBRATION_SETTING: {
                "defaults": AXIS_CALIBRATION_DEFAULTS.copy(),
                "ranges": {key: {"min": low, "max": high} for key, (low, high) in AXIS_CALIBRATION_LIMITS.items()},
                "referenceRanges": deepcopy(AXIS_CALIBRATION_REFERENCE_RANGES), "referenceStatus": "provisional",
                "supportsPreserveSpread": True,
            },
            "axisCoverageRules": deepcopy(AXIS_RELATED_RULES),
            "valueModels": deepcopy(list(MODEL_DEFINITIONS)),
            "actionDistribution": {"sigma": ACTION_SIGMA, "halfWidth": ACTION_HALF_WIDTH},
            # Common validation target declared in the v2 calibration. Only the Lab presents this reference.
            "benchmark": {"mean": 75, "sigma": 8, "minEvents": axes["minEvidence"], "minCoverage": axes["minDirectCoverage"],
                          "minPlayers": 20}}


def _number(value):
    try:
        return type(value) in (int, float) and isfinite(value)
    except OverflowError:
        return False


def _mapping(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label}: expected an object")
    return value


def normalize_df2_teammate_credit(value):
    if value is None:
        return None
    settings = _mapping(value, DF2_TEAMMATE_CREDIT_SETTING)
    if set(settings) - DF2_TEAMMATE_CREDIT_DEFAULTS.keys():
        raise ValueError("협력 수비 동료 반영에 알 수 없는 설정이 있습니다.")
    effective = DF2_TEAMMATE_CREDIT_DEFAULTS | settings
    for key, (lower, upper) in DF2_TEAMMATE_CREDIT_LIMITS.items():
        setting = effective[key]
        if not _number(setting) or not lower <= setting <= upper:
            raise ValueError(f"{key}: {lower}~{upper} 범위의 수를 입력해 주세요.")
    if type(effective["maxTeammates"]) is not int:
        raise ValueError("maxTeammates: 정수를 입력해 주세요.")
    if effective["minFactor"] > effective["maxFactor"]:
        raise ValueError("minFactor는 maxFactor보다 클 수 없습니다.")
    return effective


def normalize_axis_calibration(value):
    """Validate explicitly supplied provisional references without deriving any from replay data."""
    if value is None:
        return None
    settings = _mapping(value, AXIS_CALIBRATION_SETTING)
    if set(settings) - (AXIS_CALIBRATION_DEFAULTS.keys() | {"references"}):
        raise ValueError("축 보정에 알 수 없는 설정이 있습니다.")
    effective = AXIS_CALIBRATION_DEFAULTS | settings
    for key, (lower, upper) in AXIS_CALIBRATION_LIMITS.items():
        setting = effective[key]
        if not _number(setting) or not lower <= setting <= upper:
            raise ValueError(f"축 보정 {key}: {lower}~{upper} 범위의 수를 입력해 주세요.")

    references = _mapping(effective.get("references", {}), "axisCalibration.references")
    _, axes, _ = _definitions()
    if not references or set(references) - {axis["id"] for axis in axes["axes"]}:
        raise ValueError("축 보정 기준표에 정의된 축을 하나 이상 지정해 주세요.")
    mean_range = AXIS_CALIBRATION_REFERENCE_RANGES["mean"]
    stdev_range = AXIS_CALIBRATION_REFERENCE_RANGES["stdev"]
    required_fields = AXIS_CALIBRATION_REFERENCE_RANGES.keys()
    for axis, value in references.items():
        reference = _mapping(value, axis)
        if not required_fields <= reference.keys():
            raise ValueError(f"{axis}: 기준표 평균, 표준편차, 선수 수를 입력해 주세요.")
        if reference.keys() - (required_fields | {"preserveSpread"}):
            raise ValueError(f"{axis}: 기준표에 알 수 없는 설정이 있습니다.")
        if type(reference.get("preserveSpread", False)) is not bool:
            raise ValueError(f"{axis}: preserveSpread는 true 또는 false여야 합니다.")
        mean, stdev, players = reference["mean"], reference["stdev"], reference["players"]
        if not _number(mean) or not mean_range["min"] <= mean <= mean_range["max"]:
            raise ValueError(f"{axis}: 기준표 평균은 50~100점이어야 합니다.")
        if not _number(stdev) or not stdev_range["min"] < stdev <= stdev_range["max"]:
            raise ValueError(f"{axis}: 기준표 표준편차는 0보다 크고 25 이하여야 합니다.")
        if type(players) is not int or players < AXIS_CALIBRATION_REFERENCE_RANGES["players"]["min"]:
            raise ValueError(f"{axis}: 기준표 선수 수는 2 이상의 정수여야 합니다.")
    return effective


def event_type_key(value):
    token = "".join(letter.casefold() for letter in value if letter.isalnum())
    return {"gain": "acquisition", "interception": "intercept"}.get(token, token)


def _draft_text(values, field, label, limit, *, required=False):
    raw = values.get(field)
    if not isinstance(raw, str) or len(raw) > limit or (required and not raw.strip()):
        raise ValueError(f"{label}: invalid {field}")
    return raw.strip()


def events_for_draft(public, changes):
    """Resolve editable event definitions and the source types they disable for this replay."""
    definitions = _mapping(changes.get("eventDefinitions", {}), "eventDefinitions")
    if len(definitions) > 100:
        raise ValueError("eventDefinitions: at most 100 changes")
    formal = {event["id"]: event for event in public["events"]}
    used_types = {event_type_key(row["eventType"]) for row in (*public["events"], *public["runtimeEvents"])}
    candidates = dict(formal)
    excluded = set()
    for event_id, fields in definitions.items():
        if not isinstance(event_id, str):
            raise ValueError("eventDefinitions: IDs must be strings")
        original = formal.get(event_id)
        if fields is None:
            if original is None:
                raise ValueError(f"{event_id}: unknown event definition")
            candidates.pop(event_id)
            excluded.add(event_type_key(original["eventType"]))
            excluded.update(event_type_key(row["eventType"]) for row in public["runtimeEvents"]
                            if row.get("relatedEventId") == event_id)
            continue
        if original is None and not re.fullmatch(r"draft-[A-Za-z0-9][A-Za-z0-9-]{0,63}", event_id):
            raise ValueError(f"{event_id}: unknown event definition")
        fields = _mapping(fields, event_id)
        if set(fields) != {"name", "eventType", "documentedCode", "tags", "description"}:
            raise ValueError(f"{event_id}: invalid event definition fields")
        name = _draft_text(fields, "name", event_id, 120, required=True)
        event_type = _draft_text(fields, "eventType", event_id, 64, required=True)
        documented_code = _draft_text(fields, "documentedCode", event_id, 64)
        description = _draft_text(fields, "description", event_id, 1200)
        tags = fields["tags"]
        if (not isinstance(tags, list) or len(tags) > 24
                or any(not isinstance(tag, str) or not tag.strip() or len(tag) > 80 for tag in tags)):
            raise ValueError(f"{event_id}: invalid tags")
        if original is not None:
            if event_type != original["eventType"]:
                raise ValueError(f"{event_id}: eventType is fixed for an official definition")
        else:
            token = event_type_key(event_type)
            if not token or token in used_types or not all(letter.isalnum() or letter in " _-" for letter in event_type):
                raise ValueError(f"{event_id}: eventType must be a unique type name")
            used_types.add(token)
        candidates[event_id] = {
            "actionIds": [], "taggingCodes": [], "source": "DRAFT", **(original or {}),
            "id": event_id, "name": name, "label": name, "eventType": event_type,
            "documentedCode": documented_code, "tags": list(dict.fromkeys(tag.strip() for tag in tags)),
            "description": description, "draftStatus": "EDITED" if original else "ADDED",
        }
    return list(candidates.values()), excluded


def _weights(incoming, allowed, label):
    values = _mapping(incoming, label)
    if not set(values) <= allowed:
        raise ValueError(f"{label}: unknown weight key")
    if any(not _number(value) or not 0 <= value <= 100 for value in values.values()):
        raise ValueError(f"{label}: weights must be numbers between 0 and 100")
    if not isclose(sum(values.values()), 100, rel_tol=0, abs_tol=1e-8):
        raise ValueError(f"{label}: weights must sum to 100")
    return {key: value for key, value in sorted(values.items()) if value > 0}


def _edit_axis(axis, weights, known_actions):
    position_evidence = _position_evidence_ids(axis)
    ordinary = {key: value for key, value in weights.items() if key in known_actions}
    core = {key: value for key, value in ordinary.items() if key in axis["core"]}
    if not ordinary:
        raise ValueError(f"{axis['id']}: at least one action needs a positive weight")
    if not core:
        key = max(ordinary, key=ordinary.get)
        core[key] = ordinary[key]
    updated = {**axis, "core": core, "major": {key: value for key, value in ordinary.items() if key not in core},
               "general": sorted(known_actions - ordinary.keys()),
               "gates": {key: gate for key, gate in axis["gates"].items() if key in weights}}
    if position_evidence:
        updated["position_evidence"] = {key: value for key, value in weights.items() if key in position_evidence}
    return updated


def _midfield_axis(axis, known_actions):
    key = axis["id"]
    weights = MIDFIELD_WEIGHTS[key]
    position_evidence = {code: weight for code, weight in weights.items() if code in MIDFIELD_LABELS}
    return _midfield_direct_gates(_edit_axis({**axis, "position_evidence": position_evidence}, weights, known_actions))


def _verified_axis(axis, known_actions):
    weights = VERIFIED_WEIGHTS[axis["id"]]
    position_evidence = {key: value for key, value in weights.items() if key not in known_actions}
    gates = axis["gates"] | VERIFIED_GATES.get(axis["id"], {})
    if axis["id"] == "DF5":
        axis = {**axis, "definition": "공을 연결하거나 운반해 팀의 소유를 이어가고 공격 전개를 진전시키는 능력."}
    if axis["id"] == "GK4":
        axis = {**axis, "available_position_evidence": {"GK4_COMPLETED_PASS"}}
    return _edit_axis({**axis, "position_evidence": position_evidence, "gates": gates}, weights, known_actions)


def _midfield_direct_gates(axis):
    default = {"MF2": "midfield_controlled_outcome", "MF3": "midfield_measured_escape",
               "MF5": "midfield_defensive_outcome"}[axis["id"]]
    ordinary = axis["core"] | axis["major"]
    recovery_codes = {"S-TACKLE", "S-INTERCEPT", "S-ACQUISITION", "S-DUEL"} if axis["id"] == "MF5" else set()
    return {**axis, "gates": {code: "midfield_recovery_outcome" if code in recovery_codes else default
                              for code in ordinary}}


def definitions_for_draft(changes):
    """Build local definitions. A failed draft never changes the cached defaults."""
    config, axes, roles = _definitions()
    draft = _mapping(changes, "draft")
    toggles = ("axisCoveragePilot", "midfieldOutcomeEvidence", "verifiedCoverageEvidence")
    if set(draft) - {"actionMeans", "axisWeights", "axisConditions", "roleWeights", "roleDefinitions", "eventDefinitions",
                     "gkLongDistributionMinMeters", DF2_TEAMMATE_CREDIT_SETTING, AXIS_CALIBRATION_SETTING, *toggles}:
        raise ValueError("Unknown draft setting")
    for toggle in toggles:
        if type(draft.get(toggle, False)) is not bool:
            raise ValueError(f"{toggle}: expected a boolean")
    long_distance = draft.get("gkLongDistributionMinMeters", axes["gkLongDistributionMinMeters"])
    if (not _number(long_distance)
            or not GK_DISTRIBUTION_DISTANCE["minMeters"] <= long_distance <= GK_DISTRIBUTION_DISTANCE["maxMeters"]):
        raise ValueError("골키퍼 롱패스 기준 거리는 1~105m여야 합니다.")
    teammate_credit = normalize_df2_teammate_credit(draft.get(DF2_TEAMMATE_CREDIT_SETTING))
    if teammate_credit is not None and not draft.get("verifiedCoverageEvidence"):
        raise ValueError("협력 수비 동료 반영에는 verifiedCoverageEvidence 설정이 필요합니다.")
    axis_calibration = normalize_axis_calibration(draft.get(AXIS_CALIBRATION_SETTING))

    means = _mapping(draft.get("actionMeans", {}), "actionMeans")
    for code, value in means.items():
        if code not in config["means"]:
            raise ValueError(f"{code}: unknown action")
        minimum, maximum = _mean_limits(code, config)
        if not _number(value) or not minimum <= value <= maximum:
            raise ValueError(f"{code}: action mean must be between {minimum} and {maximum}")
    shot_shift = means.get("G-SHOT", config["means"]["G-SHOT"]) - config["means"]["G-SHOT"]
    action_config = {**config, "means": config["means"] | means,
                     "shot_outcomes": {outcome: value + shot_shift for outcome, value in config["shot_outcomes"].items()}}

    axis_changes = _mapping(draft.get("axisWeights", {}), "axisWeights")
    by_axis = {axis["id"]: axis for axis in axes["axes"]}
    if not set(axis_changes) <= by_axis.keys():
        raise ValueError("axisWeights: unknown axis")
    known_actions = set(axes["actions"])
    if draft.get("midfieldOutcomeEvidence"):
        for key in MIDFIELD_WEIGHTS:
            by_axis[key] = _midfield_axis(by_axis[key], known_actions)
    if draft.get("verifiedCoverageEvidence"):
        for key in VERIFIED_WEIGHTS:
            by_axis[key] = _verified_axis(by_axis[key], known_actions)
    for key, incoming in axis_changes.items():
        axis = by_axis[key]
        allowed = known_actions | _position_evidence_ids(axis)
        new_weights = _weights(incoming, allowed, key)
        if new_weights != direct_weights(axis):
            updated = _edit_axis(axis, new_weights, known_actions)
            by_axis[key] = (_midfield_direct_gates(updated)
                            if draft.get("midfieldOutcomeEvidence") and key in MIDFIELD_WEIGHTS else updated)
    bind_axis_conditions(by_axis, draft.get("axisConditions", {}))

    role_changes = _mapping(draft.get("roleWeights", {}), "roleWeights")
    role_definitions = _mapping(draft.get("roleDefinitions", {}), "roleDefinitions")
    role_ids = {role["id"] for role in roles}
    if not set(role_changes) <= role_ids:
        raise ValueError("roleWeights: unknown role")
    if not set(role_definitions) <= role_ids:
        raise ValueError("roleDefinitions: unknown role")
    edited_roles = []
    for role in roles:
        key = role["id"]
        edited = role.copy()
        if key in role_changes:
            edited["weights"] = _weights(role_changes[key], role["weights"].keys(), key)
        if key in role_definitions:
            fields = _mapping(role_definitions[key], key)
            if set(fields) != {"name", "description"}:
                raise ValueError(f"{key}: invalid role definition fields")
            edited["name"] = _draft_text(fields, "name", key, 120, required=True)
            edited["description"] = _draft_text(fields, "description", key, 1200)
        edited_roles.append(edited)
    return action_config, {**axes, "axes": list(by_axis.values()), "gkLongDistributionMinMeters": long_distance,
                           DF2_TEAMMATE_CREDIT_SETTING: teammate_credit,
                           AXIS_CALIBRATION_SETTING: axis_calibration}, edited_roles
