"""번호 모르는 선수(FPC 임시 100번대 '팀원 N'·'? 확인필요')와 클립 highlightTeam — FinePlay 전송 계약.

계약: 볼트 `연결성/33_번호모르는선수_골제목_전송계약.md` §1, 설계 `연결성/32` D1~D6.

- 번호 모르는 행위자: jersey·playerId·userId·playerName 을 빼고 unknownRef("unknown:<clipKey>:<n>"),
  확인필요면 needsCheck, 100 미만 추측 번호는 guessJersey. 받는 사람 번호도 같은 규칙.
- 100번대 번호는 어디에도 안 남는다 — mainPlayerJersey/Name·displayActionLabel·involvedJerseys·
  involvedPlayers·sceneData.players[].number(→ unknown: true)·sceneData.caption.
- 클립 최상위 highlightTeam: 클립 팀 == 신청 팀 사이드면 OURS, 반대면 OPPONENT, 모르면 생략.

Run:
  PYTHONPATH=apps/api python -m unittest discover -s apps/api/tests -p 'test_fineplay_unknown_actor.py'
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.fineplay_fpa import (  # noqa: E402
    FpaScene,
    _actor_needs_check,
    analysis_from_actions,
    clip_highlight_team,
    enrich_result_payload,
    hide_unknown_scene_players,
    scene_action_rows,
)
from app.scene_motion import attach_scene_motions, build_scene_data, hide_unknown_players  # noqa: E402

LINEUP = [
    {"playerId": "55", "name": "홍길동", "jerseyNumber": "10"},
    {"playerId": "56", "name": "김철수", "jerseyNumber": "9"},
    # fineplay_lineup_fill 이 넣은 '팀원 3' — FPC 안에서만 쓰는 번호.
    {"jerseyNumber": "103", "name": "팀원 3", "memberFill": True, "manualAdded": True},
]


def _dot(number, x, y, *, side="home", needs_check=False):
    dot = {"meter_x": x, "meter_y": y, "teamSide": side, "team": "ally"}
    if number:
        dot["number"] = number
    if needs_check:
        dot["needsCheck"] = True
    return dot


def _state(before, after, primary=None):
    state = {"beforeDots": before, "afterDots": after}
    if primary is not None:
        state["primary"] = primary
    return json.dumps(state)


def _row(i, player, action, *, receiver="", tags="", state="", team="home"):
    return {
        "SceneIndex": "1", "SceneActionIndex": str(i), "Player": player, "Action": action,
        "Receiver": receiver, "Tags": tags, "Team": team, "SceneState": state,
        "Coord": "Pos(80.0, 34.0)",
    }


def _analyze(rows, *, clip_key="clip-1", lineup=LINEUP, hide_unknown=True):
    scene = FpaScene(index=1, rows=rows, primary_row=rows[-1])
    actions = scene_action_rows(scene, our_side="home", lineup=lineup)
    main_action, team_view, involved = analysis_from_actions(
        actions, clip_team="home", our_side="home", team_labels={"home": "우리", "away": "상대"},
        lineup=lineup, clip_key=clip_key, hide_unknown=hide_unknown,
    )
    return actions, team_view, involved


def _no_temp_anywhere(test, payload):
    text = json.dumps(payload, ensure_ascii=False)
    test.assertNotIn("103", text)
    test.assertNotIn("팀원", text)


class TempJerseyActorTest(unittest.TestCase):
    """`10s103` → `103ss10`(팀원 3 이 받아 슈팅) 같은 100번대 행위자."""

    def setUp(self):
        state = _state(
            [_dot("10", 50, 30), _dot("103", 70, 40)],
            [_dot("10", 55, 30), _dot("103", 90, 36)],
        )
        self.rows = [
            _row(1, "10", "Pass", receiver="103", state=state),
            _row(2, "103", "Shot", tags="Goal", receiver="", state=state),
        ]

    def rows_for_guess(self):
        state = _state([_dot("10", 50, 30), _dot("103", 70, 40)], [_dot("10", 55, 30), _dot("103", 90, 36)])
        return [_row(1, "10", "Pass", receiver="103", state=state)]

    def test_actor_fields_dropped_and_ref_added(self):
        actions, view, involved = _analyze(self.rows)
        pass_row, shot_row = view["actions"]
        for key in ("jersey", "playerId", "userId", "playerName"):
            self.assertNotIn(key, shot_row)
        self.assertEqual(shot_row["unknownRef"], "unknown:clip-1:1")
        self.assertNotIn("needsCheck", shot_row)
        self.assertNotIn("guessJersey", shot_row)
        # 받는 사람이 103 이면 받는 사람 번호도 빼고 같은 사람 ref 를 단다.
        self.assertNotIn("receiver", pass_row)
        self.assertEqual(pass_row["receiverUnknownRef"], "unknown:clip-1:1")
        # 아는 선수는 그대로다.
        self.assertEqual(pass_row["jersey"], "10")
        self.assertEqual(pass_row["playerId"], "55")
        # DB 기록용 원본 액션은 103 을 그대로 갖는다 — 콘솔·재전송이 쓴다.
        self.assertEqual(actions[1]["jersey"], "103")
        self.assertEqual(actions[1]["playerName"], "팀원 3")

    def test_main_player_label_and_involved_have_no_temp_number(self):
        _actions, view, involved = _analyze(self.rows)
        self.assertNotIn("mainPlayerJersey", view)   # 대표(골)가 번호 모르는 선수
        self.assertNotIn("mainPlayerName", view)
        self.assertEqual(view["displayActionLabel"], "패스 후 골")
        self.assertEqual(view["involvedJerseys"], ["10"])
        self.assertEqual([p["playerId"] for p in involved], ["55"])
        _no_temp_anywhere(self, {"teamView": view, "involvedPlayers": involved})

    def test_same_temp_number_same_ref_and_clip_key_scopes_it(self):
        state = _state([_dot("103", 60, 30), _dot("105", 70, 30)], [_dot("103", 62, 30), _dot("105", 72, 30)])
        rows = [
            _row(1, "103", "Pass", receiver="105", state=state),
            _row(2, "105", "Pass", receiver="103", state=state),
            _row(3, "103", "Shot", state=state),
        ]
        _a, view, _i = _analyze(rows, clip_key="fpc-9-002")
        refs = [(a.get("unknownRef"), a.get("receiverUnknownRef")) for a in view["actions"]]
        self.assertEqual(refs, [
            ("unknown:fpc-9-002:1", "unknown:fpc-9-002:2"),
            ("unknown:fpc-9-002:2", "unknown:fpc-9-002:1"),
            ("unknown:fpc-9-002:1", None),
        ])

    def test_any_100_range_is_temp_even_without_member_fill(self):
        lineup = [e for e in LINEUP if not e.get("memberFill")]
        _a, view, _i = _analyze(self.rows, lineup=lineup)
        self.assertEqual(view["actions"][1]["unknownRef"], "unknown:clip-1:1")
        self.assertNotIn("103", json.dumps(view))

    def test_competition_keeps_numbers(self):
        _a, view, _i = _analyze(self.rows, hide_unknown=False)
        self.assertEqual(view["actions"][1]["jersey"], "103")
        self.assertNotIn("unknownRef", json.dumps(view))


class NeedsCheckActorTest(unittest.TestCase):
    def test_guessed_number_is_kept_as_guess_only(self):
        # 분석가가 9번으로 찍고 '? 확인필요' — 9번 회원(김철수)에게 붙으면 안 된다(D1).
        state = _state([_dot("9", 60, 30, needs_check=True)], [_dot("9", 80, 34, needs_check=True)])
        rows = [_row(1, "9", "Shot", tags="On Target", state=state)]
        _a, view, involved = _analyze(rows)
        shot = view["actions"][0]
        self.assertTrue(shot["needsCheck"])
        self.assertEqual(shot["guessJersey"], "9")
        self.assertEqual(shot["unknownRef"], "unknown:clip-1:1")
        for key in ("jersey", "playerId", "userId", "playerName"):
            self.assertNotIn(key, shot)
        self.assertEqual(involved, [])
        self.assertNotIn("mainPlayerJersey", view)
        self.assertNotIn("involvedJerseys", view)
        self.assertEqual(view["displayActionLabel"], "유효 슈팅")
        self.assertNotIn("김철수", json.dumps(view, ensure_ascii=False))

    def test_needs_check_without_number(self):
        # 번호를 못 읽어 빈칸으로 찍고 그 점에 확인필요 — 번호 없는 점과 같은 팀 행이면 확인필요.
        state = _state([_dot("", 60, 30, needs_check=True)], [_dot("", 80, 34, needs_check=True)])
        row = _row(1, "", "Dribble", state=state)
        self.assertTrue(_actor_needs_check(row))
        # 압박은 팀 단위로 번호 없이 찍는다 — 확인필요로 보지 않는다.
        self.assertFalse(_actor_needs_check(_row(1, "", "Press", state=state)))
        # 상대 팀 행에는 우리 점의 표시가 붙지 않는다.
        self.assertFalse(_actor_needs_check(_row(1, "", "Dribble", state=state, team="away")))
        _a, view, _i = _analyze([row])
        dribble = view["actions"][0]
        self.assertTrue(dribble["needsCheck"])
        self.assertEqual(dribble["unknownRef"], "unknown:clip-1:1")
        self.assertNotIn("guessJersey", dribble)

    def test_other_team_flag_does_not_leak(self):
        # 상대 9번 점의 확인필요가 우리 9번 행에 붙지 않는다.
        state = _state([_dot("9", 60, 30), _dot("9", 62, 30, side="away", needs_check=True)],
                       [_dot("9", 70, 30), _dot("9", 64, 30, side="away", needs_check=True)])
        _a, view, involved = _analyze([_row(1, "9", "Shot", state=state)])
        self.assertEqual(view["actions"][0]["jersey"], "9")
        self.assertEqual([p["playerId"] for p in involved], ["56"])

    def test_receiver_needs_check(self):
        state = _state([_dot("10", 50, 30), _dot("9", 70, 30, needs_check=True)],
                       [_dot("10", 52, 30), _dot("9", 72, 30, needs_check=True)])
        rows = [_row(1, "10", "Pass", receiver="9", state=state)]
        _a, view, _i = _analyze(rows)
        pass_row = view["actions"][0]
        self.assertNotIn("receiver", pass_row)
        self.assertEqual(pass_row["receiverUnknownRef"], "unknown:clip-1:1")
        self.assertEqual(pass_row["jersey"], "10")
        # 추측 번호는 따로 싣는다(§5).
        self.assertEqual(pass_row["receiverGuessJersey"], "9")

    def test_temp_receiver_has_no_guess(self):
        _a, view, _i = _analyze(TempJerseyActorTest().rows_for_guess())
        self.assertNotIn("receiverGuessJersey", view["actions"][0])


class SceneDotsTest(unittest.TestCase):
    STATE = {
        "beforeDots": [_dot("10", 50, 30), _dot("103", 70, 40), _dot("9", 60, 20, needs_check=True),
                       _dot("", 40, 50, needs_check=True)],
        "afterDots": [_dot("10", 55, 30), _dot("103", 90, 36), _dot("9", 62, 22, needs_check=True),
                      _dot("", 42, 52, needs_check=True)],
    }

    def test_unknown_dots_lose_number(self):
        data = build_scene_data(self.STATE, actor_jersey="103", actor_side="home", caption="골! #103")
        out = hide_unknown_players(data, self.STATE, is_unknown_number=lambda n: n.startswith("1") and len(n) == 3)
        numbers = [p.get("number") for p in out["players"]]
        unknown = [bool(p.get("unknown")) for p in out["players"]]
        self.assertEqual(numbers, ["10", None, None, None])
        self.assertEqual(unknown, [False, True, True, True])
        # 확인필요 9번 점만 추측 번호를 싣는다 — 임시 103·번호 없는 점·아는 10번은 없다(§5).
        self.assertEqual([p.get("guessJersey") for p in out["players"]], [None, None, "9", None])
        self.assertEqual(out["caption"], "골!")
        # 원본(콘솔·mp4 용)은 그대로다.
        self.assertEqual([p.get("number") for p in data["players"]], ["10", "103", "9", None])
        self.assertEqual(data["caption"], "골! #103")

    def test_known_scene_is_returned_as_is(self):
        state = {"beforeDots": [_dot("10", 50, 30)], "afterDots": [_dot("10", 55, 30)]}
        data = build_scene_data(state, actor_jersey="10", actor_side="home")
        self.assertIs(hide_unknown_players(data, state, is_unknown_number=lambda n: False), data)

    def test_db_resend_path_scene_data(self):
        """재전송 경로 — DB 액션(extra.sceneState)에 sceneData 를 붙인 뒤 조립한다."""
        scene_state = dict(self.STATE)
        actions = [
            {"seq": 1, "action": "Pass", "baseAction": "Pass", "actionLabel": "패스", "teamSide": "home",
             "jersey": "10", "playerId": "55", "playerName": "홍길동", "userId": 55,
             "extra": {"sceneState": scene_state, "receiver": "103", "groupIndex": 1}},
            {"seq": 2, "action": "Goal", "baseAction": "Shot", "actionLabel": "골", "teamSide": "home",
             "jersey": "103", "playerId": None, "playerName": "팀원 3", "userId": None,
             "extra": {"sceneState": scene_state, "tags": "Goal", "groupIndex": 1, "isGroupMain": True,
                       "goalMouth": "0.5,0.5,right"}},
        ]
        attach_scene_motions(actions, None, clip_key="c-db", storage=None, prefix="p")
        _m, view, involved = analysis_from_actions(
            actions, clip_team="home", our_side="home", team_labels={}, clip_key="c-db")
        _no_temp_anywhere(self, {"teamView": view, "involvedPlayers": involved})
        scene = next(a["sceneData"] for a in view["actions"] if a.get("sceneData"))
        self.assertIn({"unknown": True}, [{k: v for k, v in p.items() if k == "unknown"} for p in scene["players"]])
        self.assertEqual(view["actions"][1]["unknownRef"], "unknown:c-db:1")
        # 12-08: 전송 sceneData 의 번호 모르는 점에도 액션과 같은 ref
        self.assertIn("unknown:c-db:1", {p.get("unknownRef") for p in scene["players"] if p.get("unknown")})
        self.assertEqual(view["actions"][0]["receiverUnknownRef"], "unknown:c-db:1")
        # 원본 DB 액션의 sceneData 는 103 을 그대로 갖는다(콘솔 검수 화면).
        self.assertIn("103", json.dumps(actions[1]["sceneData"]))


    def test_console_preview_matches_app(self):
        """콘솔 씬모션 미리보기·MP4(12-08) — is_unknown_number 를 주면 DB 액션 sceneData 도 앱처럼 103 을 뺀다."""
        scene_state = dict(self.STATE)
        actions = [
            {"seq": 1, "action": "Pass", "baseAction": "Pass", "actionLabel": "패스", "teamSide": "home",
             "jersey": "103", "playerId": None, "userId": None,
             "extra": {"sceneState": scene_state, "receiver": "10", "groupIndex": 1, "isGroupMain": True}},
        ]
        from app.fineplay_fpa import unknown_ref_lookup
        attach_scene_motions(actions, None, clip_key="c-pv", storage=None, prefix="p",
                             is_unknown_number=lambda n: n.isdigit() and 100 <= int(n) <= 199,
                             unknown_ref_for=unknown_ref_lookup(actions, clip_key="c-pv", temp_jerseys=None))
        scene = actions[0]["sceneData"]
        # 12-08: 번호 모르는 점에 그 클립 unknownRef — 앱이 '팀원 1' 로 점·타임라인을 잇는다.
        refs = {p.get("unknownRef") for p in scene["players"] if p.get("unknown")}
        self.assertIn("unknown:c-pv:1", refs)  # 103 점
        numbers = [str(p.get("number")) for p in scene["players"] if p.get("number") is not None]
        self.assertFalse([n for n in numbers if n.isdigit() and 100 <= int(n) <= 199], numbers)
        self.assertTrue(any(p.get("unknown") for p in scene["players"]))

class FirstBuildPathTest(unittest.TestCase):
    """첫 전송 — enrich_result_payload 뒤 attach_scene_motions 로 sceneData 가 붙는 경로."""

    def test_enrich_then_attach_leaves_no_temp_number(self):
        state = _state(
            [_dot("10", 50, 30), _dot("103", 70, 40)],
            [_dot("10", 55, 30), _dot("103", 90, 36)],
        )
        rows = [
            _row(1, "10", "Pass", receiver="103", state=state),
            _row(2, "103", "Shot", tags="Goal", state=state),
        ]
        saved = SimpleNamespace(rows=rows, teamid_h="우리", teamid_a="상대", match_id="m-1")
        payload = {"clips": [{"clipKey": "fpc-1-001", "startTime": 0, "isGoal": True}]}
        _w, records = enrich_result_payload(payload, saved, our_side="home", lineup=LINEUP,
                                            clip_teams={"fpc-1-001": "home"})
        clip = payload["clips"][0]
        attach_scene_motions(records[0]["actions"], clip["teamView"]["actions"],
                             clip_key="fpc-1-001", storage=None, prefix="p")
        hide_unknown_scene_players(clip["teamView"]["actions"], records[0]["actions"],
                                   temp_jerseys={"103"})
        _no_temp_anywhere(self, clip)
        self.assertTrue(any(a.get("sceneData") for a in clip["teamView"]["actions"]))
        self.assertEqual(clip["teamView"]["actions"][1]["unknownRef"], "unknown:fpc-1-001:1")
        # DB 기록(콘솔·재전송 원본)은 103 을 그대로 갖는다.
        self.assertEqual(records[0]["actions"][1]["jersey"], "103")


class HighlightTeamTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(clip_highlight_team("home", "home"), "OURS")
        self.assertEqual(clip_highlight_team("away", "home"), "OPPONENT")
        self.assertEqual(clip_highlight_team("AWAY", "away"), "OURS")
        self.assertIsNone(clip_highlight_team(None, "home"))
        self.assertIsNone(clip_highlight_team("", "home"))


if __name__ == "__main__":
    unittest.main()
