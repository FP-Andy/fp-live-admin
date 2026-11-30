"""앱 서버 사양 바꾸기 Lambda (평소 2코어 ↔ 다경기 4코어).

앱 서버는 자기 자신을 끄고 사양을 바꿀 수 없다(버튼을 누른 콘솔·API 가 그 서버 위에 있다).
그래서 서버 밖의 이 함수가 끄기 → 사양 바꾸기 → 켜기를 한다.

- HTTP(Function URL) 요청: ``{"action": "status" | "scale_up" | "scale_down"}``
  - ``status``: 지금 사양·진행 상태를 돌려준다.
  - ``scale_up``/``scale_down``: 검사 후 **자기 자신을 비동기로 다시 불러**(InvocationType=Event)
    바로 202 를 돌려준다. 끄기 → 켜기가 수 분이라 HTTP 요청 안에서 기다리지 않는다.
- 비동기 작업(자기 호출): stop → stopped 대기 → modify-instance-attribute → start → running 대기.
  진행 상태는 **인스턴스 태그**에 적는다. 앱이 꺼져 있는 동안에도 status 로 읽을 수 있다.
- 켜기가 실패하면(용량 부족 등) **원래 사양으로 되돌려 켠다.** 어떤 경우에도 꺼진 채로
  끝내지 않는 것이 이 함수의 첫 번째 규칙이다.

사양 이름·대상 인스턴스·토큰은 전부 환경변수로 받는다(코드에 박지 않는다).
"""
from __future__ import annotations

import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone

TAG_PREFIX = "fpc:resize-"
# 진행 중으로 보는 상태. 이 상태가 STALE_SECONDS 넘게 갱신되지 않으면 함수가 중간에
# 죽은 것으로 보고 새 요청을 받는다(Lambda 는 최대 15분이라 그보다 길게 살 수 없다).
ACTIVE_STATES = {"requested", "stopping", "modifying", "starting", "rolling_back"}
STALE_SECONDS = 20 * 60
WORKER_MARK = "app-resize-worker"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


class Config:
    def __init__(self) -> None:
        self.instance_id = _env("APP_INSTANCE_ID")
        self.type_normal = _env("APP_TYPE_NORMAL")
        self.type_matchday = _env("APP_TYPE_MATCHDAY")
        self.token = _env("APP_RESIZE_TOKEN")
        self.allowed_origin = _env("APP_RESIZE_ALLOWED_ORIGIN", "*") or "*"
        self.stop_timeout = int(_env("APP_RESIZE_STOP_TIMEOUT_SECONDS", "240") or 240)
        self.start_timeout = int(_env("APP_RESIZE_START_TIMEOUT_SECONDS", "180") or 180)
        self.poll_seconds = float(_env("APP_RESIZE_POLL_SECONDS", "5") or 5)

    def missing(self) -> list[str]:
        names = {
            "APP_INSTANCE_ID": self.instance_id,
            "APP_TYPE_NORMAL": self.type_normal,
            "APP_TYPE_MATCHDAY": self.type_matchday,
            "APP_RESIZE_TOKEN": self.token,
        }
        return [key for key, value in names.items() if not value]

    def mode_of(self, instance_type: str | None) -> str:
        if instance_type and instance_type == self.type_normal:
            return "normal"
        if instance_type and instance_type == self.type_matchday:
            return "matchday"
        return "other"


def _clients():  # pragma: no cover - 실제 AWS 에서만 쓰인다. 시험은 가짜 클라이언트를 넣는다.
    import boto3

    return boto3.client("ec2"), boto3.client("lambda")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _age_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        then = datetime.fromisoformat(value)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()


def _response(cfg: Config, status_code: int, body: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": cfg.allowed_origin,
            "Access-Control-Allow-Headers": "Content-Type, Authorization",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
        },
        "body": json.dumps(body, ensure_ascii=False),
    }


# ---------------------------------------------------------------- EC2 도우미


def _instance(ec2, instance_id: str) -> dict:
    response = ec2.describe_instances(InstanceIds=[instance_id])
    reservations = response.get("Reservations") or []
    if not reservations or not reservations[0].get("Instances"):
        raise RuntimeError("대상 인스턴스를 찾지 못했습니다.")
    return reservations[0]["Instances"][0]


def _tags(instance: dict) -> dict:
    out = {}
    for tag in instance.get("Tags") or []:
        key = tag.get("Key") or ""
        if key.startswith(TAG_PREFIX):
            out[key[len(TAG_PREFIX):]] = tag.get("Value") or ""
    return out


def _write_tags(ec2, instance_id: str, **values: str | None) -> None:
    tags = [{"Key": TAG_PREFIX + key, "Value": str(value or "")[:255]} for key, value in values.items()]
    tags.append({"Key": TAG_PREFIX + "updated-at", "Value": _now()})
    ec2.create_tags(Resources=[instance_id], Tags=tags)


def _status_body(cfg: Config, instance: dict) -> dict:
    tags = _tags(instance)
    instance_type = instance.get("InstanceType")
    resize_state = tags.get("state") or "idle"
    age = _age_seconds(tags.get("updated-at"))
    stale = resize_state in ACTIVE_STATES and age is not None and age > STALE_SECONDS
    return {
        "ok": True,
        "provider": "aws",
        "instance_id": instance.get("InstanceId"),
        "instance_name": next((t["Value"] for t in instance.get("Tags") or [] if t.get("Key") == "Name"), None),
        "state": (instance.get("State") or {}).get("Name", "unknown"),
        "instance_type": instance_type,
        "mode": cfg.mode_of(instance_type),
        "types": {"normal": cfg.type_normal, "matchday": cfg.type_matchday},
        "mode_since": tags.get("mode-since") or None,
        "resize": {
            "state": resize_state,
            "in_progress": resize_state in ACTIVE_STATES and not stale,
            "stale": stale,
            "request_id": tags.get("request-id") or None,
            "target_type": tags.get("target") or None,
            "from_type": tags.get("from") or None,
            "started_at": tags.get("started-at") or None,
            "finished_at": tags.get("finished-at") or None,
            "updated_at": tags.get("updated-at") or None,
            "message": tags.get("message") or None,
        },
    }


# ---------------------------------------------------------------- HTTP 요청


def handle_http(event: dict, context, ec2, lam, cfg: Config) -> dict:
    method = ((event.get("requestContext") or {}).get("http") or {}).get("method")
    if method == "OPTIONS":
        return _response(cfg, 200, {"ok": True})

    missing = cfg.missing()
    if missing:
        # 토큰 없이 열린 함수가 되지 않게, 설정이 빠지면 아무것도 하지 않는다.
        return _response(cfg, 503, {"ok": False, "detail": "설정 누락: " + ", ".join(missing)})

    headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
    supplied = str(headers.get("authorization") or "")
    if not hmac.compare_digest(supplied.encode(), f"Bearer {cfg.token}".encode()):
        return _response(cfg, 401, {"ok": False, "detail": "Unauthorized"})

    try:
        body = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            import base64

            body = base64.b64decode(body).decode()
        payload = json.loads(body)
    except Exception:
        payload = {}
    action = str((payload or {}).get("action") or "").strip().lower()
    if action not in {"status", "scale_up", "scale_down"}:
        return _response(cfg, 400, {"ok": False, "detail": "Invalid action"})

    try:
        instance = _instance(ec2, cfg.instance_id)
    except Exception as ex:
        return _response(cfg, 502, {"ok": False, "detail": f"상태 확인 실패: {ex}"})
    status = _status_body(cfg, instance)
    if action == "status":
        return _response(cfg, 200, status)

    target = cfg.type_matchday if action == "scale_up" else cfg.type_normal
    current = status["instance_type"]
    if status["resize"]["in_progress"]:
        return _response(cfg, 409, {**status, "ok": False, "code": "in_progress", "detail": "이미 사양을 바꾸는 중입니다."})
    if current == target:
        return _response(cfg, 409, {**status, "ok": False, "code": "same_type", "detail": f"이미 {target} 입니다."})
    if status["state"] not in {"running", "stopped"}:
        return _response(cfg, 409, {**status, "ok": False, "code": "busy_state", "detail": f"서버가 {status['state']} 상태라 지금은 바꿀 수 없습니다."})

    request_id = str(uuid.uuid4())
    started_at = _now()
    _write_tags(ec2, cfg.instance_id, state="requested", **{
        "request-id": request_id, "target": target, "from": current, "started-at": started_at,
        "finished-at": "", "message": "요청 받음",
    })
    worker_event = {
        "worker": WORKER_MARK,
        "request_id": request_id,
        "target_type": target,
        "original_type": current,
        "original_state": status["state"],
        "requested_by": str(payload.get("requested_by") or "")[:120],
    }
    try:
        function = getattr(context, "invoked_function_arn", None) or getattr(context, "function_name", None) \
            or os.getenv("AWS_LAMBDA_FUNCTION_NAME")
        lam.invoke(FunctionName=function, InvocationType="Event", Payload=json.dumps(worker_event).encode())
    except Exception as ex:
        _write_tags(ec2, cfg.instance_id, state="failed", message=f"작업 시작 실패: {ex}", **{"finished-at": _now()})
        return _response(cfg, 502, {"ok": False, "detail": f"작업을 시작하지 못했습니다: {ex}"})

    status["resize"].update(state="requested", in_progress=True, request_id=request_id, target_type=target,
                            from_type=current, started_at=started_at, message="요청 받음")
    return _response(cfg, 202, {**status, "accepted": True, "detail": "요청을 받았습니다. 1~2분 뒤 다시 켜집니다."})


# ---------------------------------------------------------------- 비동기 작업


class _Worker:
    def __init__(self, ec2, cfg: Config, request_id: str, sleep=time.sleep, clock=time.monotonic):
        self.ec2, self.cfg, self.request_id = ec2, cfg, request_id
        self.sleep, self.clock = sleep, clock

    def tag(self, **values) -> None:
        try:
            _write_tags(self.ec2, self.cfg.instance_id, **values)
        except Exception:
            pass  # 태그는 기록일 뿐이다. 기록 실패로 서버를 꺼진 채 두지 않는다.

    def state(self) -> str:
        return (_instance(self.ec2, self.cfg.instance_id).get("State") or {}).get("Name", "unknown")

    def wait_for(self, wanted: str, timeout: float, *, give_up_on: tuple[str, ...] = ()) -> str:
        deadline = self.clock() + timeout
        while True:
            current = self.state()
            if current == wanted or current in give_up_on:
                return current
            if self.clock() >= deadline:
                return current
            self.sleep(self.cfg.poll_seconds)

    def start_and_wait(self) -> tuple[bool, str]:
        try:
            self.ec2.start_instances(InstanceIds=[self.cfg.instance_id])
        except Exception as ex:
            return False, _short_error(ex)
        # pending 에서 다시 stopped 로 떨어지면(용량 부족이 늦게 드러나는 경우) 기다리지 않는다.
        final = self.wait_for("running", self.cfg.start_timeout, give_up_on=("stopped", "terminated"))
        if final == "running":
            return True, "running"
        return False, f"켜지지 않음({final})"

    def ensure_running(self, original_type: str, reason: str) -> dict:
        """원래 사양으로 되돌려 켠다. 여기서도 실패하면 몇 번 더 시도한다."""
        self.tag(state="rolling_back", message=f"되돌리는 중: {reason}")
        current = self.state()
        if current in {"stopping", "pending"}:
            current = self.wait_for("stopped" if current == "stopping" else "running", self.cfg.stop_timeout,
                                    give_up_on=("stopped", "running"))
        if current == "running":
            self.tag(state="rolled_back", message=f"원래대로 켜져 있음: {reason}", **{"finished-at": _now()})
            return {"ok": False, "result": "rolled_back", "detail": reason}
        last = reason
        for attempt in range(3):
            try:
                instance = _instance(self.ec2, self.cfg.instance_id)
                if instance.get("InstanceType") != original_type:
                    self.ec2.modify_instance_attribute(InstanceId=self.cfg.instance_id,
                                                       InstanceType={"Value": original_type})
            except Exception as ex:
                last = f"원래 사양 되돌리기 실패: {_short_error(ex)}"
            ok, detail = self.start_and_wait()
            if ok:
                self.tag(state="rolled_back", message=f"원래 사양으로 다시 켬: {reason}", **{"finished-at": _now()})
                return {"ok": False, "result": "rolled_back", "detail": reason}
            last = detail
            self.sleep(self.cfg.poll_seconds)
        self.tag(state="failed_off", message=f"꺼진 상태 · 직접 켜야 함: {last}", **{"finished-at": _now()})
        return {"ok": False, "result": "failed_off", "detail": last}

    def run(self, target_type: str, original_type: str) -> dict:
        self.tag(state="stopping", message="끄는 중")
        try:
            self.ec2.stop_instances(InstanceIds=[self.cfg.instance_id])
        except Exception as ex:
            return self.ensure_running(original_type, f"끄기 실패: {_short_error(ex)}")
        final = self.wait_for("stopped", self.cfg.stop_timeout)
        if final != "stopped":
            return self.ensure_running(original_type, f"제때 꺼지지 않음({final})")

        self.tag(state="modifying", message=f"{target_type} 로 바꾸는 중")
        try:
            self.ec2.modify_instance_attribute(InstanceId=self.cfg.instance_id, InstanceType={"Value": target_type})
        except Exception as ex:
            return self.ensure_running(original_type, f"사양 바꾸기 실패: {_short_error(ex)}")

        self.tag(state="starting", message="켜는 중")
        ok, detail = self.start_and_wait()
        if not ok:
            return self.ensure_running(original_type, f"{target_type} 로 켜기 실패: {detail}")
        finished = _now()
        self.tag(state="done", message=f"{target_type} 로 켜짐", **{"finished-at": finished, "mode-since": finished})
        return {"ok": True, "result": "done", "instance_type": target_type}


def _short_error(ex: Exception) -> str:
    code = getattr(ex, "response", {}).get("Error", {}).get("Code") if hasattr(ex, "response") else None
    text = str(ex)
    return f"{code}: {text}"[:200] if code else text[:200]


def handle_worker(event: dict, ec2, cfg: Config, sleep=time.sleep, clock=time.monotonic) -> dict:
    request_id = str(event.get("request_id") or "")
    instance = _instance(ec2, cfg.instance_id)
    tags = _tags(instance)
    # 다른 요청이 이미 태그를 가져갔으면(중복 호출·재시도) 이 작업은 손대지 않는다.
    if tags.get("request-id") != request_id or tags.get("state") != "requested":
        return {"ok": False, "result": "ignored", "detail": "다른 요청이 진행 중이거나 이미 처리됨"}
    target = str(event.get("target_type") or "")
    original = str(event.get("original_type") or instance.get("InstanceType") or "")
    if target not in {cfg.type_normal, cfg.type_matchday}:
        _write_tags(ec2, cfg.instance_id, state="failed", message="허용되지 않은 사양", **{"finished-at": _now()})
        return {"ok": False, "result": "failed", "detail": "허용되지 않은 사양"}
    return _Worker(ec2, cfg, request_id, sleep=sleep, clock=clock).run(target, original)


def lambda_handler(event, context, ec2=None, lam=None, cfg: Config | None = None, sleep=time.sleep,
                   clock=time.monotonic):
    cfg = cfg or Config()
    if ec2 is None or lam is None:
        ec2, lam = _clients()
    event = event or {}
    # 비동기 자기 호출은 HTTP 모양(requestContext·body)이 아니라 작업 내용 그 자체로 온다.
    # Function URL 로 들어온 요청은 언제나 requestContext 를 가지므로 바깥에서 흉내 낼 수 없다.
    if event.get("worker") == WORKER_MARK and "requestContext" not in event and "body" not in event:
        if cfg.missing():
            return {"ok": False, "detail": "설정 누락"}
        return handle_worker(event, ec2, cfg, sleep=sleep, clock=clock)
    return handle_http(event, context, ec2, lam, cfg)
