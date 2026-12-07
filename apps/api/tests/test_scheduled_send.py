"""FinePlay 예약 전송 — 만들기·바꾸기·취소, 한 번만 집기, 늦은 전송, 실패, 권한.

예약 시각이 되면 '⬆ FinePlay로 전송' 버튼과 같은 함수(clip_result_resend)가 불린다.
실제 앱 라우트·임시 SQLite·네트워크 차단(test_match_write_access 픽스처), FinePlay 호출은 Mock.

Run:
  PYTHONPATH=apps/api:apps/api/tests python -m unittest test_scheduled_send -v
"""
from datetime import datetime, timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_scrimmage_split import _Base, _meta, _standalone_meta, fixture  # noqa: E402
from app import scheduled_send as ss  # noqa: E402
from app.models import AuditLog, HighlightClip  # noqa: E402

KST = ss.KST


def kst_input(dt_utc: datetime) -> str:
    """UTC(naive) → 화면 입력값('YYYY-MM-DDTHH:MM', KST, 시간대 없음)."""
    return ss.to_kst_iso(dt_utc)[:16]


class ScheduledSendTest(_Base):
    def setUp(self):
        super().setUp()
        self.match = self.add_job("501", _meta("501"))
        self.url = f"/api/highlight/clip-results/matches/{self.match}/scheduled-send"
        self.notify = Mock()

    def future(self, minutes=60) -> datetime:
        return (datetime.utcnow() + timedelta(minutes=minutes)).replace(second=0, microsecond=0)

    def schedule(self, minutes=60, **extra):
        at = self.future(minutes)
        r = self.client.post(self.url, json={"sendAt": kst_input(at), **extra})
        self.assertEqual(r.status_code, 200, r.text)
        return at, r.json()["scheduled_send"]

    def tick(self, now: datetime, send=None):
        return ss.run_due(fixture.SessionLocal, now=now, send=send or fixture.main._run_scheduled_send,
                          notify=self.notify, describe=fixture.main._scheduled_send_label)

    def row(self) -> ss.ScheduledSend:
        with fixture.SessionLocal() as db:
            return db.query(ss.ScheduledSend).order_by(ss.ScheduledSend.id.desc()).first()

    # ── 만들기·바꾸기·취소 ──────────────────────────────────────────────

    def test_create_reads_input_as_kst_and_shows_in_list(self):
        at, body = self.schedule(90)
        self.assertEqual(body["status"], "scheduled")
        self.assertTrue(body["send_at"].endswith("+09:00"))
        self.assertEqual(body["send_at"][:16], kst_input(at))
        self.assertEqual(self.row().send_at, at)   # 저장은 UTC
        self.assertEqual(self.client.get(self.url).json()["scheduled_send"]["id"], body["id"])
        listed = self.client.get("/api/highlight/clip-results/scheduled-sends").json()["scheduled_sends"]
        self.assertEqual(listed[str(self.match)]["status"], "scheduled")
        # 목록 표시는 보기만 하므로 운영자도 본다.
        self.assertEqual(self.clients["owner"].get("/api/highlight/clip-results/scheduled-sends").status_code, 200)
        # 예약만으로는 아무것도 나가지 않는다.
        self.assertEqual(self.sent(), [])

    def test_explicit_timezone_is_respected(self):
        at = self.future(120)
        r = self.client.post(self.url, json={"sendAt": at.isoformat() + "Z"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.row().send_at, at)

    def test_past_time_and_duplicate_are_rejected(self):
        past = self.client.post(self.url, json={"sendAt": kst_input(datetime.utcnow() - timedelta(minutes=5))})
        self.assertEqual(past.status_code, 400)
        self.assertEqual(self.client.post(self.url, json={}).status_code, 400)
        self.assertEqual(self.client.post(self.url, json={"sendAt": "내일 아침"}).status_code, 400)
        self.schedule()
        again = self.client.post(self.url, json={"sendAt": kst_input(self.future(30))})
        self.assertEqual(again.status_code, 409)

    def test_no_clips_is_404(self):
        r = self.client.post("/api/highlight/clip-results/matches/00000000-0000-0000-0000-000000000000/scheduled-send",
                             json={"sendAt": kst_input(self.future())})
        self.assertEqual(r.status_code, 404)

    def test_change_time_and_cancel(self):
        _at, body = self.schedule(60)
        later = self.future(180)
        r = self.client.patch(self.url, json={"sendAt": kst_input(later)})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["scheduled_send"]["id"], body["id"])
        self.assertEqual(self.row().send_at, later)
        self.assertEqual(self.client.patch(self.url, json={"sendAt": kst_input(datetime.utcnow() - timedelta(minutes=1))}).status_code, 400)

        # 옛 시각이 와도 나가지 않는다 — 바꾼 시각 기준이다.
        self.assertEqual(self.tick(self.future(90)), [])
        self.assertEqual(self.row().status, "scheduled")

        r = self.client.delete(self.url)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.row().status, "canceled")
        self.assertIsNone(self.client.get(self.url).json()["scheduled_send"])
        self.assertNotIn(str(self.match), self.client.get("/api/highlight/clip-results/scheduled-sends").json()["scheduled_sends"])
        self.assertEqual(self.client.delete(self.url).status_code, 404)
        self.assertEqual(self.client.patch(self.url, json={"sendAt": kst_input(later)}).status_code, 404)
        # 취소한 예약은 시각이 지나도 나가지 않는다.
        self.assertEqual(self.tick(later + timedelta(minutes=1)), [])
        self.assertEqual(self.sent(), [])
        # 취소 뒤에는 새로 예약할 수 있다.
        self.schedule(30)
        with fixture.SessionLocal() as db:
            actions = [a for (a,) in db.query(AuditLog.action).filter(AuditLog.action.like("SCHEDULED_SEND_%")).all()]
        self.assertEqual(actions.count("SCHEDULED_SEND_CREATE"), 2)
        self.assertIn("SCHEDULED_SEND_CHANGE", actions)
        self.assertIn("SCHEDULED_SEND_CANCEL", actions)

    def test_permission_same_as_send_button(self):
        body = {"sendAt": kst_input(self.future())}
        self.assertEqual(self.clients["anonymous"].post(self.url, json=body).status_code, 401)
        self.assertEqual(self.clients["owner"].post(self.url, json=body).status_code, 403)
        self.schedule()
        self.assertEqual(self.clients["owner"].patch(self.url, json=body).status_code, 403)
        self.assertEqual(self.clients["owner"].delete(self.url).status_code, 403)
        self.assertEqual(self.clients["anonymous"].get(self.url).status_code, 401)
        self.assertEqual(self.row().status, "scheduled")

    # ── 시각이 되면 ───────────────────────────────────────────────────

    def test_sends_once_at_time_with_edits_made_after_scheduling(self):
        at, _ = self.schedule(60, includeSceneMotionMp4=False)
        self.assertEqual(self.tick(at - timedelta(minutes=1)), [])   # 아직 아니다
        # 예약 뒤에 고친 제목 — 보낼 때 다시 만드니 실려야 한다.
        with fixture.SessionLocal() as db:
            db.get(HighlightClip, "fpc-501-001").title = "예약 뒤에 바꾼 제목"
            db.commit()
        done = self.tick(at)
        self.assertEqual([d["status"] for d in done], ["sent"])
        self.assertEqual(len(self.sent()), 1)
        titles = [c.get("title") for c in self.sent()[0]["clips"]]
        self.assertIn("예약 뒤에 바꾼 제목", titles)
        row = self.row()
        self.assertEqual(row.status, "sent")
        self.assertIsNone(row.late_minutes)
        self.assertIn("보냄", row.result)
        self.assertEqual(self.meta("501")["callback_status"], "sent")   # 버튼과 같은 기록
        # 다음 차례에 또 나가지 않는다.
        self.assertEqual(self.tick(at + timedelta(minutes=5)), [])
        self.assertEqual(len(self.sent()), 1)
        self.notify.assert_not_called()
        listed = self.client.get(self.url).json()["scheduled_send"]
        self.assertEqual(listed["status"], "sent")

    def test_two_workers_claim_exactly_once(self):
        at, _ = self.schedule(60)
        inner: list = []

        def send_while_other_worker_ticks(match_id, include_mp4):
            # 첫 번째 프로세스가 보내는 동안 두 번째 프로세스가 같은 차례를 돈다.
            inner.append(self.tick(at + timedelta(seconds=30)))
            return fixture.main._run_scheduled_send(match_id, include_mp4)

        done = self.tick(at, send=send_while_other_worker_ticks)
        self.assertEqual([d["status"] for d in done], ["sent"])
        self.assertEqual(inner, [[]])
        self.assertEqual(len(self.sent()), 1)
        # 같은 줄을 두 번 집을 수 없다.
        with fixture.SessionLocal() as db:
            self.assertIsNone(ss.claim(db, self.row().id, now=at))

    def test_claim_race_one_winner(self):
        at, body = self.schedule(60)
        with fixture.SessionLocal() as a, fixture.SessionLocal() as b:
            tokens = [ss.claim(a, body["id"], now=at), ss.claim(b, body["id"], now=at)]
        self.assertEqual(sum(t is not None for t in tokens), 1)

    def test_change_or_cancel_while_sending_is_refused(self):
        at, body = self.schedule(60)
        with fixture.SessionLocal() as db:
            self.assertIsNotNone(ss.claim(db, body["id"], now=at))
        self.assertEqual(self.client.delete(self.url).status_code, 409)
        self.assertEqual(self.client.patch(self.url, json={"sendAt": kst_input(self.future(200))}).status_code, 409)
        self.assertEqual(self.client.post(self.url, json={"sendAt": kst_input(self.future(200))}).status_code, 409)
        self.assertEqual(self.client.get(self.url).json()["scheduled_send"]["status"], "sending")

    def test_late_send_after_downtime_is_marked(self):
        at, _ = self.schedule(60)
        done = self.tick(at + timedelta(minutes=47))   # 서버가 내려가 있다가 다시 뜬 첫 차례
        self.assertEqual(done[0]["status"], "sent")
        self.assertEqual(done[0]["late_minutes"], 47)
        row = self.row()
        self.assertEqual(row.late_minutes, 47)
        self.assertIn("47분 늦게 보냄", row.result)
        self.assertEqual(len(self.sent()), 1)

    def test_failure_keeps_callback_status_marks_failed_and_alerts(self):
        at, _ = self.schedule(60)
        self.fineplay.post_results.side_effect = RuntimeError("503 Service Unavailable")
        done = self.tick(at)
        self.assertEqual(done[0]["status"], "failed")
        row = self.row()
        self.assertEqual(row.status, "failed")
        self.assertIn("503 Service Unavailable", row.result)
        # 버튼으로 보냈을 때와 같은 실패 기록이 잡에 남는다.
        self.assertTrue(self.meta("501")["callback_status"].startswith("failed"))
        self.notify.assert_called_once()
        message = self.notify.call_args.args[0]
        self.assertIn("예약 전송 실패", message)
        self.assertIn("match 501", message)   # 경기 이름
        self.assertIn("503 Service Unavailable", message)
        # 실패한 예약은 다시 돌지 않는다 — 사람이 확인하고 다시 보낸다.
        self.fineplay.post_results.side_effect = None
        self.assertEqual(self.tick(at + timedelta(minutes=5)), [])
        self.assertEqual(self.client.get(self.url).json()["scheduled_send"]["status"], "failed")
        # 새로 예약할 수 있다.
        self.schedule(30)

    def test_send_exception_is_recorded_as_failure(self):
        at, _ = self.schedule(60)

        def boom(match_id, include_mp4):
            raise ValueError("조립 오류")

        done = self.tick(at, send=boom)
        self.assertEqual(done[0]["status"], "failed")
        self.assertIn("조립 오류", self.row().result)
        self.notify.assert_called_once()

    def test_alert_failure_does_not_break_tick(self):
        at, _ = self.schedule(60)
        self.fineplay.post_results.side_effect = RuntimeError("down")
        self.notify.side_effect = RuntimeError("slack down")
        self.assertEqual(self.tick(at)[0]["status"], "failed")

    def test_stuck_sending_becomes_failed_without_resending(self):
        at, body = self.schedule(60)
        with fixture.SessionLocal() as db:
            ss.claim(db, body["id"], now=at)   # 이 프로세스가 보내다 죽었다
        self.assertEqual(self.tick(at + timedelta(minutes=10)), [])   # 아직은 보내는 중일 수 있다
        done = self.tick(at + timedelta(minutes=31))
        self.assertEqual([d["status"] for d in done], ["failed"])
        self.assertIn("서버가 멈췄습니다", self.row().result)
        self.assertEqual(self.sent(), [])   # 두 번 나갈 수 있으니 다시 보내지 않는다
        self.notify.assert_called_once()

    def test_include_scene_motion_flag_is_passed(self):
        at, _ = self.schedule(60, includeSceneMotionMp4=True)
        self.tick(at)
        self.assertTrue(self.meta("501")["include_scene_motion_mp4"])


class ScheduledSendKindsTest(_Base):
    """사전 작업·자체전도 버튼과 같은 길로 나간다."""

    def run_scheduled(self, match_id):
        at = (datetime.utcnow() + timedelta(minutes=10)).replace(second=0, microsecond=0)
        url = f"/api/highlight/clip-results/matches/{match_id}/scheduled-send"
        self.assertEqual(self.client.post(url, json={"sendAt": kst_input(at)}).status_code, 200)
        return ss.run_due(fixture.SessionLocal, now=at, send=fixture.main._run_scheduled_send, notify=Mock())

    def test_standalone_sends_per_side(self):
        match = self.add_job("pre-7", _standalone_meta())
        done = self.run_scheduled(match)
        self.assertEqual(done[0]["status"], "sent")
        self.assertEqual(done[0]["result"], "홈 보냄 · 어웨이 보냄")
        self.assertEqual(sorted(p["analysisRequestId"] for p in self.sent()), ["701", "702"])

    def test_scrimmage_sends_both_bundles(self):
        match = self.add_job("503", _meta("503", scrimmage=True))
        done = self.run_scheduled(match)
        self.assertEqual(done[0]["status"], "sent")
        self.assertEqual(done[0]["result"], "A팀 보냄 · B팀 보냄")
        self.assertEqual(sorted(p["scrimmageSide"] for p in self.sent()), ["A", "B"])

    def test_standalone_without_links_fails_with_reason(self):
        meta = _standalone_meta()
        meta["links"] = {}
        match = self.add_job("pre-8", meta)
        done = self.run_scheduled(match)
        self.assertEqual(done[0]["status"], "failed")
        self.assertIn("신청 연결", done[0]["result"])


class ParseTest(unittest.TestCase):
    def test_parse_send_at(self):
        self.assertEqual(ss.parse_send_at("2026-12-08T09:00"), datetime(2026, 12, 8, 0, 0))
        self.assertEqual(ss.parse_send_at("2026-12-08T09:00:42+09:00"), datetime(2026, 12, 8, 0, 0))
        self.assertEqual(ss.parse_send_at("2026-12-08T00:00:00Z"), datetime(2026, 12, 8, 0, 0))
        self.assertEqual(ss.kst_label(datetime(2026, 12, 8, 0, 0)), "12/8 09:00")
        with self.assertRaises(ss.ScheduleError):
            ss.parse_send_at("")


def load_tests(loader, tests, pattern):
    """픽스처에서 물려받은 테스트는 그 파일에서 돈다 — 여기 것만 모은다."""
    suite = unittest.TestSuite()
    for case in (ScheduledSendTest, ScheduledSendKindsTest, ParseTest):
        for name in loader.getTestCaseNames(case):
            if name in vars(case):
                suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
