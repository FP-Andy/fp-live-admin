"""앱 서버 사양 바꾸기 Lambda 단위 시험. AWS 에 접속하지 않는다(가짜 EC2·Lambda 클라이언트).

실행: python -m unittest infra/aws/app-resize-lambda/test_lambda_function.py -v
(boto3 없이도 돈다 — 실제 클라이언트는 lambda_handler 에 아무것도 넘기지 않을 때만 만든다.)
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lambda_function as lf  # noqa: E402

NORMAL, MATCHDAY, IID, TOKEN = "m7i-flex.large", "c7i-flex.xlarge", "i-0app", "secret-token"


class ClientError(Exception):
    def __init__(self, code, message="boom"):
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


class FakeEc2:
    """상태가 있는 EC2 흉내: stop → stopping → stopped, start → pending → running."""

    def __init__(self, instance_type=NORMAL, state="running"):
        self.type, self.state, self.tags = instance_type, state, {"Name": "live-admin-app"}
        self.calls = []
        self.start_failures = {}  # 사양 → 실패 횟수(용량 부족 흉내)
        self.late_failure_types = set()  # pending 뒤 stopped 로 떨어지는 사양
        self.pending_steps = 0

    def describe_instances(self, InstanceIds):
        assert InstanceIds == [IID]
        # 시간이 흐르는 것처럼: 조회할 때마다 전이 상태가 한 단계 진행된다.
        if self.state == "stopping":
            self.state = "stopped"
        elif self.state == "pending":
            self.state = "stopped" if self.type in self.late_failure_types else "running"
        tags = [{"Key": k, "Value": v} for k, v in self.tags.items()]
        return {"Reservations": [{"Instances": [{"InstanceId": IID, "InstanceType": self.type,
                                                  "State": {"Name": self.state}, "Tags": tags}]}]}

    def create_tags(self, Resources, Tags):
        assert Resources == [IID]
        for tag in Tags:
            assert len(tag["Value"]) <= 256
            self.tags[tag["Key"]] = tag["Value"]

    def stop_instances(self, InstanceIds):
        self.calls.append(("stop", self.type))
        self.state = "stopping"

    def start_instances(self, InstanceIds):
        self.calls.append(("start", self.type))
        if self.start_failures.get(self.type, 0) > 0:
            self.start_failures[self.type] -= 1
            raise ClientError("InsufficientInstanceCapacity", "용량 부족")
        self.state = "pending"

    def modify_instance_attribute(self, InstanceId, InstanceType):
        assert self.state == "stopped", "켜진 채로 사양을 바꾸면 안 된다"
        self.calls.append(("modify", InstanceType["Value"]))
        self.type = InstanceType["Value"]


class FakeLambda:
    def __init__(self):
        self.invocations = []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.invocations.append({"function": FunctionName, "type": InvocationType, "payload": json.loads(Payload)})
        return {"StatusCode": 202}


class Ctx:
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:fpc-app-resize"


def cfg():
    c = lf.Config.__new__(lf.Config)
    c.instance_id, c.type_normal, c.type_matchday, c.token = IID, NORMAL, MATCHDAY, TOKEN
    c.allowed_origin, c.stop_timeout, c.start_timeout, c.poll_seconds = "*", 60, 60, 0
    return c


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(seconds, 1)


class AppResizeLambdaTests(unittest.TestCase):
    def setUp(self):
        self.ec2, self.lam, self.cfg, self.clock = FakeEc2(), FakeLambda(), cfg(), Clock()

    def http(self, action, token=TOKEN):
        event = {"requestContext": {"http": {"method": "POST"}},
                 "headers": {"Authorization": f"Bearer {token}"} if token else {},
                 "body": json.dumps({"action": action, "requested_by": "관리자"})}
        res = lf.lambda_handler(event, Ctx(), ec2=self.ec2, lam=self.lam, cfg=self.cfg)
        return res["statusCode"], json.loads(res["body"])

    def run_worker(self):
        """HTTP 가 남긴 비동기 호출을 실제 Lambda 처럼 그 다음에 실행한다."""
        call = self.lam.invocations[-1]
        self.assertEqual(call["type"], "Event")
        self.assertEqual(call["function"], Ctx.invoked_function_arn)
        return lf.lambda_handler(call["payload"], Ctx(), ec2=self.ec2, lam=self.lam, cfg=self.cfg,
                                 sleep=self.clock.sleep, clock=self.clock)

    def test_status_reports_mode_without_touching_server(self):
        code, body = self.http("status")
        self.assertEqual(code, 200)
        self.assertEqual((body["mode"], body["instance_type"], body["resize"]["state"]), ("normal", NORMAL, "idle"))
        self.assertEqual(body["types"], {"normal": NORMAL, "matchday": MATCHDAY})
        self.assertEqual(self.ec2.calls, [])
        self.assertEqual(self.lam.invocations, [])

    def test_scale_up_returns_202_then_worker_stops_modifies_starts(self):
        code, body = self.http("scale_up")
        self.assertEqual(code, 202)
        self.assertTrue(body["accepted"])
        self.assertEqual(self.ec2.calls, [], "HTTP 요청 안에서는 서버를 건드리지 않는다")
        self.assertEqual(self.ec2.tags["fpc:resize-state"], "requested")
        result = self.run_worker()
        self.assertEqual(result["result"], "done")
        self.assertEqual(self.ec2.calls, [("stop", NORMAL), ("modify", MATCHDAY), ("start", MATCHDAY)])
        self.assertEqual((self.ec2.type, self.ec2.state), (MATCHDAY, "running"))
        code, status = self.http("status")
        self.assertEqual((status["mode"], status["resize"]["state"]), ("matchday", "done"))
        self.assertTrue(status["mode_since"])
        self.assertFalse(status["resize"]["in_progress"])

    def test_scale_down_returns_to_normal(self):
        self.ec2.type = MATCHDAY
        self.assertEqual(self.http("scale_down")[0], 202)
        self.assertEqual(self.run_worker()["result"], "done")
        self.assertEqual((self.ec2.type, self.ec2.state), (NORMAL, "running"))

    def test_start_failure_rolls_back_to_original_type_and_runs(self):
        self.ec2.start_failures[MATCHDAY] = 1
        self.assertEqual(self.http("scale_up")[0], 202)
        result = self.run_worker()
        self.assertEqual(result["result"], "rolled_back")
        self.assertIn("InsufficientInstanceCapacity", result["detail"])
        self.assertEqual((self.ec2.type, self.ec2.state), (NORMAL, "running"), "꺼진 채로 끝나면 안 된다")
        self.assertEqual(self.ec2.calls[-2:], [("modify", NORMAL), ("start", NORMAL)])
        self.assertEqual(self.ec2.tags["fpc:resize-state"], "rolled_back")

    def test_late_capacity_failure_after_pending_also_rolls_back(self):
        self.ec2.late_failure_types.add(MATCHDAY)
        self.assertEqual(self.http("scale_up")[0], 202)
        self.assertEqual(self.run_worker()["result"], "rolled_back")
        self.assertEqual((self.ec2.type, self.ec2.state), (NORMAL, "running"))

    def test_rollback_retries_and_reports_failed_off_only_when_everything_fails(self):
        self.ec2.start_failures = {MATCHDAY: 1, NORMAL: 99}
        self.http("scale_up")
        result = self.run_worker()
        self.assertEqual(result["result"], "failed_off")
        self.assertEqual(self.ec2.tags["fpc:resize-state"], "failed_off")
        self.assertEqual([c for c in self.ec2.calls if c == ("start", NORMAL)], [("start", NORMAL)] * 3)

    def test_same_type_is_rejected(self):
        code, body = self.http("scale_down")
        self.assertEqual((code, body["code"]), (409, "same_type"))
        self.assertEqual(self.lam.invocations, [])
        self.assertNotIn("fpc:resize-state", self.ec2.tags)

    def test_bad_or_missing_token_is_rejected(self):
        self.assertEqual(self.http("status", token="wrong")[0], 401)
        self.assertEqual(self.http("scale_up", token=None)[0], 401)
        self.assertEqual(self.ec2.calls, [])
        self.assertEqual(self.lam.invocations, [])

    def test_missing_configuration_refuses_everything(self):
        self.cfg.token = ""
        code, body = self.http("status", token="")
        self.assertEqual(code, 503)
        self.assertIn("APP_RESIZE_TOKEN", body["detail"])

    def test_duplicate_while_in_progress_is_rejected(self):
        self.assertEqual(self.http("scale_up")[0], 202)
        code, body = self.http("scale_up")
        self.assertEqual((code, body["code"]), (409, "in_progress"))
        self.assertEqual(len(self.lam.invocations), 1)

    def test_stale_in_progress_tag_does_not_block_forever(self):
        self.ec2.tags.update({"fpc:resize-state": "stopping", "fpc:resize-updated-at": "2026-01-01T00:00:00+00:00"})
        code, body = self.http("status")
        self.assertTrue(body["resize"]["stale"])
        self.assertEqual(self.http("scale_up")[0], 202)

    def test_worker_ignores_superseded_request(self):
        self.http("scale_up")
        stale = dict(self.lam.invocations[-1]["payload"], request_id="old")
        result = lf.lambda_handler(stale, Ctx(), ec2=self.ec2, lam=self.lam, cfg=self.cfg, sleep=self.clock.sleep, clock=self.clock)
        self.assertEqual(result["result"], "ignored")
        self.assertEqual(self.ec2.calls, [])

    def test_http_event_cannot_impersonate_worker(self):
        event = {"worker": lf.WORKER_MARK, "requestContext": {"http": {"method": "POST"}}, "headers": {},
                 "body": json.dumps({"action": "scale_up"})}
        res = lf.lambda_handler(event, Ctx(), ec2=self.ec2, lam=self.lam, cfg=self.cfg)
        self.assertEqual(res["statusCode"], 401)

    def test_invalid_action(self):
        self.assertEqual(self.http("reboot")[0], 400)

    def test_stop_timeout_leaves_server_running(self):
        class StuckEc2(FakeEc2):
            def stop_instances(self, InstanceIds):
                self.calls.append(("stop", self.type))  # 끄기 요청이 먹지 않는다

        self.ec2 = StuckEc2()
        self.http("scale_up")
        result = self.run_worker()
        self.assertEqual(result["result"], "rolled_back")
        self.assertEqual((self.ec2.type, self.ec2.state), (NORMAL, "running"))
        self.assertNotIn(("modify", MATCHDAY), self.ec2.calls)


if __name__ == "__main__":
    unittest.main()
