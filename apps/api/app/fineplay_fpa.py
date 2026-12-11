"""FinePlay 잡 ↔ FPA dual 씬 연결 — match–clip–action 구조의 데이터 빌더.

연결 규칙(2026-07-27 합의):
- 클립 귀속 팀은 태깅 시점(A=홈/D=어웨이)에 확정된 clip_teams 가 1순위,
  없으면 씬 primary 행의 팀으로 폴백.
- 클립 N개 ↔ 저장된 씬 N개를 시간/씬번호 순서로 1:1 자동 매칭한다
  (클립에서 직접 FPA 를 찍는 귀속 UI 가 생기기 전까지의 임시 브릿지).
- 씬의 모든 행 = 클립의 action 목록. 주요선수는 여러 명일 수 있다
  (패스→패스→슛 = 3명) — 우리 팀·라인업(등번호) 매칭되는 행위자 전원이
  involvedPlayers 로 들어간다.
- 씬↔클립 개수가 다르면 앞에서부터 매칭하고 경고만 남긴다(전송은 막지 않음).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .fpa import press_movement_shares
from .scene_motion import hide_unknown_players
from .xfp_score import (
    BEFOULED_CODE,
    GK_CLAIM_CODE,
    PRESS_CODE,
    SAVE_CODE,
    axis_scores,
    chance_tag,
    link_credit_score,
    prefer_progression,
    press_share_score,
    score_clip_actions,
)

# FPA Action 명(fpa.ACTION_CODES 값) → FinePlay contributionRole.
# 서버가 아는 롤: SHOOTER PASSER CROSSER DRIBBLER PENETRATOR INTERCEPTOR PRESSER DUELER
# (미지의 롤은 경고 후 원문 보존이므로 매핑 없는 액션은 롤을 생략한다.)
# 임시 xFP 자리값 — 정식 산식(클립별 xFP, ~/xFP calc_action_score 이식) 전까지
# xFP 정본 v0.1 채점 적용 — 유효 Effect Action 만 xfpScore 를 받는다 (xfp_score.py).
# 자리값 50 은 유효 액션이 하나도 없는 선수의 clipScore 폴백에만 남는다.
XFP_PLACEHOLDER_SCORE = 50

ACTION_ROLE_MAP: dict[str, str] = {
    "Shot": "SHOOTER",
    "Goal": "SHOOTER",
    "Shot On Target": "SHOOTER",
    "Blocked Shot": "SHOOTER",
    "Pass": "PASSER",
    "Assist": "PASSER",
    "Key Pass": "PASSER",
    "Cross": "CROSSER",
    "Dribble": "DRIBBLER",
    "Breakthrough": "DRIBBLER",
    "Penetration": "PENETRATOR",
    "Press": "PRESSER",
    "Intercept": "INTERCEPTOR",
    "Tackle": "DUELER",
    "Duel": "DUELER",
}

# 앱 카드 제목(sequenceSummary)·mainAction 용 한글 라벨.
ACTION_LABELS_KO: dict[str, str] = {
    "Shot": "슈팅",
    "Goal": "골",
    "Shot On Target": "유효 슈팅",
    "Blocked Shot": "블록된 슈팅",
    "Pass": "패스",
    "Cross": "크로스",
    "Dribble": "드리블",
    "Breakthrough": "돌파",
    "Penetration": "침투",
    "Press": "압박",
    "Intercept": "인터셉트",
    "Tackle": "태클",
    "Duel": "경합",
    "Acquisition": "볼 획득",
    "Clear": "클리어",
    "Cutout": "차단",
    "Block": "블록",
    "Catching": "캐칭",
    "Punching": "펀칭",
    "Save": "세이브",
    "Foul": "파울",
    "Be Fouled": "파울 유도",
    "Offside": "오프사이드",
    "Touch": "터치",
    "Throw-in": "스로인",
    "Sprint": "스프린트",
    "Miss": "미스",
    # dual 은 어시스트·키패스를 독립 액션이 아니라 Pass 의 태그로 찍는다.
    # 아래 canonical_action_name 이 태그를 보고 이 이름으로 승격한다.
    "Assist": "어시스트",
    "Key Pass": "키패스",
}

# 주요선수 롤 결정용 액션 중요도(앞일수록 높음) — 한 선수가 여러 액션이면 가장 중요한 것.
ACTION_SIGNIFICANCE = [
    "Goal", "Shot On Target", "Shot", "Blocked Shot",
    "Assist", "Key Pass",
    "Cross", "Breakthrough", "Penetration", "Dribble", "Pass",
    "Intercept", "Tackle", "Press", "Duel",
]


@dataclass
class FpaScene:
    index: int
    rows: list[dict[str, Any]]
    primary_row: dict[str, Any]


def _parse_float(value: Any) -> float | None:
    try:
        text = str(value).strip()
        if not text:
            return None
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_coord(value: Any) -> tuple[float, float] | None:
    """row Coord "Pos(66.13, 38.09)" → (x, y) 미터. 공격방향 정규화 좌표(오른쪽 공격)."""
    text = str(value or "")
    m = re.search(r"Pos\(([-\d.]+),\s*([-\d.]+)\)", text)
    if not m:
        return None
    try:
        return (float(m.group(1)), float(m.group(2)))
    except ValueError:
        return None


def _parse_scene_state(value: Any) -> dict[str, Any] | None:
    """행의 SceneState(json 문자열)에서 모션 렌더에 필요한 점 스냅샷만 추린다."""
    if isinstance(value, dict):
        parsed: Any = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return None
    if not isinstance(parsed, dict):
        return None
    state = {
        key: parsed[key]
        for key in ("beforeDots", "afterDots", "passArrows", "primary")
        if parsed.get(key) is not None
    }
    # 잔상(ghost) — dual 태깅 화면이 라인업을 미리 깔아둔 '아직 활성화 안 한' 자리.
    # 앱으로 나가는 입구에서 걷어낸다: 그 자리에 실제로 없던 선수가 씬모션에 나오면 안 된다.
    for key in ("beforeDots", "afterDots"):
        dots = state.get(key)
        if isinstance(dots, list):
            state[key] = [
                dot for dot in dots
                if not (isinstance(dot, dict) and dot.get("ghost") is True)
            ]
    return state or None


def _dot_side(dot: dict[str, Any]) -> str | None:
    side = str(dot.get("teamSide") or dot.get("team_side") or "").strip().lower()
    return side if side in ("home", "away") else None


def _actor_needs_check(row: dict[str, Any]) -> bool:
    """이 행의 행위자 등번호가 '확인필요' 로 표시됐나.

    영상으로 번호를 확정하지 못해 추측으로 찍은 점에 태거가 붙이는 표시다. 표시는 점에
    달려 있으므로(SceneState 의 before/after 점 스냅샷) 행의 등번호와 같은 점을 찾아 읽는다.
    프런트 원본은 camelCase(needsCheck), dual_pitch 페이로드는 snake_case(needs_check) 라
    둘 다 본다.

    번호를 아예 못 읽은 경우(12-07, 볼트 연결성/32 §4-2) — 행 번호가 비어 있으면 같은 팀의
    **번호 없는** 확인필요 점이 장면에 있을 때 확인필요로 본다. 행과 점을 잇는 키가 번호뿐이라
    이 경우는 장면 안 번호 없는 확인필요 점을 그 행의 행위자로 볼 수밖에 없다.
    압박은 팀 단위로 번호 없이 찍히는 액션이라 제외한다.
    점과 행의 팀 사이드가 둘 다 있으면 같은 팀일 때만 맞춘다(상대 9번 점의 표시가 우리 9번에 붙지 않게).
    """
    jersey = str(row.get("Player") or "").strip()
    side = str(row.get("Team") or "").strip().lower() or None
    if not jersey and base_action_name(row.get("Action")) == "Press":
        return False
    state = _parse_scene_state(row.get("SceneState"))
    if not state:
        return False
    for key in ("beforeDots", "afterDots"):
        for dot in state.get(key) or []:
            if not isinstance(dot, dict):
                continue
            if not (dot.get("needsCheck") or dot.get("needs_check")):
                continue
            dot_side = _dot_side(dot)
            if side and dot_side and dot_side != side:
                continue
            if str(dot.get("number") or "").strip() == jersey:
                return True
    return False


# ── 번호 모르는 선수 (볼트 연결성/32 D1·D3·D5, 전송 계약 연결성/33 §1) ──────────────
# FPC 안 임시 번호 '팀원 N' = 100+N(fineplay_lineup_fill). 실제 등번호는 0~99(12-07 운영 실측)라
# 100번대는 전부 임시로 본다. 라인업에 memberFill 로 표시된 번호도 임시다(번호가 밀려 199 를 넘을 때).
TEMP_JERSEY_MIN = 100
TEMP_JERSEY_MAX = 199
# 번호 모르는 행위자 액션에서 떼는 필드 — FinePlay 로 번호·사람이 넘어가면 안 된다.
UNKNOWN_ACTOR_DROP_KEYS = ("jersey", "playerId", "userId", "playerName")


KNOWN_MEMBER_PREFIX = "known:"


def temp_jerseys_of(*lineups: list[dict[str, Any]] | None) -> set[str]:
    """라인업에서 '팀원 N'(memberFill) 등번호를 모은다.

    번호 없는 회원(numberFill, 12-10)의 번호는 `known:<번호>` 로 같이 담는다 — 분석가는 같은 100번대로
    찍지만 누군지 아는 회원이라 '번호 모르는 선수'가 아니다(is_temp_jersey 가 빼고, 전송은 번호만 뗀다).
    한 집합에 담는 이유: 이 집합이 전송 네 경로에 이미 다 전달되므로 경로마다 새 인자를 늘리지 않는다."""
    out: set[str] = set()
    for lineup in lineups:
        for entry in lineup or []:
            if not isinstance(entry, dict):
                continue
            number = str(entry.get("jerseyNumber") or "").strip()
            if not number:
                continue
            if entry.get("numberFill"):
                out.add(KNOWN_MEMBER_PREFIX + number)
            elif entry.get("memberFill"):
                out.add(number)
    return out


def is_known_member_number(jersey: Any, temp_jerseys: set[str] | None) -> bool:
    """번호 없는 회원에게 FPC 가 붙인 번호인가 — 보낼 때 번호만 떼고 그 회원(playerId)으로 보낸다."""
    text = str(jersey or "").strip()
    return bool(text and temp_jerseys and (KNOWN_MEMBER_PREFIX + text) in temp_jerseys)


def is_temp_jersey(jersey: Any, temp_jerseys: set[str] | None = None) -> bool:
    """FPC 안에서만 쓰는 임시 번호인가 — 100~199 또는 라인업 memberFill 번호. 번호 없는 회원 번호는 아님."""
    text = str(jersey or "").strip()
    if not text:
        return False
    if is_known_member_number(text, temp_jerseys):
        return False
    if temp_jerseys and text in temp_jerseys:
        return True
    return text.isdigit() and TEMP_JERSEY_MIN <= int(text) <= TEMP_JERSEY_MAX


def _is_guess_number(number: str, temp_jerseys: set[str] | None) -> bool:
    """확인필요 점에 분석가가 찍은 추측 번호인가 — 100 미만 숫자, 임시 번호 아님."""
    n = str(number or "").strip()
    return n.isdigit() and int(n) < TEMP_JERSEY_MIN and not is_temp_jersey(n, temp_jerseys)


def _needs_check_numbers(state: dict[str, Any] | None, side: str | None) -> set[str]:
    """장면에서 확인필요가 붙은 점의 번호(그 팀 것만, 사이드 모르면 전부)."""
    out: set[str] = set()
    for key in ("beforeDots", "afterDots", "before", "after"):
        for dot in (state or {}).get(key) or []:
            if not isinstance(dot, dict) or dot.get("ghost") is True:
                continue
            if not (dot.get("needsCheck") or dot.get("needs_check")):
                continue
            dot_side = _dot_side(dot)
            if side and dot_side and dot_side != side:
                continue
            number = str(dot.get("number") or "").strip()
            if number:
                out.add(number)
    return out


def _unknown_actor_marks(
    actions: list[dict[str, Any]],
    *,
    clip_key: str | None,
    temp_jerseys: set[str] | None,
) -> tuple[dict[int, dict[str, Any]], dict[int, str]]:
    """번호 모르는 행위자·받는 사람 표시 — ({id(action): 행위자 표시}, {id(action): 받는 사람 ref}).

    행위자 표시 = {"ref": "unknown:<clipKey>:<n>", "needsCheck": bool, "guess": "9"|None}.
    같은 클립 안 같은 행위자(같은 100번대 번호 / 같은 팀의 같은 확인필요 번호)는 같은 n,
    클립이 다르면 다른 사람이다(D2). n 은 seq 순서로 처음 나온 차례 — 첫 전송·재전송이 같은 값.
    """
    refs: dict[tuple[str, str, str], str] = {}
    key_prefix = str(clip_key or "clip")

    def ref_for(kind: str, side: str, number: str) -> str:
        k = (kind, side, number)
        if k not in refs:
            refs[k] = f"unknown:{key_prefix}:{len(refs) + 1}"
        return refs[k]

    return _unknown_marks_and_refs(actions, ref_for, temp_jerseys)[:2]


def unknown_ref_lookup(
    actions: list[dict[str, Any]],
    *,
    clip_key: str | None,
    temp_jerseys: set[str] | None,
) -> Any:
    """(팀, 번호) → 그 클립 안 번호 모르는 선수 ref. 장면 점에 같은 ref 를 달아 앱이 '팀원 1' 처럼
    점·타임라인·'이 장면의 선수'를 같은 이름으로 잇게 한다(12-08 승준). 번호 없는 확인필요 점은 번호 ''.
    _unknown_actor_marks 와 같은 규칙·같은 순서라 액션의 unknownRef 와 숫자가 맞는다."""
    refs: dict[tuple[str, str, str], str] = {}
    key_prefix = str(clip_key or "clip")

    def ref_for(kind: str, side: str, number: str) -> str:
        k = (kind, side, number)
        if k not in refs:
            refs[k] = f"unknown:{key_prefix}:{len(refs) + 1}"
        return refs[k]

    _unknown_marks_and_refs(actions, ref_for, temp_jerseys)
    by_side_number = {(side, number): ref for (_kind, side, number), ref in refs.items()}

    def lookup(side: str | None, number: str | None) -> str | None:
        s = str(side or "").strip().lower()
        n = str(number or "").strip()
        return by_side_number.get((s, n)) or (by_side_number.get(("", n)) if s else None)

    return lookup


def _unknown_marks_and_refs(actions: list[dict[str, Any]], ref_for: Any, temp_jerseys: set[str] | None):
    actor_marks: dict[int, dict[str, Any]] = {}
    receiver_refs: dict[int, str] = {}
    for a in sorted(actions, key=lambda x: float(x.get("seq") or 0)):
        side = str(a.get("teamSide") or "").strip().lower()
        jersey = str(a.get("jersey") or "").strip()
        extra = a.get("extra") or {}
        flagged = bool(a.get("needsCheck") or extra.get("needsCheck"))
        temp = is_temp_jersey(jersey, temp_jerseys)
        if temp or flagged:
            guess = jersey if (flagged and _is_guess_number(jersey, temp_jerseys)) else None
            actor_marks[id(a)] = {
                "ref": ref_for("temp" if temp else "check", side, jersey),
                "needsCheck": flagged,
                "guess": guess,
            }
        receiver = str(a.get("receiver") or extra.get("receiver") or "").strip()
        if receiver:
            if is_temp_jersey(receiver, temp_jerseys):
                receiver_refs[id(a)] = ref_for("temp", side, receiver)
            elif receiver in _needs_check_numbers(_parse_scene_state(extra.get("sceneState")), side or None):
                receiver_refs[id(a)] = ref_for("check", side, receiver)
    return actor_marks, receiver_refs, None


def hide_unknown_scene_players(
    payload_actions: list[dict[str, Any]] | None,
    source_actions: list[dict[str, Any]] | None,
    *,
    temp_jerseys: set[str] | None = None,
) -> None:
    """전송 액션의 sceneData 에서 번호 모르는 점의 번호를 뺀다(제자리, sceneData 는 사본으로 교체).

    source_actions 는 extra.sceneState 를 가진 상세 액션 — seq 로 짝짓는다. 첫 전송 경로는
    sceneData 가 채점 뒤(attach_scene_motions)에 붙어서 여기를 따로 불러야 한다.
    """
    by_seq = {a.get("seq"): a for a in (source_actions or [])}

    def unknown_number(number: str) -> bool:
        return is_temp_jersey(number, temp_jerseys)

    # (팀, 번호) → ref — 전송 액션의 unknownRef/receiverUnknownRef 와 원본 액션 번호를 seq 로 짝짓는다.
    refs: dict[tuple[str, str], str] = {}
    for pa in payload_actions or []:
        src = by_seq.get(pa.get("seq")) or {}
        side = str(src.get("teamSide") or pa.get("teamSide") or "").strip().lower()
        if pa.get("unknownRef"):
            refs.setdefault((side, str(src.get("jersey") or "").strip()), pa["unknownRef"])
        if pa.get("receiverUnknownRef"):
            recv = str(src.get("receiver") or (src.get("extra") or {}).get("receiver") or "").strip()
            refs.setdefault((side, recv), pa["receiverUnknownRef"])

    def ref_for(side: Any, number: Any) -> str | None:
        return refs.get((str(side or "").strip().lower(), str(number or "").strip()))

    for pa in payload_actions or []:
        data = pa.get("sceneData")
        if not data:
            continue
        src = by_seq.get(pa.get("seq")) or {}
        state = _parse_scene_state((src.get("extra") or {}).get("sceneState"))
        pa["sceneData"] = hide_unknown_players(data, state, is_unknown_number=unknown_number, ref_for=ref_for,
                                               is_known_number=lambda n: is_known_member_number(n, temp_jerseys))


def _pick_primary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """SceneState.primary(행 인덱스)가 있으면 그 행, 없으면 슈팅류 → 첫 행 순."""
    state_text = next((r.get("SceneState") for r in rows if r.get("SceneState")), None)
    if state_text:
        try:
            primary = json.loads(state_text).get("primary")
            if isinstance(primary, int) and 0 <= primary < len(rows):
                return rows[primary]
        except (ValueError, TypeError):
            pass
    for row in rows:
        if ACTION_ROLE_MAP.get(str(row.get("Action") or "")) == "SHOOTER":
            return row
    return rows[0]


def pick_primary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """공개 래퍼 — 클립 액션 귀속 API 등 외부 호출용."""
    return _pick_primary(rows)


def action_label(action_name: str) -> str:
    """액션 영문명 → 한글 라벨(미정의 시 원문)."""
    return ACTION_LABELS_KO.get(action_name) or action_name


def load_scenes(saved_rows: list[dict[str, Any]]) -> list[FpaScene]:
    """저장된 FPA 로그 행에서 씬 목록을 SceneIndex 순으로 복원한다."""
    groups: dict[int, list[dict[str, Any]]] = {}
    for row in saved_rows or []:
        try:
            index = int(str(row.get("SceneIndex") or "").strip())
        except ValueError:
            continue
        groups.setdefault(index, []).append(row)
    scenes: list[FpaScene] = []
    for index in sorted(groups):
        rows = sorted(
            groups[index],
            key=lambda r: int(str(r.get("SceneActionIndex") or "0") or 0),
        )
        scenes.append(FpaScene(index=index, rows=rows, primary_row=_pick_primary(rows)))
    return scenes


def _find_lineup_player(lineup: list[dict[str, Any]], jersey: str) -> dict[str, Any] | None:
    jersey = str(jersey or "").strip()
    if not jersey:
        return None
    for entry in lineup or []:
        if str(entry.get("jerseyNumber") or "").strip() == jersey:
            return entry
    return None


def scrimmage_opponent_lineup(manifest: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """라커룸 자체전 매니페스트의 B팀 라인업 — 아니면 None(일반 경기: 반대편 익명 처리 그대로).

    백엔드 FpcJobManifest(2026-11-11 C-21): matchKind="SCRIMMAGE" 일 때만 opponentLineup 을 싣는다.
    두 키 중 하나라도 없으면 분기를 타지 않는다.
    """
    if not isinstance(manifest, dict) or str(manifest.get("matchKind") or "").upper() != "SCRIMMAGE":
        return None
    raw = manifest.get("opponentLineup")
    if not isinstance(raw, list):
        return None
    lineup = [e for e in raw if isinstance(e, dict)]
    return lineup or None


def _side_lineup(
    side: str,
    our_side: str,
    lineup: list[dict[str, Any]],
    opponent_lineup: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """행의 팀 사이드에 맞는 라인업 — 우리 팀은 신청 라인업, 반대편은 자체전 B팀 라인업.

    반대편 라인업은 라커룸 자체전(매니페스트 matchKind=SCRIMMAGE, opponentLineup) 에서만 온다 —
    두 팀 모두 같은 FinePlay 팀 선수라 반대편도 매칭해 결과를 돌려준다. 일반 경기는 None 이라
    지금처럼 반대편을 익명 처리한다(상대 신청 건에 개인 식별 정보를 싣지 않는다).
    """
    if side == our_side:
        return lineup
    return opponent_lineup or None


def _significance(action: str) -> int:
    try:
        return ACTION_SIGNIFICANCE.index(action)
    except ValueError:
        return len(ACTION_SIGNIFICANCE)


# 결과를 액션 이름으로 승격하는 규칙. dual 은 결과를 Action 이 아니라 Tags 에 찍는다
# (슈팅은 d/dd/ddd/db 가 전부 Shot + result tag, 키패스·어시스트도 Pass 의 태그).
# 그래서 승격하지 않으면 골도 유효슛도 전부 "슈팅" 한 덩어리로 앱에 나간다.
_CHANCE_PROMOTIONS: tuple[tuple[str, str], ...] = (
    # 골이 난 쪽이 우선 — 어시스트는 키패스이기도 하다.
    ("Assist", "Assist"),
    ("Key Pass", "Key Pass"),
)

_ACTION_PROMOTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    # 앞에 오는 태그가 우선 — 골은 유효슈팅이기도 하므로 순서가 곧 우선순위다.
    "Shot": (("Goal", "Goal"), ("On Target", "Shot On Target"), ("Blocked", "Blocked Shot")),
    "Pass": _CHANCE_PROMOTIONS,
    # 크로스도 같은 태그를 받는다 — 자동 태깅(fpa.auto_tag_key_pass_and_assist)이
    # Pass 와 Cross 를 똑같이 훑고, 수동으로도 `c.a` 로 찍힌다. 그런데 승격 대상이
    # 패스뿐이던 시절엔 어시스트 크로스가 이름 "Cross" 로 남아 어시스트로 안 보였다.
    "Cross": _CHANCE_PROMOTIONS,
}

# 승격된 이름 → 원래 액션. 승격이 이름을 갈아치우기 때문에 이게 없으면 골이
# 슈팅 집계에서 빠진다 — 골은 골이면서 슈팅이고, 어시스트는 어시스트면서 패스다.
# 두 층을 다 실어 보내야 소비하는 쪽이 원하는 층으로 셀 수 있다.
# **크로스는 뺀다.** "Assist" 한 키에 "Pass" 와 "Cross" 가 겹치기 때문이다. 이 역매핑은
# 이미 승격된 이름만 저장돼 있는 옛 행의 폴백이고, 그 시절엔 크로스가 승격되지 않았으므로
# 옛 "Assist" 행은 전부 패스다. 새 경로는 역추적하지 않고 **원본 Action 을 그대로** 쓴다
# (base_action_name 주석 참조).
_ACTION_BASE: dict[str, str] = {
    promoted: base
    for base, rules in _ACTION_PROMOTIONS.items()
    if base != "Cross"
    for _tag, promoted in rules
}


def _tags_of(value: Any) -> set[str]:
    return {part.strip() for part in str(value or "").split(",") if part.strip()}


def canonical_action_name(action: Any, tags: Any) -> str:
    """dual 행의 (Action, Tags) → 결과까지 반영한 액션 이름.

    "Shot" + "Goal" → "Goal", "Pass" + "Assist" → "Assist". 승격된 이름은
    ACTION_LABELS_KO·ACTION_SIGNIFICANCE·ACTION_ROLE_MAP·_SHOT_ACTIONS 가 이미
    알고 있어서, 라벨(골/유효 슈팅/어시스트)과 대표 액션 랭크가 함께 살아난다.
    24코드(actionCode)는 승격 전후가 같으므로 채점은 흔들리지 않는다.

    실패한 액션은 승격하지 않는다 — "Fail" 이 붙은 패스는 어시스트일 수 없고,
    승격해 버리면 _is_failed_action 이 놓쳐 점수 제외가 풀린다.
    """
    name = str(action or "").strip()
    tag_set = _tags_of(tags)
    if "Fail" in tag_set:
        return name
    for tag, promoted in _ACTION_PROMOTIONS.get(name, ()):
        if tag in tag_set:
            return promoted
    return name


def base_action_name(action: Any) -> str:
    """집계용 상위 층 이름. **원본 Action 을 넣으면 그대로 돌려준다.**

    새 경로는 승격 전 원본을 그대로 넘긴다("Cross" → "Cross"). 아래 역매핑은 승격된
    이름만 저장돼 있는 **옛 행의 폴백**이다 — "Goal"→"Shot", "Assist"→"Pass".

    집계하는 쪽이 두 층을 다 셀 수 있게 payload 에 baseAction 으로 함께 싣는다.
    골은 골이면서 슈팅이고 어시스트는 어시스트면서 패스인데, 승격은 이름을
    갈아치우므로 이게 없으면 골이 슈팅 집계에서 통째로 빠진다.

    승격 대상이 아닌 액션(크로스·드리블 등)은 자기 자신이 base 다 — 모든 액션이
    baseAction 을 갖게 해서 소비하는 쪽이 예외 없이 한 필드만 보면 되게 한다.
    """
    name = str(action or "").strip()
    return _ACTION_BASE.get(name, name)


def _row_metrics(row: dict[str, Any]) -> dict[str, float]:
    return {
        key: value
        for key, value in (
            ("xg", _parse_float(row.get("xG"))),
            ("xgot", _parse_float(row.get("xGOT"))),
            ("receptionXg", _parse_float(row.get("xRC"))),
            ("packing", _parse_float(row.get("xPK"))),
            ("epv", _parse_float(row.get("EPV"))),
            ("pc", _parse_float(row.get("PC"))),
        )
        if value is not None
    }


def rematch_action_players(
    actions: list[dict[str, Any]],
    *,
    our_side: str,
    lineup: list[dict[str, Any]],
    opponent_lineup: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """저장된 액션들을 전송 관점(our_side)에 맞춰 선수 매칭을 다시 한다.

    사전작업은 한 태깅본을 홈/어웨이 두 신청으로 내보내는데, DB 액션은 저장 시점
    관점으로 playerId 가 붙어 있다. 전송 시점에 우리 팀 행은 그 신청의 라인업으로
    재매칭하고, 반대편 행은 개인 식별 필드를 뗀다(상대 라인업이 없고, 상대 신청
    건에 개인 식별 정보를 싣지 않는다). 등번호·팀 사이드·지표는 그대로 남는다.

    opponent_lineup(라커룸 자체전 B팀)이 있으면 반대편 행도 그 라인업으로 매칭한다 — `_side_lineup`.
    """
    out: list[dict[str, Any]] = []
    for action in actions:
        a = dict(action)
        side = str(a.get("teamSide") or "").strip().lower()
        side_lineup = _side_lineup(side, our_side, lineup, opponent_lineup)
        entry = _find_lineup_player(side_lineup, str(a.get("jersey") or "")) if side_lineup else None
        if entry:
            a["playerId"] = str(entry["playerId"]) if entry.get("playerId") else None
            a["playerName"] = entry.get("name")
            a["userId"] = (
                int(str(entry["playerId"]))
                if str(entry.get("playerId") or "").isdigit()
                else None
            )
        else:
            a["playerId"] = None
            a["playerName"] = None
            a["userId"] = None
        out.append(a)
    return out


def scene_action_rows(
    scene: FpaScene,
    *,
    our_side: str,
    lineup: list[dict[str, Any]],
    opponent_lineup: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """씬의 모든 행 → action 목록(DB·페이로드 공용 상세형).

    등번호→playerId 매칭은 우리 팀(our_side) 행에만 시도한다
    (라인업은 신청 팀 것뿐이므로). 자체전 B팀 라인업(opponent_lineup)이 있으면 반대편도 매칭한다.
    """
    actions: list[dict[str, Any]] = []
    for i, row in enumerate(scene.rows):
        # 결과 태그(Goal/On Target/Assist…)를 액션 이름에 반영한다 — 안 하면
        # 골·유효슛·빗나간 슛이 전부 "슈팅" 하나로 뭉개져 앱까지 나간다.
        action_name = canonical_action_name(row.get("Action"), row.get("Tags"))
        side = str(row.get("Team") or "").strip().lower()
        jersey = str(row.get("Player") or "").strip()
        side_lineup = _side_lineup(side, our_side, lineup, opponent_lineup)
        entry = _find_lineup_player(side_lineup, jersey) if side_lineup else None
        action: dict[str, Any] = {
            "seq": i + 1,
            "sceneActionIndex": int(str(row.get("SceneActionIndex") or i + 1) or i + 1),
            # dual 시간 기록 — 클립 내 초로 환산해 구간 시작 기본값으로 쓴다 (equal_split_offsets).
            "recordedTime": _parse_timeline_seconds(row.get("Time")),
            "action": action_name,
            # 집계용 상위 층 — 골도 슈팅으로, 어시스트도 패스로 세지게 한다.
            # 승격된 이름이 아니라 **원본** 을 넣는다 — "Assist" 하나로는 패스였는지
            # 크로스였는지 되짚을 수 없다(_ACTION_BASE 주석).
            "baseAction": base_action_name(row.get("Action")),
            "actionLabel": ACTION_LABELS_KO.get(action_name) or action_name,
            "teamSide": side or None,
            "jersey": jersey or None,
            "playerId": str(entry["playerId"]) if entry and entry.get("playerId") else None,
            "playerName": entry.get("name") if entry else None,
            # 개인 페이지 "내 액션" 필터용 — 라인업 playerId 가 숫자면 실계정 userId.
            "userId": (
                int(str(entry["playerId"]))
                if entry and str(entry.get("playerId") or "").isdigit()
                else None
            ),
            **_row_metrics(row),
        }
        extra = {
            key: value
            for key, value in (("tags", row.get("Tags")), ("receiver", row.get("Receiver")))
            if str(value or "").strip()
        }
        # 등번호 식별 불확실 — 앱이 "이 액션은 10번이 아닐 수도 있다" 를 알 수 있게 함께 보낸다.
        # extra 에도 넣어 DB 왕복(재전송)에서 살아남게 한다.
        if _actor_needs_check(row):
            action["needsCheck"] = True
            extra["needsCheck"] = True
        coord = _parse_coord(row.get("Coord"))
        if coord is not None:
            action["x"], action["y"] = coord
            # DB(extra 컬럼)에도 보존 — 재전송 때 24코드 OWN/OPP 판정에 필요.
            extra["x"], extra["y"] = coord
        # 장면 모션 렌더 소스 — before/after 점 스냅샷을 액션 단위로 보존한다.
        scene_state = _parse_scene_state(row.get("SceneState"))
        if scene_state:
            extra["sceneState"] = scene_state
        # 슛 골대 클릭 지점("gx,gy,공격방향") — 씬 모션 슛 경로 렌더용.
        goal_mouth = str(row.get("GoalMouth") or "").strip()
        if goal_mouth:
            extra["goalMouth"] = goal_mouth
        if extra:
            action["extra"] = extra
        actions.append(action)
    _assign_action_groups(actions, scene.rows)
    return actions


def _assign_action_groups(actions: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    """FPA 태깅 단위(장면)로 액션을 묶는다 — groupIndex + 그룹 주 액션(isGroupMain).

    같은 장면의 행들은 동일한 SceneState 문자열을 공유한다(장면당 1회 직렬화).
    그룹 주 액션 = 장면 ★(SceneState.primary, 장면 내 행 인덱스) → 슈팅류 → 첫 행.
    앱 타임라인이 이 정보로 '패스(주) ↳ 침투(부)' 상하관계를 그린다.
    """
    if not actions:
        return
    groups: list[list[int]] = []
    prev_state: str | None = None
    for i in range(len(actions)):
        state = str(rows[i].get("SceneState") or "") if i < len(rows) else ""
        if prev_state is None or state != prev_state:
            groups.append([])
        groups[-1].append(i)
        prev_state = state
    for g_idx, members in enumerate(groups, start=1):
        main_local: int | None = None
        state = _parse_scene_state(rows[members[0]].get("SceneState")) if members[0] < len(rows) else None
        primary = (state or {}).get("primary")
        if isinstance(primary, int) and 0 <= primary < len(members):
            main_local = primary
        if main_local is None:
            for local, i in enumerate(members):
                if ACTION_ROLE_MAP.get(str(actions[i].get("action") or "")) == "SHOOTER":
                    main_local = local
                    break
        if main_local is None:
            main_local = 0
        for local, i in enumerate(members):
            actions[i]["groupIndex"] = g_idx
            # DB(extra 컬럼)에도 실어 재전송 때 그룹이 보존되게 한다.
            extra = actions[i].setdefault("extra", {})
            extra["groupIndex"] = g_idx
            if local == main_local:
                actions[i]["isGroupMain"] = True
                extra["isGroupMain"] = True


def _parse_timeline_seconds(value: Any) -> float | None:
    """dual 시간 기록("MM:SS"·"H:MM:SS"·초) → 초. 파싱 불가면 None."""
    text = str(value or "").strip()
    if not text:
        return None
    parts = text.split(":")
    try:
        if len(parts) == 1:
            return float(parts[0])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except ValueError:
        return None
    return None


def equal_split_offsets(actions: list[dict[str, Any]], clip_duration: float) -> None:
    """액션 구간(클립 내 초) 채우기 — dual 기록 시간 우선, 나머지 균등 분할(제자리 수정).

    분석관이 dual 에서 클립 내 시간(예: 00:03)으로 기록했으면 그 값이 구간 시작이
    되어 앱 타임라인·시크와 동기화된다. 클립 길이를 벗어난 값(경기 시계로 찍은
    경우)은 무시하고 균등 분할로 폴백한다. 콘솔 클립 결과에서 수정하면 그 값이 최우선.
    """
    n = len(actions)
    if n <= 0 or clip_duration <= 0:
        return
    # 1) dual 기록 시간 — 클립 범위(+1s 슬랙) 안일 때만 시작으로 채택.
    #    **0 은 '미기록'으로 본다**: dual 시간 입력의 기본값이 "00:00" 이라 시간을 안 적은
    #    액션까지 0초 기록으로 둔갑하고, 그러면 전 액션이 0 에 몰려(끝=다음 시작=0) 앱
    #    타임라인 시크가 죽는다. 진짜 클립 첫머리 액션은 아래 분할에서 어차피 0 을 받는다.
    for a in actions:
        if a.get("startOffset") is None:
            t = a.get("recordedTime")
            if isinstance(t, (int, float)) and 0 < t <= clip_duration + 1:
                a["startOffset"] = round(min(float(t), clip_duration), 2)
    # 2) 시작이 빈 액션은 **앞뒤 확정값 사이**를 균등 분할한다. 전역 i/n 으로 채우면
    #    일부만 시간을 적었을 때 뒤 액션이 앞 액션보다 이른 시각으로 밀려 순서가 꼬인다.
    i = 0
    while i < n:
        if actions[i].get("startOffset") is not None:
            i += 1
            continue
        j = i
        while j < n and actions[j].get("startOffset") is None:
            j += 1
        count = j - i
        has_prev = i > 0
        lo = float(actions[i - 1]["startOffset"]) if has_prev else 0.0
        hi = float(actions[j]["startOffset"]) if j < n else clip_duration
        if hi < lo:
            hi = lo
        for k in range(count):
            # 앞 앵커가 있으면 그 뒤로 밀어 넣고(k+1/count+1), 없으면 클립 시작부터 채운다.
            frac = (k + 1) / (count + 1) if has_prev else k / max(count, 1)
            actions[i + k]["startOffset"] = round(lo + (hi - lo) * frac, 2)
        i = j
    # 3) 끝 = 다음 액션 시작(없으면 클립 끝). 시작보다 앞서지 않게 클램프.
    for i, a in enumerate(actions):
        if a.get("endOffset") is None:
            nxt = next(
                (float(b["startOffset"]) for b in actions[i + 1:] if b.get("startOffset") is not None),
                clip_duration,
            )
            a["endOffset"] = round(max(nxt, float(a["startOffset"])), 2)


def analysis_from_actions(
    actions: list[dict[str, Any]],
    *,
    clip_team: str | None,
    our_side: str,
    team_labels: dict[str, str],
    fpa_match_id: str | None = None,
    scene_index: int | None = None,
    primary_seq: int | None = None,
    lineup: list[dict[str, Any]] | None = None,
    opponent_lineup: list[dict[str, Any]] | None = None,
    clip_key: str | None = None,
    hide_unknown: bool = True,
    temp_jerseys: set[str] | None = None,
) -> tuple[str | None, dict[str, Any], list[dict[str, Any]]]:
    """액션 목록 → (mainAction, teamView, involvedPlayers).

    씬 기반 enrichment 와 DB 기반 재전송이 공유하는 조립 규칙.

    대표 액션 선정(3단계):
      1) 클립 결과 탭에서 지정한 명시값(extra.isPrimary) — 최우선.
      2) 자동: 정본 v0.1 규칙 — 유효 Effect Action 의 백분위 argmax.
      3) 폴백(채점 불가 시): ACTION_SIGNIFICANCE 중요도순, 동급이면 나중(seq 큰) 액션.
    (태깅 시 ★(SceneState.primary)는 씬 채점·롤용으로만 쓰고 클립 대표에는 안 쓴다.)

    lineup 은 압박(S9) 점수 분배에만 쓴다 — 압박은 번호 없이 찍혀 액션 행에 행위자가
    없으므로, 프레임 이동량으로 가려낸 등번호를 라인업에서 playerId 로 바꿔야 한다.
    없으면 이미 involvedPlayers 에 있는 선수의 점수만 올린다(`_attach_press_shares`).

    hide_unknown(기본 켬): 번호 모르는 행위자(100번대 임시 번호·확인필요)를 FinePlay 계약대로
    내보낸다(볼트 연결성/33 §1) — 번호·선수 필드를 빼고 unknownRef 를 달며, 대표 선수·제목·
    관여 번호·주요선수·장면 점 번호에도 남기지 않는다. 채점은 원래 번호로 끝낸 뒤에 뗀다.
    대회 인입(competition-results)은 다른 계약이라 끈다. temp_jerseys 는 라인업 밖에서 받은
    임시 번호(잡 매니페스트 memberFill) — lineup·opponent_lineup 의 memberFill 은 알아서 더한다.
    """
    if not actions:
        fallback = clip_team_fallback_view(clip_team, our_side, team_labels)
        return None, fallback or {}, []

    primary = next(
        (a for a in actions if (a.get("extra") or {}).get("isPrimary")),
        None,
    )
    if primary is None and primary_seq is not None:
        primary = next((a for a in actions if a.get("seq") == primary_seq), None)
    explicit_primary = primary is not None
    if primary is None:
        primary = min(
            actions,
            key=lambda a: (
                _significance(str(a.get("action") or "")),
                -float(a.get("seq") or 0),
            ),
        )

    # 페이로드용 액션(간결형): DB 전용 필드 제외.
    payload_actions = [
        {k: v for k, v in a.items() if k not in ("sceneActionIndex", "extra", "recordedTime") and v is not None}
        for a in actions
    ]
    shot_rows = [a for a in actions if str(a.get("action") or "") in _SHOT_ACTIONS]
    temp_set = set(temp_jerseys or ()) | temp_jerseys_of(lineup, opponent_lineup)
    if hide_unknown:
        unknown_actor, unknown_receiver = _unknown_actor_marks(
            actions, clip_key=clip_key, temp_jerseys=temp_set)
    else:
        unknown_actor, unknown_receiver = {}, {}
    for a, pa in zip(actions, payload_actions):
        # 그룹(FPA 태깅 장면) 정보 — DB 재전송 경로는 extra 에만 있으므로 승격.
        ex = a.get("extra") or {}
        if pa.get("groupIndex") is None and ex.get("groupIndex") is not None:
            pa["groupIndex"] = ex["groupIndex"]
        if ex.get("isGroupMain") and not pa.get("isGroupMain"):
            pa["isGroupMain"] = True
        # 게이지 렌더용 — tags·receiver 는 extra 에만 있어 간결형에서 빠진다. 앱 게이지가
        # 슛 결과(유효/빗나감/막힘)·GK 펀칭 구분·패스 도착점에 쓰므로 top-level 로 승격한다.
        if pa.get("tags") is None and ex.get("tags") is not None:
            pa["tags"] = ex["tags"]
        if not pa.get("receiver") and ex.get("receiver"):
            pa["receiver"] = ex["receiver"]
        # 재전송 경로(DB) 액션은 좌표가 extra 에만 있다 — 분류 전에 승격.
        if a.get("x") is None and ex.get("x") is not None:
            a["x"] = ex.get("x")
            a["y"] = ex.get("y")
            pa.setdefault("x", ex.get("x"))
            pa.setdefault("y", ex.get("y"))
        # 실패 패스/크로스 — 기록·표시는 하되 점수 계산에서 제외한다.
        if _is_failed_action(str(a.get("action") or ""), ex):
            pa["failed"] = True
        # 24코드 표준 액션 ID — 표기(라벨)는 앱이 코드 매핑으로 책임진다.
        code = classify_action_code(
            a,
            linked_shot_xg=_linked_shot_xg(shot_rows, a),
        )
        if code:
            pa["actionCode"] = code

    # 정본 v0.1 Action xFP — 24코드·연결 슈팅이 준비된 뒤 장면(Event) 규칙으로 채점.
    # 유효 Effect Action 만 점수를 받는다 (임시 50점 자리값 대체).
    score_clip_actions(payload_actions)

    # 대표 액션 — 명시 지정이 없으면 점수 argmax, 동점이면 백분위로 가른다.
    # 정본은 Action Percentile argmax 였고 점수가 백분위의 단조 함수였을 땐 같은 뜻이었다.
    # 슛이 결과별 밴드로 바뀌면서 둘이 갈라진다 — 저 xG 골(98점·백분위 0.20)이
    # 어시스트(72점·백분위 0.31)에 밀려 대표를 뺏기므로, 기준을 점수로 옮긴다.
    if not explicit_primary:
        best = max(
            (pa for pa in payload_actions if pa.get("xfpScore") is not None),
            key=lambda pa: (pa["xfpScore"], pa.get("xfpPercentile") or 0.0),
            default=None,
        )
        if best is not None:
            primary = next(a for a, pa in zip(actions, payload_actions) if pa is best)
    for a, pa in zip(actions, payload_actions):
        if a is primary:
            pa["isClipPrimary"] = True

    primary_action = str(primary.get("action") or "")
    primary_side = str(primary.get("teamSide") or "").strip().lower()
    clip_side = clip_team if clip_team in ("home", "away") else (primary_side or None)
    is_ours = clip_side == our_side

    labels: list[str] = []
    for a in actions:
        label = str(a.get("actionLabel") or "")
        if label and (not labels or labels[-1] != label):
            labels.append(label)

    team_view: dict[str, Any] = {
        "source": "fpa-dual",
        "highlightTeam": "OURS" if is_ours else "OPPONENT",
        "teamSide": clip_side,
        "teamLabel": team_labels.get(clip_side or "") or None,
        "sequenceSummary": "→".join(labels[:4]),
        "actions": payload_actions,
        **{k: primary[k] for k in ("xg", "xgot", "receptionXg", "packing", "epv", "pc") if primary.get(k) is not None},
    }
    if fpa_match_id:
        team_view["fpaMatchId"] = fpa_match_id
    if scene_index is not None:
        team_view["sceneIndex"] = scene_index
    primary_code = next(
        (pa.get("actionCode") for a, pa in zip(actions, payload_actions) if a is primary),
        None,
    )
    if primary_code:
        team_view["mainActionCode"] = primary_code
    # 대표 행위자가 번호 모르는 선수면 번호·이름을 싣지 않는다 — 제목도 번호 없이("패스 후 슈팅").
    raw_jersey = str(primary.get("jersey") or "").strip()
    jersey = "" if id(primary) in unknown_actor else raw_jersey
    if jersey and is_known_member_number(jersey, temp_set):
        # 번호 없는 회원(201~) — 번호는 FPC 안 값이라 싣지 않고, 누군지는 알므로 이름은 싣는다.
        jersey = ""
        if primary.get("playerName"):
            team_view["mainPlayerName"] = primary["playerName"]
    if jersey:
        team_view["mainPlayerJersey"] = jersey
        if primary.get("playerName"):
            team_view["mainPlayerName"] = primary["playerName"]

    # 서사형 제목 — "[직전 액션] 후 [N]번의 [대표 액션]". 앱 클립 제목 1순위 소스.
    ordered = sorted(actions, key=lambda a: float(a.get("seq") or 0))
    primary_label = ACTION_LABELS_KO.get(primary_action) or (primary_action or "액션")
    p_idx = next((i for i, a in enumerate(ordered) if a is primary), 0)
    prev_label = str(ordered[p_idx - 1].get("actionLabel") or "").strip() if p_idx > 0 else ""
    headline = f"{jersey}번의 {primary_label}" if jersey else primary_label
    if prev_label:
        headline = f"{prev_label} 후 {headline}"
    team_view["displayActionLabel"] = headline

    # 관여 등번호 — 행위자(액션 찍힌 선수) 기준, 등장 순서 유지·중복 제거.
    involved_jerseys: list[str] = []
    for a in ordered:
        if id(a) in unknown_actor:
            continue
        j = str(a.get("jersey") or "").strip()
        if j and not is_known_member_number(j, temp_set) and j not in involved_jerseys:
            involved_jerseys.append(j)
    if involved_jerseys:
        team_view["involvedJerseys"] = involved_jerseys

    # 주요선수(복수): 우리 팀 + 라인업 매칭된 행위자 전원. 롤은 가장 중요한 액션 기준.
    involved: list[dict[str, Any]] = []
    by_player: dict[str, list[dict[str, Any]]] = {}
    for a in actions:
        # 확인필요 추측 번호가 라인업 회원 번호와 같아도 그 회원에게 붙이지 않는다(D1).
        if a.get("playerId") and id(a) not in unknown_actor:
            by_player.setdefault(str(a["playerId"]), []).append(a)
    for player_id, player_actions in by_player.items():
        best = min(player_actions, key=lambda a: _significance(str(a.get("action") or "")))
        player: dict[str, Any] = {
            "playerId": player_id,
            "playerName": best.get("playerName"),
            "playerView": {
                "jerseyNumber": None if is_known_member_number(best.get("jersey"), temp_set) else best.get("jersey"),
                "actions": [
                    {k: v for k, v in a.items()
                     # baseAction 필수 — 백엔드 득점·도움 집계가 이 배열을 센다
                     # (docs/handoff_2026-08-07_goal_assist_ranking.md).
                     if k in ("seq", "action", "baseAction", "actionLabel",
                              "xg", "xgot", "receptionXg", "packing", "epv", "pc", "startOffset", "endOffset")
                     and v is not None}
                    for a in player_actions
                ],
                **{k: best[k] for k in ("xg", "xgot", "receptionXg", "packing", "epv", "pc") if best.get(k) is not None},
            },
        }
        # 롤은 **baseAction** 으로 정한다 — 선수가 실제로 한 동작이 롤이고, 승격된
        # 이름(골·어시스트)은 결과 라벨이다. 이렇게 해야 어시스트 크로스가 CROSSER 로
        # 남는다. 슈팅·패스 계열은 승격 전후 롤이 같아 바뀌는 게 없다.
        role = ACTION_ROLE_MAP.get(
            str(best.get("baseAction") or best.get("action") or "")
        )
        if role:
            player["contributionRole"] = role
        # 클립 점수 — 그 선수 유효 Effect Action xFP 의 최대값. 유효 액션이 없으면
        # 자리값 유지 (백엔드가 0~100 검증·저장, 경기 단위 평균 matchPlayerScores 파생).
        player_seqs = {float(a.get("seq") or 0) for a in player_actions}
        player_scores = [
            pa["xfpScore"]
            for pa in payload_actions
            if pa.get("xfpScore") is not None and float(pa.get("seq") or 0) in player_seqs
        ]
        player["clipScore"] = max(player_scores) if player_scores else XFP_PLACEHOLDER_SCORE
        involved.append(player)

    _attach_press_shares(actions, payload_actions, involved, our_side=our_side, lineup=lineup,
                         opponent_lineup=opponent_lineup,
                         skip_temp=temp_set if hide_unknown else None)

    if hide_unknown:
        # 번호 모르는 행위자 — 채점·대표 선정이 끝난 뒤에 번호·선수 필드를 뗀다(채점이 번호를 쓴다).
        for a, pa in zip(actions, payload_actions):
            mark = unknown_actor.get(id(a))
            if mark is not None:
                for key in UNKNOWN_ACTOR_DROP_KEYS:
                    pa.pop(key, None)
                pa["unknownRef"] = mark["ref"]
                if mark["needsCheck"]:
                    pa["needsCheck"] = True
                else:
                    pa.pop("needsCheck", None)
                if mark["guess"]:
                    # 운영 참고용 — 백엔드가 저장만 하고 앱 응답엔 안 낸다(계약 33 §1).
                    pa["guessJersey"] = mark["guess"]
            receiver_ref = unknown_receiver.get(id(a))
            if receiver_ref is not None:
                pa.pop("receiver", None)
                pa["receiverUnknownRef"] = receiver_ref
                # 확인필요 + 추측 번호(100 미만) — 앱이 '9번 · 확인 필요' 로 보인다(12-11, 계약 33 §5).
                recv = str(a.get("receiver") or (a.get("extra") or {}).get("receiver") or "").strip()
                if _is_guess_number(recv, temp_set):
                    pa["receiverGuessJersey"] = recv
        # 재전송 경로는 sceneData 가 이미 붙어 있다 — 장면 점 번호도 뺀다.
        hide_unknown_scene_players(payload_actions, actions, temp_jerseys=temp_set)

    # 번호 없는 회원 — 액션은 playerId 로 그 회원에게 붙고, FPC 안 번호는 내보내지 않는다(D3).
    # 장면 점 번호는 hide_unknown_scene_players 가 뗀다(위 hide_unknown 블록·첫 전송 경로).
    for pa in payload_actions:
        if is_known_member_number(pa.get("jersey"), temp_set):
            pa.pop("jersey", None)
        if is_known_member_number(pa.get("receiver"), temp_set):
            pa.pop("receiver", None)

    main_action = ACTION_LABELS_KO.get(primary_action) or (primary_action or None)
    return main_action, team_view, involved


def _attach_press_shares(
    actions: list[dict[str, Any]],
    payload_actions: list[dict[str, Any]],
    involved: list[dict[str, Any]],
    *,
    our_side: str,
    lineup: list[dict[str, Any]] | None,
    opponent_lineup: list[dict[str, Any]] | None = None,
    skip_temp: set[str] | None = None,
) -> None:
    """압박(S9) 점수를 프레임 이동량 비율로 압박자들에게 붙인다(제자리).

    압박은 팀 단위라 번호 없이 찍혀 위 by_player 루프에 들어오지 못한다 — 그래서 채점된
    점수가 어느 선수에게도 도달하지 않았다. 여기서 프레임의 아군 이동량으로 압박자를
    가려내(fpa.press_movement_shares) 각자의 몫을 clipScore 에 반영한다.

    clipScore 는 그 선수 액션 점수의 **max** 이므로, 다른 액션이 더 높으면 그대로 유지된다
    — 압박이 점수를 깎는 일은 없다. 액션 행이 아예 없던 순수 압박자는 새로 만들어 넣는다
    (그게 압박 장면의 일반적인 형태다).

    라인업이 없으면(상대 팀 클립·매칭 실패) playerId 를 만들 수 없어 새 선수는 못 넣는다.
    이미 있는 선수의 점수만 올린다 — 조용히 틀린 playerId 를 만드는 것보다 낫다.

    skip_temp 를 주면(번호 모르는 선수 숨김) 임시 번호·확인필요 점은 압박자로 세지 않는다 —
    추측 번호가 그 번호 회원에게 점수를 붙이면 안 된다(D1).
    """
    by_id = {str(p["playerId"]): p for p in involved}
    side = str(our_side or "").strip().lower()

    for action, payload in zip(actions, payload_actions):
        if payload.get("actionCode") != PRESS_CODE:
            continue
        team_score = payload.get("xfpScore")
        if team_score is None:
            continue
        # 압박한 팀 기준으로만 나눈다 — 상대 팀 압박은 우리 라인업에 없다(자체전이면 B팀 라인업으로).
        actor_side = str(action.get("teamSide") or "").strip().lower()
        press_lineup = lineup
        if side and actor_side and actor_side != side:
            if not opponent_lineup:
                continue
            press_lineup = opponent_lineup
        state = _parse_scene_state((action.get("extra") or {}).get("sceneState"))
        shares = press_movement_shares(state, actor_side or side)
        if not shares:
            continue
        if skip_temp is not None:
            flagged = _needs_check_numbers(state, actor_side or side or None)
            shares = {
                j: v for j, v in shares.items()
                if not is_temp_jersey(j, skip_temp) and j not in flagged
            }
        # 비율 자체는 페이로드에 싣지 않는다 — fineplay_plan._ACTION_ANALYSIS_KEYS 는
        # 무료(basic) 건에서 **떼어낼** 키 목록이라, 거기 없는 새 필드는 그대로 새어 나간다.
        # 분배 결과는 involvedPlayers.clipScore 로 이미 드러나고 그건 basic 에서 제거된다.
        for jersey, share in shares.items():
            entry = _find_lineup_player(press_lineup or [], jersey)
            player_id = str(entry["playerId"]) if entry and entry.get("playerId") else None
            score = press_share_score(int(team_score), share)
            player = by_id.get(player_id) if player_id else None
            if player is None:
                if player_id is None:
                    continue  # 라인업에 없는 등번호 — 새 선수를 만들 근거가 없다
                player = {
                    "playerId": player_id,
                    "playerName": entry.get("name") if entry else None,
                    "playerView": {"jerseyNumber": None if is_known_member_number(jersey, skip_temp) else jersey, "actions": []},
                    "contributionRole": ACTION_ROLE_MAP.get("Press"),
                    "clipScore": XFP_PLACEHOLDER_SCORE,
                }
                involved.append(player)
                by_id[player_id] = player
            player["clipScore"] = max(int(player.get("clipScore") or XFP_PLACEHOLDER_SCORE), score)


def build_clip_analysis(
    scene: FpaScene,
    *,
    clip_team: str | None,
    our_side: str,
    team_labels: dict[str, str],
    lineup: list[dict[str, Any]],
    fpa_match_id: str,
    opponent_lineup: list[dict[str, Any]] | None = None,
    clip_key: str | None = None,
) -> tuple[str | None, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """씬 하나 → (mainAction, teamView, involvedPlayers, actionRows).

    clip_team: 태깅 시점(A/D)에 확정된 클립 귀속 팀 — 있으면 팀 판정 1순위.
    our_side: FPA 로그에서 FinePlay 신청 팀이 어느 쪽인지 ('home'|'away').
    """
    action_rows = scene_action_rows(scene, our_side=our_side, lineup=lineup, opponent_lineup=opponent_lineup)
    # 태깅 ★(SceneState.primary)는 클립 대표 선정에서 제외 — 자동 규칙 + 클립 결과 탭 지정만 쓴다.
    main_action, team_view, involved = analysis_from_actions(
        action_rows,
        clip_team=clip_team,
        our_side=our_side,
        team_labels=team_labels,
        fpa_match_id=fpa_match_id,
        lineup=lineup,
        opponent_lineup=opponent_lineup,
        scene_index=scene.index,
        clip_key=clip_key,
    )
    return main_action, team_view, involved, action_rows


_SHOT_ACTIONS = {"Shot", "Goal", "Shot On Target", "Blocked Shot"}
# 승격된 패스류 — 24코드 판정에서 빠지면 actionCode 가 없어 점수까지 사라진다.
_PASS_ACTIONS = {"Pass", "Assist", "Key Pass"}
_DEFENSE_ACTIONS = {"Intercept", "Tackle", "Acquisition", "Cutout", "Block", "Clear"}
# 실패 표시 대상 — 하이라이트 마지막이 실패 패스/크로스로 끝나도 기록은 하되
# 점수 계산에서 제외한다(태그 "Fail" 기준). 표시·모션(빨간 화살표)만 나간다.
#
# 경합(Duel)이 여기 든 이유는 다르다. 패스·크로스는 실패해도 '시도' 라는 의미가 남지만,
# **경합은 이겼냐 졌냐가 액션의 전부**다. 진 경합에 점수가 붙으면 태그 자체가 무의미해진다.
# 실제로 그랬다 — 로컬에 남은 유일한 경합 행이 Fail 인데 ΔPC=0.102 로 68점을 받고 있었고,
# 경합을 위치 기반(xfp_score.DUEL_CODES)으로 바꾸면 그 자리에서 77점이 된다.
_FAILABLE_ACTIONS = {"Pass", "Cross", "Duel"}


def _is_failed_action(action_name: str, extra: dict[str, Any] | None) -> bool:
    if action_name not in _FAILABLE_ACTIONS:
        return False
    return "Fail" in str((extra or {}).get("tags") or "")


def _same_side(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """두 액션이 같은 팀인가. 한쪽이라도 팀이 비어 있으면(옛 행) 같다고 본다 —
    모르는 것을 근거로 연결을 끊으면 멀쩡한 어시스트가 조용히 점수를 잃는다."""
    x = str(a.get("teamSide") or "").strip().lower()
    y = str(b.get("teamSide") or "").strip().lower()
    return not x or not y or x == y


def _later_shots(shot_rows: list[dict[str, Any]], action: dict[str, Any]) -> list[dict[str, Any]]:
    """그 액션 **뒤**에 오는 **같은 팀**의 슈팅, seq 순.

    팀을 가리는 이유: 클립에는 두 팀의 액션이 섞여 있다. 안 가리면 우리 패스 뒤에
    턴오버가 나서 **상대가** 슛한 것만으로 그 패스가 '득점 연결' 로 승격되고,
    상대 슛의 xG 로 채점된다 — 실측으로 91점짜리 전진 패스가 상대의 xG 0.30 슛 때문에
    94점이 됐다. 우리 선수가 한 일과 아무 상관이 없는 값이다.
    """
    seq = float(action.get("seq") or 0)
    rows = [s for s in shot_rows if float(s.get("seq") or 0) > seq and _same_side(s, action)]
    return sorted(rows, key=lambda s: float(s.get("seq") or 0))


def _linked_shot_xg(shot_rows: list[dict[str, Any]], action: dict[str, Any]) -> float | None:
    """그 액션 뒤 첫 슈팅(같은 팀)의 xG. xG 가 없는 슛은 건너뛴다."""
    for s in _later_shots(shot_rows, action):
        xg = float(s.get("xg") or 0)
        if xg > 0:
            return xg
    return None


def classify_action_code(
    action: dict[str, Any], *, linked_shot_xg: float | None = None
) -> str | None:
    """24개 표준 액션 코드(G1~S14) v0 판정 — 노션 'xFP 24개 액션 정의' 기준.

    1차 로직(2026-07-28 합의): 가장 높은 지표를 받은 기대효과로 군을 정한다 —
    슈팅류는 G1, 그 외에는 EPV vs PC 큰 쪽(Progression/Possession).
    진영(OWN/OPP)은 공격방향 정규화 좌표 x>52.5 기준, 좌표 없으면 OPP 가정.
    패스/크로스 뒤에 같은 클립에서 슈팅이 이어지면 득점 연결(G2/G3).
    정밀 판정(Direct/Indirect 인과·credit)은 정식 산식 이식 때 개정한다.

    '큰 쪽' 을 무엇으로 재나 (2026-08-13 개정): 원값(`epv >= pc`)이 아니라 **두 축의
    최종 점수**를 비교한다(xfp_score.prefer_progression). 원값 비교는 단위가 5배
    다른 두 값을 맞대던 것이라, ΔPC 가 중앙값만 넘으면 전진이 무조건 탈락했다 —
    근거와 실측은 xfp_score.py 의 `axis_scores` 위 주석에 있다.
    """
    name = str(action.get("action") or "")
    x = action.get("x")
    opp = (float(x) > 52.5) if isinstance(x, (int, float)) else True

    def progression_wins(prog_code: str, poss_code: str) -> bool:
        return prefer_progression(action, progression_code=prog_code, possession_code=poss_code)

    def link_wins(link_code: str, axis_code: str, prog_code: str, poss_code: str) -> str:
        """득점 연결 승격이 점수를 **깎지 못하게** — 세 축 중 높은 쪽 코드.

        승격은 원시값을 ΔEPV 에서 '받은 지점 xG'(태그) 또는 '뒤따른 슛의 xG × 0.7'
        (연결 슛 폴백)로 갈아끼운다.
        그래서 뒤에 약한 슛 하나만 있으면, 그 슛과 인과가 거의 없는 롱패스까지 그
        슛의 낮은 xG 로 채점됐다 — 자기 진영에서 상대 박스 앞까지 65m 를 보낸 패스가
        전진 축으론 91점인데, 뒤에 xG 0.01 짜리 중거리 슛이 있으면 **51점**이 됐다.
        `axis_scores` 위 주석이 원값 비교를 버린 것과 같은 결함이다: 코드가 채점
        재료를 정하는 구조에서, 한 축을 고르면 나머지 축의 측정이 통째로 버려진다.

        그래서 여기서도 **최종 점수의 max** 를 쓴다. 연결 축이 이기면 G2/G3 로 남고,
        아니면 원래의 전진/소유 코드로 돌아간다. 하방을 새로 깔지는 않는다 —
        PASS_SCORE_BANDS 주석이 "약한 신호에 하방을 깔면 먼 패스가
        과대평가된다" 고 한 판단은 그대로 유효하고, 여기서 바뀌는 건 '측정이 사라지지
        않는다' 뿐이다.

        어시스트·키패스에도 같이 건다. 연결 축은 **받은 지점**의 가치만 보므로, 패서가
        볼을 얼마나 옮겼는지(ΔEPV)는 아예 안 들어간다 — 자기 진영에서 박스 앞까지
        보내 준 패스나 박스 옆에서 툭 내준 패스나, 받은 자리가 같으면 같은 점수다.
        밴드(74~95 · 70~92)가 하방을 깔아 주지만 **상방은 오히려 막는다**: 전진 축으로
        91점인 패스가 받은 지점이 애매하다는 이유로 77점이 될 수 있다. 두 축을 맞대면
        둘 중 잘한 쪽이 남는다. 밴드 하한은 그대로 지켜진다 — 축이 이기려면 하한보다
        높아야 하므로, 이기든 지든 최종 점수가 하한 아래로 내려가지 않는다.
        """
        link = link_credit_score(action, code=link_code, linked_shot_xg=linked_shot_xg)
        if link is None:
            return axis_code
        prog, poss = axis_scores(action, progression_code=prog_code, possession_code=poss_code)
        axis = prog if axis_code == prog_code else poss
        if axis is None:
            return link_code
        return link_code if link >= axis else axis_code

    if name in _SHOT_ACTIONS:
        return "G1"
    if name in _PASS_ACTIONS:
        prog_code, poss_code = ("P1", "S1") if not opp else ("P2", "S2")
        axis_code = prog_code if progression_wins(prog_code, poss_code) else poss_code
        # 득점 연결 축은 **어시스트·키패스 태그가 있을 때만** 본다(xfp_score.chance_tag).
        # 태그가 없으면 전진/소유만으로 잰다. 씬이 잘려 뒤 슈팅이 같은 클립에 없어도
        # 태그만 있으면 연결이고, 반대로 뒤에 슛이 있어도 태그가 없으면 연결이 아니다.
        # 연결 축으로만 잰다는 뜻은 아니다 — 전진/소유와 맞대 높은 쪽을 쓴다(link_wins).
        if chance_tag(action):
            return link_wins("G2", axis_code, prog_code, poss_code)
        return axis_code
    if name == "Cross":
        # 크로스는 소유 축이 없다(24코드에 짝이 없다) — 전진(P3)과만 맞댄다.
        # 어시스트 크로스는 이름이 "Cross" 로 남으므로 chance_tag 가 태그를 본다.
        return link_wins("G3", "P3", "P3", "S2") if chance_tag(action) else "P3"
    if name in ("Dribble", "Breakthrough"):
        prog_code, poss_code = ("P4", "S3") if not opp else ("P5", "S4")
        return prog_code if progression_wins(prog_code, poss_code) else poss_code
    if name == "Penetration":
        return "P6"
    if name in _DEFENSE_ACTIONS:
        return "S5" if not opp else "S7"
    if name == "Press":
        return "S9"
    # 골키퍼 — 코드가 없어 점수가 통째로 빠져 있던 액션들이다.
    # 세이브는 xGOT(goal 곡선), 캐칭·펀칭은 킥 위치 위협×회수계수(gk_claim 전용 곡선).
    if name == "Save":
        return SAVE_CODE
    if name in ("Catching", "Punching"):
        return GK_CLAIM_CODE
    if name == "Duel":
        return "S11" if not opp else "S12"
    # 파울 유도 — 얻어낸 지점의 EPV 레벨로 잰다(BEFOULED_CODE 주석). 진영과 무관하게
    # 같은 코드다. 위치는 점수(그 지점 EPV)에만 반영되지 코드를 가르지 않는다.
    if name == "Be Fouled":
        return BEFOULED_CODE
    return None


def annotate_action_codes(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """직렬화된 DB 액션 목록에 actionCode·xfpScore 를 제자리 주석 — 콘솔 결과 탭 검수용.

    재전송 페이로드와 같은 규칙(좌표는 extra 승격, 뒤 슈팅 연결 시 G2/G3)으로 계산하고,
    정본 v0.1 Action xFP 채점(장면 규칙·유효 Effect Action 만 점수)까지 동일하게 돌린다 —
    콘솔에서 보는 점수 = 앱으로 나가는 점수.
    """
    shot_rows = [a for a in actions if str(a.get("action") or "") in _SHOT_ACTIONS]
    for a in actions:
        ex = a.get("extra") or {}
        if a.get("x") is None and ex.get("x") is not None:
            a["x"] = ex.get("x")
            a["y"] = ex.get("y")
        if a.get("groupIndex") is None and ex.get("groupIndex") is not None:
            a["groupIndex"] = ex["groupIndex"]
        if _is_failed_action(str(a.get("action") or ""), ex):
            a["failed"] = True
        code = classify_action_code(
            a,
            linked_shot_xg=_linked_shot_xg(shot_rows, a),
        )
        if code:
            a["actionCode"] = code
    score_clip_actions(actions)
    return actions


def clip_team_fallback_view(clip_team: str | None, our_side: str, team_labels: dict[str, str]) -> dict[str, Any] | None:
    """씬이 매칭되지 않은 클립도 태깅 팀 귀속만은 전달한다."""
    if clip_team not in ("home", "away"):
        return None
    return {
        "source": "clip-tag",
        "highlightTeam": "OURS" if clip_team == our_side else "OPPONENT",
        "teamSide": clip_team,
        "teamLabel": team_labels.get(clip_team) or None,
    }


def clip_highlight_team(team_side: Any, our_side: Any) -> str | None:
    """클립 최상위 highlightTeam — 클립 팀이 신청 팀 사이드면 "OURS", 반대면 "OPPONENT", 모르면 None.

    하이라이트만·xFP 둘 다 싣는다(계약 연결성/33 §1). 앱이 xFP 없는 클립 제목을
    'N번 클립 · 상대 골' 로 가르는 데 쓴다. teamView.highlightTeam 은 그대로 둔다.
    """
    side = str(team_side or "").strip().lower()
    ours = str(our_side or "").strip().lower()
    if side not in ("home", "away") or ours not in ("home", "away"):
        return None
    return "OURS" if side == ours else "OPPONENT"


def enrich_result_payload(
    payload: dict[str, Any],
    saved_log: Any,
    *,
    our_side: str,
    lineup: list[dict[str, Any]],
    clip_teams: dict[str, str | None] | None = None,
    video_order: dict[str, int] | None = None,
    opponent_lineup: list[dict[str, Any]] | None = None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """결과 콜백 payload 의 clips[] 에 FPA 분석 필드를 채운다(제자리 수정).

    클립은 (영상 순서, startTime) 오름차순, 씬은 SceneIndex 오름차순으로 1:1 매칭.
    영상별 타임라인이 각자 0부터라 다중 영상 신청은 video_order(매니페스트 videos[]
    순서) 없이는 전역 순서가 어긋난다. 미지정이면 startTime 만으로 정렬(영상 1개와 동일).
    반환: (경고 목록, DB 기록용 클립별 액션 레코드
           [{clip_key, fpa_match_id, scene_index, actions}]).
    """
    warnings: list[str] = []
    records: list[dict[str, Any]] = []
    clip_teams = clip_teams or {}
    our_side = (our_side or "home").strip().lower()
    team_labels = {"home": saved_log.teamid_h or "", "away": saved_log.teamid_a or ""}

    scenes = load_scenes(list(saved_log.rows or []))
    clips = payload.get("clips") or []
    vorder = video_order or {}
    ordered = sorted(
        clips,
        key=lambda c: (
            vorder.get(str(c.get("sourceVideoId") or ""), 0),
            float(c.get("startTime") or 0),
        ),
    )

    if not scenes:
        warnings.append(f"FPA 매치 {saved_log.match_id} 에 저장된 씬이 없습니다.")
    elif len(ordered) != len(scenes):
        warnings.append(
            f"클립 {len(ordered)}개 ↔ FPA 씬 {len(scenes)}개 — 앞에서부터 순서대로 매칭했습니다."
        )

    matched = {id(c) for c, _ in zip(ordered, scenes)}
    for clip, scene in zip(ordered, scenes):
        clip_key = str(clip.get("clipKey") or clip.get("fpcClipId") or "")
        main_action, team_view, involved, action_rows = build_clip_analysis(
            scene,
            clip_team=clip_teams.get(clip_key),
            our_side=our_side,
            team_labels=team_labels,
            lineup=lineup,
            fpa_match_id=str(saved_log.match_id),
            opponent_lineup=opponent_lineup,
            clip_key=clip_key,
        )
        if main_action and not clip.get("mainAction"):
            clip["mainAction"] = main_action
        clip["teamView"] = team_view
        if involved:
            clip["involvedPlayers"] = involved
        records.append({
            "clip_key": clip_key,
            "fpa_match_id": str(saved_log.match_id),
            "scene_index": scene.index,
            "actions": action_rows,
        })

    # 씬이 안 붙은 클립: 태깅 팀 귀속만이라도 페이로드에 남긴다.
    for clip in ordered:
        if id(clip) in matched:
            continue
        clip_key = str(clip.get("clipKey") or clip.get("fpcClipId") or "")
        fallback = clip_team_fallback_view(clip_teams.get(clip_key), our_side, team_labels)
        if fallback and not clip.get("teamView"):
            clip["teamView"] = fallback

    return warnings, records
