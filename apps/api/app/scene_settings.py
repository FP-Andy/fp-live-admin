"""씬모션 편집 설정 이어 적용 — 라인업·홈 공격 방향·전후반을 "이 클립부터" 적용한다.

2026-12-04 승준 요구 확정(볼트 12월 작업 목록 A-6):
  클립 N 에서 라인업(선발↔교체·자리)·홈 공격 방향·전후반을 바꾸면
  1. 클립 N 과 그 뒤 클립에 적용되어 보인다.
  2. N 보다 앞 클립에는 적용되지 않는다.
  3. 뒤 클립이라도 **이미 씬을 만든 클립**은 만들 때 기록된 값을 쓴다(이 모듈이 아니라 화면이 그 기록을 먼저 쓴다).

저장은 잡 단위(`job_metadata.scene_settings`)의 **변경 지점 목록**이다 — 모든 클립·작업자가 같은 값을 본다.

    {"points": [{"clipId": "...", "half": "2H", "homeDirection": "left",
                 "roster": {"home": [...] | "original"},
                 "updatedAt": "...", "updatedBy": "..."}],
     "rosterImportedFrom": ["<matchId>"]}

- 지점에는 **바뀐 항목만** 담는다. 같은 클립에서 다시 바꾸면 그 항목을 덮는다.
- 지점은 클립 id 에 붙는다. 순서는 읽을 때 지금 클립 순서(order_index)로 정한다 — 클립 순서를 바꾸면 지점도 따라간다.
  지운 클립에 붙은 지점은 무시한다.
- 방향은 **홈 팀 공격 방향**으로 담는다. 화면의 direction 은 '지금 행위 팀' 기준이라(팀을 바꾸면 뒤집힌다)
  그대로 담으면 어웨이 클립에 반대로 적용된다.
- roster 는 화면의 교체 반영(rosterOverride)과 같은 모양(사이드별 선수 목록). "original" 은 "여기부터 신청 원본으로".
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

META_KEY = "scene_settings"
HALVES = ("1H", "2H")
DIRECTIONS = ("left", "right")
SIDES = ("home", "away")
ROSTER_ORIGINAL = "original"
_PLAYER_KEYS = ("jersey", "name", "positionSlot", "isSubstitute", "bib", "rosterNumber", "bibAmbiguous", "positionInferred", "tempFrom")
MAX_PLAYERS = 60


class SceneSettingsError(ValueError):
    pass


def _clean_roster_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > MAX_PLAYERS:
        raise SceneSettingsError("명단은 선수 목록이어야 합니다.")
    out = []
    for p in value:
        if not isinstance(p, dict) or not str(p.get("jersey") or "").strip():
            raise SceneSettingsError("명단의 선수마다 등번호가 필요합니다.")
        item = {k: p[k] for k in _PLAYER_KEYS if k in p and p[k] is not None}
        item["jersey"] = str(item["jersey"]).strip()
        item["positionSlot"] = str(item.get("positionSlot") or "")
        item["isSubstitute"] = bool(item.get("isSubstitute"))
        out.append(item)
    return out


def clean_patch(patch: Any) -> dict[str, Any]:
    """PUT 본문 → 지점에 넣을 항목. 모르는 값은 거절한다(조용히 버리면 저장된 줄 안다)."""
    if not isinstance(patch, dict):
        raise SceneSettingsError("본문이 올바르지 않습니다.")
    out: dict[str, Any] = {}
    if patch.get("half") is not None:
        if patch["half"] not in HALVES:
            raise SceneSettingsError("half 는 1H 또는 2H 입니다.")
        out["half"] = patch["half"]
    if patch.get("homeDirection") is not None:
        if patch["homeDirection"] not in DIRECTIONS:
            raise SceneSettingsError("homeDirection 은 left 또는 right 입니다.")
        out["homeDirection"] = patch["homeDirection"]
    if patch.get("roster") is not None:
        roster = patch["roster"]
        if not isinstance(roster, dict) or not roster or any(k not in SIDES for k in roster):
            raise SceneSettingsError("roster 는 home/away 별 명단입니다.")
        out["roster"] = {
            side: (ROSTER_ORIGINAL if value == ROSTER_ORIGINAL else _clean_roster_list(value))
            for side, value in roster.items()
        }
    if not out:
        raise SceneSettingsError("바꿀 항목이 없습니다.")
    return out


def points_of(metadata: dict | None) -> list[dict[str, Any]]:
    raw = ((metadata or {}).get(META_KEY) or {}).get("points") or []
    return [p for p in raw if isinstance(p, dict) and p.get("clipId")]


def ordered_points(points: Iterable[dict[str, Any]], clip_order: list[str]) -> list[dict[str, Any]]:
    """지금 클립 순서대로 정렬. 없는 클립(지운 클립)의 지점은 뺀다."""
    pos = {cid: i for i, cid in enumerate(clip_order)}
    return sorted((p for p in points if p["clipId"] in pos), key=lambda p: pos[p["clipId"]])


def effective(points: Iterable[dict[str, Any]], clip_order: list[str], clip_id: str) -> dict[str, Any]:
    """클립의 유효 설정 — 이 클립 이하에서 가장 가까운 지점을 항목별로 겹쳐 적용한다.

    values 에 없는 항목은 지점이 없다는 뜻(화면 기본값: 1H · 홈 오른쪽 · 신청 원본 명단).
    sources 는 그 값이 어느 클립에서 왔는지.
    """
    if clip_id not in clip_order:
        return {"values": {}, "sources": {}}
    upto = clip_order.index(clip_id)
    pos = {cid: i for i, cid in enumerate(clip_order)}
    values: dict[str, Any] = {}
    sources: dict[str, Any] = {}
    for p in ordered_points(points, clip_order):
        if pos[p["clipId"]] > upto:
            break
        for key in ("half", "homeDirection"):
            if key in p:
                values[key] = p[key]
                sources[key] = p["clipId"]
        for side, value in (p.get("roster") or {}).items():
            values.setdefault("roster", {})[side] = value
            sources.setdefault("roster", {})[side] = p["clipId"]
    return {"values": values, "sources": sources}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def upsert(points: list[dict[str, Any]], clip_id: str, patch: dict[str, Any], *, actor: str = "", now: str | None = None) -> list[dict[str, Any]]:
    """클립 지점에 항목을 넣거나 덮는다(같은 클립 재변경 = 덮어쓰기). roster 는 사이드별로 덮는다."""
    out = [dict(p) for p in points]
    point = next((p for p in out if p["clipId"] == clip_id), None)
    if point is None:
        point = {"clipId": clip_id}
        out.append(point)
    for key in ("half", "homeDirection"):
        if key in patch:
            point[key] = patch[key]
    if "roster" in patch:
        point["roster"] = {**(point.get("roster") or {}), **patch["roster"]}
    point["updatedAt"] = now or _now()
    point["updatedBy"] = actor
    return out


def remove(points: list[dict[str, Any]], clip_id: str, field: str | None = None, side: str | None = None) -> list[dict[str, Any]]:
    """되돌리기 — 지점 통째로(field 없음), 항목 하나, 또는 명단 한 사이드만 지운다. 비면 지점도 지운다."""
    out = []
    for p in points:
        if p["clipId"] != clip_id:
            out.append(p)
            continue
        if field is None:
            continue
        q = dict(p)
        if field == "roster" and side:
            roster = {k: v for k, v in (q.get("roster") or {}).items() if k != side}
            if roster:
                q["roster"] = roster
            else:
                q.pop("roster", None)
        else:
            q.pop(field, None)
        if any(k in q for k in ("half", "homeDirection", "roster")):
            out.append(q)
    return out


def change_labels(point: dict[str, Any]) -> list[str]:
    """지점이 바꾼 것을 짧은 말로 — 클립 목록 배지·편집 화면 표시용."""
    labels = []
    if "half" in point:
        labels.append("전반" if point["half"] == "1H" else "후반")
    if "homeDirection" in point:
        labels.append("홈 공격 " + ("오른쪽" if point["homeDirection"] == "right" else "왼쪽"))
    for side, value in (point.get("roster") or {}).items():
        name = "홈" if side == "home" else "어웨이"
        labels.append(f"{name} 명단 원본" if value == ROSTER_ORIGINAL else f"{name} 명단")
    return labels


def labels_by_clip(points: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    return {p["clipId"]: change_labels(p) for p in points if p.get("clipId")}
