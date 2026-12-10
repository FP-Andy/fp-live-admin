"""번호 모르는 선발 자리를 '팀원 N' 으로 채운다 (2026-12-02 앱 회의, 12-07 승준 결정 D5).

설계: 볼트 `연결성/32_임시번호_확인필요_선수표시_설계` §3·§4-2.

신청 팀 선발 중 **등번호가 없는 자리**(앱이 빈자리를 '정보 없는 선수' isUnknown 으로 채워 보낸다)는
그 자리(positionSlot) 그대로 '팀원 1', '팀원 2' … 로 바꾸고, 선발 수가 정원보다 적으면 모자란 만큼 더 넣는다.

등번호는 **100+N**(팀원 1 → 101). 실제 등번호는 0~99 라(12-07 운영 실측, 99 초과 0건) 진짜 번호와
겹치지 않는다 — 분석가는 번호를 모르는 동안 `103ss7` 처럼 찍고, 영상에서 번호를 알아보면 그 번호로 찍는다.
라인업에 100 이상 번호가 이미 있으면 그 번호는 건너뛴다.

왜 바꾸나(12-07) — 예전에는 선발 '수'만 셌다. 앱이 빈자리를 번호 없는 '정보 없는 선수'로 채워
11명으로 보내므로 수는 늘 11이었고, 그 자리는 명단 탭·before 미리 배치에서 빠졌다(번호가 없어서).
자리를 살려 101~ 로 바꾸면 포메이션대로 점이 미리 깔린다.

왜 서버(잡 매니페스트)에 넣나 — dual 태깅은 등번호로 선수를 가린다. 브라우저에만 두면
클립마다, 작업자마다 '팀원 1' 의 번호가 달라진다. 잡 하나를 모든 클립이 같이 쓰므로
(HighlightClip.job_id) 매니페스트 라인업에 넣으면 어디서 열어도 같은 번호가 보인다.

FinePlay 로 보낼 때 — 이 선수들은 playerId 가 없다. 100번대·'팀원 N' 이름은 FinePlay 로 보내지 않는다(§4-3) —
전송 조립(fineplay_fpa.analysis_from_actions)이 번호·이름을 빼고 unknownRef 로 보낸다(계약 연결성/33 §1).

manualAdded=True 를 같이 단다 — 매니페스트를 다시 받아도(fineplay_import.keep_manual_players)
새 라인업에 없는 등번호면 남는다. memberFill=True 는 이 함수가 넣은 것이라는 표시다.
회원(playerId 있음)인데 번호만 없는 선수는 바꾸지 않는다 — 누군지 아는 사람이다.

이름만 적고 번호를 비운 선수(12-09 승준 결정 D7) — 신청자가 적은 이름은 누군지 아는 단서라 **이름을 남긴다**.
그 자리에 임시 번호(100+N)·memberFill 만 붙이고 나머지(이름·자리)는 신청 원본 그대로 둔다.
'팀원 N' 이름은 이름도 번호도 없는 빈자리('정보 없는 선수' isUnknown·빈 칸)에만 쓴다.
번호는 '팀원 N' 을 먼저 매기고(팀원 1 ↔ 101 이 어긋나지 않게) 이름 있는 선수는 그 뒤 빈 번호를 받는다.
manualAdded 는 달지 않는다 — 신청에 원래 있던 선수라, 매니페스트를 다시 받으면 새 라인업의 그 선수로 바뀌고
열 때 다시 번호가 붙는다(달면 번호 없는 원본과 번호 붙은 사본이 둘 다 남는다).
전송 때 100번대 번호를 빼는 것은 같다(번호 모르는 행위자로 보냄).

회원인데 번호만 없는 선수(12-10 승준 — 12월 묶음) — 누군지 아는 사람이라 '번호 모르는 선수'가 아니다.
번호가 없으면 태깅 명단(_fineplay_lineup_sides)·미리 배치에서 빠져 분석가가 영상 번호로만 찍게 되고,
그 기록이 회원에게 붙지 않았다. 그래서 **200+N**(201~) 번호를 붙여 명단에 보이게 한다(선발·교체 모두,
이름·playerId·자리는 그대로, `numberFill: true`). 100번대와 띄운 이유: 100번대는 전송 때 '번호 모르는
선수'로 바뀌고, 이 선수는 **그 회원**으로 보내야 한다. 전송 때 200번대 번호만 뗀다(is_known_member_number)
— 액션·관여 선수는 playerId 로 그 회원에게 붙고, 장면 점·제목에는 번호가 나가지 않는다(D3 가짜 번호 금지).
"""

from __future__ import annotations

import re
from typing import Any

MEMBER_NAME_PREFIX = "팀원"
DEFAULT_STARTERS = 11
_MEMBER_NAME = re.compile(rf"^{MEMBER_NAME_PREFIX}\s*(\d+)$")


def is_starter(entry: dict[str, Any]) -> bool:
    if entry.get("isSubstitute"):
        return False
    return str(entry.get("positionSlot") or "").strip().upper() != "SUB"


def starter_target(formation: str | None) -> int:
    """선발 정원. 앱 포메이션('4-3-3' 등)이면 숫자 합 + 골키퍼, 못 읽으면 11.

    앱이 지금 쓰는 포메이션은 전부 11명이지만, 커스텀·다른 인원 포메이션이 오면 그 수를 따른다
    (5~11명일 때만 — 그 밖의 값은 잘못 읽은 것으로 보고 11)."""
    parts = re.findall(r"\d+", str(formation or ""))
    if len(parts) >= 2:
        total = sum(int(p) for p in parts) + 1
        if 5 <= total <= 11:
            return total
    return DEFAULT_STARTERS


MEMBER_NUMBER_BASE = 100
KNOWN_MEMBER_NUMBER_BASE = 200
KNOWN_MEMBER_NUMBER_MAX = 299


def is_known_member_number(jersey: Any) -> bool:
    """FPC 안에서만 쓰는 '번호 없는 회원' 번호(201~)인가 — FinePlay 로 보낼 때 뗀다. 진짜 번호는 0~99."""
    text = str(jersey or "").strip()
    return text.isdigit() and KNOWN_MEMBER_NUMBER_BASE <= int(text) <= KNOWN_MEMBER_NUMBER_MAX


def _is_numberless_member(entry: dict[str, Any]) -> bool:
    """회원(playerId 있음)인데 번호가 없는 선수 — 선발·교체 모두."""
    return not _jersey(entry) and bool(str(entry.get("playerId") or "").strip())


def _jersey(entry: dict[str, Any]) -> str:
    return str(entry.get("jerseyNumber") or "").strip()


def _is_numberless_slot(entry: dict[str, Any]) -> bool:
    """번호도 회원도 없는 선발 자리 — 앱의 '정보 없는 선수'(isUnknown), 빈 칸, 이름만 적은 선수."""
    return is_starter(entry) and not _jersey(entry) and not str(entry.get("playerId") or "").strip()


def _given_name(entry: dict[str, Any]) -> str:
    """신청자가 적은 이름. '정보 없는 선수'(isUnknown)·빈 이름·'팀원 N' 꼴이면 빈 문자열(D7)."""
    if entry.get("isUnknown"):
        return ""
    name = str(entry.get("name") or "").strip()
    if not name or _MEMBER_NAME.match(name):
        return ""
    return name


def member_number(n: int) -> int:
    return MEMBER_NUMBER_BASE + n


def apply_member_fill(lineup: list[Any] | None, formation: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(새 라인업, 이번에 넣은 '팀원' 항목들). 바꿀 게 없으면 넣은 항목이 빈 목록 — 여러 번 불러도 한 번만.

    번호 없는 선발 자리는 **그 자리에서** 팀원으로 바꾸고(positionSlot·gridX·gridY 유지),
    그래도 선발이 정원보다 적으면 끝에 더 붙인다."""
    entries = [dict(e) for e in (lineup or []) if isinstance(e, dict)]
    used = {_jersey(e) for e in entries} - {""}
    taken_numbers = [
        int(m.group(1))
        for e in entries
        if (m := _MEMBER_NAME.match(str(e.get("name") or "").strip()))
    ]
    state = {"next": max(taken_numbers, default=0) + 1}
    added: list[dict[str, Any]] = []

    def make(base: dict[str, Any] | None = None) -> dict[str, Any] | None:
        n = state["next"]
        number = member_number(n)
        while str(number) in used and number < 1000:
            number += 1
        if number >= 1000:
            return None
        state["next"] = n + 1
        used.add(str(number))
        member = {k: v for k, v in (base or {}).items() if k in ("positionSlot", "gridX", "gridY")}
        member.update({
            "jerseyNumber": str(number),
            "name": f"{MEMBER_NAME_PREFIX} {n}",
            "isSubstitute": False,
            "manualAdded": True,
            "memberFill": True,
        })
        added.append(member)
        return member

    def next_free_number() -> int | None:
        number = MEMBER_NUMBER_BASE + 1
        while str(number) in used and number < 1000:
            number += 1
        if number >= 1000:
            return None
        used.add(str(number))
        return number

    out: list[dict[str, Any]] = []
    named_slots: list[int] = []
    for e in entries:
        if _is_numberless_slot(e):
            if _given_name(e):
                named_slots.append(len(out))  # D7: 번호는 '팀원 N' 다 매긴 뒤에
                out.append(e)
                continue
            member = make(e)
            out.append(member if member else e)
        else:
            out.append(e)
    need = starter_target(formation) - sum(1 for e in out if is_starter(e))
    while need > 0:
        member = make()
        if not member:
            break
        out.append(member)
        need -= 1
    for index in named_slots:
        number = next_free_number()
        if number is None:
            break
        named = {k: v for k, v in out[index].items() if k != "isUnknown"}
        named.update({"jerseyNumber": str(number), "isSubstitute": False, "memberFill": True})
        out[index] = named
        added.append(named)
    # 번호 없는 회원 — 201~(위 '팀원'·이름만 선수 번호와 범위가 달라 서로 밀지 않는다)
    known = KNOWN_MEMBER_NUMBER_BASE + 1
    for index, e in enumerate(out):
        if not _is_numberless_member(e):
            continue
        while str(known) in used and known <= KNOWN_MEMBER_NUMBER_MAX:
            known += 1
        if known > KNOWN_MEMBER_NUMBER_MAX:
            break
        used.add(str(known))
        member = {**e, "jerseyNumber": str(known), "numberFill": True}
        out[index] = member
        added.append(member)
    return out, added


def plan_member_fill(lineup: list[Any] | None, formation: str | None = None) -> list[dict[str, Any]]:
    """넣을 '팀원 N' 항목들(호환용). 저장은 apply_member_fill 의 새 라인업으로 한다."""
    return apply_member_fill(lineup, formation)[1]
