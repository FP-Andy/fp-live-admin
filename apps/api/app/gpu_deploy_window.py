"""운영 배포 때 GPU 를 잠깐만 켠다 (2026-12-09 승준: "GPU 를 미리 켜지 않아도 배포되게").

배포 워크플로는 새 코트사이드 작업자가 GPU(T4)에 붙는지 `nvidia-smi` 로 확인한다. GPU 가 꺼져 있으면
그 확인이 실패해 배포가 멈췄다 — 그래서 배포 전에 사람이 System 화면에서 GPU 를 켜 둬야 했다.

    python -m app.gpu_deploy_window ensure-on   # 꺼져 있으면 켜고 켜질 때까지 기다린다. 마지막 줄: 원래 켜져 있었나(true/false)
    python -m app.gpu_deploy_window restore     # 배포가 켠 GPU 를 다시 끈다(그사이 GPU 일이 생겼으면 그대로 둔다)

- 켜고 끄는 것은 System 화면·자동 끄기와 같은 제어 URL(media-control Lambda)의 status/start/stop 뿐이다.
- 켜고 끈 사실은 자동 끄기 상태(gpu_auto_stop_state)와 감사 로그(GPU_DEPLOY_START/STOP)에 남긴다 —
  자동 끄기가 "방금 누가 켰다"를 알고 유휴 시간을 새로 재게 하고, 화면에서 이유를 볼 수 있게.
- restore 는 실패해도 배포를 실패로 만들지 않는다(끄지 못하면 자동 끄기가 30분 뒤 끈다).
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timedelta
from typing import Callable

import httpx

from . import gpu_auto_stop as gas

START_WAIT_SECONDS = 8 * 60      # 끄는 중(약 6분 30초)이었으면 다 꺼진 뒤 켜야 해서 넉넉히
POLL_SECONDS = 10


def control_request(action: str) -> dict:
    """System 화면(main._highlight_worker_control_request)과 같은 요청."""
    url = os.getenv("HIGHLIGHT_WORKER_CONTROL_URL", "").strip()
    if not url:
        raise RuntimeError("HIGHLIGHT_WORKER_CONTROL_URL 이 없습니다")
    token = os.getenv("HIGHLIGHT_WORKER_CONTROL_TOKEN", "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    payload = {
        "action": action,
        "instance_id": os.getenv("HIGHLIGHT_WORKER_INSTANCE_ID", "").strip() or None,
        "instance_name": os.getenv("HIGHLIGHT_WORKER_INSTANCE_NAME", "fhl-gpu-worker").strip() or "fhl-gpu-worker",
        "confirmed_live_action": False,
    }
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("제어 응답이 올바르지 않습니다")
    return data


def _state(control: Callable[[str], dict]) -> str:
    return str(control("status").get("state") or "unknown").lower()


def _audit(db, action: str, details: dict, now: datetime) -> None:
    from .models import AuditLog
    db.add(AuditLog(actor_id=None, actor_name="deploy", actor_role="SYSTEM", action=action,
                    target_type="system", target_id=gas.STATE_ID, severity="INFO", details=details, created_at=now))


def ensure_on(control: Callable[[str], dict] = control_request, *, session_factory=None,
              sleep: Callable[[float], None] = time.sleep, clock: Callable[[], datetime] = datetime.utcnow,
              wait_seconds: int = START_WAIT_SECONDS, log: Callable[[str], None] = print) -> bool:
    """GPU 를 켜진 상태로 만든다. 돌려주는 값 = 원래 켜져 있었나. 시간 안에 못 켜면 RuntimeError."""
    state = _state(control)
    if state == "running":
        log("GPU 이미 켜져 있음 — 배포 뒤에도 그대로 둡니다")
        return True
    deadline = clock() + timedelta(seconds=wait_seconds)
    started = False
    while clock() < deadline:
        if state == "running":
            break
        if state in ("stopped",) and not started:
            control("start")
            started = True
            log("GPU 가 꺼져 있어 배포 확인용으로 켭니다")
            if session_factory:
                with session_factory() as db:
                    now = clock()
                    gas.note_manual_start(db, now)  # 유휴 시간을 지금부터 다시 잰다
                    _audit(db, "GPU_DEPLOY_START", {"reason": "deploy preflight"}, now)
                    db.commit()
        elif state == "stopping":
            log("GPU 를 끄는 중 — 다 꺼지면 켭니다")
        sleep(POLL_SECONDS)
        state = _state(control)
    if state != "running":
        raise RuntimeError(f"GPU 를 {wait_seconds // 60}분 안에 켜지 못했습니다(지금 {state})")
    log("GPU 켜짐")
    return False


def restore(control: Callable[[str], dict] = control_request, *, session_factory=None,
            clock: Callable[[], datetime] = datetime.utcnow, log: Callable[[str], None] = print,
            settings: gas.Settings | None = None) -> str:
    """배포가 켠 GPU 를 끈다. 그사이 GPU 일이 생겼거나 누가 코트사이드 작업 화면을 쓰고 있으면 그대로 둔다."""
    settings = settings or gas.Settings.from_env()
    if _state(control) != "running":
        log("GPU 가 이미 켜져 있지 않음 — 할 일 없음")
        return "not_running"
    if session_factory:
        with session_factory() as db:
            now = clock()
            blockers = gas.manual_stop_blockers(db, now, settings)
            work = gas.collect_gpu_work(db, now, settings, lambda: None, None)
            fresh = timedelta(minutes=settings.presence_fresh_minutes)
            recent_screen = any(seen is not None and now - seen <= fresh
                                for seen in (work.presence_at, work.courtside_screen_at))
            if blockers or recent_screen:
                reason = ", ".join(blockers) or "코트사이드 작업 화면 사용 중"
                log(f"GPU 를 쓰는 중이라 켜 둡니다({reason}) — 자동 끄기가 이어서 봅니다")
                _audit(db, "GPU_DEPLOY_KEEP", {"reason": reason}, now)
                db.commit()
                return "kept"
            control("stop")
            row = gas.load_state(db)
            row.running_since = None
            row.last_state = "stopping"
            row.last_stop_requested_at = now
            row.warned_at = None
            row.start_pending_reason = None
            row.updated_at = now
            gas.gpu_cost.safe(gas.gpu_cost.mark_off, db, now, "stop_request")
            _audit(db, "GPU_DEPLOY_STOP", {"reason": "deploy preflight done"}, now)
            db.commit()
    else:
        control("stop")
    log("배포 확인이 끝나 GPU 를 다시 끕니다")
    return "stopped"


def main(argv: list[str]) -> int:
    from .db import SessionLocal
    command = argv[1] if len(argv) > 1 else ""
    if command == "ensure-on":
        was_running = ensure_on(session_factory=SessionLocal, log=lambda m: print(m, file=sys.stderr))
        print("true" if was_running else "false")
        return 0
    if command == "restore":
        try:
            print(restore(session_factory=SessionLocal, log=lambda m: print(m, file=sys.stderr)))
        except Exception as exc:  # 배포를 실패로 만들지 않는다 — 자동 끄기가 이어서 끈다
            print(f"GPU 를 다시 끄지 못했습니다: {exc}", file=sys.stderr)
            print("error")
        return 0
    print("usage: python -m app.gpu_deploy_window ensure-on|restore", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
