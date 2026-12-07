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
        # 12-07 D5: 팀원 N 은 100+N — 진짜 번호(0~99)와 겹치지 않는다
        self.assertEqual([a["jerseyNumber"] for a in added][:3], ["101", "102", "103"])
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

    def test_numberless_slots_become_members_in_place(self):
        """앱이 빈자리를 '정보 없는 선수'(isUnknown, 번호 없음)로 채워 11명으로 보낸다 — 그 자리를 팀원으로."""
        slots = ["gk"] + [f"player_{i}" for i in range(1, 11)]
        lineup = [_starter(10, "본인", "77", "player_5")]
        lineup += [{"playerId": None, "name": "정보 없는 선수", "jerseyNumber": None, "positionSlot": s,
                    "isUnknown": True, "gridX": 1, "gridY": 2} for s in slots if s != "player_5"]
        new, added = fill.apply_member_fill(lineup, "4-3-3")
        self.assertEqual(len(new), 11)            # 자리 수 그대로 — 끝에 더 붙이지 않는다
        self.assertEqual(len(added), 10)
        self.assertEqual(new[0]["name"], "본인")
        self.assertEqual(new[1]["name"], "팀원 1")
        self.assertEqual(new[1]["jerseyNumber"], "101")
        self.assertEqual(new[1]["positionSlot"], "gk")  # 자리 유지 → before 미리 배치
        self.assertEqual(new[1]["gridX"], 1)
        self.assertNotIn("isUnknown", new[1])
        self.assertEqual(new[-1]["jerseyNumber"], "110")
        # 두 번째 호출은 아무것도 안 바꾼다
        again, added2 = fill.apply_member_fill(new, "4-3-3")
        self.assertEqual(added2, [])
        self.assertEqual(again, new)

    def test_member_without_number_kept(self):
        """회원인데 번호만 없는 선수는 누군지 아는 사람 — 팀원으로 바꾸지 않는다."""
        lineup = [{"playerId": "55", "name": "회원", "jerseyNumber": None, "positionSlot": "gk"}]
        new, added = fill.apply_member_fill(lineup, "4-3-3")
        self.assertEqual(new[0]["name"], "회원")
        self.assertEqual(len(added), 10)

    def test_skips_real_numbers_at_or_above_100(self):
        lineup = [_starter(101, "백일번", "9")]
        added = fill.plan_member_fill(lineup, "4-3-3")
        self.assertEqual(added[0]["name"], "팀원 1")
        self.assertEqual(added[0]["jerseyNumber"], "102")
        self.assertNotIn("101", [a["jerseyNumber"] for a in added])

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
