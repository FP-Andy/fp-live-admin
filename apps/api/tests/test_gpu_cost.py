"""GPU 비용 표시(12-09 승준) — 켜진 시간 집계·감사 로그 채우기·월 바뀜·단가 설정.

숫자 검증: 12/1~8(UTC) Cost Explorer 실측 BoxUsage:g4dn.xlarge 57.9시간·$30.45 를 같은 기간 CloudTrail
StartInstances/StopInstances(fhl-gpu-worker, 성공 건만, 2026-12-09 조회)로 재구성해 맞춘다.
"""
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import test_match_write_access as fixture
from test_gpu_auto_onoff import Base, T0
from app import gpu_auto_stop as gas
from app import gpu_cost
from app.models import AuditLog

# (UTC, start|stop, 누가) — app = 제어 Lambda(fhl-gpu-worker-control, 이 앱이 부름 → 감사 로그 있음),
# root·fineplay-ops = AWS 콘솔·CLI 직접(감사 로그 없음).
CLOUDTRAIL = [
    ("2026-11-27T07:57:57", "stop", "fineplay-ops"),
    ("2026-12-02T08:49:37", "start", "fineplay-ops"),
    ("2026-12-02T09:58:09", "stop", "app"),
    ("2026-12-02T13:23:38", "start", "app"),
    ("2026-12-02T15:00:24", "stop", "app"),
    ("2026-12-03T07:03:32", "start", "app"),
    ("2026-12-03T07:38:49", "stop", "app"),
    ("2026-12-03T09:08:36", "start", "app"),
    ("2026-12-03T09:44:01", "stop", "app"),
    ("2026-12-03T12:35:53", "start", "app"),
    ("2026-12-03T18:10:54", "stop", "app"),
    ("2026-12-03T20:56:53", "start", "app"),
    ("2026-12-04T00:08:29", "stop", "app"),
    ("2026-12-04T03:43:35", "start", "app"),
    ("2026-12-04T06:14:03", "stop", "app"),
    ("2026-12-04T06:24:04", "start", "root"),
    ("2026-12-04T06:27:30", "stop", "root"),
    ("2026-12-04T06:54:03", "start", "root"),
    ("2026-12-04T06:58:02", "stop", "root"),
    ("2026-12-04T07:59:05", "start", "root"),
    ("2026-12-04T08:03:05", "stop", "root"),
    ("2026-12-04T12:11:32", "start", "app"),
    ("2026-12-04T19:42:07", "stop", "app"),
    ("2026-12-05T07:05:44", "start", "app"),
    ("2026-12-05T09:56:03", "stop", "app"),
    ("2026-12-05T10:12:08", "start", "app"),
    ("2026-12-05T12:07:34", "stop", "app"),
    ("2026-12-05T12:14:37", "start", "app"),
    ("2026-12-05T15:39:30", "start", "app"),
    ("2026-12-05T15:41:40", "stop", "app"),
    ("2026-12-05T15:52:40", "start", "app"),
    ("2026-12-05T18:35:19", "stop", "app"),
    ("2026-12-06T08:09:34", "start", "app"),
    ("2026-12-06T11:25:56", "stop", "app"),
    ("2026-12-06T11:32:59", "start", "app"),
    ("2026-12-06T15:26:33", "stop", "app"),
    ("2026-12-06T17:35:13", "start", "app"),
    ("2026-12-06T18:42:49", "stop", "app"),
    ("2026-12-06T18:49:52", "start", "app"),
    ("2026-12-06T19:57:16", "stop", "app"),
    ("2026-12-07T05:16:04", "start", "app"),
    ("2026-12-07T06:23:34", "stop", "app"),
    ("2026-12-07T08:35:14", "start", "app"),
    ("2026-12-07T09:11:33", "stop", "app"),
    ("2026-12-07T09:18:36", "start", "app"),
    ("2026-12-07T10:56:00", "stop", "app"),
    ("2026-12-07T11:24:07", "start", "app"),
    ("2026-12-07T12:00:21", "stop", "app"),
    ("2026-12-07T12:44:33", "start", "app"),
    ("2026-12-07T18:03:12", "stop", "app"),
    ("2026-12-08T02:36:51", "start", "app"),
    ("2026-12-08T03:13:11", "stop", "app"),
    ("2026-12-08T03:47:22", "start", "app"),
    ("2026-12-08T04:24:07", "stop", "app"),
    ("2026-12-08T04:38:13", "start", "app"),
    ("2026-12-08T05:14:33", "stop", "app"),
    ("2026-12-08T05:30:01", "start", "root"),
    ("2026-12-08T05:34:06", "stop", "root"),
    ("2026-12-08T07:23:07", "start", "app"),
    ("2026-12-08T07:59:37", "stop", "app"),
    ("2026-12-08T14:57:34", "start", "app"),
    ("2026-12-08T17:52:14", "stop", "app"),
    ("2026-12-09T02:30:57", "start", "app"),
    ("2026-12-09T03:37:42", "stop", "app"),
    ("2026-12-09T04:43:02", "start", "app"),
    ("2026-12-09T05:02:24", "stop", "app"),
    ("2026-12-09T05:21:51", "start", "app"),
    ("2026-12-09T05:22:39", "stop", "app"),
]
CE_HOURS = 57.9
AUDIT_ONLY_HOURS = 56.54  # 콘솔 직접 조작(12-02 fineplay-ops 1.14h · root 4건 0.26h)만큼 적다
CE_USD = 30.45


def at(text):
    return datetime.fromisoformat(text)


def hours_between(spans, lo, hi):
    total = 0.0
    for start, end in spans:
        a, b = max(start, lo), min(end or hi, hi)
        if b > a:
            total += (b - a).total_seconds()
    return total / 3600


class SpansFromEventsTests(unittest.TestCase):
    def test_cloudtrail_rebuild_matches_cost_explorer(self):
        spans = gpu_cost.spans_from_events([(at(t), kind) for t, kind, _ in CLOUDTRAIL])
        hours = hours_between(spans, datetime(2026, 12, 1), datetime(2026, 12, 9))
        self.assertAlmostEqual(hours, CE_HOURS, delta=0.1)
        self.assertAlmostEqual(hours * gpu_cost.CostSettings().usd_per_hour, CE_USD, delta=0.1)

    def test_audit_only_misses_console_operations(self):
        # 감사 로그에는 이 앱이 부른 켜고 끄기만 있다 — 콘솔에서 직접 한 것(root·fineplay-ops)은 빠진다.
        spans = gpu_cost.spans_from_events([(at(t), kind) for t, kind, who in CLOUDTRAIL if who == "app"])
        hours = hours_between(spans, datetime(2026, 12, 1), datetime(2026, 12, 9))
        self.assertAlmostEqual(hours, AUDIT_ONLY_HOURS, delta=0.05)
        self.assertLess(CE_HOURS - hours, 1.6)

    def test_double_start_and_stray_stop_are_ignored(self):
        spans = gpu_cost.spans_from_events([(T0, "stop"), (T0 + timedelta(hours=1), "start"),
                                            (T0 + timedelta(hours=2), "start"), (T0 + timedelta(hours=3), "stop"),
                                            (T0 + timedelta(hours=4), "stop"), (T0 + timedelta(hours=5), "start")])
        self.assertEqual(spans, [(T0 + timedelta(hours=1), T0 + timedelta(hours=3)), (T0 + timedelta(hours=5), None)])


class CostTrackingTests(Base):
    def observe(self, when, state):
        with fixture.SessionLocal() as db:
            gpu_cost.observe(db, when, state)
            db.commit()

    def summary(self, when, **settings):
        with fixture.SessionLocal() as db:
            return gpu_cost.summary(db, when, gpu_cost.CostSettings(**settings))

    def spans(self):
        with fixture.SessionLocal() as db:
            return [(r.started_at, r.ended_at, r.source, r.end_reason)
                    for r in db.query(gpu_cost.GpuUsageSpan).order_by(gpu_cost.GpuUsageSpan.started_at)]

    def test_running_minutes_add_up_and_stop_closes(self):
        for minute in range(0, 61):
            self.observe(self.at(minute), "running")
        now = self.summary(self.at(60))
        self.assertAlmostEqual(now["running"]["hours"], 1.0, places=3)
        self.assertAlmostEqual(now["running"]["usd"], 0.526, places=3)
        self.assertAlmostEqual(now["month_usd"], 0.526, places=3)
        self.observe(self.at(61), "stopping")
        self.observe(self.at(62), "stopping")
        self.observe(self.at(70), "stopped")
        later = self.summary(self.at(120))
        self.assertIsNone(later["running"])
        self.assertAlmostEqual(later["month_hours"], 61 / 60, places=3)
        self.assertEqual(len(self.spans()), 1)

    def test_pending_and_unknown_do_not_open_or_close(self):
        self.observe(self.at(0), "pending")
        self.observe(self.at(1), "unknown")
        self.assertEqual(self.spans(), [])
        self.observe(self.at(2), "running")
        self.observe(self.at(3), "unknown")
        self.observe(self.at(4), "pending")
        self.assertIsNone(self.spans()[0][1])

    def test_restart_gap_is_filled_but_long_gap_is_not(self):
        self.observe(self.at(0), "running")
        self.observe(self.at(12), "running")       # 배포로 12분 못 봄 → 이어서 켜진 것
        self.assertEqual(len(self.spans()), 1)
        # 확인이 끊긴 동안(20분 넘게)은 화면에 "지금 켜짐"을 띄우지 않고 마지막 확인까지만 센다.
        self.assertIsNone(self.summary(self.at(40))["running"])
        self.assertAlmostEqual(self.summary(self.at(40))["month_hours"], 12 / 60, places=3)
        self.observe(self.at(12 + 7 * 60), "running")   # 7시간 끊김 → 모르는 시간, 새로 연다
        spans = self.spans()
        self.assertEqual(len(spans), 2)
        self.assertEqual(spans[0][1], self.at(12))
        self.assertEqual(spans[0][3], "gap")
        # 오래 못 본 뒤 꺼짐을 보면 마지막으로 켜진 걸 본 시각에 닫는다.
        self.observe(self.at(12 + 7 * 60 + 30), "stopped")
        self.assertEqual(self.spans()[1][1], self.at(12 + 7 * 60))

    def test_month_change_counts_only_this_month(self):
        # 12-31 23:00 KST 부터 1-01 01:00 KST 까지 켜짐 → 1월 표시는 1시간.
        eve = datetime(2026, 12, 31, 14, 0)  # UTC = 23:00 KST
        for minute in range(0, 121):
            self.observe(eve + timedelta(minutes=minute), "running")
        jan = self.summary(eve + timedelta(minutes=120))
        self.assertEqual(jan["month"], "2027-01")
        self.assertAlmostEqual(jan["month_hours"], 1.0, places=3)
        self.assertAlmostEqual(jan["running"]["hours"], 2.0, places=3)   # 이번 켜짐은 달과 상관없이 전부
        dec = self.summary(eve + timedelta(minutes=59))
        self.assertEqual(dec["month"], "2026-12")
        self.assertAlmostEqual(dec["month_hours"], 59 / 60, places=3)

    def test_rate_and_exchange_come_from_settings(self):
        for minute in range(0, 31):
            self.observe(self.at(minute), "running")
        cheap = self.summary(self.at(30), usd_per_hour=1.0, krw_per_usd=1500.0)
        self.assertAlmostEqual(cheap["month_usd"], 0.5, places=3)
        self.assertEqual(cheap["krw_per_usd"], 1500.0)
        with patch.dict("os.environ", {"GPU_COST_USD_PER_HOUR": "0.7", "GPU_COST_KRW_PER_USD": "abc"}):
            env = gpu_cost.CostSettings.from_env()
        self.assertEqual((env.usd_per_hour, env.krw_per_usd), (0.7, 1380.0))

    def test_backfill_from_audit_rebuilds_this_month(self):
        # 감사 로그 = CloudTrail 중 이 앱이 부른 것. 12-09 06:00 UTC 시점 KST 12월(11-30 15:00 UTC~).
        names = {"start": "HIGHLIGHT_WORKER_EC2_AUTO_START", "stop": "HIGHLIGHT_WORKER_EC2_AUTO_STOP"}
        with fixture.SessionLocal() as db:
            for text, kind, who in CLOUDTRAIL:
                if who == "app":
                    db.add(AuditLog(action=names[kind], target_type="system", severity="WARN", created_at=at(text)))
            db.add(AuditLog(action="HIGHLIGHT_WORKER_EC2_START", target_type="system", severity="WARN",
                            created_at=datetime(2026, 11, 20, 1)))   # 지난달 켜서 11-27 콘솔로 끔 — 감사엔 끄기 없음
            db.commit()
            now = datetime(2026, 12, 9, 6, 0)
            added = gpu_cost.backfill_from_audit(db, now)
            db.commit()
            self.assertGreater(added, 20)
            self.assertEqual(gpu_cost.backfill_from_audit(db, now), 0)   # 두 번째는 하지 않는다
            summary = gpu_cost.summary(db, now, gpu_cost.CostSettings())
        # 지난달 켜기(짝 없는 끄기는 콘솔 조작)는 넘겨받지 않는다 — 1일 0시엔 꺼져 있었다고 본다.
        # 12/1~9 15:00 KST = CloudTrail 앱 조작분(UTC 12/1~8 56.54h + 12/9 UTC 3구간 1.45h).
        print(f"\n[audit backfill] KST 12-01~12-09 15:00: {summary['month_hours']:.2f}h ${summary['month_usd']:.2f}")
        self.assertAlmostEqual(summary["month_hours"], AUDIT_ONLY_HOURS + 1.45, delta=0.05)
        self.assertIsNone(summary["running"])

    def test_backfill_with_no_audit_leaves_marker(self):
        with fixture.SessionLocal() as db:
            self.assertEqual(gpu_cost.backfill_from_audit(db, T0), 0)
            db.commit()
            self.assertEqual(gpu_cost.backfill_from_audit(db, T0 + timedelta(hours=1)), 0)
            self.assertEqual(db.query(gpu_cost.GpuUsageSpan).count(), 1)
            self.assertEqual(gpu_cost.summary(db, T0 + timedelta(hours=1))["month_hours"], 0)


class AutoOnOffRecordsCostTests(Base):
    def spans(self):
        with fixture.SessionLocal() as db:
            return [(r.started_at, r.ended_at, r.source, r.end_reason)
                    for r in db.query(gpu_cost.GpuUsageSpan).order_by(gpu_cost.GpuUsageSpan.started_at)]

    def test_auto_stop_closes_span_at_stop_request(self):
        results = self.every(0, 40)
        stop_minute = next(i for i, r in enumerate(results) if r.stopped)
        spans = self.spans()
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0][:2], (self.at(0), self.at(stop_minute)))
        self.assertEqual(spans[0][3], "stop_request")

    def test_slack_notices_carry_cost(self):
        # 12-09 승준 "GPU 알림에 금액도" — 예고: 이번 켜짐 지금까지 + 이번 달 누적 / 꺼짐: 켜져 있던 시간·금액 + 누적 / 켜기: 시간당
        self.every(0, 40)
        warn = next(n for n in self.notices if "뒤 끕니다" in n)
        stopped = next(n for n in self.notices if "GPU를 껐습니다" in n)
        self.assertRegex(warn, r"이번에 켜진 지 \d+분 · 약 [\d,]+원\(\$\d+\.\d\d\) · \d+월 누적 ")
        self.assertRegex(stopped, r"이번에 켜져 있던 시간 \d+분 · 약 [\d,]+원\(\$\d+\.\d\d\) · \d+월 누적 ")
        self.fake.state = "stopped"
        # #339(12-11 병합): 화면이 아니라 실제 추론 티켓으로만 켠다.
        self.transport("wake-job", "preparing", 51)
        self.tick(51)
        started = next(n for n in self.notices if "GPU를 켰습니다" in n)
        self.assertIn("시간당 약 726원($0.53)", started)

    def test_krw_text(self):
        self.assertEqual(gpu_cost.krw_text(0.63, 1380), "약 869원")
        self.assertEqual(gpu_cost.krw_text(31.09, 1380), "약 4.3만 원")
        self.assertEqual(gpu_cost.krw_text(1.2, 1380), "약 1,660원")
        self.assertEqual(gpu_cost.krw_text(7.25, 1380), "약 1만 원")

    def test_auto_start_opens_span_at_request(self):
        self.fake.state = "stopped"
        self.tick(0)
        self.transport("wake-job", "preparing", 2)  # #339: 실제 추론 티켓으로만 켠다
        result = self.tick(2)
        self.assertTrue(result.started)
        spans = self.spans()
        self.assertEqual(spans, [(self.at(2), None, "request", None)])
        self.fake.state = "running"
        self.tick(3)
        self.assertEqual(len(self.spans()), 1)

    def test_manual_start_and_stop_record_span(self):
        with fixture.SessionLocal() as db:
            gas.note_manual_start(db, self.at(0))
            db.commit()
            gas.note_manual_stop(db, self.at(45))
            db.commit()
        self.assertEqual(self.spans(), [(self.at(0), self.at(45), "request", "stop_request")])

    def test_cost_failure_does_not_break_tick(self):
        with patch.object(gpu_cost, "observe", side_effect=RuntimeError("boom")):
            result = self.tick(0)
        self.assertEqual(result.decision, "idle_waiting")
        self.assertEqual(self.state().last_state, "running")


if __name__ == "__main__":
    unittest.main()
