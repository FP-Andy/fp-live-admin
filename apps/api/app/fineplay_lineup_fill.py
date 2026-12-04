"""라인업이 모자라면 '팀원 N' 으로 채운다 (2026-12-02 앱 회의 결정, 이름은 승준 12-02 결정).

신청 팀의 선발이 정원(11명)보다 적게 오면 모자란 만큼 '팀원 1', '팀원 2' … 를 넣는다.
등번호는 그 팀이 안 쓰는 번호 중 작은 것부터 고른다.

왜 서버(잡 매니페스트)에 넣나 — dual 태깅은 등번호로 선수를 가린다. 브라우저에만 두면
클립마다, 작업자마다 '팀원 1' 의 번호가 달라진다. 잡 하나를 모든 클립이 같이 쓰므로
(HighlightClip.job_id) 매니페스트 라인업에 넣으면 어디서 열어도 같은 번호가 보인다.
명단 탭 "선수 추가"(`POST /api/fpa/matches/{id}/fineplay-lineup/player`)가 쓰는 자리와 같다.

FinePlay 로 보낼 때 — 이 선수들은 playerId 가 없다. 전송 매칭(fineplay_fpa._find_lineup_player)
은 등번호로 이 항목을 찾지만 playerId 가 비어 있어 실제 회원에 붙지 않고, 액션 행에는
등번호만 남는다. 백엔드는 그것을 '미매칭(등번호)' 으로 저장한다.

manualAdded=True 를 같이 단다 — 매니페스트를 다시 받아도(fineplay_import.keep_manual_players)
새 라인업에 없는 등번호면 남는다. memberFill=True 는 이 함수가 넣은 것이라는 표시다.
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


def _jersey(entry: dict[str, Any]) -> str:
    return str(entry.get("jerseyNumber") or "").strip()


def plan_member_fill(lineup: list[Any] | None, formation: str | None = None) -> list[dict[str, Any]]:
    """넣을 '팀원 N' 항목들. 모자라지 않으면 빈 목록 — 여러 번 불러도 한 번만 채워진다."""
    entries = [e for e in (lineup or []) if isinstance(e, dict)]
    need = starter_target(formation) - sum(1 for e in entries if is_starter(e))
    if need <= 0:
        return []
    used = {_jersey(e) for e in entries} - {""}
    # 이미 넣은 '팀원 N' 다음 번호부터 — 사람이 하나를 지웠어도 이름이 겹치지 않게.
    taken_numbers = [
        int(m.group(1))
        for e in entries
        if (m := _MEMBER_NAME.match(str(e.get("name") or "").strip()))
    ]
    next_number = max(taken_numbers, default=0) + 1
    added: list[dict[str, Any]] = []
    candidate = 1
    while len(added) < need and candidate <= 99:
        if str(candidate) not in used:
            added.append({
                "jerseyNumber": str(candidate),
                "name": f"{MEMBER_NAME_PREFIX} {next_number}",
                "isSubstitute": False,
                "manualAdded": True,
                "memberFill": True,
            })
            used.add(str(candidate))
            next_number += 1
        candidate += 1
    return added
