"""라인업이 모자라면 '팀원 N' 으로 채운다 (2026-12-02).

Run: python -m unittest discover -s apps/api/tests -p test_fineplay_lineup_fill.py -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import fineplay_fpa as fpa  # noqa: E402
from app import fineplay_import  # noqa: E402
from app import fineplay_lineup_fill as fill  # noqa: E402


def _starter(jersey, name, pid="1", slot="player_1_0"):
    return {"playerId": pid, "name": name, "jerseyNumber": jersey, "positionSlot": slot}


class PlanMemberFillTest(unittest.TestCase):
    def test_fills_up_to_eleven_with_unused_numbers(self):
        lineup = [_starter(1, "골키퍼", "10", "gk"), _starter(2, "둘", "11"), _starter(4, "넷", "12"),
                  {"playerId": "13", "name": "교체", "jerseyNumber": 3, "isSubstitute": True, "positionSlot": "SUB"}]
        added = fill.plan_member_fill(lineup, "4-3-3")
        self.assertEqual(len(added), 8)  # 선발 3명 → 11명
        self.assertEqual([a["name"] for a in added][:3], ["팀원 1", "팀원 2", "팀원 3"])
        # 1·2·4(선발)와 3(교체)은 쓰는 번호 — 5부터
        self.assertEqual([a["jerseyNumber"] for a in added][:3], ["5", "6", "7"])
        self.assertTrue(all(not a["isSubstitute"] and a["manualAdded"] and a["memberFill"] for a in added))
        self.assertTrue(all("playerId" not in a for a in added))

    def test_idempotent(self):
        lineup = [_starter(9, "구")]
        first = fill.plan_member_fill(lineup, "4-4-2")
        self.assertEqual(len(first), 10)
        self.assertEqual(fill.plan_member_fill(lineup + first, "4-4-2"), [])

    def test_full_lineup_untouched(self):
        lineup = [_starter(n, f"선수{n}", str(100 + n)) for n in range(1, 12)]
        self.assertEqual(fill.plan_member_fill(lineup, "4-3-3"), [])

    def test_empty_lineup_gets_eleven(self):
        added = fill.plan_member_fill([], "")
        self.assertEqual(len(added), 11)
        self.assertEqual(added[-1]["name"], "팀원 11")

    def test_names_continue_after_existing_members(self):
        lineup = [_starter(1, "골키퍼"), {"jerseyNumber": "2", "name": "팀원 2", "memberFill": True}]
        added = fill.plan_member_fill(lineup, "4-3-3")
        self.assertEqual(added[0]["name"], "팀원 3")

    def test_starter_target_from_formation(self):
        self.assertEqual(fill.starter_target("4-2-3-1"), 11)
        self.assertEqual(fill.starter_target("1-2-1"), 5)
        self.assertEqual(fill.starter_target("c0_1"), 11)
        self.assertEqual(fill.starter_target(None), 11)

    def test_members_go_unmatched_to_fineplay(self):
        """전송 매칭: 등번호로 '팀원' 항목을 찾지만 playerId 가 없어 회원에 붙지 않는다."""
        lineup = [_starter(7, "김선수", "101")]
        lineup += fill.plan_member_fill(lineup, "4-3-3")
        member = next(e for e in lineup if e.get("memberFill"))
        actions = [{"seq": 1, "action": "Pass", "teamSide": "home", "jersey": member["jerseyNumber"]},
                   {"seq": 2, "action": "Pass", "teamSide": "home", "jersey": "7"}]
        out = fpa.rematch_action_players(actions, our_side="home", lineup=lineup)
        self.assertIsNone(out[0]["playerId"])
        self.assertIsNone(out[0]["userId"])
        self.assertEqual(out[0]["jersey"], member["jerseyNumber"])
        self.assertEqual(out[1]["playerId"], "101")

    def test_kept_when_manifest_refreshed(self):
        """매니페스트를 다시 받아도 새 라인업에 없는 등번호의 '팀원' 은 남는다."""
        old = [_starter(7, "김선수", "101")]
        old += fill.plan_member_fill(old, "4-3-3")
        merged, kept = fineplay_import.keep_manual_players(old, [_starter(7, "김선수", "101")])
        self.assertEqual(len(kept), 10)
        self.assertEqual(len(merged), 11)


if __name__ == "__main__":
    unittest.main()
