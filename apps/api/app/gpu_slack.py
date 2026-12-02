"""GPU 자동 끄기 슬랙 개인 DM + [계속 사용] 버튼 (2026-12-02).

- 비밀값 ``GPU_SLACK_BOT_TOKEN``(xoxb, ``chat:write``)·``GPU_SLACK_SIGNING_SECRET`` 은 서버 env 에만 둔다.
  토큰이 없으면 DM 을 보내지 않고 기존 채널 웹후크만 쓴다(배포해도 동작이 깨지지 않는다).
- 사람 매칭: FPC ``users`` 에는 이메일이 없어 ``users.lookupByEmail`` 을 쓰지 않는다. 일정 알림이 쓰는
  이름표 ``SCHEDULE_SLACK_MENTION_MAP_JSON``(FPC 이름 → ``<@U…>`` 또는 ``U…``)으로 슬랙 사용자 ID 를 얻는다.
- 대상: GPU 를 쓰던 코트사이드 경기의 작업자(``courtside_editors``) → 지정이 없으면 그 경기 최근 활동자
  (``courtside_presence``·화면 신호) → FHL·방송 그래픽 작업을 넣은 사람(``owner_id``). 합쳐 중복 제거.
- 밤에도 DM 을 보낸다(12-02 승준). 필요하면 ``GPU_AUTO_STOP_QUIET_HOURS=23-08`` 처럼 넣어 그 시간 DM 만 생략.
- [계속 사용] 버튼: ``POST /api/slack/interactions`` — 슬랙 서명(``X-Slack-Signature``, 5분 안 타임스탬프)이
  맞을 때만 예고를 취소한다. 세션 인증은 받지 않지만 서명 없이는 무조건 401.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qs

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import gpu_auto_stop as gas
from .db import get_db
from .models import AuditLog, BroadcastOverlayProject, CourtsideEditor, CourtsidePresence, HighlightJob, User

logger = logging.getLogger("gpu_slack")
router = APIRouter()

KEEP_ACTION = "gpu_keep_using"
SLACK_API = "https://slack.com/api/chat.postMessage"
SIGNATURE_MAX_AGE = 300

# 코트사이드 FPC 계정 이름(영문) → 일정 이름표(SCHEDULE_SLACK_MENTION_MAP_JSON)에 있는 사람 이름.
# 이름표는 FLA 담당자 한글 이름으로 되어 있어, 영문 계정으로 일하는 코트사이드 작업자를 못 찾던 것을 잇는다.
# (2026-12-02 승준 확인) 바뀌면 GPU_SLACK_NAME_ALIASES_JSON 으로 통째로 덮어쓴다.
DEFAULT_NAME_ALIASES = {"jack": "이상준", "joseph": "변승준", "andy": "이용근", "jay": "임재형", "shawn": "백승민"}


@dataclass(frozen=True)
class SlackSettings:
    bot_token: str
    signing_secret: str
    quiet_start: int | None
    quiet_end: int | None
    console_url: str
    mention_map: dict
    name_aliases: dict = None
    fallback_ids: tuple = ()

    @classmethod
    def from_env(cls) -> "SlackSettings":
        start, end = parse_quiet_hours(os.getenv("GPU_AUTO_STOP_QUIET_HOURS", ""))
        origin = (os.getenv("GPU_NOTICE_CONSOLE_ORIGIN", "").strip()
                  or os.getenv("COURTSIDE_PUBLIC_ORIGIN", "").strip()
                  or "https://console.fineludens.kr").rstrip("/")
        return cls(
            bot_token=os.getenv("GPU_SLACK_BOT_TOKEN", "").strip(),
            signing_secret=os.getenv("GPU_SLACK_SIGNING_SECRET", "").strip(),
            quiet_start=start,
            quiet_end=end,
            console_url=origin + "/admin/system",
            mention_map=(mention := parse_mention_map(os.getenv("SCHEDULE_SLACK_MENTION_MAP_JSON", ""))),
            name_aliases=parse_name_aliases(os.getenv("GPU_SLACK_NAME_ALIASES_JSON", "")),
            # 작업자를 못 찾았을 때 대신 받을 사람(이름표 이름, 쉼표로 여럿). 기본은 승준.
            fallback_ids=tuple(dict.fromkeys(
                mention[name] for name in (n.strip() for n in os.getenv("GPU_SLACK_FALLBACK_NAMES", "변승준").split(","))
                if name and name in mention
            )),
        )


def parse_name_aliases(raw: str) -> dict:
    """``{"jack": "이상준"}`` — 비었거나 형식이 틀리면 기본값."""
    try:
        parsed = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError:
        parsed = None
    source = parsed if isinstance(parsed, dict) else DEFAULT_NAME_ALIASES
    return {str(k).strip().lower(): str(v).strip() for k, v in source.items() if str(k).strip() and str(v).strip()}


def parse_quiet_hours(value: str) -> tuple[int | None, int | None]:
    """``23-08`` → (23, 8). 비우거나 ``off`` 면 밤 생략 없음."""
    match = re.fullmatch(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*", value or "")
    if not match:
        return None, None
    start, end = int(match.group(1)), int(match.group(2))
    if not (0 <= start <= 23 and 0 <= end <= 23) or start == end:
        return None, None
    return start, end


def is_quiet(now: datetime, settings: SlackSettings) -> bool:
    if settings.quiet_start is None or settings.quiet_end is None:
        return False
    hour = (now + gas.KST_OFFSET).hour
    if settings.quiet_start < settings.quiet_end:
        return settings.quiet_start <= hour < settings.quiet_end
    return hour >= settings.quiet_start or hour < settings.quiet_end


def parse_mention_map(raw: str) -> dict:
    """일정 알림 이름표(main._schedule_slack_mention_map 과 같은 형식)에서 FPC 이름 → 슬랙 ID."""
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out = {}
    for name, value in parsed.items():
        slack_id = slack_user_id(str(value))
        if str(name).strip() and slack_id:
            out[str(name).strip()] = slack_id
    return out


def slack_user_id(value: str) -> str | None:
    """``<@U123>``·``<@U123|이름>``·``U123`` → ``U123``. 그룹 멘션(``<!subteam…>``)이나 이름은 DM 불가."""
    raw = value.strip()
    match = re.fullmatch(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", raw) or re.fullmatch(r"([UW][A-Z0-9]+)", raw)
    return match.group(1) if match else None


def target_user_ids(db: Session, state, now: datetime) -> list[str]:
    """GPU 를 쓰던 사람(FPC 사용자 ID). 위 모듈 설명의 우선순위대로 모은다."""
    since = max(value for value in (state.running_since, now - timedelta(hours=12)) if value is not None)
    users: list[str] = []

    def add(ids):
        for ident in ids:
            if ident and ident not in users:
                users.append(ident)

    presence = db.execute(select(CourtsidePresence.match_id, CourtsidePresence.user_id)
                          .where(CourtsidePresence.updated_at >= since)).all()
    screens = db.execute(select(gas.GpuScreenActivity.match_id, gas.GpuScreenActivity.user_id)
                         .where(gas.GpuScreenActivity.surface == "courtside",
                                gas.GpuScreenActivity.match_id.is_not(None),
                                gas.GpuScreenActivity.last_input_at >= since)).all()
    by_match: dict[str, list[str]] = {}
    for match_id, user_id in list(presence) + list(screens):
        by_match.setdefault(str(match_id), []).append(user_id)
    for match_id, recent in by_match.items():
        try:
            editors = db.scalars(select(CourtsideEditor.user_id)
                                 .where(CourtsideEditor.match_id == _uuid(match_id))).all()
        except ValueError:
            editors = []
        add(sorted(editors) if editors else recent)

    for model, modes in ((HighlightJob, gas.GPU_HIGHLIGHT_MODES), (BroadcastOverlayProject, None)):
        query = select(model.owner_id).where(model.updated_at >= since, model.owner_id.is_not(None))
        if modes:
            query = query.where(model.mode.in_(modes))
        add(db.scalars(query).all())
    return users


def _uuid(value: str):
    import uuid
    return uuid.UUID(str(value))


def resolve_slack_id(settings: SlackSettings, *names: str) -> str | None:
    """FPC 이름(또는 계정 ID) → 슬랙 ID. 이름표에 바로 있으면 그것, 없으면 별칭(영문 계정 → 한글 이름)으로."""
    aliases = settings.name_aliases if settings.name_aliases is not None else parse_name_aliases("")
    for raw in names:
        name = (raw or "").strip()
        if not name:
            continue
        found = settings.mention_map.get(name) or settings.mention_map.get(aliases.get(name.lower(), ""))
        if found:
            return found
    return None


def slack_targets(db: Session, state, now: datetime, settings: SlackSettings) -> list[str]:
    ids = target_user_ids(db, state, now)
    names = dict(db.execute(select(User.id, User.name).where(User.id.in_(ids))).all()) if ids else {}
    out: list[str] = []
    for ident in ids:
        slack_id = resolve_slack_id(settings, names.get(ident) or "", ident)
        if slack_id and slack_id not in out:
            out.append(slack_id)
    # 아무도 못 찾았으면(이름표에 없음·FPA 작업처럼 넣은 사람 기록 없음) 대체 수신자에게.
    return out or list(settings.fallback_ids)


def post_message(token: str, channel: str, text: str, blocks: list | None = None) -> dict:
    with httpx.Client(timeout=5.0) as client:
        response = client.post(SLACK_API, headers={"Authorization": "Bearer " + token},
                               json={"channel": channel, "text": text, **({"blocks": blocks} if blocks else {})})
        response.raise_for_status()
        data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"slack: {data.get('error') or 'unknown'}")
    return data


def warn_blocks(text: str, console_url: str) -> list:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "actions", "elements": [
            {"type": "button", "action_id": KEEP_ACTION, "style": "primary", "value": "keep",
             "text": {"type": "plain_text", "text": "계속 사용"}},
            {"type": "button", "action_id": "gpu_open_console", "url": console_url,
             "text": {"type": "plain_text", "text": "콘솔 열기"}},
        ]},
    ]


def make_direct_notifier(settings: SlackSettings | None = None):
    """gas.run_tick 의 ``direct``. 토큰이 없으면 None — 채널 웹후크만 쓴다."""
    settings = settings or SlackSettings.from_env()
    if not settings.bot_token:
        return None

    def direct(kind: str, db: Session, state, now: datetime, text: str) -> list[str]:
        if is_quiet(now, settings):
            return []
        if kind == "warn":
            targets = slack_targets(db, state, now, settings)
            blocks = warn_blocks(text, settings.console_url)
        else:
            try:
                targets = json.loads(state.dm_targets or "[]")
            except ValueError:
                targets = []
            blocks = None
        sent = []
        for user in targets:
            try:
                post_message(settings.bot_token, user, text, blocks)
                sent.append(user)
            except Exception as exc:  # 한 사람 실패가 나머지를 막지 않게 한다.
                logger.warning("GPU DM failed for one user: %s", exc)
        return sent

    return direct


def verify_signature(secret: str, timestamp: str | None, signature: str | None, body: bytes,
                     now: float | None = None) -> bool:
    if not secret or not timestamp or not signature:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if abs((time.time() if now is None else now) - sent_at) > SIGNATURE_MAX_AGE:
        return False
    base = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _reply(response_url: str, text: str) -> None:
    # 슬랙이 준 응답 주소만 부른다(hooks.slack.com). 다른 주소는 따라가지 않는다.
    if not response_url.startswith("https://hooks.slack.com/"):
        return
    try:
        with httpx.Client(timeout=5.0) as client:
            client.post(response_url, json={"replace_original": True, "text": text})
    except Exception as exc:
        logger.warning("Slack response_url failed: %s", exc)


@router.post("/api/slack/interactions")
async def slack_interactions(request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    settings = SlackSettings.from_env()
    body = await request.body()
    if len(body) > 64000 or not verify_signature(settings.signing_secret,
                                                 request.headers.get("x-slack-request-timestamp"),
                                                 request.headers.get("x-slack-signature"), body):
        raise HTTPException(401, "서명을 확인할 수 없습니다.")
    try:
        payload = json.loads(parse_qs(body.decode())["payload"][0])
    except (KeyError, IndexError, ValueError, UnicodeDecodeError):
        raise HTTPException(400, "요청 형식을 확인하세요.") from None
    actions = payload.get("actions") if isinstance(payload, dict) else None
    if payload.get("type") != "block_actions" or not isinstance(actions, list) \
            or not any(isinstance(a, dict) and a.get("action_id") == KEEP_ACTION for a in actions):
        return Response(status_code=200)

    now = datetime.utcnow()
    slack_user = payload.get("user") or {}
    slack_id = str(slack_user.get("id") or "")
    names = {value: name for name, value in settings.mention_map.items()}
    who = names.get(slack_id) or str(slack_user.get("name") or slack_user.get("username") or slack_id or "슬랙")
    state = db.get(gas.GpuAutoStopState, gas.STATE_ID)
    running = bool(state and (state.last_state or "") == "running")
    gas.keep_using(db, now)
    db.add(AuditLog(action="GPU_AUTO_STOP_KEEP_USING", target_type="system", target_id=gas.STATE_ID,
                    actor_name=f"{who} (슬랙)", severity="INFO",
                    details={"via": "slack", "slack_user": slack_id, "gpu_state": state.last_state if state else None},
                    created_at=now))
    db.commit()
    idle = gas.Settings.from_env().idle_minutes
    text = (f"계속 사용으로 바꿨습니다({who}). {idle}분 동안 다시 셉니다." if running
            else "GPU가 이미 꺼졌습니다. 코트사이드 화면을 열거나 작업을 넣으면 다시 켜집니다(약 1분).")
    response_url = payload.get("response_url")
    if isinstance(response_url, str):
        background.add_task(_reply, response_url, text)
    return Response(status_code=200)
