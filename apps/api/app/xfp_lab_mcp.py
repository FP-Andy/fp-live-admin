"""MCP tools for comparing and saving isolated xFP Lab settings."""

from collections.abc import Callable
import hashlib
import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import xfp_lab_api, xfp_validation
from .db import get_db
from .models import User
from .xfp_lab_canonical import current_canonical, resolve_canonical_policy
from .xfp_lab_engine import catalog
from .xfp_lab_engine.catalog import (
    AXIS_CALIBRATION_DEFAULTS, AXIS_CALIBRATION_LIMITS, AXIS_CALIBRATION_REFERENCE_RANGES, AXIS_CALIBRATION_SETTING,
    DF2_TEAMMATE_CREDIT_DEFAULTS, DF2_TEAMMATE_CREDIT_LIMITS, DF2_TEAMMATE_CREDIT_SETTING,
    normalize_axis_calibration, normalize_df2_teammate_credit,
)
from .xfp_lab_engine.replay import compare_drafts
from .xfp_lab_mcp_auth import require_lab_mcp_user
from .xfp_lab_mcp_versions import save_preview, store_preview
from .xfp_lab_release_api import read_release
from .xfp_lab_source import load_lab_source
from .xfp_validation_api import (
    SUPPORTED_PROTOCOLS, _origin_allowed, _rpc_error, _tool_result, get_fetcher,
)

router = APIRouter()
MCP_PATH = "/api/mcp/xfp-lab"
MAX_BODY_BYTES = 512 * 1024
GK_DISTANCE_SETTING = "gkLongDistributionMinMeters"
BOOLEAN_SETTINGS = {"axisCoveragePilot", "midfieldOutcomeEvidence", "verifiedCoverageEvidence"}
Id = Annotated[int, Field(strict=True, ge=1, le=999999999999999)]
MapSetting = Literal["actionMeans", "axisWeights", "axisConditions", "roleWeights", "roleDefinitions", "eventDefinitions"]


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ListInput(ToolInput):
    before: Id | None = None


class ContextInput(ToolInput):
    versionId: Id | None = None
    includeCatalog: bool = False


class ReleaseManifestInput(ToolInput):
    versionId: Id
    section: Literal["summary", "policy", "verification", "fixture"] = "summary"


def _bounded_setting_field(key, defaults, limits):
    lower, upper = limits[key]
    return Field(default=defaults[key], ge=lower, le=upper, strict=True)


class TeammateCreditInput(ToolInput):
    radiusMeters: float = _bounded_setting_field("radiusMeters", DF2_TEAMMATE_CREDIT_DEFAULTS, DF2_TEAMMATE_CREDIT_LIMITS)
    maxFactor: float = _bounded_setting_field("maxFactor", DF2_TEAMMATE_CREDIT_DEFAULTS, DF2_TEAMMATE_CREDIT_LIMITS)
    minFactor: float = _bounded_setting_field("minFactor", DF2_TEAMMATE_CREDIT_DEFAULTS, DF2_TEAMMATE_CREDIT_LIMITS)
    maxTeammates: int = _bounded_setting_field("maxTeammates", DF2_TEAMMATE_CREDIT_DEFAULTS, DF2_TEAMMATE_CREDIT_LIMITS)


class AxisCalibrationReferenceInput(ToolInput):
    mean: float = Field(ge=AXIS_CALIBRATION_REFERENCE_RANGES["mean"]["min"],
                        le=AXIS_CALIBRATION_REFERENCE_RANGES["mean"]["max"], strict=True)
    stdev: float = Field(gt=AXIS_CALIBRATION_REFERENCE_RANGES["stdev"]["min"],
                         le=AXIS_CALIBRATION_REFERENCE_RANGES["stdev"]["max"], strict=True)
    players: int = Field(ge=AXIS_CALIBRATION_REFERENCE_RANGES["players"]["min"], strict=True)
    preserveSpread: bool = Field(default=False, strict=True)


class AxisCalibrationInput(ToolInput):
    targetMean: float = _bounded_setting_field("targetMean", AXIS_CALIBRATION_DEFAULTS, AXIS_CALIBRATION_LIMITS)
    targetSigma: float = _bounded_setting_field("targetSigma", AXIS_CALIBRATION_DEFAULTS, AXIS_CALIBRATION_LIMITS)
    maxSpreadMultiplier: float = _bounded_setting_field("maxSpreadMultiplier", AXIS_CALIBRATION_DEFAULTS, AXIS_CALIBRATION_LIMITS)
    references: dict[str, AxisCalibrationReferenceInput] = Field(default_factory=dict)


class DraftPatch(ToolInput):
    actionMeans: dict[str, Any] = Field(default_factory=dict)
    axisWeights: dict[str, Any] = Field(default_factory=dict)
    axisConditions: dict[str, Any] = Field(default_factory=dict)
    gkLongDistributionMinMeters: float | None = Field(default=None, ge=1, le=105, strict=True)
    df2TeammateCredit: TeammateCreditInput | None = None
    axisCalibration: AxisCalibrationInput | None = None
    roleWeights: dict[str, Any] = Field(default_factory=dict)
    roleDefinitions: dict[str, Any] = Field(default_factory=dict)
    eventDefinitions: dict[str, Any] = Field(default_factory=dict)
    axisCoveragePilot: bool = Field(default=False, strict=True)
    midfieldOutcomeEvidence: bool = Field(default=False, strict=True)
    verifiedCoverageEvidence: bool = Field(default=False, strict=True)


class PreviewInput(ToolInput):
    baseVersionId: Id | None = None
    requestIds: list[Id] | None = Field(default=None, min_length=1, max_length=xfp_lab_api.MAX_REQUESTS)
    scope: Literal["all"] | None = None
    changes: DraftPatch = Field(default_factory=DraftPatch)
    resetOverrides: dict[MapSetting, list[str]] = Field(default_factory=dict)
    actionIds: list[str] = Field(default_factory=list, max_length=50)
    axisIds: list[str] = Field(default_factory=list, max_length=24)


class SaveInput(ToolInput):
    previewId: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")


def _tool(name, title, description, model, *, writes=False):
    return {
        "name": name, "title": title, "description": description, "inputSchema": model.model_json_schema(),
        "annotations": {"readOnlyHint": not writes, "destructiveHint": False,
                        "idempotentHint": name != "preview_xfp_lab_draft", "openWorldHint": False},
    }


TOOL_INPUTS = {
    "list_xfp_lab_versions": ListInput,
    "get_xfp_lab_context": ContextInput,
    "get_xfp_lab_release_manifest": ReleaseManifestInput,
    "preview_xfp_lab_draft": PreviewInput,
    "save_xfp_lab_draft": SaveInput,
}
TOOLS = [
    _tool("list_xfp_lab_versions", "xFP Lab 저장본 목록",
          "최근 FPC 개선본의 ID, 이름, 경기 범위를 읽습니다. 다음 페이지는 nextBefore를 before로 보냅니다.", ListInput),
    _tool("get_xfp_lab_context", "xFP Lab 설정 읽기",
          "versionId로 저장된 개선본의 설정을 읽습니다. 편집 가능한 정의가 필요하면 includeCatalog를 켭니다.", ContextInput),
    _tool("get_xfp_lab_release_manifest", "인수용 xFP Lab 정책과 검증 자료 읽기",
          "FPC에서 검증한 개선본을 번호로 조회합니다. summary는 버전·변경값·엔진·표본 식별자, "
          "policy는 적용된 전체 정책, verification은 표본의 전후 계산 결과, fixture는 고정 검산 입력을 반환합니다. "
          "검증 자료가 없다면 FPC Lab의 저장본 화면에서 실경기 검증을 먼저 실행하세요.", ReleaseManifestInput),
    _tool("preview_xfp_lab_draft", "같은 실경기로 개선본 전후 비교",
          "기존 개선본(baseVersionId)과 변경 후보를 한 실경기 스냅샷으로 비교합니다. "
          "대상은 requestIds 1~25개 또는 scope=all이며, 생략하면 저장본의 경기 범위를 사용합니다. "
          "changes는 설정 그룹별 ID를 수정합니다. 축·역할 가중치는 해당 ID의 전체 맵을 보냅니다. "
          "axisConditions는 축 ID → 직접 근거 코드 → 조건이며, 해당 축의 조건 맵 전체를 보냅니다. "
          "좌표·거리·PC·EPV·xG는 [최소, 최대]이고 한쪽은 null로 둘 수 있습니다. "
          "useDefaultGate=false는 해당 항목의 기본 조건을 해제하며, excludeGoalsConceded=true는 실점 기록을 제외합니다. "
          "gkLongDistributionMinMeters는 긴 배급의 최소 거리이며 null이면 기본값으로 돌립니다. "
          "df2TeammateCredit는 같은 수비 이벤트에서 확인된 동료의 거리별 기여를 실험하며 기본 반경은 10m입니다. "
          "verifiedCoverageEvidence=true가 필요하며 바꿀 필드만 보내고, null을 보내 기존 방식으로 돌릴 수 있습니다. "
          "axisCalibration은 축별로 직접 입력한 잠정 기준표를 사용합니다. 처음에는 references에 축 ID와 "
          "mean, stdev, players를 담고, 수정할 때는 바꿀 축의 기준표만 보낼 수 있습니다. null은 보정을 끕니다. "
          "기준표에 preserveSpread=true를 넣으면 해당 축은 배율을 1로 고정하고 평균만 보정합니다. "
          "resetOverrides에는 기본값으로 돌릴 설정 그룹별 ID 배열을 보냅니다. "
          "midfieldOutcomeEvidence는 미드필더 소유·탈압박·볼 탈취에 이벤트 결과 근거를 사용합니다. "
          "verifiedCoverageEvidence는 위치·수신·실제 수비 개입이 확인된 축 근거를 추가합니다. "
          "actionIds 또는 axisIds로 변화가 없는 항목도 전후 요약에 포함할 수 있습니다. "
          "이 도구는 운영 점수나 저장본을 수정하지 않으며, 저장에 쓸 previewId를 반환합니다.", PreviewInput, writes=True),
    _tool("save_xfp_lab_draft", "검증한 변경을 새 FPC 개선본으로 저장",
          "사용자가 저장을 요청했을 때 previewId와 이름을 보냅니다. 기존 개선본이나 운영 점수에 손대지 "
          "않고 FPC Lab에 새 버전을 만들며, 같은 요청을 재시도하면 기존 버전을 반환합니다.", SaveInput, writes=True),
]

INSTRUCTIONS = (
    "FPC xFP Lab 전용입니다. 저장본을 읽고 같은 실경기로 기존 개선본과 변경 후보를 비교합니다. "
    "비교 결과를 먼저 보여 주고, 사용자가 저장을 요청하면 해당 previewId로 새 개선본을 저장하세요. "
    "Lab 버전을 열 수 있는 labPath를 반환합니다. FinePlay 운영 점수를 쓰는 기능은 없습니다."
)


def _apply_patch(base, changes, resets):
    """Replace one definition or weight map at a time, preserving unrelated saved overrides."""
    merged = dict(base)
    for group, ids in resets.items():
        merged[group] = {key: value for key, value in merged.get(group, {}).items() if key not in ids}
    for group, value in changes.items():
        if group in {GK_DISTANCE_SETTING, DF2_TEAMMATE_CREDIT_SETTING, AXIS_CALIBRATION_SETTING} and value is None:
            merged.pop(group, None)
        elif group == AXIS_CALIBRATION_SETTING:
            previous = merged.get(group) or {}
            references = previous.get("references", {}) | value.get("references", {})
            merged[group] = normalize_axis_calibration({**previous, **value, "references": references})
        elif group == DF2_TEAMMATE_CREDIT_SETTING:
            merged[group] = normalize_df2_teammate_credit((merged.get(group) or {}) | value)
        elif group == GK_DISTANCE_SETTING or group in BOOLEAN_SETTINGS:
            merged[group] = value
        else:
            merged[group] = merged.get(group, {}) | value
    return merged


def _setting_diff(before, after):
    diff = {}
    for group in sorted(before.keys() | after.keys()):
        left, right = before.get(group), after.get(group)
        if group in BOOLEAN_SETTINGS:
            if bool(left) != bool(right):
                diff[group] = {"before": bool(left), "after": bool(right)}
            continue
        if group == DF2_TEAMMATE_CREDIT_SETTING:
            left, right = normalize_df2_teammate_credit(left), normalize_df2_teammate_credit(right)
        elif group == AXIS_CALIBRATION_SETTING:
            left, right = normalize_axis_calibration(left), normalize_axis_calibration(right)
        if group in {GK_DISTANCE_SETTING, DF2_TEAMMATE_CREDIT_SETTING, AXIS_CALIBRATION_SETTING}:
            if left != right:
                diff[group] = {"before": left, "after": right}
            continue
        left, right = left or {}, right or {}
        entries = {
            key: {"before": left.get(key), "after": right.get(key),
                  "beforeOverridden": key in left, "afterOverridden": key in right}
            for key in sorted(left.keys() | right.keys())
            if (key in left) != (key in right) or left.get(key) != right.get(key)
        }
        if entries:
            diff[group] = entries
    return diff


def _compact_distribution(value):
    return {
        key: ({outcome: _compact_distribution(stats) for outcome, stats in item.items()}
              if key == "byOutcome" else item)
        for key, item in value.items() if key != "density"
    }


def _axis_summary(row):
    keys = ("targetMean", "observedCount", "unobservedCount", "provisionalCount", "qualifiedCount",
            "playerCoverage", "relatedOnlyCount", "scorableCount")
    result = {key: row[key] for key in keys if key in row}
    result["observed"] = _compact_distribution(row["observed"])
    if "calibration" in row:
        result["calibration"] = row["calibration"]
        if "rawObserved" in row:
            result["rawObserved"] = _compact_distribution(row["rawObserved"])
    if "withRelated" in row:
        result["withRelated"] = _compact_distribution(row["withRelated"])
    coverage = row["playerCoverage"]
    profiles = coverage["profiledPlayers"]
    result["directPlayerRate"] = round(coverage["scoredPlayers"] / profiles, 4) if profiles else None
    result["scorablePlayerRate"] = round(coverage.get("scorablePlayers", coverage["scoredPlayers"]) / profiles, 4) if profiles else None
    return result


def _distributions(before, after, group, requested, summary):
    original, candidate = before["distributions"][group], after["distributions"][group]
    return {
        key: {"before": summary(original[key]), "after": summary(value)}
        for key, value in candidate.items()
        if key in requested or original[key] != value
    }


def _lab_path(version_id):
    return f"/admin/fpa/xfp-lab?version={version_id}"


def _preview(body, db, user, fetcher, context_fetcher):
    base_id = body.baseVersionId
    if base_id is None:
        canonical = current_canonical(db)
        resolve_canonical_policy(db, canonical)
        base_id = canonical.version_id if canonical is not None else None
    base = xfp_lab_api.get_version(base_id, Response(), db, user) if base_id is not None else None
    if body.scope is not None and body.requestIds is not None:
        raise HTTPException(422, "전체 경기와 신청 ID 중 하나만 선택해 주세요.")
    if body.scope == "all":
        scope, ids = "all", []
    elif body.requestIds is not None:
        scope, ids = "selected", body.requestIds
    elif base is not None:
        scope, ids = base["scope"], base["requestIds"]
    else:
        raise HTTPException(422, "신청 ID 또는 전체 경기 범위를 선택해 주세요.")

    current = catalog()
    for ids_to_include, definitions in ((body.actionIds, current["actions"]), (body.axisIds, current["axes"])):
        unknown = set(ids_to_include) - {row["id"] for row in definitions}
        if unknown:
            raise HTTPException(422, f"정의에 없는 ID: {', '.join(sorted(unknown))}")
    before = base["changes"] if base else {}
    # Catch invalidated saved definitions before doing any FinePlay reads.
    xfp_lab_api.validated_version_settings(
        xfp_lab_api.VersionSettings(scope=scope, requestIds=ids, changes=before), current,
    )
    edited = _apply_patch(before, body.changes.model_dump(exclude_unset=True), body.resetOverrides)
    settings = xfp_lab_api.validated_version_settings(
        xfp_lab_api.VersionSettings(scope=scope, requestIds=ids, changes=edited), current,
    )
    after = settings["changes"]
    ids = settings["requestIds"]
    key = xfp_lab_api._signing_key()
    source = load_lab_source(
        db, ids if scope == "selected" else None, fetcher=fetcher, context_fetcher=context_fetcher,
        actor_key=lambda actor: xfp_lab_api._actor_key(key, actor), fresh_published=True,
    )
    if not source["events"] and not source.get("candidate_axis_only_events"):
        raise HTTPException(409, "선택 범위에서 재계산 가능한 이벤트를 찾지 못했습니다.")
    missing_ids = sorted({row["requestId"] for row in source["requests"]
                          if row["publishedStatus"] == "NO_FPC_REQUEST_LINK"})
    snapshot_id = hashlib.sha256(xfp_lab_api._snapshot_payload(source, all_available=scope == "all")).hexdigest()
    original, candidate = compare_drafts(source, before, after)
    diff = _setting_diff(before, after)
    reference_axes = set((before.get(AXIS_CALIBRATION_SETTING) or {}).get("references", {}))
    reference_axes.update((after.get(AXIS_CALIBRATION_SETTING) or {}).get("references", {}))
    comparison = {
        "scoredEvents": {"before": original["scoredEventCount"], "after": candidate["scoredEventCount"]},
        "actions": _distributions(original, candidate, "actions", set(body.actionIds) | diff.get("actionMeans", {}).keys(),
                                  _compact_distribution),
        "axes": _distributions(original, candidate, "axes", set(body.axisIds) | diff.get("axisWeights", {}).keys()
                               | diff.get("axisConditions", {}).keys()
                               | ({"GK4", "GK5"} if GK_DISTANCE_SETTING in diff else set())
                               | ({"DF2"} if DF2_TEAMMATE_CREDIT_SETTING in diff else set()) | reference_axes,
                               _axis_summary),
        "rolesByPosition": {"before": original["roleSummary"], "after": candidate["roleSummary"]},
        "binEdges": candidate["distributions"]["binEdges"],
    }
    preview_id = store_preview(db, user, base_version_id=base_id, snapshot_id=snapshot_id,
                               scope=scope, request_ids=ids, changes=after)
    return {
        "previewId": preview_id, "snapshotId": snapshot_id, "baseVersionId": base_id,
        "catalogVersion": current["version"], "actionVersion": current["actionVersion"],
        "comparisonPolicy": "candidate-to-candidate", "scope": scope, "requestIds": ids,
        "missingRequestIds": missing_ids, "sample": source["summary"], "settingsDiff": diff,
        "comparison": comparison, "publishedScoresChanged": False,
    }


def _call(db, user, name, args, fetcher, context_fetcher):
    try:
        body = TOOL_INPUTS[name].model_validate(args)
        if isinstance(body, ListInput):
            result = xfp_lab_api.list_versions(Response(), body.before, db, user)
        elif isinstance(body, ContextInput):
            version = (xfp_lab_api.get_version(body.versionId, Response(), db, user)
                       if body.versionId is not None else None)
            result = {"version": version}
            if version is not None:
                result["labPath"] = _lab_path(version["id"])
            if body.includeCatalog:
                result["catalog"] = catalog()
            canonical = current_canonical(db)
            result["canonical"] = {"versionId": canonical.version_id if canonical else None,
                                   "revision": canonical.revision if canonical else 0}
        elif isinstance(body, ReleaseManifestInput):
            result = read_release(db, body.versionId, body.section)
        elif isinstance(body, PreviewInput):
            result = _preview(body, db, user, fetcher, context_fetcher)
        else:
            version = save_preview(db, user, preview_id=body.previewId, name=body.name)
            result = {"version": version, "labPath": _lab_path(version["id"]), "publishedScoresChanged": False}
        return _tool_result(result)
    except ValidationError as exc:
        issues = [{"field": ".".join(map(str, item["loc"])), "message": item["msg"]} for item in exc.errors()]
        return _tool_result({"error": "invalid_arguments", "issues": issues}, is_error=True)
    except HTTPException as exc:
        return _tool_result({"error": "lab_request_failed", "status": exc.status_code, "message": exc.detail}, is_error=True)
    except (ValueError, LookupError) as exc:
        return _tool_result({"error": "lab_request_failed", "message": str(exc)}, is_error=True)


def _handle(db, user, message, fetcher, context_fetcher):
    if not isinstance(message, dict):
        return _rpc_error(None, -32600, "Invalid Request")
    rid = message.get("id")
    method = message.get("method")
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return _rpc_error(rid, -32600, "Invalid Request")
    if "id" not in message:
        return None
    params = message.get("params", {})
    if not isinstance(params, dict):
        return _rpc_error(rid, -32602, "params must be an object")
    if method == "initialize":
        requested = params.get("protocolVersion")
        result = {"protocolVersion": requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                  "capabilities": {"tools": {"listChanged": False}}, "instructions": INSTRUCTIONS,
                  "serverInfo": {"name": "fpc-xfp-lab", "title": "FPC xFP Lab", "version": "1.1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOL_INPUTS or not isinstance(args, dict):
            return _rpc_error(rid, -32602, "Unknown tool or invalid arguments")
        result = _call(db, user, name, args, fetcher, context_fetcher)
    else:
        return _rpc_error(rid, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": rid, "result": result}


@router.post(MCP_PATH)
async def mcp_post(
    request: Request, db: Session = Depends(get_db), user: User = Depends(require_lab_mcp_user),
    fetcher: xfp_validation.PublishedFetcher = Depends(get_fetcher),
    context_fetcher: Callable[[list[str]], dict[str, dict]] = Depends(xfp_lab_api.get_lab_context_fetcher),
):
    headers = {"Cache-Control": "no-store"}
    if not _origin_allowed(request):
        return JSONResponse(status_code=403, content={"error": "origin_not_allowed"}, headers=headers)
    protocol = request.headers.get("mcp-protocol-version")
    if protocol and protocol not in SUPPORTED_PROTOCOLS:
        return JSONResponse(status_code=400, content=_rpc_error(None, -32600, "Unsupported MCP protocol"), headers=headers)
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content=_rpc_error(None, -32600, "Request too large"), headers=headers)
        payload.extend(chunk)
    try:
        body = json.loads(payload)
    except (ValueError, RecursionError):
        return JSONResponse(status_code=400, content=_rpc_error(None, -32700, "Parse error"), headers=headers)
    reply = await run_in_threadpool(_handle, db, user, body, fetcher, context_fetcher)
    return JSONResponse(reply, headers=headers) if reply is not None else Response(status_code=202, headers=headers)


@router.get(MCP_PATH)
@router.delete(MCP_PATH)
def mcp_no_stream():
    return Response(status_code=405, headers={"Allow": "POST"})
