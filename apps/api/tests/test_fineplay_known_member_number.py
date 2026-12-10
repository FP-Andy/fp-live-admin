"""회원인데 라커룸 번호가 없는 선수(12-10 승준, 12월 묶음) — 분석가에겐 같은 100번대, 보낼 때는 그 회원으로.

- 채우기: playerId 있고 번호 없는 선수(선발·교체) → 다음 빈 100번대, numberFill, 이름·playerId·자리 그대로.
- 전송: 그 번호로 찍은 액션은 playerId 로 그 회원에게 붙는다(번호 모르는 선수 아님 — unknownRef 없음).
  그 번호는 액션·받는 사람·관여 번호·대표 번호·관여 선수 번호·장면 점·캡션 어디에도 나가지 않는다.

Run: PYTHONPATH=apps/api python -m unittest discover -s apps/api/tests -p 'test_fineplay_known_member_number.py'
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import fineplay_lineup_fill as fill  # noqa: E402
from app.fineplay_fpa import (  # noqa: E402
    FpaScene, analysis_from_actions, enrich_result_payload, hide_unknown_scene_players, is_known_member_number,
    is_temp_jersey, scene_action_rows, temp_jerseys_of,
)
from app.scene_motion import attach_scene_motions  # noqa: E402


def _dot(number, x, y):
    return {"meter_x": x, "meter_y": y, "teamSide": "home", "team": "ally", "number": number}


def _row(i, player, action, *, receiver="", tags="", state=""):
    return {"SceneIndex": "1", "SceneActionIndex": str(i), "Player": player, "Action": action,
            "Receiver": receiver, "Tags": tags, "Team": "home", "SceneState": state, "Coord": "Pos(80.0, 34.0)"}


class FillTest(unittest.TestCase):
    def test_member_without_number_gets_next_100_range(self):
        lineup = [{"playerId": "55", "name": "회원", "jerseyNumber": None, "positionSlot": "gk"},
                  {"playerId": "57", "name": "교체회원", "jerseyNumber": None, "positionSlot": "SUB", "isSubstitute": True},
                  {"playerId": None, "name": "정보 없는 선수", "jerseyNumber": None, "positionSlot": "player_1", "isUnknown": True}]
        new, added = fill.apply_member_fill(lineup, "1-2-1")
        member, sub = new[0], new[1]
        self.assertEqual((member["name"], member["playerId"], member["jerseyNumber"], member["positionSlot"]),
                         ("회원", "55", "105", "gk"))  # 팀원 1~4(101~104) 다음
        self.assertTrue(member["numberFill"])
        self.assertNotIn("memberFill", member)   # 번호 모르는 선수가 아니다
        self.assertEqual((sub["jerseyNumber"], sub["isSubstitute"]), ("106", True))
        self.assertEqual(new[2]["name"], "팀원 1")  # 빈자리는 그대로 '팀원 N'(101~)
        self.assertEqual(new[2]["jerseyNumber"], "101")
        self.assertIn(member, added)
        self.assertEqual(fill.apply_member_fill(new, "1-2-1")[1], [])  # 두 번째는 그대로

    def test_server_tells_member_apart(self):
        lineup = [{"jerseyNumber": "101", "name": "팀원 1", "memberFill": True},
                  {"playerId": "77", "jerseyNumber": "102", "name": "회원", "numberFill": True}]
        temp = temp_jerseys_of(lineup)
        self.assertTrue(is_temp_jersey("101", temp))
        self.assertFalse(is_temp_jersey("102", temp))      # 누군지 아는 회원
        self.assertTrue(is_known_member_number("102", temp))
        self.assertTrue(is_temp_jersey("105", temp))       # 라인업에 없는 100번대는 여전히 번호 모르는 선수
        self.assertFalse(is_known_member_number("101", temp))


LINEUP = [
    {"playerId": "55", "name": "홍길동", "jerseyNumber": "10"},
    {"playerId": "77", "name": "번호없는회원", "jerseyNumber": "102", "numberFill": True},
    {"jerseyNumber": "101", "name": "팀원 1", "memberFill": True, "manualAdded": True},
]


class SendTest(unittest.TestCase):
    def setUp(self):
        self.state = json.dumps({"beforeDots": [_dot("10", 50, 30), _dot("102", 70, 40), _dot("101", 30, 20)],
                                 "afterDots": [_dot("10", 55, 30), _dot("102", 90, 36), _dot("101", 32, 22)]})
        self.rows = [_row(1, "10", "Pass", receiver="102", state=self.state),
                     _row(2, "102", "Shot", tags="Goal", state=self.state)]

    def _assert_no_fpc_number(self, payload):
        text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("102", text)
        self.assertNotIn("101", text)

    def test_actions_go_to_the_member_without_number(self):
        scene = FpaScene(index=1, rows=self.rows, primary_row=self.rows[-1])
        actions = scene_action_rows(scene, our_side="home", lineup=LINEUP)
        _m, view, involved = analysis_from_actions(
            actions, clip_team="home", our_side="home", team_labels={}, lineup=LINEUP, clip_key="c1")
        pass_row, shot_row = view["actions"]
        self.assertEqual(shot_row["playerId"], "77")
        self.assertEqual(shot_row["userId"], 77)
        self.assertEqual(shot_row["playerName"], "번호없는회원")
        self.assertNotIn("jersey", shot_row)
        self.assertNotIn("unknownRef", shot_row)
        self.assertNotIn("receiver", pass_row)
        self.assertNotIn("receiverUnknownRef", pass_row)
        self.assertNotIn("mainPlayerJersey", view)
        self.assertEqual(view["mainPlayerName"], "번호없는회원")
        self.assertEqual(view["displayActionLabel"], "패스 후 골")
        self.assertEqual(view["involvedJerseys"], ["10"])
        member = next(p for p in involved if p["playerId"] == "77")
        self.assertIsNone(member["playerView"]["jerseyNumber"])
        self._assert_no_fpc_number({"teamView": view, "involvedPlayers": involved})
        self.assertEqual(actions[1]["jersey"], "102")  # DB 원본(콘솔)은 그대로

    def test_first_send_scene_data_has_no_fpc_number(self):
        saved = SimpleNamespace(rows=self.rows, teamid_h="우리", teamid_a="상대", match_id="m-1")
        payload = {"clips": [{"clipKey": "fpc-1-001", "startTime": 0, "isGoal": True}]}
        _w, records = enrich_result_payload(payload, saved, our_side="home", lineup=LINEUP,
                                            clip_teams={"fpc-1-001": "home"})
        clip = payload["clips"][0]
        attach_scene_motions(records[0]["actions"], clip["teamView"]["actions"],
                             clip_key="fpc-1-001", storage=None, prefix="p")
        hide_unknown_scene_players(clip["teamView"]["actions"], records[0]["actions"],
                                   temp_jerseys=temp_jerseys_of(LINEUP))
        self.assertTrue(any(a.get("sceneData") for a in clip["teamView"]["actions"]))
        self._assert_no_fpc_number(clip)
        players = [p for a in clip["teamView"]["actions"] for p in (a.get("sceneData") or {}).get("players", [])]
        # 회원 점(70,40 → 90,36)은 '번호 모르는 선수'가 아니고, 팀원 1(101) 점만 unknown
        for action in clip["teamView"]["actions"]:
            scene = action.get("sceneData")
            if scene:
                self.assertEqual(sum(1 for p in scene["players"] if p.get("unknown")), 1)

    def test_db_resend_path(self):
        state = json.loads(self.state)
        actions = [
            {"seq": 1, "action": "Pass", "baseAction": "Pass", "actionLabel": "패스", "teamSide": "home",
             "jersey": "10", "playerId": "55", "playerName": "홍길동", "userId": 55,
             "extra": {"sceneState": state, "receiver": "102", "groupIndex": 1}},
            {"seq": 2, "action": "Goal", "baseAction": "Shot", "actionLabel": "골", "teamSide": "home",
             "jersey": "102", "playerId": "77", "playerName": "번호없는회원", "userId": 77,
             "extra": {"sceneState": state, "tags": "Goal", "groupIndex": 1, "isGroupMain": True}},
        ]
        attach_scene_motions(actions, None, clip_key="c-db", storage=None, prefix="p")
        _m, view, involved = analysis_from_actions(
            actions, clip_team="home", our_side="home", team_labels={}, clip_key="c-db",
            temp_jerseys=temp_jerseys_of(LINEUP))
        self._assert_no_fpc_number({"teamView": view, "involvedPlayers": involved})
        self.assertEqual(view["actions"][1]["playerId"], "77")


if __name__ == "__main__":
    unittest.main()
