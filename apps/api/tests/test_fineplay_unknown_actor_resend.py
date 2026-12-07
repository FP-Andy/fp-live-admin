"""번호 모르는 선수·highlightTeam — DB 재전송(_build_clip_result_payload·resend 라우트) 경로.

순수 함수 쪽은 test_fineplay_unknown_actor.py. 여기는 실제 앱 라우트·임시 SQLite 로
DB 에 103('팀원 3')·확인필요 액션이 저장된 클립을 다시 보낼 때 100번대가 안 새는지,
하이라이트만 건에도 highlightTeam 이 실리는지, 클립 팀 변경 문구용 clip_team_routes 를 본다.

Run:
  PYTHONPATH=apps/api:apps/api/tests python -m unittest test_fineplay_unknown_actor_resend -v
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_scrimmage_split as base  # noqa: E402

LINEUP = [
    {"playerId": "101", "name": "김에이", "jerseyNumber": 7},
    {"playerId": "102", "name": "박에이", "jerseyNumber": 10},
    {"jerseyNumber": "103", "name": "팀원 3", "memberFill": True, "manualAdded": True},
]
STATE = {
    "beforeDots": [{"id": "a", "teamSide": "home", "number": "7", "meter_x": 50, "meter_y": 30},
                   {"id": "b", "teamSide": "home", "number": "103", "meter_x": 70, "meter_y": 40},
                   {"id": "c", "teamSide": "home", "number": "10", "meter_x": 60, "meter_y": 20,
                    "needsCheck": True}],
    "afterDots": [{"id": "a", "teamSide": "home", "number": "7", "meter_x": 55, "meter_y": 30},
                  {"id": "b", "teamSide": "home", "number": "103", "meter_x": 90, "meter_y": 36},
                  {"id": "c", "teamSide": "home", "number": "10", "meter_x": 62, "meter_y": 22,
                   "needsCheck": True}],
}
CLIPS = [
    ("001", "home", True, [
        (1, "Pass", "home", "7", "101", 101, {"sceneState": STATE, "receiver": "103", "groupIndex": 1}),
        (2, "Shot", "home", "103", None, None,
         {"sceneState": STATE, "tags": "Goal", "groupIndex": 1, "isGroupMain": True, "goalMouth": "0.5,0.5,right"}),
        # 분석가가 10번으로 찍고 '? 확인필요' — 10번 회원(박에이)에게 붙으면 안 된다.
        (3, "Dribble", "home", "10", "102", 102, {"sceneState": STATE, "needsCheck": True, "groupIndex": 1}),
    ]),
    ("002", "away", True, [
        (1, "Shot", "away", "9", None, None, {"tags": "Goal"}),
    ]),
    ("003", None, False, []),
]


def _manifest(rid):
    return {"analysisRequestId": int(rid), "team": {"teamId": "T1", "teamName": "우리팀"},
            "opponent": {"name": "상대팀"}, "lineup": LINEUP}


def _meta(rid, *, tier="xfp"):
    return {"analysis_request_id": rid, "manifest": _manifest(rid), "fpa_link": {"our_side": "home"},
            "plan": {"tier": tier, "options": ["XFP_SINGLE"] if tier == "xfp" else ["BASIC_HIGHLIGHT"],
                     "source": "manifest"}}


class UnknownActorResendTest(base._Base):
    def add(self, job_id, metadata):
        match_id = self.add_job(job_id, metadata, clips=CLIPS)
        # add_job 은 player_name 을 '선수{pid}' 로 넣는다 — 103 은 실제처럼 '팀원 3' 으로 맞춘다.
        with base.fixture.SessionLocal() as db:
            for row in db.query(base.HighlightClipAction).filter_by(jersey="103").all():
                row.player_name = "팀원 3"
            db.commit()
        return match_id

    def test_resend_has_no_temp_number_and_marks_unknown(self):
        match = self.add("601", _meta("601"))
        r = self.client.post(f"/api/highlight/clip-results/matches/{match}/resend", json={})
        self.assertEqual(r.status_code, 200, r.text)
        payload = self.sent()[-1]
        text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("103", text)
        self.assertNotIn("팀원", text)
        clip = base._clip(payload, "001")
        pass_row, shot_row, dribble_row = clip["teamView"]["actions"]
        key = clip["clipKey"]
        self.assertEqual(shot_row["unknownRef"], f"unknown:{key}:1")
        self.assertEqual(pass_row["receiverUnknownRef"], f"unknown:{key}:1")
        self.assertEqual(dribble_row["unknownRef"], f"unknown:{key}:2")
        self.assertTrue(dribble_row["needsCheck"])
        self.assertEqual(dribble_row["guessJersey"], "10")
        for row in (shot_row, dribble_row):
            for field in ("jersey", "playerId", "userId", "playerName"):
                self.assertNotIn(field, row)
        self.assertEqual(clip["teamView"]["displayActionLabel"], "패스 후 골")
        self.assertNotIn("mainPlayerJersey", clip["teamView"])
        self.assertEqual(clip["teamView"]["involvedJerseys"], ["7"])
        self.assertEqual([p["playerId"] for p in clip["involvedPlayers"]], ["101"])
        scene = next(a["sceneData"] for a in clip["teamView"]["actions"] if a.get("sceneData"))
        self.assertEqual([(p.get("number"), bool(p.get("unknown"))) for p in scene["players"]],
                         [("7", False), (None, True), (None, True)])
        self.assertEqual(scene.get("caption"), "골!")
        # highlightTeam — 클립 팀 기준, 팀 모르는 003 은 생략.
        self.assertEqual({c["clipKey"][-3:]: c.get("highlightTeam") for c in payload["clips"]},
                         {"001": "OURS", "002": "OPPONENT", "003": None})
        # DB 는 그대로 — 콘솔은 103 을 계속 본다.
        with base.fixture.SessionLocal() as db:
            self.assertEqual(db.query(base.HighlightClipAction).filter_by(jersey="103").count(), 1)

    def test_highlight_only_has_highlight_team(self):
        match = self.add("602", _meta("602", tier="basic"))
        r = self.client.post(f"/api/highlight/clip-results/matches/{match}/resend", json={})
        self.assertEqual(r.status_code, 200, r.text)
        payload = self.sent()[-1]
        self.assertEqual({c["clipKey"][-3:]: (c.get("highlightTeam"), c["isGoal"]) for c in payload["clips"]},
                         {"001": ("OURS", True), "002": ("OPPONENT", True), "003": (None, False)})
        self.assertNotIn("teamView", json.dumps(payload))

    def test_clip_team_routes_by_job_type(self):
        self.add("603", _meta("603"))
        self.add_job("pre-8", base._standalone_meta())
        self.add_job("604", base._meta("604", scrimmage=True))
        competition = _meta("605")
        competition["manifest"]["competition"] = {"name": "대회"}
        self.add_job("605", competition)
        expected = {"603": False, "pre-8": True, "604": True, "605": True}
        for job_id, routes in expected.items():
            r = self.client.get(f"/api/highlight/clip-results/clips/fpc-{job_id}-001")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIs(r.json()["clip_team_routes"], routes, job_id)
        r = self.client.get("/api/highlight/clip-results/matches")
        self.assertEqual(r.status_code, 200, r.text)
        rows = {m["job_id"]: m["clip_team_routes"] for m in r.json()}
        self.assertEqual(rows, expected)


def load_tests(loader, tests, pattern):
    """픽스처(MatchWriteAccess)에서 물려받은 테스트는 그 파일에서 돈다 — 여기 것만 모은다."""
    suite = unittest.TestSuite()
    for name in loader.getTestCaseNames(UnknownActorResendTest):
        if name in vars(UnknownActorResendTest):
            suite.addTest(UnknownActorResendTest(name))
    return suite


if __name__ == "__main__":
    unittest.main()
