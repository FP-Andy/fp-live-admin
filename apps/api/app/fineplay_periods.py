"""하이라이트 구간 카드(H-2, 2026-12-03) — "이 클립 앞에 '후반전' 카드".

카드는 클립 영상에 굽지 않는다. FPC 는 결과 JSON 최상위 ``periods`` 에 위치(클립 키)와 문구만 싣고,
FinePlay 앱이 팀 전체 하이라이트 이어보기 때 그 클립 앞에 카드를 끼운다.

    "periods": [{"beforeClipKey": "fpc-12-001", "kind": "FIRST_HALF", "label": "전반전"}]

저장 자리는 잡 메타 ``periods`` 하나다(다른 작업자·다른 PC 에서도 보인다).

- 이미 만든 클립 앞 카드: 태깅 화면에서 바로 ``PUT .../periods`` 로 저장한다(키가 정해져 있다).
- 아직 안 만든 태그의 카드: 생성 요청의 클립 항목에 ``period`` 로 실려 오고, 렌더 워커가 클립 키를
  정한 뒤 ``periods`` 로 옮긴다(:func:`from_entries`). 키가 자리 번호라 화면에서 미리 알 수 없기 때문이다.
- 보낼 때(:func:`attach`) 지금 결과에 없는 클립을 가리키는 카드는 빼고 경고를 남긴다.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

KINDS = ("FIRST_HALF", "SECOND_HALF", "EXTRA_FIRST", "EXTRA_SECOND", "Q1", "Q2", "Q3", "Q4", "CUSTOM")
CUSTOM = "CUSTOM"
DEFAULT_LABELS = {
    "FIRST_HALF": "전반전",
    "SECOND_HALF": "후반전",
    "EXTRA_FIRST": "연장 전반",
    "EXTRA_SECOND": "연장 후반",
    "Q1": "1쿼터",
    "Q2": "2쿼터",
    "Q3": "3쿼터",
    "Q4": "4쿼터",
}
MAX_LABEL = 12

META_KEY = "periods"
WARNINGS_META = "period_warnings"
# 태깅 화면의 일반 생성 — 키를 다시 매기므로 카드도 생성 요청에 실린 것으로 통째로 바꾼다.
FROM_ENTRIES_META = "periods_from_entries"


def one_line(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def normalize(raw: Any) -> dict[str, str] | None:
    """카드 한 장의 kind·label 정리. 쓸 수 없으면 None.

    label 이 비면 kind 기본 문구, CUSTOM 인데 비면 None. 한 줄로 합치고 12자에서 자른다.
    """
    if not isinstance(raw, dict):
        return None
    kind = one_line(raw.get("kind")).upper() or CUSTOM
    if kind not in KINDS:
        kind = CUSTOM
    label = one_line(raw.get("label"))[:MAX_LABEL].strip()
    if not label:
        label = DEFAULT_LABELS.get(kind, "")
    if not label:
        return None
    return {"kind": kind, "label": label}


def clean_list(raw: Any) -> list[dict[str, str]]:
    """저장용 목록 — 키가 없거나 쓸 수 없는 카드는 빼고, 같은 클립 앞 카드는 앞의 것만."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        key = one_line(item.get("beforeClipKey"))
        card = normalize(item)
        if not key or card is None or key in seen:
            continue
        seen.add(key)
        out.append({"beforeClipKey": key, **card})
    return out


def stored(metadata: Any) -> list[dict[str, str]]:
    return clean_list((metadata or {}).get(META_KEY) if isinstance(metadata, dict) else None)


def from_entries(keyed_entries: Iterable[tuple[str, dict]]) -> list[dict[str, str]]:
    """(클립 키, 잡 메타 clips 항목) → 그 항목에 실린 카드 목록(클립 순서)."""
    out: list[dict[str, Any]] = []
    for key, entry in keyed_entries:
        card = normalize((entry or {}).get("period"))
        if key and card:
            out.append({"beforeClipKey": key, **card})
    return clean_list(out)


def merge(base: list[dict[str, str]], extra: list[dict[str, str]]) -> list[dict[str, str]]:
    """같은 클립 키는 extra 가 이긴다(새로 만든 클립의 카드)."""
    keys = {p["beforeClipKey"] for p in extra}
    return clean_list([p for p in base if p["beforeClipKey"] not in keys] + list(extra))


def attach(payload: Any, metadata: Any) -> list[str]:
    """보낼 결과에 ``periods`` 를 싣는다(제자리). 돌려주는 값은 경고 문구 목록.

    지금 결과의 클립에 없는 키를 가리키는 카드는 뺀다(클립 검수에서 지운 클립 등). 카드가 하나도 없으면
    키를 아예 싣지 않는다 — 카드 기능 전 결과와 똑같은 모양이다.
    """
    if not isinstance(payload, dict):
        return []
    clip_keys = {
        str(c.get("clipKey") or "")
        for c in payload.get("clips") or []
        if isinstance(c, dict)
    }
    kept: list[dict[str, str]] = []
    warnings: list[str] = []
    for card in stored(metadata):
        if card["beforeClipKey"] in clip_keys:
            kept.append(card)
        else:
            warnings.append(f"구간 카드 '{card['label']}' 는 클립 {card['beforeClipKey']} 이 결과에 없어 뺐습니다")
    if kept:
        payload[META_KEY] = kept
    else:
        payload.pop(META_KEY, None)
    return warnings
