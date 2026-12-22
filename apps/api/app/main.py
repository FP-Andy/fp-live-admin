import asyncio
import base64
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import io
import logging
import tempfile
import json
import math
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import UUID
from fastapi import BackgroundTasks, Body, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import desc, func, inspect, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
import os
import httpx
import pandas as pd
from PIL import Image
from .lineup_pdf import parse_lineup_pdf
from .highlight_render_queue import HighlightRenderTask
from . import gpu_auto_stop
from . import gpu_cost
from . import media_auto_stop
from . import notify_channels
from . import gpu_notice, gpu_slack
from .scene_motion_queue import SceneMotionTask, enqueue as enqueue_scene_motion, find_task as find_scene_motion_task
from .manual_highlight_log import router as manual_highlight_log_router
from .competition_queue import (
    CompetitionSendWorker,
    cancel as cancel_competition_send,
    enqueue as enqueue_competition_send,
)
from . import scheduled_send
from .branding_refresh import BrandingRefreshQueue
from .team_branding import (create_team_logo_router, match_team_names, team_logo_urls, resolve_branding, mark_manual_branding, reset_branding)

from .auth import (
    router as auth_router, bootstrap_admin_accounts,
    get_session_user as _get_session_user,
    require_session_user as _require_session_user,
    require_admin as _require_superuser,
    session_user_id as _get_authenticated_user_id,
)
from .courtside_access import router as courtside_access_router
from .xfp_validation_api import router as xfp_validation_router
from .xfp_lab_api import router as xfp_lab_router
from .xfp_lab_mcp import router as xfp_lab_mcp_router
from .xfp_lab_mcp_auth import router as xfp_lab_mcp_auth_router
from .xfp_lab_release_api import router as xfp_lab_release_router
from .courtside_bridge import router as courtside_bridge_router
from .db import Base, SessionLocal, engine, get_db
from .fcm_cards import (
    GOALKEEPER_TEMPLATE_PATH,
    TEMPLATE_DIR,
    build_card_image,
    build_cards_zip,
    find_template_path,
    render_player_maps,
)
from .fcm_stats import normalize_position, position_from_slot, select_player_stats
from .xgot import estimate_xgot as _estimate_xgot
from .fpa import (
    analyze_card_workbook,
    build_analysis_workbook,
    build_visual_reports,
    build_visual_reports_archive,
    extract_players,
    generate_log_entry,
    import_logs_from_workbook,
    parse_logs_to_dataframe,
)
from .fpa_model_baselines import build_fpa_model_room_baseline_artifacts, canonicalize_xfp_weights_payload
from . import record_sheet
from . import scene_settings
from . import matchday_client
from .fpa_schemas import FcmAnalyzeWorkbookResponse, FpaExportLogsRequest, FpaGenerateLogRequest, FpaGenerateLogResponse, FpaImportLogsResponse, FpaPlayersResponse, FpaSavedLogsRequest, FpaSavedLogsResponse, FpaVisualizeResponse
from . import highlight_card_store as card_store
from . import highlight_template_editor as template_editor
from .highlight_cards import CardTemplate, render_board
from .highlight_cards import (
    DEFAULT_TEMPLATE_ID,
    TEMPLATES,
    describe as describe_card_template,
    get_template,
    render_card,
)
from .highlight_jobs import (
    brand_asset,
    template_asset,
    CARD_MAX_SEC,
    CARD_MIN_SEC,
    CARD_SEC,
    DEFAULT_SPORT,
    _card_logo,
    normalize_sport,
    clips_dir,
    create_player_proxy_for_job,
    cut_clips_for_job,
    delete_job_files,
    download_link_for_job,
    fetch_youtube_sources_for_job,
    fineplay_youtube_path,
    probe_video_info_url,
    youtube_cookie_health,
    youtube_pot_health,
    YT_HEIGHT_CHOICES,
    YT_MAX_HEIGHT,
    list_manual_clip_info,
    merge_clips_for_job,
    merge_manual_clips_for_job,
    run_produce_job,
    run_fineplay_produce,
    FINEPLAY_PIPELINE_VERSION,
    ensure_highlight_runtime_dirs,
    exports_dir,
    job_dir,
    probe_video_dimensions,
    safe_clip_path,
    serialize_job,
    update_job,
    upload_dir,
)
from .fineplay_client import default_client as fineplay_default_client
from .fineplay_fpa import (
    FpaScene as FineplayFpaScene,
    action_label as fineplay_action_label,
    analysis_from_actions as fineplay_analysis_from_actions,
    annotate_action_codes as fineplay_annotate_action_codes,
    base_action_name as fineplay_base_action_name,
    canonical_action_name as fineplay_canonical_action_name,
    clip_highlight_team as fineplay_clip_highlight_team,
    equal_split_offsets as fineplay_equal_split_offsets,
    pick_primary as fineplay_pick_primary,
    rematch_action_players as fineplay_rematch_action_players,
    scene_action_rows as fineplay_scene_action_rows,
    scrimmage_opponent_lineup as fineplay_scrimmage_opponent_lineup,
    temp_jerseys_of as fineplay_temp_jerseys_of,
    is_temp_jersey as fineplay_is_temp_jersey,
    is_known_member_number as fineplay_is_known_member_number,
    unknown_ref_lookup as fineplay_unknown_ref_lookup,
)
from .fineplay_models import parse_manifest as fineplay_parse_manifest
from . import fineplay_scrimmage
from . import fineplay_append
from . import fineplay_periods
from . import fineplay_import
from . import fineplay_lineup_fill
from .fineplay_plan import (
    plan_from_manifest as fineplay_plan_from_manifest,
    prepare_payload as fineplay_prepare_payload,
    resolve_plan as fineplay_resolve_plan,
    xfp_enabled as fineplay_xfp_enabled,
)
from .highlight_storage import default_storage as highlight_default_storage
from .highlight_storage import output_prefix as highlight_output_prefix
from .scene_motion import attach_scene_motions, scene_motion_key
from .broadcast_assets import (
    BroadcastAssetStore,
    composite_asset_pair,
    GOAL_ASSET_TYPE,
    LIVE_ASSET_TYPES,
    render_live_coder_asset_pairs,
    store_asset_pair,
)
from .models import Match, BroadcastChannel, ScheduleEntry, ScheduleNotificationLog, State, PossessionSegment, LaneSegment, Event, DominanceBin, MatchMarker, MatchHighlight, Outbox, User, WebhookSubscription, AuditLog, FcmSubmission, CompetitionClass, FcmTemplate, FpaSavedLog, HighlightClip, HighlightClipAction, HighlightJob, BroadcastOverlayProject, HighlightCardTemplate, HighlightTagDraft
from .schemas import (
    ArchiveMatchRequest,
    AcquireLockRequest,
    AttachIngestRequest,
    AttackLaneEventRequest,
    AttachSrtRequest,
    CompetitionClassCreateRequest,
    CompetitionClassResponse,
    CompetitionClassUpdateRequest,
    CreateMatchRequest,
    IngestProtocol,
    LineupManualPlayerDeleteRequest,
    LineupManualPlayerRequest,
    MatchResultResponse,
    MatchResponse,
    MatchHighlightRequest,
    MatchMarkerRequest,
    EventsResetRequest,
    FcmTemplateResponse,
    FcmTemplateUpdateRequest,
    FcmSubmissionResponse,
    FcmSubmissionUpsertRequest,
    PossessionResetRequest,
    ReleaseLockRequest,
    ScheduleEntryRequest,
    ScheduleEntryResponse,
    ScheduleImportResponse,
    StateRequest,
    TimelineEditorListItem,
    TimelineEditorListResponse,
    TimelineEditorUpsertRequest,
    UpdateArchivedMatchRequest,
    WebhookSubscriptionCreateRequest,
    XGEstimateRequest,
    XGEventRequest,
    XGOTEstimateRequest,
)
from .basketball_state import apply_patch as apply_basketball_patch
from .match_request_policy import require_sport, require_same_request, state_response
from .services import apply_attack_event, apply_possession_segment, apply_xg_event, backfill_attack_scores, enqueue_outbox, latest_outbox, outbox_worker, recompute_dominance
from .xg import estimate_xg as shared_estimate_xg, is_in_penalty_area as shared_is_in_penalty_area, normalize_shot_x as shared_normalize_shot_x

app = FastAPI(title="Live Match Admin API")
app.include_router(manual_highlight_log_router)
app.include_router(auth_router)
app.include_router(courtside_access_router)
app.include_router(courtside_bridge_router)
from .fpa_cv import router as fpa_cv_router
app.include_router(fpa_cv_router)
from .futsal_analysis_snapshots import router as analysis_snapshots_router
from .agent_fla import router as agent_fla_router, tombstone_reply as _agent_fla_tombstone_reply
from . import futsal_substitution_redetection  # register private review evidence routes
from . import futsal_recovery_jobs  # persistent, bounded RF-DETR jobs
app.include_router(analysis_snapshots_router)
app.include_router(agent_fla_router)  # /api/agent/fla/** — 직원 에이전트 토큰 전용(이사68)
from .courtside_gpu_agent import router as courtside_gpu_agent_router
app.include_router(courtside_gpu_agent_router)  # /api/courtside-agent/** — 노트북 GPU 작업자(FHL) 토큰 전용
from .courtside_workbench import router as courtside_workbench_router
app.include_router(courtside_workbench_router)  # 노트북 작업대: 코드 묶음·코트/메시 대리 (같은 토큰)
from .courtside_workbench_sync import router as courtside_workbench_sync_router  # noqa: E402
app.include_router(courtside_workbench_sync_router)  # 노트북 작업대: 단계별 서버 백업·이어받기·경기 잠금
from .courtside_agent_recordings import router as courtside_agent_recordings_router  # noqa: E402
app.include_router(courtside_agent_recordings_router)  # 노트북 작업대: 광각 녹화 조각 목록·받기 주소
app.include_router(gpu_notice.router)  # GPU 자동 끄기 화면 안내(로그인 사용자용 좁은 API)
app.include_router(gpu_slack.router)  # GPU 끄기 예고 DM 의 [계속 사용] 버튼(슬랙 서명 필수)
app.include_router(xfp_validation_router)  # xFP 검증 조회 — 콘솔 REST(관리자) + MCP(읽기 전용 토큰), T6
app.include_router(xfp_lab_router)
app.include_router(xfp_lab_mcp_auth_router)
app.include_router(xfp_lab_mcp_router)
app.include_router(xfp_lab_release_router)

origins = [v.strip() for v in os.getenv("CORS_ORIGINS", "*").split(",") if v.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins if origins else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

worker_stop_event = asyncio.Event()
worker_task: asyncio.Task | None = None
competition_send_worker: CompetitionSendWorker | None = None
system_monitor_task: asyncio.Task | None = None
schedule_slack_task: asyncio.Task | None = None
broadcast_asset_task: asyncio.Task | None = None
gpu_auto_stop_task: asyncio.Task | None = None
scheduled_send_task: asyncio.Task | None = None
media_auto_stop_task: asyncio.Task | None = None
PUBLIC_HLS_BASE = os.getenv("PUBLIC_HLS_BASE", "https://console.fineludens.kr").rstrip("/")
# Console 대시보드는 운영 화면을 열 때마다 gateway 상태를 확인한다. 미디어 서버가 꺼진
# 상태에서는 이 확인이 전체 화면을 기다리게 해서는 안 된다.
GATEWAY_STATUS_TIMEOUT_SECONDS = float(os.getenv("GATEWAY_STATUS_TIMEOUT_SECONDS", "0.35"))
GATEWAY_STATUS_FAILURE_COOLDOWN_SECONDS = float(os.getenv("GATEWAY_STATUS_FAILURE_COOLDOWN_SECONDS", "15"))
_gateway_status_failure_until = 0.0
_gateway_status_failure_detail = ""
_gateway_status_failure_lock = threading.Lock()
HLS_PROBE_TIMEOUT_SECONDS = float(os.getenv("HLS_PROBE_TIMEOUT_SECONDS", "1.5"))
MEDIA_CONTROL_URL = os.getenv("MEDIA_CONTROL_URL", "").strip()
MEDIA_CONTROL_TOKEN = os.getenv("MEDIA_CONTROL_TOKEN", "").strip()
MEDIA_INSTANCE_ID = os.getenv("MEDIA_INSTANCE_ID", "").strip()
MEDIA_INSTANCE_NAME = os.getenv("MEDIA_INSTANCE_NAME", "live-admin-media").strip() or "live-admin-media"
HIGHLIGHT_WORKER_CONTROL_URL = os.getenv("HIGHLIGHT_WORKER_CONTROL_URL", "").strip()
HIGHLIGHT_WORKER_CONTROL_TOKEN = os.getenv("HIGHLIGHT_WORKER_CONTROL_TOKEN", "").strip()
HIGHLIGHT_WORKER_INSTANCE_ID = os.getenv("HIGHLIGHT_WORKER_INSTANCE_ID", "").strip()
HIGHLIGHT_WORKER_INSTANCE_NAME = os.getenv("HIGHLIGHT_WORKER_INSTANCE_NAME", "fhl-gpu-worker").strip() or "fhl-gpu-worker"
SYSTEM_MONITOR_ENABLED = os.getenv("SYSTEM_MONITOR_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
SYSTEM_MONITOR_SLACK_WEBHOOK_URL = os.getenv("SYSTEM_MONITOR_SLACK_WEBHOOK_URL", "").strip()
SYSTEM_MONITOR_SCHEDULE_CSV_URL = os.getenv(
    "SYSTEM_MONITOR_SCHEDULE_CSV_URL",
    "https://docs.google.com/spreadsheets/d/10Ha_KDtbYIJr83PAxsoirTrVvqLnGKMKbXVdIEy5ibE/export?format=csv&gid=317978883",
).strip()
SYSTEM_MONITOR_PREMATCH_MINUTES = int(os.getenv("SYSTEM_MONITOR_PREMATCH_MINUTES", "30"))
SYSTEM_MONITOR_POSTMATCH_MINUTES = int(os.getenv("SYSTEM_MONITOR_POSTMATCH_MINUTES", "180"))
SYSTEM_MONITOR_ACTIVE_CHECK_SECONDS = int(os.getenv("SYSTEM_MONITOR_ACTIVE_CHECK_SECONDS", "60"))
SYSTEM_MONITOR_IDLE_CHECK_SECONDS = int(os.getenv("SYSTEM_MONITOR_IDLE_CHECK_SECONDS", "300"))
SCHEDULE_SLACK_ENABLED = os.getenv("SCHEDULE_SLACK_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
SCHEDULE_SLACK_WEBHOOK_URL = os.getenv("SCHEDULE_SLACK_WEBHOOK_URL", "").strip()
SCHEDULE_SLACK_DAILY_HOUR = int(os.getenv("SCHEDULE_SLACK_DAILY_HOUR", "9"))
SCHEDULE_SLACK_DAILY_MINUTE = int(os.getenv("SCHEDULE_SLACK_DAILY_MINUTE", "0"))
SCHEDULE_SLACK_REMINDER_MINUTES = int(os.getenv("SCHEDULE_SLACK_REMINDER_MINUTES", "60"))
# 1분마다 본다 — 60분 전 알림과 미디어 서버 자동 켜기가 제시각(1분 안)에 나가게(12-18, 예전 30분은 30~60분 전 사이로 흩어짐).
SCHEDULE_SLACK_CHECK_SECONDS = int(os.getenv("SCHEDULE_SLACK_CHECK_SECONDS", "60"))
SCHEDULE_SLACK_POST_EMPTY_DAILY = os.getenv("SCHEDULE_SLACK_POST_EMPTY_DAILY", "0").strip().lower() in {"1", "true", "yes", "on"}
SCHEDULE_SLACK_MENTION_MAP_JSON = os.getenv("SCHEDULE_SLACK_MENTION_MAP_JSON", "").strip()
# 경기 일정 알림을 Google Chat(경기 일정 공간 수신 웹훅)에도 보낸다(2026-12-21, 슬랙 → Chat 전환).
# 슬랙은 NOTIFY_SLACK_UNTIL(기본 2027-01-01 00:00 KST) 전까지만 같이 보내고, 그 뒤엔 Chat 에만 보낸다.
# 미루려면 .env 에 NOTIFY_SLACK_UNTIL=<ISO 시각>, 끝없이 보내려면 NOTIFY_SLACK_UNTIL=never 후 api 재생성.
GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL = os.getenv("GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL", "").strip()
_parse_notify_slack_until = notify_channels.parse_slack_until
NOTIFY_SLACK_UNTIL = _parse_notify_slack_until(os.getenv("NOTIFY_SLACK_UNTIL"))
# FinePlay 예약 전송을 확인하는 주기(초). 예약은 분 단위라 30초면 늦어도 1분 안에 나간다.
SCHEDULED_SEND_ENABLED = os.getenv("SCHEDULED_SEND_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}
SCHEDULED_SEND_CHECK_SECONDS = int(os.getenv("SCHEDULED_SEND_CHECK_SECONDS", "30"))
# 일정 알림에 미디어 서버 상태를 붙일 리그. 경기 송출·녹화는 미디어 서버를 거치는데(중계 쪽이 미디어 서버로
# 송출하고 녹화가 거기서 끌어온다) 켜고 끄기는 사람이 하므로, 켜는 걸 잊지 않게 한다.
# 기본 "*" = 등록된 모든 일정. 특정 리그만 붙이려면 "KBL,K3" 처럼 쉼표로.
SCHEDULE_MEDIA_SERVER_LEAGUES = {
    item.strip().upper()
    for item in os.getenv("SCHEDULE_MEDIA_SERVER_LEAGUES", "*").split(",")
    if item.strip()
}
KST = timezone(timedelta(hours=9))
FCM_RUNTIME_DIR = Path(os.getenv("FCM_RUNTIME_DIR", "/app/runtime/fcm")).resolve()
FCM_TEMPLATE_RUNTIME_DIR = FCM_RUNTIME_DIR / "templates"
FPA_MODEL_ROOM_DIR = Path(os.getenv("FPA_MODEL_ROOM_DIR", "/app/runtime/fpa_model_room")).resolve()
BROADCAST_RUNTIME_DIR = Path(os.getenv("BROADCAST_RUNTIME_DIR", "/app/runtime/broadcast")).resolve()
BROADCAST_LOGO_DIR = BROADCAST_RUNTIME_DIR / "logos"
BROADCAST_ASSET_REFRESH_SECONDS = max(10, int(os.getenv("BROADCAST_ASSET_REFRESH_SECONDS", "60")))
BROADCAST_ASSET_RENDER_CONCURRENCY = max(1, min(8, int(os.getenv("BROADCAST_ASSET_RENDER_CONCURRENCY", "1"))))
BROADCAST_INGEST_KEY = os.getenv("BROADCAST_INGEST_KEY", "").strip()
_broadcast_asset_render_lock = threading.BoundedSemaphore(BROADCAST_ASSET_RENDER_CONCURRENCY)

FPA_MODEL_ROOM_SLOTS: dict[str, dict[str, str]] = {
    "xg": {
        "label": "xG",
        "description": "Shot location and context model for expected goals.",
    },
    "xgot": {
        "label": "xGOT",
        "description": "On-target shot quality model using goalmouth placement.",
    },
    "epv": {
        "label": "EPV",
        "description": "Possession value model for event and carry deltas.",
    },
    "pitch_control": {
        "label": "Pitch Control",
        "description": "Before/after control surface for dual pitch states.",
    },
    "xfp_weights": {
        "label": "xFP Weights",
        "description": "Action, pattern, and role weighting package.",
    },
}
FPA_MODEL_ROOM_BASELINE_SEED_FILES: dict[str, tuple[str, str, str]] = {
    "xg": (
        "fineplay_xg_code_formula_v0_1.json",
        "Current xG Formula Baseline",
        "Generated from live admin xG code and xFP v0.2 teacher metrics.",
    ),
    "xgot": (
        "fineplay_xgot_code_formula_v0_1.json",
        "Current xGOT Formula Baseline",
        "Generated from live admin xGOT placement formula.",
    ),
    "epv": (
        "fineplay_epv_xfp_reference_v0_1.json",
        "xFP EPV Reference Baseline",
        "Generated from xFP EPV state-value design and v0.2 metrics.",
    ),
    "pitch_control": (
        "fineplay_pitch_control_proxy_v0_1.json",
        "Pitch Control Proxy Baseline",
        "Generated from xFP freeze-frame pitch control interface.",
    ),
    "xfp_weights": (
        "fineplay_xfp_weights_canonical_v0_2_config_pack.json",
        "xFP Canonical Weight Config Pack",
        "Generated from xFP v0.2 configs with shared A01-A24 canonical action ids and legacy alias mapping.",
    ),
}

DOM_POSSESSION_WEIGHT = float(os.getenv("DOM_POSSESSION_WEIGHT", "0.35"))
DOM_XG_WEIGHT = float(os.getenv("DOM_XG_WEIGHT", "0.65"))
DOM_ATTACK_WEIGHT = float(os.getenv("DOM_ATTACK_WEIGHT", "0.25"))
DOM_XG_SCALE = float(os.getenv("DOM_XG_SCALE", "1.8"))
DOM_GOAL_XG_MULTIPLIER = float(os.getenv("DOM_GOAL_XG_MULTIPLIER", "2.5"))
DOMINANCE_CACHE_TTL_SECONDS = float(os.getenv("DOMINANCE_CACHE_TTL_SECONDS", "3.0"))
_dominance_response_cache: dict[tuple[str, int, bool], tuple[float, dict]] = {}
MATCH_RESPONSE_CACHE_TTL_SECONDS = float(os.getenv("MATCH_RESPONSE_CACHE_TTL_SECONDS", "3.0"))
_match_response_cache: dict[str, tuple[float, object]] = {}
BROADCAST_SNAPSHOT_CACHE_TTL_SECONDS = float(os.getenv("BROADCAST_SNAPSHOT_CACHE_TTL_SECONDS", "3.0"))
_broadcast_snapshot_cache: dict[str, tuple[float, dict]] = {}


def _cache_get(cache: dict, key):
    if MATCH_RESPONSE_CACHE_TTL_SECONDS <= 0:
        return None
    cached = cache.get(key)
    if cached and time.monotonic() - cached[0] <= MATCH_RESPONSE_CACHE_TTL_SECONDS:
        return cached[1]
    return None


def _cache_set(cache: dict, key, value):
    if MATCH_RESPONSE_CACHE_TTL_SECONDS > 0:
        cache[key] = (time.monotonic(), value)
    return value


def _normalize_hls_url(hls_url: str | None) -> str | None:
    if not hls_url:
        return hls_url
    if hls_url.startswith("/hls/"):
        return f"{PUBLIC_HLS_BASE}{hls_url}"

    parsed = urlsplit(hls_url)
    if parsed.path.startswith("/hls/"):
        normalized = f"{PUBLIC_HLS_BASE}{parsed.path}"
        if parsed.query:
            normalized = f"{normalized}?{parsed.query}"
        return normalized
    return hls_url


def _normalize_fcm_team_side(team_side: str) -> str:
    normalized_side = team_side.strip().upper()
    if normalized_side not in {"HOME", "AWAY"}:
        raise HTTPException(status_code=400, detail="team_side must be HOME or AWAY")
    return normalized_side


def _fcm_workbook_path(match_id: UUID, team_side: str) -> Path:
    FCM_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    return FCM_RUNTIME_DIR / f"{match_id}_{team_side.lower()}.xlsx"


def _fcm_shared_workbook_path(match_id: UUID) -> Path:
    FCM_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    return FCM_RUNTIME_DIR / f"{match_id}_shared.xlsx"


def _fcm_card_workbook_source(match_id: UUID, team_side: str) -> tuple[Path | None, str | None]:
    """카드 생성과 데이터 제출 미리보기가 같이 쓰는 데이터 파일 선택 규칙.

    팀별 파일(그 팀을 고른 상태에서 올린 파일·반영한 FPA 로그)이 있으면 그것, 없으면 공용 파일.
    돌려주는 kind 는 'team' | 'shared', 파일이 없으면 (None, None).
    """
    team_path = _fcm_workbook_path(match_id, team_side)
    if team_path.exists():
        return team_path, "team"
    shared_path = _fcm_shared_workbook_path(match_id)
    if shared_path.exists():
        return shared_path, "shared"
    return None, None


def _fcm_workbook_meta_path(workbook_path: Path) -> Path:
    return workbook_path.with_name(f"{workbook_path.stem}.meta.json")


def _write_fcm_workbook(workbook_path: Path, workbook: bytes, *, origin: str, filename: str | None = None) -> None:
    """FCM 워크북을 쓰고 옆에 출처 메타({origin, filename, written_at})를 남긴다.

    미리보기가 "사용한 데이터: FPA 로그 반영(시각)" / "업로드 파일 이름(날짜)"를 보여 준다.
    메타는 워크북보다 먼저 쓴다 — 미리보기 캐시 키가 워크북 mtime 이라 순서가 바뀌어도 그림은 맞다.
    """
    meta = {
        "origin": origin,
        "filename": (filename or "").strip() or None,
        "written_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        _fcm_workbook_meta_path(workbook_path).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    workbook_path.write_bytes(workbook)


def _read_fcm_workbook_meta(workbook_path: Path) -> dict[str, Any] | None:
    try:
        meta = json.loads(_fcm_workbook_meta_path(workbook_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def _store_fcm_uploaded_workbook(match_id: UUID, workbook: bytes, team_side: str | None, filename: str | None) -> None:
    """파일 업로드: 공용 파일 + (팀을 골랐으면) 그 팀의 팀별 파일."""
    side = _normalize_fcm_team_side(team_side) if team_side else None
    _write_fcm_workbook(_fcm_shared_workbook_path(match_id), workbook, origin="upload", filename=filename)
    if side:
        _write_fcm_workbook(_fcm_workbook_path(match_id, side), workbook, origin="upload", filename=filename)


def _store_fcm_fpa_log_workbook(match_id: UUID, workbook: bytes, team_side: str | None) -> None:
    """FPA 로그 반영: 공용 파일 + 선택 팀의 팀별 파일을 새 로그 워크북으로 바꾼다.

    팀별 파일이 공용 파일보다 앞서므로, 예전에 그 팀으로 올린 파일이 남아 있으면 카드가 옛
    파일로 그려졌다. 다른 팀의 팀별 파일은 그 팀이 따로 올린 엑셀일 수 있어 건드리지 않는다.
    """
    side = _normalize_fcm_team_side(team_side) if team_side else None
    _write_fcm_workbook(_fcm_shared_workbook_path(match_id), workbook, origin="fpa_log")
    if side:
        _write_fcm_workbook(_fcm_workbook_path(match_id, side), workbook, origin="fpa_log")


_fcm_player_maps_cache: dict[tuple, dict[str, Any]] = {}
_fcm_player_maps_cache_lock = threading.Lock()
_FCM_PLAYER_MAPS_CACHE_LIMIT = 48


def _fcm_png_base64(image: Any) -> str | None:
    if image is None:
        return None
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _fcm_player_maps_payload(match_id: UUID, team_side: str, player_id: str, team_name: str | None) -> dict[str, Any]:
    """데이터 제출 화면 미리보기 — 카드 생성(_build_fcm_card_payload)과 같은 파일·같은 렌더 함수.

    이미지는 렌더 함수 결과 원본(카드의 _fit_to_box 전)이다. 파일이 없으면 source=None 과 빈 결과.
    같은 (파일, mtime, 팀, 선수) 결과는 짧게 캐시한다(matplotlib 렌더가 1초 남짓 걸린다).
    """
    result: dict[str, Any] = {
        "heatmap_png": None,
        "passmap_png": None,
        "heatmap_points": 0,
        "passes": 0,
        "key_passes": 0,
        "source": None,
        "same_number_other_team": False,
        "card_type_hint": None,
        "render_error": None,
    }
    workbook_path, kind = _fcm_card_workbook_source(match_id, team_side)
    if not workbook_path:
        return result
    try:
        stat = workbook_path.stat()
    except OSError:
        return result
    meta = _read_fcm_workbook_meta(workbook_path) or {}
    result["source"] = {
        "kind": kind,
        "origin": meta.get("origin") or None,
        "filename": meta.get("filename") or None,
        "written_at": meta.get("written_at") or None,
        "file_modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
    }
    cache_key = (str(workbook_path), stat.st_mtime_ns, stat.st_size, team_side, team_name or "", player_id)
    with _fcm_player_maps_cache_lock:
        cached = _fcm_player_maps_cache.get(cache_key)
    if cached is None:
        rendered: dict[str, Any] = {}
        try:
            maps = render_player_maps(workbook_path.read_bytes(), player_id, team_side, team_name)
            rendered = {
                "heatmap_png": _fcm_png_base64(maps.heatmap),
                "passmap_png": _fcm_png_base64(maps.passmap),
                "heatmap_points": maps.heatmap_points,
                "passes": maps.passes,
                "key_passes": maps.key_passes,
                "same_number_other_team": maps.other_team_rows > 0,
                "card_type_hint": "GOALKEEPER" if maps.goalkeeper_actions > 0 else "PLAYER",
            }
        except Exception as ex:
            # 카드 생성도 렌더 실패를 삼키고 빈 칸으로 낸다 — 미리보기는 그 사유를 같이 알려 준다.
            rendered = {"render_error": str(ex) or ex.__class__.__name__}
        cached = rendered
        with _fcm_player_maps_cache_lock:
            _fcm_player_maps_cache[cache_key] = cached
            while len(_fcm_player_maps_cache) > _FCM_PLAYER_MAPS_CACHE_LIMIT:
                _fcm_player_maps_cache.pop(next(iter(_fcm_player_maps_cache)))
    result.update(cached)
    return result


def _ensure_runtime_schema() -> None:
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    match_columns = {column["name"] for column in inspector.get_columns("matches")}
    event_columns = {column["name"] for column in inspector.get_columns("events")}
    dominance_columns = {column["name"] for column in inspector.get_columns("dominance_bins")}
    competition_class_columns = {column["name"] for column in inspector.get_columns("competition_classes")} if "competition_classes" in table_names else set()
    fcm_submission_columns = {column["name"] for column in inspector.get_columns("fcm_submissions")} if "fcm_submissions" in table_names else set()
    fcm_template_columns = {column["name"] for column in inspector.get_columns("fcm_templates")} if "fcm_templates" in table_names else set()
    highlight_job_columns = {column["name"] for column in inspector.get_columns("highlight_jobs")} if "highlight_jobs" in table_names else set()
    broadcast_overlay_project_columns = {column["name"] for column in inspector.get_columns("broadcast_overlay_projects")} if "broadcast_overlay_projects" in table_names else set()
    clip_action_columns = {column["name"] for column in inspector.get_columns("highlight_clip_actions")} if "highlight_clip_actions" in table_names else set()
    clip_columns = {column["name"] for column in inspector.get_columns("highlight_clips")} if "highlight_clips" in table_names else set()
    statements: list[str] = []

    if "highlight_clips" in table_names and "title" not in clip_columns:
        statements.append("ALTER TABLE highlight_clips ADD COLUMN title VARCHAR")

    # dual 태깅 원본 보관 — 클립을 다시 열어 이어서 수정할 수 있게 한다.
    if "highlight_clips" in table_names and "fpa_scenes" not in clip_columns:
        statements.append("ALTER TABLE highlight_clips ADD COLUMN fpa_scenes JSONB")

    # 골/장면 구분 — 하이라이트만(basic) 건도 앱이 골 여부를 알 수 있게 한다.
    if "highlight_clips" in table_names and "is_goal" not in clip_columns:
        statements.append("ALTER TABLE highlight_clips ADD COLUMN is_goal BOOLEAN NOT NULL DEFAULT FALSE")

    if "highlight_jobs" in table_names and "owner_id" not in highlight_job_columns:
        statements.append("ALTER TABLE highlight_jobs ADD COLUMN owner_id VARCHAR")
        statements.append("CREATE INDEX IF NOT EXISTS ix_highlight_jobs_owner_id ON highlight_jobs (owner_id)")

    # FPA 경기 선택기는 누적된 경기 테이블을 최신순으로 자주 읽는다. 목록 전용 복합
    # 인덱스로 필터·정렬·페이지 조회가 전체 스캔으로 커지지 않게 한다.
    if "matches" in table_names:
        statements.append(
            "CREATE INDEX IF NOT EXISTS ix_matches_fpa_picker "
            "ON matches (competition_class, round_number, created_at DESC)"
        )
        statements.append(
            "CREATE INDEX IF NOT EXISTS ix_matches_fpa_picker_recent "
            "ON matches (created_at DESC)"
        )
        statements.append(
            "CREATE INDEX IF NOT EXISTS ix_matches_dashboard_page "
            "ON matches (sport, archived, created_at DESC)"
        )
        statements.append(
            "CREATE INDEX IF NOT EXISTS ix_matches_dashboard_class_page "
            "ON matches (sport, archived, competition_class, created_at DESC)"
        )

    # 녹화 중계 오버레이 편집: 기존 초안에도 전·후반 종료 기준점을 추가한다.
    if "broadcast_overlay_projects" in table_names and "first_half_video_end_sec" not in broadcast_overlay_project_columns:
        statements.append("ALTER TABLE broadcast_overlay_projects ADD COLUMN first_half_video_end_sec DOUBLE PRECISION")
    if "broadcast_overlay_projects" in table_names and "second_half_video_end_sec" not in broadcast_overlay_project_columns:
        statements.append("ALTER TABLE broadcast_overlay_projects ADD COLUMN second_half_video_end_sec DOUBLE PRECISION")
    if "broadcast_overlay_projects" in table_names and "source_download_url" not in broadcast_overlay_project_columns:
        statements.append("ALTER TABLE broadcast_overlay_projects ADD COLUMN source_download_url TEXT")
    if "broadcast_overlay_projects" in table_names and "output_upload_url" not in broadcast_overlay_project_columns:
        statements.append("ALTER TABLE broadcast_overlay_projects ADD COLUMN output_upload_url TEXT")

    # 템플릿 에디터: 기존 표에 전체 명세(spec) 자리를 더한다.
    if "highlight_card_templates" in table_names:
        card_template_columns = {c["name"] for c in inspector.get_columns("highlight_card_templates")}
        if "spec" not in card_template_columns:
            statements.append("ALTER TABLE highlight_card_templates ADD COLUMN spec JSONB")

    if "highlight_clip_actions" in table_names and "start_offset" not in clip_action_columns:
        statements.append("ALTER TABLE highlight_clip_actions ADD COLUMN start_offset DOUBLE PRECISION")
        statements.append("ALTER TABLE highlight_clip_actions ADD COLUMN end_offset DOUBLE PRECISION")

    if "highlight_clip_actions" in table_names and "user_id" not in clip_action_columns:
        statements.append("ALTER TABLE highlight_clip_actions ADD COLUMN user_id BIGINT")
    if "highlight_clip_actions" in table_names and "reception_xg" not in clip_action_columns:
        statements.append("ALTER TABLE highlight_clip_actions ADD COLUMN reception_xg DOUBLE PRECISION")
    if "highlight_clip_actions" in table_names and "packing" not in clip_action_columns:
        statements.append("ALTER TABLE highlight_clip_actions ADD COLUMN packing DOUBLE PRECISION")

    if "role" not in user_columns:
        statements.append("ALTER TABLE users ADD COLUMN role VARCHAR NOT NULL DEFAULT 'OPERATOR'")
    if "sport" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN sport VARCHAR NOT NULL DEFAULT 'FOOTBALL'")
    if "competition_class" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN competition_class VARCHAR NOT NULL DEFAULT 'K3'")
    if "round_number" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN round_number INTEGER NOT NULL DEFAULT 1")
    if "first_half_minutes" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN first_half_minutes INTEGER NOT NULL DEFAULT 45")
    if "second_half_minutes" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN second_half_minutes INTEGER NOT NULL DEFAULT 45")
    if "extra_first_half_minutes" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN extra_first_half_minutes INTEGER NOT NULL DEFAULT 15")
    if "extra_second_half_minutes" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN extra_second_half_minutes INTEGER NOT NULL DEFAULT 15")
    if "archived" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN archived BOOLEAN NOT NULL DEFAULT FALSE")
    if "archived_at" not in match_columns:
        statements.append("ALTER TABLE matches ADD COLUMN archived_at TIMESTAMP NULL")
    if "competition_classes" in table_names and "team_options" not in competition_class_columns:
        statements.append("ALTER TABLE competition_classes ADD COLUMN team_options JSONB NOT NULL DEFAULT '[]'::jsonb")
    if "competition_classes" in table_names and "extra_first_half_minutes" not in competition_class_columns:
        statements.append("ALTER TABLE competition_classes ADD COLUMN extra_first_half_minutes INTEGER NOT NULL DEFAULT 15")
    if "competition_classes" in table_names and "extra_second_half_minutes" not in competition_class_columns:
        statements.append("ALTER TABLE competition_classes ADD COLUMN extra_second_half_minutes INTEGER NOT NULL DEFAULT 15")
    if "fcm_submissions" in table_names and "team_side" not in fcm_submission_columns:
        statements.append("ALTER TABLE fcm_submissions ADD COLUMN team_side VARCHAR NOT NULL DEFAULT 'HOME'")
    if "fcm_submissions" in table_names and "player_name" not in fcm_submission_columns:
        statements.append("ALTER TABLE fcm_submissions ADD COLUMN player_name VARCHAR NOT NULL DEFAULT ''")
    if "fcm_submissions" in table_names and "card_type" not in fcm_submission_columns:
        statements.append("ALTER TABLE fcm_submissions ADD COLUMN card_type VARCHAR NOT NULL DEFAULT 'PLAYER'")
    if "fcm_submissions" in table_names and "penalty_shootout" not in fcm_submission_columns:
        statements.append("ALTER TABLE fcm_submissions ADD COLUMN penalty_shootout JSONB NOT NULL DEFAULT '[]'::jsonb")
    if "fcm_templates" in table_names and "competition_class" not in fcm_template_columns:
        statements.append("ALTER TABLE fcm_templates ADD COLUMN competition_class VARCHAR")
    if "fcm_templates" in table_names and "card_type" not in fcm_template_columns:
        statements.append("ALTER TABLE fcm_templates ADD COLUMN card_type VARCHAR NOT NULL DEFAULT 'PLAYER'")
    if "is_goal" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN is_goal BOOLEAN NOT NULL DEFAULT FALSE")
    if "is_own_goal" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN is_own_goal BOOLEAN NOT NULL DEFAULT FALSE")
    if "shot_x" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN shot_x DOUBLE PRECISION")
    if "shot_y" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN shot_y DOUBLE PRECISION")
    if "xgot" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN xgot DOUBLE PRECISION")
    if "is_on_target" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN is_on_target BOOLEAN NOT NULL DEFAULT FALSE")
    if "goalmouth_x" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN goalmouth_x DOUBLE PRECISION")
    if "goalmouth_y" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN goalmouth_y DOUBLE PRECISION")
    if "is_header" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN is_header BOOLEAN NOT NULL DEFAULT FALSE")
    if "is_weak_foot" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN is_weak_foot BOOLEAN NOT NULL DEFAULT FALSE")
    if "under_pressure" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN under_pressure BOOLEAN NOT NULL DEFAULT FALSE")
    if "one_on_one" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN one_on_one BOOLEAN NOT NULL DEFAULT FALSE")
    if "shot_pace_band" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN shot_pace_band VARCHAR")
    if "player_name" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN player_name VARCHAR")
    if "player_number" not in event_columns:
        statements.append("ALTER TABLE events ADD COLUMN player_number VARCHAR")
    if "home_attack_score" not in dominance_columns:
        statements.append("ALTER TABLE dominance_bins ADD COLUMN home_attack_score DOUBLE PRECISION NOT NULL DEFAULT 0")
    if "away_attack_score" not in dominance_columns:
        statements.append("ALTER TABLE dominance_bins ADD COLUMN away_attack_score DOUBLE PRECISION NOT NULL DEFAULT 0")

    unique_match_constraint_names: list[str] = []
    unique_match_index_names: list[str] = []
    if "fcm_submissions" in table_names:
        for constraint in inspector.get_unique_constraints("fcm_submissions"):
            cols = constraint.get("column_names") or []
            if cols == ["match_id"] and constraint.get("name"):
                unique_match_constraint_names.append(constraint["name"])
        for index in inspector.get_indexes("fcm_submissions"):
            cols = index.get("column_names") or []
            if index.get("unique") and cols == ["match_id"] and index.get("name"):
                unique_match_index_names.append(index["name"])

    if not statements and not unique_match_constraint_names and not unique_match_index_names:
        return

    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))
        for constraint_name in unique_match_constraint_names:
            conn.execute(text(f'ALTER TABLE fcm_submissions DROP CONSTRAINT IF EXISTS "{constraint_name}"'))
        for index_name in unique_match_index_names:
            conn.execute(text(f'DROP INDEX IF EXISTS "{index_name}"'))


def _default_half_minutes_for_class(code: str | None) -> tuple[int, int]:
    normalized = _normalize_competition_class(code)
    if "SUFA" in normalized:
        return 20, 20
    return 45, 45


DEFAULT_COMPETITION_TEAM_OPTIONS: dict[str, list[str]] = {
    "K3": [
        "FC강릉",
        "FC목포",
        "경주한수원FC",
        "당진시민축구단",
        "대전코레일FC",
        "부산교통공사축구단",
        "시흥시민축구단",
        "양평FC",
        "여주FC",
        "울산시민축구단",
        "전북현대모터스",
        "창원FC",
        "춘천시민축구단",
        "포천시민축구단",
    ],
    "WK": [
        "강진SWANSWFC",
        "경주한수원WFC",
        "상무여자축구단",
        "서울시청",
        "세종스포츠토토여자축구단",
        "수원FC위민",
        "인천현대제철",
        "화천 KSPO 여자축구단",
    ],
    "SUFA-S": [
        "고려대 FC DREAM",
        "서울시립대 아마축구부",
        "숭실대 SSC",
        "연세대 FC연세",
        "연세대 WTF",
        "중앙대 청우회",
        "한양대 라이언",
        "한체대 태풍",
    ],
    "SUFA-A": [
        "고려대 아마추어축구부",
        "광운대 KWPE",
        "동국대 FC TOTO",
        "서울시립대 AZURE",
        "서강대 서강축구반",
        "중앙대 FC BASTARD",
        "한체대 FC LABAMBA",
        "한체대 FC 리히트",
    ],
    "SUFA-B": [
        "건국대 N:TROPY",
        "상명대 캐논",
        "서강대 KLASSIKER",
        "서울과기대 FC CTRL",
        "서울과기대 FC GAIA",
        "성균관대 성균축구단",
        "한국외대 야생마FC",
        "한양대 한백사",
    ],
    "SUFA-L": [
        "고려대 FC ELISE",
        "국민대 한마음 레이디스",
        "동국대 FC 엘레펜테",
        "서울대 SNUWFC",
        "서울시립대 WFC.BETA",
        "숙명여대 FC숙명",
        "연세대 W-KICKS",
        "이화여대 ESSA",
        "이화여대 FC콕",
        "한체대 FC천마",
    ],
}


def _normalize_team_options(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        name = str(value or "").strip()
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        normalized.append(name)
    return normalized


def _seed_competition_classes(db: Session) -> None:
    defaults = [
        ("K3", "K3", 45, 45),
        ("WK", "WK", 45, 45),
        ("CUSTOM", "CUSTOM", 45, 45),
        ("SUFA-S", "SUFA-S", 20, 20),
        ("SUFA-A", "SUFA-A", 20, 20),
        ("SUFA-B", "SUFA-B", 20, 20),
        ("SUFA-L", "SUFA-L", 20, 20),
    ]
    existing = {row.code: row for row in db.query(CompetitionClass).all()}
    for code, name, first_half_minutes, second_half_minutes in defaults:
        team_options = DEFAULT_COMPETITION_TEAM_OPTIONS.get(code, [])
        existing_row = existing.get(code)
        if existing_row:
            if team_options and not _normalize_team_options(existing_row.team_options):
                existing_row.team_options = team_options
            continue
        db.add(
            CompetitionClass(
                code=code,
                name=name,
                first_half_minutes=first_half_minutes,
                second_half_minutes=second_half_minutes,
                team_options=team_options,
            )
        )
    db.commit()


def _seed_existing_fcm_templates(db: Session) -> None:
    if not TEMPLATE_DIR.exists():
        return

    existing_paths = {row.image_path for row in db.query(FcmTemplate.image_path).all()}
    existing_names = {row.name for row in db.query(FcmTemplate.name).all()}
    candidates = sorted(TEMPLATE_DIR.glob("*.png"))

    for index, path in enumerate(candidates, start=1):
        name = f"{path.stem} 기본 템플릿"
        path_text = str(path)
        if path_text in existing_paths or name in existing_names:
            continue
        db.add(
            FcmTemplate(
                name=name,
                match_regex=re.escape(path.stem),
                image_path=path_text,
                priority=100 + index,
                active=True,
            )
        )
    db.commit()


def _serialize_competition_class(row: CompetitionClass) -> dict:
    return {
        "code": row.code,
        "name": row.name,
        "first_half_minutes": int(row.first_half_minutes or 45),
        "second_half_minutes": int(row.second_half_minutes or row.first_half_minutes or 45),
        "extra_first_half_minutes": int(getattr(row, "extra_first_half_minutes", None) or 15),
        "extra_second_half_minutes": int(getattr(row, "extra_second_half_minutes", None) or 15),
        "team_options": _normalize_team_options(row.team_options),
        "created_at": row.created_at.isoformat(),
    }


COMPETITION_TEAM_CSV_NAME_COLUMNS = ("팀명", "팀", "team", "Team", "Team Name", "team_name")
COMPETITION_TEAM_CSV_PAIR_COLUMNS = ("홈팀", "어웨이팀", "home_team", "away_team", "Home", "Away")


def _parse_competition_team_csv(raw_bytes: bytes) -> list[str]:
    text_value = raw_bytes.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text_value))
    fieldnames = [field.strip() for field in (reader.fieldnames or [])]
    if not fieldnames:
        raise HTTPException(status_code=400, detail="CSV 헤더가 필요합니다.")

    name_columns = [column for column in COMPETITION_TEAM_CSV_NAME_COLUMNS if column in fieldnames]
    pair_columns = [column for column in COMPETITION_TEAM_CSV_PAIR_COLUMNS if column in fieldnames]
    source_columns = name_columns or pair_columns or fieldnames[:1]
    team_names: list[str] = []
    seen: set[str] = set()

    for row in reader:
        if not any((value or "").strip() for value in row.values()):
            continue
        for column in source_columns:
            name = (row.get(column) or "").strip()
            key = name.casefold()
            if not name or key in seen:
                continue
            seen.add(key)
            team_names.append(name)

    return team_names


def _competition_team_csv(row: CompetitionClass) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["대회코드", "대회명", "팀명"])
    teams = _normalize_team_options(row.team_options)
    if teams:
        for team in teams:
            writer.writerow([row.code, row.name, team])
    else:
        writer.writerow([row.code, row.name, ""])
    return output.getvalue()


SCHEDULE_CSV_COLUMNS = ["리그", "라운드", "날짜", "시간", "홈팀", "어웨이팀", "FLA담당자", "FPA(홈)", "FPA(어웨이)"]


def _validate_schedule_date(value: str) -> str:
    raw = (value or "").strip()
    try:
        return datetime.strptime(raw, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as ex:
        raise HTTPException(status_code=400, detail="날짜는 YYYY-MM-DD 형식이어야 합니다.") from ex


def _validate_schedule_time(value: str) -> str:
    raw = (value or "").strip()
    try:
        return datetime.strptime(raw, "%H:%M").strftime("%H:%M")
    except ValueError as ex:
        raise HTTPException(status_code=400, detail="시간은 HH:MM 형식이어야 합니다.") from ex


def _normalize_schedule_entry(body: ScheduleEntryRequest) -> dict:
    home_team = body.home_team.strip()
    away_team = body.away_team.strip()
    if not home_team or not away_team:
        raise HTTPException(status_code=400, detail="홈팀과 어웨이팀은 필수입니다.")
    return {
        "league": body.league.strip(),
        "round_label": body.round_label.strip(),
        "match_date": _validate_schedule_date(body.match_date),
        "kickoff_time": _validate_schedule_time(body.kickoff_time),
        "home_team": home_team,
        "away_team": away_team,
        "fla_staff": body.fla_staff.strip(),
        "fpa_home_staff": body.fpa_home_staff.strip(),
        "fpa_away_staff": body.fpa_away_staff.strip(),
    }


def _serialize_schedule_entry(row: ScheduleEntry) -> dict:
    return {
        "id": row.id,
        "league": row.league or "",
        "round_label": row.round_label or "",
        "match_date": row.match_date,
        "kickoff_time": row.kickoff_time,
        "home_team": row.home_team,
        "away_team": row.away_team,
        "fla_staff": row.fla_staff or "",
        "fpa_home_staff": row.fpa_home_staff or "",
        "fpa_away_staff": row.fpa_away_staff or "",
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _schedule_key(payload: dict) -> tuple[str, str, str, str]:
    return (
        payload["match_date"],
        payload["kickoff_time"],
        payload["home_team"],
        payload["away_team"],
    )


def _parse_schedule_csv(raw_bytes: bytes) -> tuple[list[dict], list[str]]:
    text_value = raw_bytes.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text_value))
    fieldnames = [field.strip() for field in (reader.fieldnames or [])]
    missing = [column for column in SCHEDULE_CSV_COLUMNS if column not in fieldnames]
    if missing:
        raise HTTPException(status_code=400, detail=f"CSV 컬럼이 누락되었습니다: {', '.join(missing)}")

    rows: list[dict] = []
    errors: list[str] = []
    for index, row in enumerate(reader, start=2):
        if not any((value or "").strip() for value in row.values()):
            continue
        try:
            payload = {
                "league": (row.get("리그") or "").strip(),
                "round_label": (row.get("라운드") or "").strip(),
                "match_date": _validate_schedule_date(row.get("날짜") or ""),
                "kickoff_time": _validate_schedule_time(row.get("시간") or ""),
                "home_team": (row.get("홈팀") or "").strip(),
                "away_team": (row.get("어웨이팀") or "").strip(),
                "fla_staff": (row.get("FLA담당자") or "").strip(),
                "fpa_home_staff": (row.get("FPA(홈)") or "").strip(),
                "fpa_away_staff": (row.get("FPA(어웨이)") or "").strip(),
            }
            if not payload["home_team"] or not payload["away_team"]:
                raise ValueError("홈팀/어웨이팀 누락")
            rows.append(payload)
        except HTTPException as ex:
            errors.append(f"{index}행: {ex.detail}")
        except Exception as ex:
            errors.append(f"{index}행: {ex}")
    return rows, errors


def _schedule_slack_mention_map() -> dict[str, str]:
    if not SCHEDULE_SLACK_MENTION_MAP_JSON:
        return {}
    try:
        parsed = json.loads(SCHEDULE_SLACK_MENTION_MAP_JSON)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(name).strip(): str(value).strip() for name, value in parsed.items() if str(name).strip() and str(value).strip()}


def _schedule_slack_mention(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    if raw.startswith("<@") or raw.startswith("<!"):
        return raw
    if re.match(r"^[UW][A-Z0-9]+$", raw):
        return f"<@{raw}>"
    return raw


def _schedule_entry_mentions(row: ScheduleEntry) -> list[str]:
    mention_map = _schedule_slack_mention_map()
    if not mention_map:
        return []
    combined = " ".join([row.fla_staff or "", row.fpa_home_staff or "", row.fpa_away_staff or ""])
    mentions: list[str] = []
    for name, target in mention_map.items():
        if name in combined:
            mention = _schedule_slack_mention(target)
            if mention and mention not in mentions:
                mentions.append(mention)
    return mentions


def _schedule_entry_kickoff_kst(row: ScheduleEntry) -> datetime | None:
    try:
        return datetime.strptime(f"{row.match_date} {row.kickoff_time}", "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    except ValueError:
        return None


def _schedule_entry_competition(row: ScheduleEntry) -> str:
    return " ".join(part for part in [row.league or "", row.round_label or ""] if part).strip() or "-"


def _schedule_entry_staff_text(row: ScheduleEntry) -> str:
    parts = []
    if row.fla_staff:
        parts.append(f"FLA {row.fla_staff}")
    if row.fpa_home_staff:
        parts.append(f"FPA홈 {row.fpa_home_staff}")
    if row.fpa_away_staff:
        parts.append(f"FPA어웨이 {row.fpa_away_staff}")
    return " / ".join(parts)


def _format_schedule_entry_line(row: ScheduleEntry) -> str:
    staff = _schedule_entry_staff_text(row)
    mentions = " ".join(_schedule_entry_mentions(row))
    suffix = ""
    if staff:
        suffix = f" / {staff}"
    if mentions:
        suffix = f"{suffix} / {mentions}" if suffix else f" / {mentions}"
    return f"- {row.kickoff_time} | {_schedule_entry_competition(row)} | {row.home_team} vs {row.away_team}{suffix}"


def _schedule_entry_needs_media_server(row: ScheduleEntry) -> bool:
    if "*" in SCHEDULE_MEDIA_SERVER_LEAGUES:
        return True
    return (row.league or "").strip().upper() in SCHEDULE_MEDIA_SERVER_LEAGUES


# 일정 60분 전에 미디어 서버를 켠 결과(_schedule_media_auto_start_if_due). 알림 문구와 기록에 쓴다.
SCHEDULE_MEDIA_START_STARTED = "started"
SCHEDULE_MEDIA_START_ALREADY_ON = "already_on"
SCHEDULE_MEDIA_START_FAILED = "failed"
# 일정 켜기가 실패한 마지막 시각(UTC). 5분 안에는 다시 부르지 않는다(Lambda 장애 때 매분·일정마다 부르지 않게).
SCHEDULE_MEDIA_START_RETRY = timedelta(minutes=5)
_schedule_media_start_failed_at: datetime | None = None


def _schedule_media_server_line(media_status: dict | None, start_outcome: str | None = None, *, daily: bool = False) -> str:
    if start_outcome == SCHEDULE_MEDIA_START_STARTED:
        return "미디어 서버: 꺼져 있어 자동으로 켰습니다 (2~3분 뒤 사용 가능)"
    if start_outcome == SCHEDULE_MEDIA_START_FAILED:
        return "미디어 서버: 꺼져 있어 자동으로 켜려 했지만 실패했습니다 ⚠️ System Control에서 켜 주세요"
    state = str((media_status or {}).get("state") or "unknown").lower()
    if daily and state in {"stopped", "stopping"} and media_auto_stop.Settings.from_env().schedule_start_active:
        return f"미디어 서버: 꺼짐 — 경기 {SCHEDULE_SLACK_REMINDER_MINUTES}분 전에 자동으로 켭니다"
    if state == "running":
        return "미디어 서버: 켜짐"
    if state == "pending":
        return "미디어 서버: 켜는 중"
    if state in {"stopped", "stopping"}:
        return "미디어 서버: 꺼짐 ⚠️ 경기 전에 System Control에서 켜 주세요"
    return "미디어 서버: 상태 확인 안 됨 ⚠️ System Control에서 켜져 있는지 확인해 주세요"


async def _schedule_media_server_status() -> dict:
    # 제어 Lambda 를 동기 httpx 로 부르므로 워커 이벤트 루프를 막지 않게 스레드에서 돈다.
    return await asyncio.to_thread(_media_control_status)


def _build_schedule_daily_message(
    target_date: str,
    rows: list[ScheduleEntry],
    now_kst: datetime,
    media_status: dict | None = None,
) -> str:
    if not rows:
        return (
            f"경기 일정 알림 | {target_date} KST\n"
            "오늘 등록된 경기는 없습니다."
        )
    lines = [_format_schedule_entry_line(row) for row in rows]
    media_lines = [_schedule_media_server_line(media_status, daily=True)] if any(_schedule_entry_needs_media_server(row) for row in rows) else []
    return "\n".join(
        [
            f"경기 일정 알림 | {target_date} KST",
            f"오늘 등록된 경기는 총 {len(rows)}경기입니다.",
            *lines,
            *media_lines,
            f"확인 시각: {now_kst:%Y-%m-%d %H:%M} KST",
        ]
    )


def _build_schedule_reminder_message(
    row: ScheduleEntry,
    kickoff: datetime,
    now_kst: datetime,
    media_status: dict | None = None,
    start_outcome: str | None = None,
) -> str:
    staff = _schedule_entry_staff_text(row) or "-"
    mentions = " ".join(_schedule_entry_mentions(row))
    mention_line = f"\n담당자 멘션: {mentions}" if mentions else ""
    media_line = (f"\n- {_schedule_media_server_line(media_status, start_outcome)}"
                  if _schedule_entry_needs_media_server(row) else "")
    return (
        f"경기 시작 {SCHEDULE_SLACK_REMINDER_MINUTES}분 전 알림 | {kickoff:%Y-%m-%d %H:%M} KST\n"
        f"- 대회: {_schedule_entry_competition(row)}\n"
        f"- 경기: {row.home_team} vs {row.away_team}\n"
        f"- 담당: {staff}"
        f"{media_line}"
        f"{mention_line}\n"
        f"확인 시각: {now_kst:%Y-%m-%d %H:%M} KST"
    )


async def _send_schedule_slack(message: str) -> bool:
    if not SCHEDULE_SLACK_WEBHOOK_URL:
        return False
    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await client.post(SCHEDULE_SLACK_WEBHOOK_URL, json={"text": message})
        response.raise_for_status()
    return True


async def _send_schedule_google_chat(message: str, thread_key: str | None = None) -> bool:
    if not GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL:
        return False
    body: dict = {"text": message}
    params: dict[str, str] = {}
    if thread_key:
        # 같은 날 알림(9시 요약 + 60분 전)을 한 스레드에 모은다. 스레드가 없으면 새로 연다.
        body["thread"] = {"threadKey": thread_key}
        params["messageReplyOption"] = "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.post(GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL, params=params, json=body)
        response.raise_for_status()
    return True


SCHEDULE_CHANNEL_SLACK = "slack"
SCHEDULE_CHANNEL_GCHAT = "gchat"


def _schedule_slack_active(now: datetime) -> bool:
    """슬랙 웹훅이 있고 아직 종료 시각(NOTIFY_SLACK_UNTIL) 전인가."""
    return bool(SCHEDULE_SLACK_WEBHOOK_URL) and (NOTIFY_SLACK_UNTIL is None or now < NOTIFY_SLACK_UNTIL)


def _schedule_channels(now: datetime) -> list[str]:
    channels = []
    if _schedule_slack_active(now):
        channels.append(SCHEDULE_CHANNEL_SLACK)
    if GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL:
        channels.append(SCHEDULE_CHANNEL_GCHAT)
    return channels


def _schedule_channel_key(dedupe_key: str, channel: str) -> str:
    # 슬랙은 예전 키 그대로 — 배포 전에 슬랙으로 보낸 알림을 다시 보내지 않게.
    return dedupe_key if channel == SCHEDULE_CHANNEL_SLACK else f"{dedupe_key}|{channel}"


def _schedule_chat_text(message: str) -> str:
    """슬랙 멘션(<@U…>)은 Chat 에서 안 읽히므로 뺀다. 이름은 본문(FLA·FPA 줄)에 이미 있다. <!here> 류는 전체 멘션으로."""
    text = re.sub(r"<!(here|channel|everyone)(\|[^>]*)?>", "<users/all>", message)
    text = re.sub(r"<@[A-Z0-9]+(\|[^>]*)?>", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]*/[ \t]*(?=\n|$)", "", text)  # 요약 줄 끝 " / <@U…>" 가 남긴 " /"
    text = re.sub(r"\n담당자 멘션:[ \t]*(?=\n|$)", "", text)
    return re.sub(r"[ \t]+\n", "\n", text)


def _schedule_pending_channels(db: Session, dedupe_key: str, now: datetime) -> list[str]:
    return [ch for ch in _schedule_channels(now) if not _schedule_notification_sent(db, _schedule_channel_key(dedupe_key, ch))]


async def _deliver_schedule_notice(
    db: Session,
    channels: list[str],
    message: str,
    *,
    kind: str,
    dedupe_key: str | None,
    target_date: str | None,
    schedule_entry_id: str | None,
    thread_key: str | None,
) -> bool:
    """채널마다 따로 보내고 따로 기록한다. 한쪽이 실패해도 다른 쪽은 보낸다(실패한 쪽은 다음 차례에 다시)."""
    any_sent = False
    for channel in channels:
        try:
            if channel == SCHEDULE_CHANNEL_SLACK:
                sent = await _send_schedule_slack(message)
            else:
                sent = await _send_schedule_google_chat(_schedule_chat_text(message), thread_key)
        except Exception as ex:
            print(f"schedule notice {channel} failed: {getattr(ex, 'detail', ex)}")
            sent = False
        if not sent:
            continue
        any_sent = True
        if dedupe_key:
            _record_schedule_notification(
                db,
                kind=kind if channel == SCHEDULE_CHANNEL_SLACK else f"{kind}_GCHAT",
                dedupe_key=_schedule_channel_key(dedupe_key, channel),
                target_date=target_date,
                schedule_entry_id=schedule_entry_id,
                message=message,
            )
    return any_sent


def _schedule_notification_sent(db: Session, dedupe_key: str) -> bool:
    return db.query(ScheduleNotificationLog.id).filter(ScheduleNotificationLog.dedupe_key == dedupe_key).first() is not None


def _record_schedule_notification(
    db: Session,
    *,
    kind: str,
    dedupe_key: str,
    target_date: str | None,
    schedule_entry_id: str | None,
    message: str,
) -> None:
    db.add(
        ScheduleNotificationLog(
            kind=kind,
            dedupe_key=dedupe_key,
            target_date=target_date,
            schedule_entry_id=schedule_entry_id,
            message_preview=message[:500],
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def _schedule_entries_for_date(db: Session, target_date: str) -> list[ScheduleEntry]:
    return (
        db.query(ScheduleEntry)
        .filter(ScheduleEntry.match_date == target_date)
        .order_by(ScheduleEntry.kickoff_time.asc(), ScheduleEntry.home_team.asc())
        .all()
    )


async def _send_schedule_daily_if_due(db: Session, now_kst: datetime, *, force: bool = False) -> bool:
    target_date = now_kst.strftime("%Y-%m-%d")
    due_at = now_kst.replace(hour=SCHEDULE_SLACK_DAILY_HOUR, minute=SCHEDULE_SLACK_DAILY_MINUTE, second=0, microsecond=0)
    if not force and now_kst < due_at:
        return False
    dedupe_key = f"schedule-daily:{target_date}"
    channels = _schedule_channels(now_kst) if force else _schedule_pending_channels(db, dedupe_key, now_kst)
    if not channels:
        return False

    rows = _schedule_entries_for_date(db, target_date)
    if not rows and not SCHEDULE_SLACK_POST_EMPTY_DAILY and not force:
        return False
    media_status = await _schedule_media_server_status() if any(_schedule_entry_needs_media_server(row) for row in rows) else None
    message = _build_schedule_daily_message(target_date, rows, now_kst, media_status)
    return await _deliver_schedule_notice(
        db, channels, message, kind="DAILY", dedupe_key=dedupe_key, target_date=target_date,
        schedule_entry_id=None, thread_key=f"schedule-{target_date}",
    )


def _schedule_reminder_due_rows(db: Session, now_kst: datetime) -> list[tuple[ScheduleEntry, datetime]]:
    """경기 시작 SCHEDULE_SLACK_REMINDER_MINUTES 전 ≤ 지금 < 시작 인 일정."""
    reminder_delta = timedelta(minutes=SCHEDULE_SLACK_REMINDER_MINUTES)
    target_dates = {now_kst.strftime("%Y-%m-%d"), (now_kst + timedelta(days=1)).strftime("%Y-%m-%d")}
    rows = (
        db.query(ScheduleEntry)
        .filter(ScheduleEntry.match_date.in_(target_dates))
        .order_by(ScheduleEntry.match_date.asc(), ScheduleEntry.kickoff_time.asc(), ScheduleEntry.home_team.asc())
        .all()
    )
    due = []
    for row in rows:
        kickoff = _schedule_entry_kickoff_kst(row)
        if kickoff and kickoff - reminder_delta <= now_kst < kickoff:
            due.append((row, kickoff))
    return due


def _schedule_media_start_key(row: ScheduleEntry) -> str:
    return f"schedule-media-start:{row.id}:{row.match_date}:{row.kickoff_time}"


def _schedule_media_start_outcome(db: Session, row: ScheduleEntry) -> str | None:
    log = db.query(ScheduleNotificationLog).filter(ScheduleNotificationLog.dedupe_key == _schedule_media_start_key(row)).first()
    return log.message_preview if log else None


async def _schedule_media_auto_start_if_due(db: Session, now_kst: datetime) -> dict[str, str]:
    """일정 60분 전(알림과 같은 때)에 미디어 서버가 꺼져 있으면 켠다. 슬랙 설정과 상관없이 돈다.

    한 일정에 한 번만 판단한다(schedule_notification_logs, kind=MEDIA_START, message_preview=결과).
    그래서 켠 뒤 사람이 일부러 끄면 같은 일정 때문에 다시 켜지 않는다. 이미 켜져 있거나 켜는 중이면
    켜지 않고 "already_on" 으로 남긴다. 끄는 중·상태 모름·켜기 실패는 남기지 않고 다음 차례에 다시 본다.
    반환: {일정 id: 결과} — 알림 문구가 쓴다.
    """
    global _schedule_media_start_failed_at
    settings = media_auto_stop.Settings.from_env()
    if not settings.schedule_start_active or not MEDIA_CONTROL_URL:
        return {}
    now_utc = now_kst.astimezone(timezone.utc).replace(tzinfo=None)
    outcomes: dict[str, str] = {}
    media_status: dict | None = None
    started_now = False
    for row, _kickoff in _schedule_reminder_due_rows(db, now_kst):
        if not _schedule_entry_needs_media_server(row):
            continue
        recorded = _schedule_media_start_outcome(db, row)
        if recorded:
            outcomes[str(row.id)] = recorded
            continue
        if started_now:
            outcome = SCHEDULE_MEDIA_START_STARTED  # 같은 차례에 앞 일정이 켰다
        else:
            if media_status is None:
                media_status = await _schedule_media_server_status()
            state = str(media_status.get("state") or "unknown").lower()
            if state in {"running", "pending"}:
                outcome = SCHEDULE_MEDIA_START_ALREADY_ON
            elif state == "stopped":
                if (_schedule_media_start_failed_at is not None
                        and now_utc - _schedule_media_start_failed_at < SCHEDULE_MEDIA_START_RETRY):
                    outcomes[str(row.id)] = SCHEDULE_MEDIA_START_FAILED
                    continue
                try:
                    data = await asyncio.to_thread(_media_control_request, "start")
                except Exception as ex:
                    print(f"schedule media auto-start failed: {getattr(ex, 'detail', ex)}")
                    _schedule_media_start_failed_at = now_utc
                    outcomes[str(row.id)] = SCHEDULE_MEDIA_START_FAILED
                    continue
                _schedule_media_start_failed_at = None
                started_now = True
                outcome = SCHEDULE_MEDIA_START_STARTED
                media_auto_stop.note_schedule_start(db, now_utc)
                _audit(
                    db,
                    "MEDIA_EC2_SCHEDULE_START",
                    "system",
                    actor=None,
                    target_id=MEDIA_INSTANCE_ID or MEDIA_INSTANCE_NAME,
                    severity="WARN",
                    details={
                        "schedule_entry_id": str(row.id),
                        "kickoff": f"{row.match_date} {row.kickoff_time}",
                        "league": row.league,
                        "result": data,
                    },
                )
            else:
                continue  # 끄는 중·상태 모름 → 다음 차례(1분 뒤)에 다시
        outcomes[str(row.id)] = outcome
        _record_schedule_notification(
            db,
            kind="MEDIA_START",
            dedupe_key=_schedule_media_start_key(row),
            target_date=row.match_date,
            schedule_entry_id=str(row.id),
            message=outcome,
        )
        reminder_key = f"schedule-reminder:{row.id}:{row.match_date}:{row.kickoff_time}:{SCHEDULE_SLACK_REMINDER_MINUTES}"
        # 앞서 켜기에 실패했다고 알린 채널에만, 다시 시도해 켰다고 한 줄로 알려 준다.
        retry_channels = [
            ch for ch in _schedule_channels(now_kst)
            if _schedule_notification_sent(db, _schedule_channel_key(reminder_key, ch))
        ] if outcome == SCHEDULE_MEDIA_START_STARTED and SCHEDULE_SLACK_ENABLED else []
        if retry_channels:
            await _deliver_schedule_notice(
                db, retry_channels,
                f"미디어 서버를 다시 시도해 켰습니다 (2~3분 뒤 사용 가능) | "
                f"{row.match_date} {row.kickoff_time} {row.home_team} vs {row.away_team}",
                kind="MEDIA_RETRY", dedupe_key=None, target_date=row.match_date,
                schedule_entry_id=str(row.id), thread_key=f"schedule-{row.match_date}",
            )
    return outcomes


async def _send_schedule_reminders_if_due(db: Session, now_kst: datetime,
                                          media_start: dict[str, str] | None = None) -> int:
    reminder_delta = timedelta(minutes=SCHEDULE_SLACK_REMINDER_MINUTES)
    target_dates = {
        now_kst.strftime("%Y-%m-%d"),
        (now_kst + timedelta(days=1)).strftime("%Y-%m-%d"),
    }
    rows = (
        db.query(ScheduleEntry)
        .filter(ScheduleEntry.match_date.in_(target_dates))
        .order_by(ScheduleEntry.match_date.asc(), ScheduleEntry.kickoff_time.asc(), ScheduleEntry.home_team.asc())
        .all()
    )
    sent_count = 0
    media_status: dict | None = None
    for row in rows:
        kickoff = _schedule_entry_kickoff_kst(row)
        if not kickoff:
            continue
        reminder_at = kickoff - reminder_delta
        if now_kst < reminder_at or now_kst >= kickoff:
            continue
        dedupe_key = f"schedule-reminder:{row.id}:{row.match_date}:{row.kickoff_time}:{SCHEDULE_SLACK_REMINDER_MINUTES}"
        channels = _schedule_pending_channels(db, dedupe_key, now_kst)
        if not channels:
            continue
        if media_status is None and _schedule_entry_needs_media_server(row):
            media_status = await _schedule_media_server_status()
        start_outcome = (media_start or {}).get(str(row.id))
        message = _build_schedule_reminder_message(row, kickoff, now_kst, media_status, start_outcome)
        if await _deliver_schedule_notice(
            db, channels, message, kind="REMINDER", dedupe_key=dedupe_key, target_date=row.match_date,
            schedule_entry_id=str(row.id), thread_key=f"schedule-{row.match_date}",
        ):
            sent_count += 1
    return sent_count


async def schedule_slack_worker(stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        sleep_seconds = max(60, SCHEDULE_SLACK_CHECK_SECONDS)
        try:
            db = SessionLocal()
            try:
                now_kst = datetime.now(KST)
                # 미디어 서버 켜기는 슬랙 설정과 상관없이 먼저 — 알림은 그 결과를 적는다.
                media_start = await _schedule_media_auto_start_if_due(db, now_kst)
                if SCHEDULE_SLACK_ENABLED and _schedule_channels(now_kst):
                    await _send_schedule_daily_if_due(db, now_kst)
                    await _send_schedule_reminders_if_due(db, now_kst, media_start)
            finally:
                db.close()
        except Exception as ex:
            print(f"schedule slack worker failed: {ex}")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=sleep_seconds)
        except asyncio.TimeoutError:
            pass


def _gateway_start_stream(
    match_id: UUID,
    ingest_url: str | None,
    ingest_protocol: IngestProtocol | None = None,
) -> dict:
    gateway_base = os.getenv("GATEWAY_API_BASE", "http://host.docker.internal:8090").rstrip("/")
    if not gateway_base:
        raise HTTPException(status_code=500, detail="GATEWAY_API_BASE not configured")

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(
                f"{gateway_base}/matches/start",
                json={
                    "match_id": str(match_id),
                    "source_url": ingest_url,
                    "ingest_protocol": ingest_protocol,
                    # Backward compatibility with older gateway request fields.
                    "srt_url": ingest_url,
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"gateway start failed: {ex}") from ex

    hls_url = data.get("hls_url")
    if not hls_url:
        raise HTTPException(status_code=502, detail="gateway response missing hls_url")
    return data


def _gateway_rtmp_info(match_id: UUID) -> dict:
    gateway_base = os.getenv("GATEWAY_API_BASE", "http://host.docker.internal:8090").rstrip("/")
    if not gateway_base:
        raise HTTPException(status_code=500, detail="GATEWAY_API_BASE not configured")

    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(f"{gateway_base}/matches/{match_id}/rtmp-info")
            resp.raise_for_status()
            data = resp.json()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"gateway rtmp info failed: {ex}") from ex

    if not data.get("server_url") or not data.get("stream_key"):
        raise HTTPException(status_code=502, detail="gateway response missing RTMP info")
    return data


def _resolve_ingest_fields(
    ingest_url: str | None,
    srt_url: str | None,
    ingest_protocol: IngestProtocol | None,
) -> tuple[str | None, IngestProtocol | None]:
    chosen_url = (ingest_url or srt_url or "").strip() or None
    if ingest_protocol:
        return chosen_url, ingest_protocol
    if chosen_url and chosen_url.lower().startswith("rtmp://"):
        return chosen_url, "RTMP"
    if chosen_url:
        return chosen_url, "SRT"
    return None, None


def _gateway_stop_stream(match_id: UUID) -> None:
    gateway_base = os.getenv("GATEWAY_API_BASE", "http://host.docker.internal:8090").rstrip("/")
    if not gateway_base:
        return

    try:
        with httpx.Client(timeout=5.0) as client:
            client.post(f"{gateway_base}/matches/{match_id}/stop")
    except Exception:
        # Best-effort stop to avoid blocking delete path.
        return


def _gateway_clear_stream(match_id: UUID) -> None:
    gateway_base = os.getenv("GATEWAY_API_BASE", "http://host.docker.internal:8090").rstrip("/")
    if not gateway_base:
        raise HTTPException(status_code=500, detail="GATEWAY_API_BASE not configured")

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(f"{gateway_base}/matches/{match_id}/clear")
            resp.raise_for_status()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"gateway clear failed: {ex}") from ex


def _gateway_status() -> dict:
    global _gateway_status_failure_until, _gateway_status_failure_detail
    gateway_base = os.getenv("GATEWAY_API_BASE", "http://host.docker.internal:8090").rstrip("/")
    if not gateway_base:
        raise HTTPException(status_code=500, detail="GATEWAY_API_BASE not configured")

    # 꺼진 gateway에 대시보드 탭마다 다시 접속하면 1초짜리 timeout이 누적된다.
    # 첫 실패 뒤에는 짧은 cooldown 동안 즉시 실패를 돌려주고, 다른 API·DB 작업을 막지 않는다.
    with _gateway_status_failure_lock:
        if time.monotonic() < _gateway_status_failure_until:
            raise HTTPException(status_code=503, detail=_gateway_status_failure_detail or "gateway status temporarily unavailable")

    try:
        with httpx.Client(timeout=GATEWAY_STATUS_TIMEOUT_SECONDS) as client:
            resp = client.get(f"{gateway_base}/matches/status")
            resp.raise_for_status()
            data = resp.json()
    except Exception as ex:
        detail = f"gateway status failed: {ex}"
        with _gateway_status_failure_lock:
            _gateway_status_failure_detail = detail
            _gateway_status_failure_until = time.monotonic() + GATEWAY_STATUS_FAILURE_COOLDOWN_SECONDS
        raise HTTPException(status_code=502, detail=detail) from ex

    with _gateway_status_failure_lock:
        _gateway_status_failure_until = 0.0
        _gateway_status_failure_detail = ""

    lines = data.get("lines") or []
    running_match_ids: list[str] = []
    for line in lines:
        if not isinstance(line, str):
            continue
        parts = line.split(maxsplit=2)
        if len(parts) >= 2 and parts[1] == "RUNNING":
            running_match_ids.append(parts[0])

    return {
        "ok": True,
        "lines": lines,
        "running_match_ids": running_match_ids,
    }


def _media_control_request(action: str, *, confirmed_live_action: bool = False) -> dict:
    if not MEDIA_CONTROL_URL:
        raise HTTPException(status_code=503, detail="MEDIA_CONTROL_URL not configured")

    headers: dict[str, str] = {}
    if MEDIA_CONTROL_TOKEN:
        headers["Authorization"] = f"Bearer {MEDIA_CONTROL_TOKEN}"

    payload = {
        "action": action,
        "instance_id": MEDIA_INSTANCE_ID or None,
        "instance_name": MEDIA_INSTANCE_NAME,
        "confirmed_live_action": confirmed_live_action,
    }

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(MEDIA_CONTROL_URL, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"media control failed: {ex}") from ex

    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="media control returned invalid response")
    return data


def _media_control_status() -> dict:
    try:
        data = _media_control_request("status")
    except HTTPException as ex:
        return {
            "configured": bool(MEDIA_CONTROL_URL),
            "ok": False,
            "state": "unknown",
            "detail": ex.detail,
            "instance_id": MEDIA_INSTANCE_ID or None,
            "instance_name": MEDIA_INSTANCE_NAME,
        }

    return {
        "configured": bool(MEDIA_CONTROL_URL),
        "ok": bool(data.get("ok", True)),
        "state": data.get("state") or "unknown",
        "detail": data.get("detail"),
        "instance_id": data.get("instance_id") or MEDIA_INSTANCE_ID or None,
        "instance_name": data.get("instance_name") or MEDIA_INSTANCE_NAME,
        "instance_type": data.get("instance_type"),
        "public_ip": data.get("public_ip"),
        "private_ip": data.get("private_ip"),
        "provider": data.get("provider") or "aws",
        "metrics": data.get("metrics") if isinstance(data.get("metrics"), dict) else {"available": False},
    }


def _highlight_worker_control_request(action: str, *, confirmed_live_action: bool = False) -> dict:
    if not HIGHLIGHT_WORKER_CONTROL_URL:
        raise HTTPException(status_code=503, detail="HIGHLIGHT_WORKER_CONTROL_URL not configured")

    headers: dict[str, str] = {}
    if HIGHLIGHT_WORKER_CONTROL_TOKEN:
        headers["Authorization"] = f"Bearer {HIGHLIGHT_WORKER_CONTROL_TOKEN}"

    payload = {
        "action": action,
        "instance_id": HIGHLIGHT_WORKER_INSTANCE_ID or None,
        "instance_name": HIGHLIGHT_WORKER_INSTANCE_NAME,
        "confirmed_live_action": confirmed_live_action,
    }

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(HIGHLIGHT_WORKER_CONTROL_URL, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"highlight worker control failed: {ex}") from ex

    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="highlight worker control returned invalid response")
    return data


def _highlight_worker_control_status() -> dict:
    try:
        data = _highlight_worker_control_request("status")
    except HTTPException as ex:
        return {
            "configured": bool(HIGHLIGHT_WORKER_CONTROL_URL),
            "ok": False,
            "state": "unknown",
            "detail": ex.detail,
            "instance_id": HIGHLIGHT_WORKER_INSTANCE_ID or None,
            "instance_name": HIGHLIGHT_WORKER_INSTANCE_NAME,
        }

    return {
        "configured": bool(HIGHLIGHT_WORKER_CONTROL_URL),
        "ok": bool(data.get("ok", True)),
        "state": data.get("state") or "unknown",
        "detail": data.get("detail"),
        "instance_id": data.get("instance_id") or HIGHLIGHT_WORKER_INSTANCE_ID or None,
        "instance_name": data.get("instance_name") or HIGHLIGHT_WORKER_INSTANCE_NAME,
        "instance_type": data.get("instance_type"),
        "public_ip": data.get("public_ip"),
        "private_ip": data.get("private_ip"),
        "provider": data.get("provider") or "aws",
        "metrics": data.get("metrics") if isinstance(data.get("metrics"), dict) else {"available": False},
    }


def _read_cpu_times() -> tuple[int, int] | None:
    try:
        first_line = Path("/proc/stat").read_text().splitlines()[0]
        values = [int(value) for value in first_line.split()[1:]]
    except Exception:
        return None
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return idle, sum(values)


def _local_cpu_percent() -> float | None:
    first = _read_cpu_times()
    if not first:
        return None
    time.sleep(0.05)
    second = _read_cpu_times()
    if not second:
        return None
    idle_delta = second[0] - first[0]
    total_delta = second[1] - first[1]
    if total_delta <= 0:
        return None
    return round(max(0.0, min(100.0, (1 - idle_delta / total_delta) * 100)), 2)


def _meminfo_kib() -> dict[str, int]:
    result: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, raw_value = line.split(":", 1)
            result[key] = int(raw_value.strip().split()[0])
    except Exception:
        return {}
    return result


def _local_resource_status() -> dict:
    meminfo = _meminfo_kib()
    total_kib = meminfo.get("MemTotal", 0)
    available_kib = meminfo.get("MemAvailable", 0)
    used_kib = max(0, total_kib - available_kib) if total_kib else 0
    disk = shutil.disk_usage("/")
    return {
        "ok": True,
        "provider": "local",
        "instance_name": "live-admin-app",
        "state": "running",
        "metrics": {
            "available": True,
            "cpu_average_percent": _local_cpu_percent(),
            "memory_percent": round((used_kib / total_kib) * 100, 2) if total_kib else None,
            "memory_used_gib": round(used_kib / 1024 / 1024, 2) if total_kib else None,
            "memory_total_gib": round(total_kib / 1024 / 1024, 2) if total_kib else None,
            "disk_percent": round((disk.used / disk.total) * 100, 2) if disk.total else None,
            "disk_used_gib": round(disk.used / 1024 / 1024 / 1024, 2),
            "disk_total_gib": round(disk.total / 1024 / 1024 / 1024, 2),
            "sample_time": datetime.utcnow().isoformat(),
        },
    }


def _system_metric_level(value: Any) -> int:
    if not isinstance(value, (int, float)):
        return 0
    if value >= 90:
        return 90
    if value >= 80:
        return 80
    if value >= 70:
        return 70
    return 0


def _format_system_metric(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "지표 없음"
    return f"{value:.1f}%"


def _server_metric_points(label: str, server: dict, *, include_memory_disk: bool = False) -> list[dict]:
    metrics = server.get("metrics") if isinstance(server.get("metrics"), dict) else {}
    points = [
        {
            "key": f"{label}:cpu",
            "server": label,
            "metric": "CPU",
            "value": metrics.get("cpu_max_percent", metrics.get("cpu_average_percent")),
            "average": metrics.get("cpu_average_percent"),
            "state": server.get("state") or "unknown",
            "instance_type": server.get("instance_type"),
        }
    ]
    if include_memory_disk:
        points.extend(
            [
                {
                    "key": f"{label}:memory",
                    "server": label,
                    "metric": "Memory",
                    "value": metrics.get("memory_percent"),
                    "average": metrics.get("memory_percent"),
                    "state": server.get("state") or "unknown",
                    "instance_type": server.get("instance_type"),
                },
                {
                    "key": f"{label}:disk",
                    "server": label,
                    "metric": "Disk",
                    "value": metrics.get("disk_percent"),
                    "average": metrics.get("disk_percent"),
                    "state": server.get("state") or "unknown",
                    "instance_type": server.get("instance_type"),
                },
            ]
        )
    return points


def _parse_schedule_rows(csv_text: str) -> list[dict]:
    matches: list[dict] = []
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        date_raw = (row.get("날짜") or row.get("date") or "").strip()
        time_raw = (row.get("시간") or row.get("time") or "").strip()
        if not date_raw or not time_raw:
            continue
        try:
            kickoff = datetime.strptime(f"{date_raw} {time_raw}", "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        except ValueError:
            continue
        matches.append(
            {
                "league": (row.get("리그") or "").strip(),
                "round": (row.get("라운드") or "").strip(),
                "kickoff": kickoff,
                "home": (row.get("홈팀") or "").strip(),
                "away": (row.get("어웨이팀") or "").strip(),
            }
        )
    return matches


def _fetch_system_monitor_schedule() -> list[dict]:
    if not SYSTEM_MONITOR_SCHEDULE_CSV_URL:
        return []
    with httpx.Client(timeout=10.0, follow_redirects=True) as client:
        response = client.get(SYSTEM_MONITOR_SCHEDULE_CSV_URL)
        response.raise_for_status()
        return _parse_schedule_rows(response.text)


def _schedule_window_status(matches: list[dict], now_kst: datetime) -> dict:
    monitor_start_delta = timedelta(minutes=SYSTEM_MONITOR_PREMATCH_MINUTES)
    monitor_end_delta = timedelta(minutes=SYSTEM_MONITOR_POSTMATCH_MINUTES)
    today = now_kst.date()
    today_matches = [match for match in matches if match["kickoff"].date() == today]
    monitored = [
        match
        for match in today_matches
        if match["kickoff"] - monitor_start_delta <= now_kst <= match["kickoff"] + monitor_end_delta
    ]
    live = [
        match
        for match in today_matches
        if match["kickoff"] <= now_kst <= match["kickoff"] + monitor_end_delta
    ]
    next_match = min((match for match in matches if match["kickoff"] >= now_kst), key=lambda item: item["kickoff"], default=None)
    return {
        "active": bool(monitored),
        "today_match_count": len(today_matches),
        "monitored_match_count": len(monitored),
        "live_estimate_match_count": len(live),
        "next_kickoff": next_match["kickoff"].isoformat() if next_match else None,
    }


async def _send_system_monitor_slack(message: str) -> None:
    if not SYSTEM_MONITOR_SLACK_WEBHOOK_URL:
        return
    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await client.post(SYSTEM_MONITOR_SLACK_WEBHOOK_URL, json={"text": message})
        response.raise_for_status()


def _collect_system_monitor_resources() -> dict:
    return {
        "App/API": _local_resource_status(),
        "Media Gateway": _media_control_status(),
        "FHL GPU Worker": _highlight_worker_control_status(),
    }


def _build_system_monitor_message(point: dict, level: int, window: dict, now_kst: datetime) -> str:
    value = _format_system_metric(point.get("value"))
    average = _format_system_metric(point.get("average"))
    state = point.get("state") or "unknown"
    instance_type = point.get("instance_type") or "-"
    return (
        f"FPC 서버 부하 경고 (KST {now_kst:%Y-%m-%d %H:%M})\n"
        f"판단: {level}% 이상\n"
        f"- 대상: {point['server']} / {point['metric']}\n"
        f"- 현재: peak {value}, avg {average} / {state} / {instance_type}\n"
        f"- 경기 윈도우: 감시 {window['monitored_match_count']}경기, 진행 추정 {window['live_estimate_match_count']}경기"
    )


async def system_monitor_worker(stop_event: asyncio.Event) -> None:
    levels: dict[str, int] = {}
    last_schedule_fetch = 0.0
    schedule: list[dict] = []
    while not stop_event.is_set():
        sleep_seconds = max(30, SYSTEM_MONITOR_IDLE_CHECK_SECONDS)
        try:
            if not SYSTEM_MONITOR_ENABLED:
                await asyncio.wait_for(stop_event.wait(), timeout=sleep_seconds)
                continue

            now_monotonic = time.monotonic()
            if not schedule or now_monotonic - last_schedule_fetch >= 900:
                schedule = await asyncio.to_thread(_fetch_system_monitor_schedule)
                last_schedule_fetch = now_monotonic

            now_kst = datetime.now(KST)
            window = _schedule_window_status(schedule, now_kst)
            if window["active"]:
                sleep_seconds = max(30, SYSTEM_MONITOR_ACTIVE_CHECK_SECONDS)
                resources = await asyncio.to_thread(_collect_system_monitor_resources)
                points: list[dict] = []
                points.extend(_server_metric_points("App/API", resources["App/API"], include_memory_disk=True))
                points.extend(_server_metric_points("Media Gateway", resources["Media Gateway"]))
                points.extend(_server_metric_points("FHL GPU Worker", resources["FHL GPU Worker"]))

                for point in points:
                    level = _system_metric_level(point.get("value"))
                    previous_level = levels.get(point["key"], 0)
                    if level and level > previous_level:
                        await _send_system_monitor_slack(_build_system_monitor_message(point, level, window, now_kst))
                    levels[point["key"]] = level
            else:
                levels.clear()
        except asyncio.TimeoutError:
            pass
        except Exception as ex:
            print(f"system monitor failed: {ex}")

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=sleep_seconds)
        except asyncio.TimeoutError:
            pass


def _gpu_auto_stop_tick(settings: gpu_auto_stop.Settings) -> None:
    db = SessionLocal()
    try:
        result = gpu_auto_stop.run_tick(
            db,
            now=datetime.utcnow(),
            settings=settings,
            control=_highlight_worker_control_request,
            notify=gpu_auto_stop.slack_notifier(settings.slack_webhook_url),
            direct=gpu_slack.make_direct_notifier(),
        )
        if result.error or result.stopped or result.started:
            print(f"gpu auto-stop: {result.decision} {result.error or ''}".rstrip())
    finally:
        db.close()


def _gpu_cost_tick() -> None:
    # 자동 켜고 끄기가 꺼진 환경에서도 GPU 켜진 시간(비용 표시)은 센다 — status 만 본다.
    db = SessionLocal()
    try:
        state = str(_highlight_worker_control_request("status").get("state") or "unknown").lower()
        gpu_cost.observe(db, datetime.utcnow(), state)
        db.commit()
    except HTTPException:
        db.rollback()
    finally:
        db.close()


async def gpu_auto_stop_worker(stop_event: asyncio.Event) -> None:
    # 기본은 꺼짐(GPU_AUTO_STOP_ENABLED=1 일 때만). 제어 URL이 없으면 끌 방법이 없으니 돌지 않는다.
    settings = gpu_auto_stop.Settings.from_env()
    cost_settings = gpu_cost.CostSettings.from_env()
    while not stop_event.is_set():
        if settings.enabled and HIGHLIGHT_WORKER_CONTROL_URL:
            try:
                await asyncio.to_thread(_gpu_auto_stop_tick, settings)
            except Exception as ex:
                # DB 연결 끊김 같은 예외도 루프를 죽이지 않는다. 다음 차례에 다시 본다.
                print(f"gpu auto-stop failed: {ex}")
        elif cost_settings.track and HIGHLIGHT_WORKER_CONTROL_URL:
            try:
                await asyncio.to_thread(_gpu_cost_tick)
            except Exception as ex:
                print(f"gpu cost tick failed: {ex}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.check_seconds)
        except asyncio.TimeoutError:
            pass


def _scheduled_send_tick() -> list[dict]:
    """예약 전송 한 차례. 실패 알림은 서버 경고 채널(SYSTEM_MONITOR_SLACK_WEBHOOK_URL)로 보낸다."""
    return scheduled_send.run_due(
        SessionLocal,
        now=datetime.utcnow(),
        send=_run_scheduled_send,
        notify=gpu_auto_stop.slack_notifier(SYSTEM_MONITOR_SLACK_WEBHOOK_URL),
        describe=_scheduled_send_label,
    )


async def scheduled_send_worker(stop_event: asyncio.Event) -> None:
    # API 프로세스마다 돈다. 같은 예약을 두 곳이 집지 않는 건 scheduled_send.claim 이 맡는다.
    while not stop_event.is_set():
        if SCHEDULED_SEND_ENABLED:
            try:
                await asyncio.to_thread(_scheduled_send_tick)
            except Exception as ex:
                # DB 연결 끊김 같은 예외도 루프를 죽이지 않는다. 다음 차례에 다시 본다.
                print(f"scheduled send failed: {ex}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=max(5, SCHEDULED_SEND_CHECK_SECONDS))
        except asyncio.TimeoutError:
            pass


def _probe_hls_url(hls_url: str | None) -> dict:
    normalized_url = _normalize_hls_url(hls_url)
    if not normalized_url:
        return {
            "ok": False,
            "status_code": None,
            "detail": "No HLS URL configured",
            "checked_at": datetime.utcnow().isoformat(),
        }

    try:
        with httpx.Client(timeout=HLS_PROBE_TIMEOUT_SECONDS, follow_redirects=True) as client:
            response = client.get(normalized_url)
            ok = response.status_code == 200
            return {
                "ok": ok,
                "status_code": response.status_code,
                "detail": "HLS playlist reachable" if ok else f"HLS returned {response.status_code}",
                "checked_at": datetime.utcnow().isoformat(),
            }
    except Exception as ex:
        return {
            "ok": False,
            "status_code": None,
            "detail": str(ex),
            "checked_at": datetime.utcnow().isoformat(),
        }


@app.on_event("startup")
async def startup() -> None:
    global worker_task, system_monitor_task, schedule_slack_task, broadcast_asset_task, competition_send_worker, gpu_auto_stop_task, scheduled_send_task
    global media_auto_stop_task
    Base.metadata.create_all(bind=engine)
    _ensure_runtime_schema()
    gpu_auto_stop.ensure_schema(engine)  # gpu_auto_stop_state 새 컬럼(모두 NULL 허용)
    ensure_highlight_runtime_dirs()
    db = SessionLocal()
    try:
        try:
            # gpu_usage_span 이 비어 있으면(첫 배포) 이번 달 1일부터 감사 로그로 한 번 채운다.
            if gpu_cost.backfill_from_audit(db, datetime.utcnow()):
                print("gpu cost: backfilled this month from audit log")
            db.commit()
        except Exception as ex:
            db.rollback()
            print(f"gpu cost backfill failed: {ex}")
        bootstrap_admin_accounts(db)
        _seed_competition_classes(db)
        _seed_existing_fcm_templates(db)
    finally:
        db.close()
    competition_send_worker = CompetitionSendWorker(SessionLocal, engine, _run_competition_send)
    competition_send_worker.start()
    worker_task = asyncio.create_task(outbox_worker(worker_stop_event))
    system_monitor_task = asyncio.create_task(system_monitor_worker(worker_stop_event))
    schedule_slack_task = asyncio.create_task(schedule_slack_worker(worker_stop_event))
    broadcast_asset_task = asyncio.create_task(broadcast_asset_worker(worker_stop_event))
    gpu_auto_stop_task = asyncio.create_task(gpu_auto_stop_worker(worker_stop_event))
    scheduled_send_task = asyncio.create_task(scheduled_send_worker(worker_stop_event))
    # 미디어 서버 자동 끄기(기본 꺼짐, MEDIA_AUTO_STOP_ENABLED=1). FLA 목록이 비고 스트림이 없을 때만 끈다.
    media_auto_stop_task = asyncio.create_task(media_auto_stop.worker(
        worker_stop_event, SessionLocal, _media_control_request, _gateway_status,
        control_configured=bool(MEDIA_CONTROL_URL)))


@app.on_event("shutdown")
async def shutdown() -> None:
    if competition_send_worker:
        competition_send_worker.close()
    worker_stop_event.set()
    if worker_task:
        await worker_task
    if system_monitor_task:
        await system_monitor_task
    if schedule_slack_task:
        await schedule_slack_task
    if broadcast_asset_task:
        await broadcast_asset_task
    if gpu_auto_stop_task:
        await gpu_auto_stop_task
    if scheduled_send_task:
        await scheduled_send_task
    if media_auto_stop_task:
        await media_auto_stop_task


def _require_write_lock(match_obj: Match, user: User | None) -> None:
    if not isinstance(user, User):
        raise HTTPException(status_code=401, detail="Authentication required")
    if _is_superuser(user):
        return
    if match_obj.operator_id and match_obj.operator_id != user.id:
        raise HTTPException(status_code=403, detail="Operator lock held by another user")


def _require_match_not_archived(match_obj: Match) -> None:
    if match_obj.archived:
        raise HTTPException(status_code=409, detail="Archived matches are read-only")


def _require_archived_editor_access(match_obj: Match, user: User) -> None:
    if not _is_superuser(user):
        raise HTTPException(status_code=403, detail="Superadmin only")
    if not match_obj.archived:
        raise HTTPException(status_code=409, detail="Event editor is available for archived matches only")


def _resolve_user_id(explicit_user_id: str | None, session_user: User | None) -> str:
    if not session_user:
        raise HTTPException(status_code=401, detail="Authentication required")
    # Retain the old field for callers sending their own ID, never as identity.
    if explicit_user_id is not None and explicit_user_id != session_user.id:
        raise HTTPException(status_code=403, detail="user_id must match the authenticated session")
    return session_user.id


def _is_superuser(user: User | str | None) -> bool:
    if isinstance(user, User):
        return (user.role or "OPERATOR") == "SUPERADMIN"
    return False


def _normalize_competition_class(value: str | None) -> str:
    normalized = (value or "K3").strip().upper()
    return normalized or "K3"


COMPETITION_CODE_PATTERN = re.compile(r"[A-Z0-9가-힣-]+")
MATCH_NAME_PATTERN = re.compile(r"^\[(?P<class>[A-Z0-9가-힣-]+) \| (?P<round>\d+)R\] (?P<home>.+) vs (?P<away>.+)$")


def _is_in_penalty_area(x: float, y: float) -> bool:
    return shared_is_in_penalty_area(x, y)


def _normalize_shot_x(
    team: str,
    attack_lr: str,
    start_x: float,
) -> float:
    return shared_normalize_shot_x(team, attack_lr, start_x)


def _estimate_xg(
    team: str,
    attack_lr: str,
    start_x: float,
    start_y: float,
    is_header: bool,
    is_weak_foot: bool,
) -> dict:
    return shared_estimate_xg(team, attack_lr, start_x, start_y, is_header, is_weak_foot)


def _normalize_sport(value: str | None) -> str:
    normalized = (value or "FOOTBALL").strip().upper()
    if normalized not in {"FOOTBALL", "BASKETBALL", "FUTSAL"}:
        raise HTTPException(status_code=400, detail="sport must be FOOTBALL, BASKETBALL, or FUTSAL")
    return normalized


def _match_list_metadata(metadata: Any) -> dict:
    """목록 화면의 주기적 조회에 필요한 최소 메타데이터만 보낸다.

    경기 상세용 metadata에는 아카이브·에셋 URL·라인업처럼 큰 데이터가 함께
    쌓인다. 대시보드와 Live Coder는 3~5초마다 목록을 새로 받아야 하지만 그
    데이터는 필요 없으므로, 목록 전용 요청에서는 상태 칩에 필요한 값만 남긴다.
    """
    source = metadata if isinstance(metadata, dict) else {}
    compact: dict[str, Any] = {}
    for key in ("period_mode", "match_minutes"):
        if key in source:
            compact[key] = source[key]
    # FPA 선택기는 이 목록 응답만으로 홈·어웨이 라벨을 채운다. 상세 metadata 전체를
    # 보내지 않되, 태깅 시작에 필요한 최소 식별 정보는 남긴다.
    for key in ("stream_mode", "ingest_protocol", "home_team", "away_team"):
        if key in source:
            compact[key] = source[key]
    broadcast = source.get("broadcast")
    if isinstance(broadcast, dict) and "scoreboard_visible" in broadcast:
        compact["broadcast"] = {"scoreboard_visible": broadcast["scoreboard_visible"]}
    return compact


def _serialize_match(row: Match, include_sport: bool = True, compact: bool = False) -> dict:
    default_first_half, default_second_half = _default_half_minutes_for_class(row.competition_class)
    raw_metadata = row.metadata_json if isinstance(row.metadata_json, dict) else {}
    period_mode = str(raw_metadata.get("period_mode") or "HALVES").upper()
    single_match = period_mode == "SINGLE"
    first_minutes = int(raw_metadata.get("match_minutes") or row.first_half_minutes or default_first_half) if single_match else int(row.first_half_minutes or default_first_half)
    second_minutes = 0 if single_match else int(row.second_half_minutes or default_second_half)
    payload = {
        "id": row.id,
        "name": row.name,
        "competition_class": _normalize_competition_class(row.competition_class),
        "round_number": int(row.round_number or 1),
        "first_half_minutes": first_minutes,
        "second_half_minutes": second_minutes,
        "extra_first_half_minutes": int(getattr(row, "extra_first_half_minutes", None) or 15),
        "extra_second_half_minutes": int(getattr(row, "extra_second_half_minutes", None) or 15),
        "archived": bool(row.archived),
        "archived_at": row.archived_at.isoformat() if row.archived_at else None,
        "created_at": row.created_at.isoformat(),
        "hls_url": _normalize_hls_url(row.hls_url),
        "metadata": _match_list_metadata(row.metadata_json) if compact else row.metadata_json,
        "operator_id": row.operator_id,
    }
    if include_sport:
        payload["sport"] = _normalize_sport(getattr(row, "sport", None))
    return payload


def _default_broadcast_state(match_obj: Match) -> dict:
    now = datetime.utcnow().isoformat()
    return {
        "match_id": str(match_obj.id),
        "sport": _normalize_sport(getattr(match_obj, "sport", None)),
        "scoreboard_visible": True,
        "active_graphic": None,
        "possession_visible": False,
        "selected_xg_event_id": None,
        "event_graphic": None,
        "fullscreen_graphic": None,
        "fullscreen_image_urls": {},
        "theme_id": "fineplay_dark",
        "home_label": "Home",
        "away_label": "Away",
        "home_color": "#ff7900",
        "away_color": "#3d22f3",
        "home_logo_url": "",
        "away_logo_url": "",
        "home_score": None,
        "away_score": None,
        "clock_ms": 0,
        "clock_running": False,
        "clock_started_at": None,
        "sequence": 0,
        "updated_at": now,
    }


def _broadcast_state(match_obj: Match, *, include_branding_sources: bool = False) -> dict:
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    state = metadata.get("broadcast") if isinstance(metadata.get("broadcast"), dict) else {}
    base = _default_broadcast_state(match_obj)
    base.update({k: v for k, v in state.items() if k in base or k in {"event_payload"}})
    branding = resolve_branding(metadata, team_logo_urls(match_obj))
    if not include_branding_sources:
        branding.pop("branding_sources", None)
    base.update(branding)
    base["match_id"] = str(match_obj.id)
    base["sport"] = _normalize_sport(getattr(match_obj, "sport", None))
    base["scoreboard_visible"] = bool(base.get("scoreboard_visible"))
    base["possession_visible"] = bool(base.get("possession_visible"))
    if base.get("active_graphic") not in {None, "ATTACK_DIRECTION_HOME", "ATTACK_DIRECTION_AWAY", "XG"}:
        base["active_graphic"] = None
    if not isinstance(base.get("fullscreen_image_urls"), dict):
        base["fullscreen_image_urls"] = {}
    base["sequence"] = int(base.get("sequence") or 0)
    base["clock_ms"] = max(0, int(base.get("clock_ms") or 0))
    base["clock_running"] = bool(base.get("clock_running") or False)
    for key, fallback in (("home_color", "#ff7900"), ("away_color", "#3d22f3")):
        value = str(base.get(key) or fallback).strip()
        base[key] = value if re.fullmatch(r"#[0-9A-Fa-f]{6}", value) else fallback
    for key, fallback in (("home_label", "Home"), ("away_label", "Away")):
        value = str(base.get(key) or fallback).strip()
        base[key] = value[:20] if value else fallback
    for key in ("home_logo_url", "away_logo_url"):
        base[key] = str(base.get(key) or "").strip()[:500]
    for key in ("home_score", "away_score"):
        raw_score = base.get(key)
        base[key] = None if raw_score is None else max(0, int(raw_score or 0))
    return base


def _broadcast_clock_ms(state: dict, now: datetime | None = None) -> int:
    base_ms = max(0, int(state.get("clock_ms") or 0))
    if not state.get("clock_running"):
        return base_ms
    raw_started_at = state.get("clock_started_at")
    if not raw_started_at:
        return base_ms
    try:
        started_at = datetime.fromisoformat(str(raw_started_at))
    except ValueError:
        return base_ms
    current = now or datetime.utcnow()
    return max(0, base_ms + int((current - started_at).total_seconds() * 1000))


def _broadcast_logo_path(filename: str) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", filename)
    path = (BROADCAST_LOGO_DIR / safe_name).resolve()
    if BROADCAST_LOGO_DIR.resolve() not in path.parents:
        raise HTTPException(status_code=400, detail="Invalid logo path")
    return path


def _team_names_from_match(match_obj: Match) -> dict:
    return match_team_names(match_obj)


def _broadcast_shots_comparison_baseline(match_obj: Match) -> dict:
    """Return safe, manual shot-count carry-ins for the broadcast comparison.

    A live operator can discover a missed batch of shots after a match is
    already under way.  Keeping that correction separate from XG events means
    the comparison can start from the verified score without fabricating shot
    locations, player data, or expected-goal values.  New FLA XG events are
    still counted normally by the renderer on top of these values.
    """
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    raw = metadata.get("broadcast_shots_comparison_baseline")
    raw = raw if isinstance(raw, dict) else {}

    baseline: dict[str, dict[str, int]] = {}
    for side in ("HOME", "AWAY"):
        values = raw.get(side)
        values = values if isinstance(values, dict) else {}
        shots = max(0, int(values.get("shots") or 0))
        on_target = min(shots, max(0, int(values.get("on_target") or 0)))
        baseline[side] = {"shots": shots, "on_target": on_target}
    return baseline


def _football_score_from_events(match_id: UUID, db: Session, *, as_of_clock_ms: int | None = None) -> dict:
    rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG", Event.is_goal.is_(True))
        .all()
    )
    if as_of_clock_ms is not None:
        clock_context = _clock_normalization_context(match_id, db)
        rows = [
            row for row in rows
            if _normalize_match_clock_ms(row.clock_ms, clock_context) <= max(0, int(as_of_clock_ms))
        ]
    return {
        "HOME": sum(1 for row in rows if row.team == "HOME"),
        "AWAY": sum(1 for row in rows if row.team == "AWAY"),
    }


def _build_broadcast_snapshot(match_obj: Match, db: Session, *, as_of_clock_ms: int | None = None) -> dict:
    state = _broadcast_state(match_obj)
    teams = _team_names_from_match(match_obj)
    latest_state = _latest_state(match_obj.id, db)
    score = _football_score_from_events(match_obj.id, db, as_of_clock_ms=as_of_clock_ms)
    home_score = score["HOME"] if state.get("home_score") is None else int(state.get("home_score") or 0)
    away_score = score["AWAY"] if state.get("away_score") is None else int(state.get("away_score") or 0)
    result = _build_partner_match_result(match_obj.id, db) if state["sport"] == "FOOTBALL" else {}
    coder_clock_ms = _broadcast_clock_ms(state)
    snapshot = {
        "match": {
            "id": str(match_obj.id),
            "name": match_obj.name,
            "sport": state["sport"],
            "home": {"name": teams["HOME"], "score": home_score},
            "away": {"name": teams["AWAY"], "score": away_score},
            "clock": _fmt_clock_ms(coder_clock_ms),
            "clock_ms": coder_clock_ms,
            "running": bool(state.get("clock_running")),
            "fla_clock": result.get("aggregate_clock") or (_fmt_clock_ms(latest_state.clock_ms) if latest_state else "00:00"),
            "fla_clock_ms": result.get("aggregate_clock_ms") or (latest_state.clock_ms if latest_state else 0),
            # Broadcast captures must follow the configured match format.
            # Jecheon U14/U15, for example, use 30/30 and 35/35 rather than
            # the standard 45/45 minute format.
            "first_half_minutes": max(1, int(getattr(match_obj, "first_half_minutes", None) or 45)),
            "second_half_minutes": max(1, int(getattr(match_obj, "second_half_minutes", None) or getattr(match_obj, "first_half_minutes", None) or 45)),
        },
        "broadcast_state": state,
        "analysis": {
            "possession": result.get("possession"),
            "attack_direction": result.get("attack_direction") or [],
            "xg": result.get("xg") or [],
            "shots_comparison_baseline": _broadcast_shots_comparison_baseline(match_obj),
            "match_dominance": result.get("match_dominance"),
        },
        "updated_at": datetime.utcnow().isoformat(),
    }
    if as_of_clock_ms is not None and state["sport"] == "FOOTBALL":
        _trim_broadcast_snapshot_to_clock(snapshot, match_obj, db, max(0, int(as_of_clock_ms)))
    return snapshot


def _trim_broadcast_snapshot_to_clock(snapshot: dict, match_obj: Match, db: Session, clock_ms: int) -> None:
    """Rebuild the time-sensitive parts of a stored broadcast frame.

    Archive assets are immutable from an editorial-data perspective.  When a
    crest or team colour changes afterwards we must not redraw the 15-minute
    card with the final 90-minute statistics.  This helper keeps the snapshot
    at the original match-clock point while allowing its presentation branding
    to be freshly rendered.
    """
    cutoff = max(0, int(clock_ms))
    clock_context = _clock_normalization_context(match_obj.id, db)
    raw_latest_clock = _latest_state(match_obj.id, db)
    current_raw_clock = raw_latest_clock.clock_ms if raw_latest_clock else cutoff
    analysis = snapshot.get("analysis") if isinstance(snapshot.get("analysis"), dict) else {}

    poss_rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_obj.id)
        .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc())
        .all()
    )
    home_ms = 0
    away_ms = 0
    for segment in poss_rows:
        start_ms = _normalize_match_clock_ms(segment.start_ms, clock_context)
        raw_end_ms = segment.end_ms if segment.end_ms is not None else current_raw_clock
        end_ms = _normalize_match_clock_ms(raw_end_ms, clock_context)
        duration_ms = max(0, min(end_ms, cutoff) - min(start_ms, cutoff))
        if segment.team == "HOME":
            home_ms += duration_ms
        elif segment.team == "AWAY":
            away_ms += duration_ms
    possession_total = home_ms + away_ms
    analysis["possession"] = {
        "match_name": match_obj.name,
        "match_id": str(match_obj.id),
        "aggregate_clock_ms": cutoff,
        "aggregate_clock": _fmt_clock_ms(cutoff),
        "raw_aggregate_clock_ms": cutoff,
        "raw_aggregate_clock": _fmt_clock_ms(cutoff),
        "home_pct": (home_ms / possession_total * 100.0) if possession_total else 0.0,
        "away_pct": (away_ms / possession_total * 100.0) if possession_total else 0.0,
    }

    lane_rows = (
        db.query(Event)
        .filter(Event.match_id == match_obj.id, Event.type == "ATTACK_LANE")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc())
        .all()
    )
    lane_rows = [row for row in lane_rows if _normalize_match_clock_ms(row.clock_ms, clock_context) <= cutoff]
    attack_rows: list[dict] = []
    for side in ("HOME", "AWAY"):
        team_rows = [row for row in lane_rows if row.team == side]
        counts = {lane: sum(1 for row in team_rows if row.lane == lane) for lane in ("LEFT", "CENTER", "RIGHT")}
        total = sum(counts.values())
        attack_rows.append({
            "match_name": match_obj.name,
            "match_id": str(match_obj.id),
            "aggregate_clock_ms": cutoff,
            "aggregate_clock": _fmt_clock_ms(cutoff),
            "raw_aggregate_clock_ms": cutoff,
            "raw_aggregate_clock": _fmt_clock_ms(cutoff),
            "team": side,
            "direction": team_rows[-1].lane if team_rows else None,
            "direction_ratio": {
                "left_pct": (counts["LEFT"] / total * 100.0) if total else 0.0,
                "center_pct": (counts["CENTER"] / total * 100.0) if total else 0.0,
                "right_pct": (counts["RIGHT"] / total * 100.0) if total else 0.0,
                "left_count": counts["LEFT"],
                "center_count": counts["CENTER"],
                "right_count": counts["RIGHT"],
                "total_count": total,
            },
        })
    analysis["attack_direction"] = attack_rows

    analysis["xg"] = [
        item for item in (analysis.get("xg") or [])
        if isinstance(item, dict) and int(item.get("event_clock_ms") or 0) <= cutoff
    ]
    dominance = dict(analysis.get("match_dominance") or {})
    dominance["aggregate_clock_ms"] = cutoff
    dominance["aggregate_clock"] = _fmt_clock_ms(cutoff)
    dominance["raw_aggregate_clock_ms"] = cutoff
    dominance["raw_aggregate_clock"] = _fmt_clock_ms(cutoff)
    dominance["items"] = [
        item for item in (dominance.get("items") or [])
        if isinstance(item, dict) and int(item.get("base_time_ms") or 0) < cutoff
    ]
    analysis["match_dominance"] = dominance
    snapshot["analysis"] = analysis
    snapshot["match"]["fla_clock_ms"] = cutoff
    snapshot["match"]["fla_clock"] = _fmt_clock_ms(cutoff)
    snapshot["match"]["home"]["score"] = sum(1 for item in analysis["xg"] if item.get("is_goal") and item.get("team") == "HOME")
    snapshot["match"]["away"]["score"] = sum(1 for item in analysis["xg"] if item.get("is_goal") and item.get("team") == "AWAY")


def _build_scoreboard_broadcast_snapshot(match_obj: Match, db: Session) -> dict:
    state = _broadcast_state(match_obj)
    teams = _team_names_from_match(match_obj)
    latest_state = _latest_state(match_obj.id, db)
    score = _football_score_from_events(match_obj.id, db)
    home_score = score["HOME"] if state.get("home_score") is None else int(state.get("home_score") or 0)
    away_score = score["AWAY"] if state.get("away_score") is None else int(state.get("away_score") or 0)
    coder_clock_ms = _broadcast_clock_ms(state)
    return {
        "match": {
            "id": str(match_obj.id),
            "name": match_obj.name,
            "sport": state["sport"],
            "home": {"name": teams["HOME"], "score": home_score},
            "away": {"name": teams["AWAY"], "score": away_score},
            "clock": _fmt_clock_ms(coder_clock_ms),
            "clock_ms": coder_clock_ms,
            "running": bool(state.get("clock_running")),
            "fla_clock": _fmt_clock_ms(latest_state.clock_ms) if latest_state else "00:00",
            "fla_clock_ms": latest_state.clock_ms if latest_state else 0,
        },
        "broadcast_state": state,
        "analysis": {},
        "updated_at": datetime.utcnow().isoformat(),
    }


def _broadcast_assets_manifest(match_obj: Match) -> dict:
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    raw = metadata.get("broadcast_assets") if isinstance(metadata.get("broadcast_assets"), dict) else {}
    return {
        "version": 2,
        "live": dict(raw.get("live") or {}),
        "archive": dict(raw.get("archive") or {}),
        "xg_goals": dict(raw.get("xg_goals") or {}),
        "dominance": dict(raw.get("dominance") or {}),
        "last_generated_at": raw.get("last_generated_at"),
    }


def _broadcast_graphics_enabled(match_obj: Match) -> bool:
    """Return whether this match is opted in to automatic Broadcast graphics.

    Legacy matches predate this setting, so a missing value deliberately means
    enabled.  Only an explicit JSON boolean ``false`` opts a match out.
    """
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    return metadata.get("broadcast_enabled") is not False


def _broadcast_is_running(match_obj: Match, db: Session) -> bool:
    """Return the current FLA clock playback state for the showroom status.

    Live Coder has its own presentation clock for scorebug controls. It must
    never start or stop the showroom renderer; the renderer follows the state
    written by the FLA match workspace instead.
    """
    latest_state = _latest_state(match_obj.id, db)
    return bool(latest_state and latest_state.running)


def _broadcast_has_started(match_obj: Match, db: Session) -> bool:
    """Render after the FLA clock starts, including while the match is paused.

    A paused FLA workspace still has a valid latest state and should publish
    the most recent PNG layer at the normal refresh interval.  The running
    flag remains a UI/status signal only; a nonzero FLA clock is the asset
    lifecycle signal.
    """
    latest_state = _latest_state(match_obj.id, db)
    return bool(latest_state and latest_state.clock_ms > 0)


def _broadcast_clock_from_snapshot(snapshot: dict) -> int:
    match = snapshot.get("match") if isinstance(snapshot.get("match"), dict) else {}
    return max(0, int(match.get("fla_clock_ms") or match.get("clock_ms") or 0))


def _broadcast_dominance_checkpoints(match_obj: Match) -> tuple[tuple[int, str, str], tuple[int, str, str]]:
    """Return the halftime and full-match capture checkpoints for this match."""
    first_half = max(1, int(getattr(match_obj, "first_half_minutes", None) or 45))
    second_half = max(1, int(getattr(match_obj, "second_half_minutes", None) or first_half))
    return (
        (first_half, "match-dominance-halftime", "halftime"),
        (first_half + second_half, "match-dominance-fulltime", "fulltime"),
    )


def _build_broadcast_halftime_snapshot(match_obj: Match, db: Session) -> tuple[dict, int] | None:
    """Build the final first-half frame after added time has actually ended.

    The halftime marker is written when the next half starts. Its clock is
    therefore the authoritative first-half cutoff: a 45+N goal is included,
    while a second-half action is not. The graphic itself still presents the
    period as 45 minutes, with any added-time goal marker anchored at 45'.
    """
    first_half_ms = max(1, int(getattr(match_obj, "first_half_minutes", None) or 45)) * 60_000
    halftime_start_ms = _period_start_marker_ms(match_obj.id, db, "HALFTIME_START")
    if halftime_start_ms is None or int(halftime_start_ms) < first_half_ms:
        return None

    source_clock_ms = int(halftime_start_ms)
    snapshot = _build_broadcast_snapshot(match_obj, db, as_of_clock_ms=source_clock_ms)
    snapshot["match"].update({
        "clock": _fmt_clock_ms(first_half_ms),
        "clock_ms": first_half_ms,
        "fla_clock": _fmt_clock_ms(first_half_ms),
        "fla_clock_ms": first_half_ms,
        "running": False,
    })
    for event in snapshot.get("analysis", {}).get("xg") or []:
        if event.get("is_goal") and int(event.get("event_clock_ms") or 0) > first_half_ms:
            event["event_clock_ms"] = first_half_ms
            event["event_clock"] = _fmt_clock_ms(first_half_ms)
    return snapshot, source_clock_ms


def _refresh_broadcast_assets_unlocked(match_obj: Match, db: Session, *, force: bool = False) -> dict | None:
    """Render current live assets and capture their required archive points.

    The five live comparison graphics are fixed at six FLA time-clock points.
    Shot xG is instead fixed once for every goal event, so three goals produce
    exactly three immutable goal-shot artifacts.
    """
    if _normalize_sport(getattr(match_obj, "sport", None)) != "FOOTBALL":
        return None
    if not _broadcast_graphics_enabled(match_obj):
        return None
    if not force and (match_obj.archived or not _broadcast_has_started(match_obj, db)):
        return None

    snapshot = _build_broadcast_snapshot(match_obj, db)
    clock_ms = _broadcast_clock_from_snapshot(snapshot)
    manifest = _broadcast_assets_manifest(match_obj)
    store = BroadcastAssetStore()
    match_key = str(match_obj.id)
    live: dict[str, dict] = {}
    archive = dict(manifest.get("archive") or {})
    xg_goals = dict(manifest.get("xg_goals") or {})
    rendered_live = render_live_coder_asset_pairs(snapshot, LIVE_ASSET_TYPES)
    for asset_type in LIVE_ASSET_TYPES:
        # All five cards share one Chromium launch, while each pair is still
        # written independently so the stable public URLs stay unchanged.
        rendered = rendered_live[asset_type]
        live[asset_type] = store_asset_pair(
            store,
            f"{match_key}/live/{asset_type}/latest",
            asset_type,
            snapshot,
            rendered=rendered,
        ).as_dict()
    # A delayed refresh can cross several 15-minute points.  Capture each
    # missing archive with its own historical FLA snapshot, never the latest
    # state that happened to trigger this worker run.
    for minute in (15, 30, 45, 60, 75, 90):
        if clock_ms < minute * 60_000:
            continue
        stored_assets = archive.setdefault(str(minute), {})
        missing_asset_types = [asset_type for asset_type in LIVE_ASSET_TYPES if asset_type not in stored_assets]
        if not missing_asset_types:
            continue
        historical_snapshot = _build_broadcast_snapshot(match_obj, db, as_of_clock_ms=minute * 60_000)
        rendered_archive = render_live_coder_asset_pairs(historical_snapshot, missing_asset_types)
        for asset_type in missing_asset_types:
            stored_assets[asset_type] = store_asset_pair(
                store,
                f"{match_key}/archive/{minute}/{asset_type}",
                asset_type,
                historical_snapshot,
                immutable=True,
                rendered=rendered_archive[asset_type],
            ).as_dict()
    manifest["live"] = live
    manifest["archive"] = archive

    # Store one immutable Shot xG card for every actual goal, independently of
    # the 15-minute archive schedule. Rendering with the goal event id keeps
    # the trajectory focused on that specific scoring shot.
    xg_rows = snapshot.get("analysis", {}).get("xg") or []
    for goal in xg_rows:
        if not isinstance(goal, dict) or not goal.get("is_goal"):
            continue
        event_id = str(goal.get("event_id") or "").strip()
        existing_goal = xg_goals.get(event_id)
        if not event_id or (isinstance(existing_goal, dict) and existing_goal.get("asset_url")):
            continue
        goal_snapshot = {
            **snapshot,
            "broadcast_state": {
                **(snapshot.get("broadcast_state") or {}),
                "selected_xg_event_id": event_id,
            },
        }
        rendered_goal = render_live_coder_asset_pairs(
            goal_snapshot,
            [GOAL_ASSET_TYPE],
            xg_event_id=event_id,
        )[GOAL_ASSET_TYPE]
        xg_goals[event_id] = {
            **store_asset_pair(
                store,
                f"{match_key}/goals/{event_id}/{GOAL_ASSET_TYPE}",
                GOAL_ASSET_TYPE,
                goal_snapshot,
                immutable=True,
                rendered=rendered_goal,
            ).as_dict(),
            "event_id": event_id,
            "event_clock_ms": int(goal.get("event_clock_ms") or 0),
            "event_clock": str(goal.get("event_clock") or ""),
            "team": str(goal.get("team") or ""),
        }
    manifest["xg_goals"] = xg_goals

    dominance = dict(manifest.get("dominance") or {})
    for minute, asset_type, slot in _broadcast_dominance_checkpoints(match_obj):
        existing = dominance.get(slot) if isinstance(dominance.get(slot), dict) else {}
        source_clock_ms: int | None = None
        if slot == "halftime":
            captured = _build_broadcast_halftime_snapshot(match_obj, db)
            if captured is None:
                # Do not freeze a 45:00 card while first-half added time is
                # still underway. It is captured once the halftime marker
                # confirms the period has ended.
                continue
            historical_snapshot, source_clock_ms = captured
            # A forced refresh is used after a renderer/layout release. Keep
            # the normal de-duplication for the minute worker, but never let
            # it preserve an image rendered by the old template code.
            if not force and existing.get("asset_url") and int(existing.get("source_clock_ms") or -1) == source_clock_ms:
                continue
        else:
            if clock_ms < minute * 60_000 or (not force and existing.get("asset_url")):
                continue
            historical_snapshot = _build_broadcast_snapshot(match_obj, db, as_of_clock_ms=minute * 60_000)

        dominance_rendered = render_live_coder_asset_pairs(historical_snapshot, [asset_type])
        stored = store_asset_pair(
            store,
            f"{match_key}/archive/{minute}/{asset_type}",
            asset_type,
            historical_snapshot,
            immutable=True,
            rendered=dominance_rendered[asset_type],
        ).as_dict()
        if source_clock_ms is not None:
            stored["source_clock_ms"] = source_clock_ms
        dominance[slot] = stored
    manifest["dominance"] = dominance
    manifest["last_generated_at"] = datetime.utcnow().isoformat()

    # Rendering takes long enough for an operator to update the branding while
    # this worker is running.  The ORM object was loaded before the render, so
    # refresh its JSON column immediately before writing the asset manifest.
    # Otherwise this final commit can put the old (often empty) broadcast
    # state back and make a manually uploaded logo disappear.
    db.refresh(match_obj, attribute_names=["metadata_json"])
    metadata = dict(match_obj.metadata_json or {})
    metadata["broadcast_assets"] = manifest
    match_obj.metadata_json = metadata
    db.commit()
    return manifest


def _refresh_broadcast_assets(match_obj: Match, db: Session, *, force: bool = False) -> dict | None:
    """Serialize browser captures so concurrent updates cannot compete for Chromium."""
    with _broadcast_asset_render_lock:
        return _refresh_broadcast_assets_unlocked(match_obj, db, force=force)


def _rebuild_broadcast_branding_assets(match_obj: Match, db: Session) -> dict:
    """Refresh branding on every existing public card without changing its data.

    A logo/colour edit can happen after 15-minute snapshots already exist.  In
    that case each archive is rebuilt from the original clock point; active
    and archived matches therefore retain the same stats, goals and xT while
    showing the new team identity consistently.
    """
    if not _broadcast_graphics_enabled(match_obj):
        return _broadcast_assets_manifest(match_obj)

    with _broadcast_asset_render_lock:
        manifest = _broadcast_assets_manifest(match_obj)
        store = BroadcastAssetStore()
        match_key = str(match_obj.id)

        latest_snapshot = _build_broadcast_snapshot(match_obj, db)
        latest_clock_ms = _broadcast_clock_from_snapshot(latest_snapshot)
        live = dict(manifest.get("live") or {})
        existing_live_types = [asset_type for asset_type in LIVE_ASSET_TYPES if asset_type in live]
        if existing_live_types:
            rendered_live = render_live_coder_asset_pairs(latest_snapshot, existing_live_types)
            for asset_type in existing_live_types:
                live[asset_type] = store_asset_pair(
                    store,
                    f"{match_key}/live/{asset_type}/latest",
                    asset_type,
                    latest_snapshot,
                    rendered=rendered_live[asset_type],
                ).as_dict()
        manifest["live"] = live

        archive = dict(manifest.get("archive") or {})
        for minute_key, stored_assets in archive.items():
            try:
                archive_clock_ms = max(0, int(minute_key)) * 60_000
            except (TypeError, ValueError):
                continue
            asset_types = [asset_type for asset_type in LIVE_ASSET_TYPES if asset_type in (stored_assets or {})]
            if not asset_types:
                continue
            historical_snapshot = _build_broadcast_snapshot(match_obj, db, as_of_clock_ms=archive_clock_ms)
            rendered = render_live_coder_asset_pairs(historical_snapshot, asset_types)
            next_assets = dict(stored_assets or {})
            for asset_type in asset_types:
                next_assets[asset_type] = store_asset_pair(
                    store,
                    f"{match_key}/archive/{minute_key}/{asset_type}",
                    asset_type,
                    historical_snapshot,
                    immutable=True,
                    rendered=rendered[asset_type],
                ).as_dict()
            archive[minute_key] = next_assets
        manifest["archive"] = archive

        xg_goals = dict(manifest.get("xg_goals") or {})
        for event_id, stored_goal in xg_goals.items():
            if not isinstance(stored_goal, dict):
                continue
            event_clock_ms = max(0, int(stored_goal.get("event_clock_ms") or latest_clock_ms))
            goal_snapshot = _build_broadcast_snapshot(match_obj, db, as_of_clock_ms=event_clock_ms)
            goal_snapshot["broadcast_state"] = {
                **(goal_snapshot.get("broadcast_state") or {}),
                "selected_xg_event_id": event_id,
            }
            rendered_goal = render_live_coder_asset_pairs(
                goal_snapshot,
                [GOAL_ASSET_TYPE],
                xg_event_id=event_id,
            )[GOAL_ASSET_TYPE]
            xg_goals[event_id] = {
                **store_asset_pair(
                    store,
                    f"{match_key}/goals/{event_id}/{GOAL_ASSET_TYPE}",
                    GOAL_ASSET_TYPE,
                    goal_snapshot,
                    immutable=True,
                    rendered=rendered_goal,
                ).as_dict(),
                "event_id": event_id,
                "event_clock_ms": event_clock_ms,
                "event_clock": str(stored_goal.get("event_clock") or _fmt_clock_ms(event_clock_ms)),
                "team": str(stored_goal.get("team") or ""),
            }
        manifest["xg_goals"] = xg_goals

        dominance = dict(manifest.get("dominance") or {})
        for minute, asset_type, slot in _broadcast_dominance_checkpoints(match_obj):
            if not isinstance(dominance.get(slot), dict):
                continue
            source_clock_ms: int | None = None
            if slot == "halftime":
                captured = _build_broadcast_halftime_snapshot(match_obj, db)
                if captured is None:
                    continue
                historical_snapshot, source_clock_ms = captured
            else:
                historical_snapshot = _build_broadcast_snapshot(match_obj, db, as_of_clock_ms=minute * 60_000)
            rendered = render_live_coder_asset_pairs(historical_snapshot, [asset_type])[asset_type]
            stored = store_asset_pair(
                store,
                f"{match_key}/archive/{minute}/{asset_type}",
                asset_type,
                historical_snapshot,
                immutable=True,
                rendered=rendered,
            ).as_dict()
            if source_clock_ms is not None:
                stored["source_clock_ms"] = source_clock_ms
            dominance[slot] = stored
        manifest["dominance"] = dominance
        manifest["last_generated_at"] = datetime.utcnow().isoformat()

        # Do not let a long branding rebuild overwrite a newer logo upload
        # with the broadcast state that was present when the rebuild began.
        db.refresh(match_obj, attribute_names=["metadata_json"])
        metadata = dict(match_obj.metadata_json or {})
        metadata["broadcast_assets"] = manifest
        match_obj.metadata_json = metadata
        db.commit()
        return manifest


_BROADCAST_COMPLETED_DEMO_KEY = "completed-90m-v2"
_BROADCAST_COMPLETED_DEMO_HOME = "데모 홈"
_BROADCAST_COMPLETED_DEMO_AWAY = "데모 어웨이"
_BROADCAST_COMPLETED_DEMO_POINTS = (15, 23, 30, 38, 45, 60, 71, 75, 90)

# Each value is a 3-minute sample in the [-1, 1] dominance range.  Possession,
# xG, and attacks below are all entered through the same services used by FLA,
# so the resulting xT is calculated from actual stored dominance bins rather
# than being a number drawn just for the showroom.
_BROADCAST_COMPLETED_DEMO_DOMINANCE = (
    .58, .71, .64, .77, .52, .48, .62, .68, .54, .41,
    .59, .37, .44, .33, -.25, .21, .16, -.08, -.18, -.32,
    -.45, -.59, -.71, -.64, -.48, -.39, -.28, -.18, -.12, -.09,
)

_BROADCAST_COMPLETED_DEMO_ATTACKS = (
    (2, "HOME", "LEFT"), (5, "HOME", "CENTER"), (8, "AWAY", "RIGHT"),
    (11, "HOME", "CENTER"), (14, "HOME", "RIGHT"), (17, "AWAY", "LEFT"),
    (20, "HOME", "CENTER"), (23, "HOME", "LEFT"), (26, "AWAY", "RIGHT"),
    (29, "HOME", "CENTER"), (32, "HOME", "RIGHT"), (35, "AWAY", "CENTER"),
    (38, "AWAY", "LEFT"), (41, "HOME", "CENTER"), (44, "AWAY", "RIGHT"),
    (48, "HOME", "LEFT"), (51, "AWAY", "CENTER"), (54, "HOME", "CENTER"),
    (57, "AWAY", "RIGHT"), (60, "AWAY", "LEFT"), (63, "AWAY", "CENTER"),
    (66, "HOME", "RIGHT"), (69, "AWAY", "RIGHT"), (72, "AWAY", "CENTER"),
    (75, "HOME", "LEFT"), (78, "AWAY", "RIGHT"), (81, "HOME", "CENTER"),
    (84, "AWAY", "LEFT"), (87, "HOME", "RIGHT"), (89, "AWAY", "CENTER"),
)

_BROADCAST_COMPLETED_DEMO_SHOTS = (
    # minute, team, xG, xGOT, player, goal, on-target, shot x/y, goalmouth x/y
    (12, "HOME", .13, .18, "김도윤", False, True, 86, 16, .28, .62),
    (18, "AWAY", .08, .00, "이현우", False, False, 80, 53, .72, .44),
    (23, "HOME", .41, .79, "박준서", True, True, 90, 27, .62, .76),
    (31, "HOME", .18, .26, "김도윤", False, True, 84, 43, .44, .31),
    (38, "AWAY", .57, .92, "최민재", True, True, 94, 46, .36, .72),
    (49, "HOME", .07, .00, "정우진", False, False, 77, 21, .56, .25),
    (63, "AWAY", .19, .32, "이현우", False, True, 88, 55, .75, .57),
    (71, "AWAY", .26, .83, "한지훈", True, True, 91, 38, .49, .69),
    (82, "HOME", .53, .58, "박준서", False, True, 95, 29, .58, .39),
    (88, "AWAY", .15, .00, "최민재", False, False, 83, 14, .19, .33),
)


def _is_completed_broadcast_demo(match_obj: Match) -> bool:
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    demo = metadata.get("broadcast_demo") if isinstance(metadata.get("broadcast_demo"), dict) else {}
    return demo.get("key") == _BROADCAST_COMPLETED_DEMO_KEY


def _completed_broadcast_demo_match(db: Session) -> Match | None:
    rows = (
        db.query(Match)
        .filter(Match.sport == "FOOTBALL")
        .order_by(Match.created_at.desc())
        .all()
    )
    return next((row for row in rows if _is_completed_broadcast_demo(row)), None)


def _reset_completed_broadcast_demo_data(match_obj: Match, db: Session) -> None:
    """Reset only the dedicated fixture row before rendering it again."""
    for model in (MatchMarker, DominanceBin, Event, LaneSegment, PossessionSegment, State):
        db.query(model).filter(model.match_id == match_obj.id).delete(synchronize_session=False)
    db.flush()


def _completed_broadcast_demo_metadata(match_obj: Match, clock_ms: int, sequence: int) -> dict:
    broadcast = _default_broadcast_state(match_obj)
    broadcast.update({
        "home_label": _BROADCAST_COMPLETED_DEMO_HOME,
        "away_label": _BROADCAST_COMPLETED_DEMO_AWAY,
        "clock_ms": clock_ms,
        "clock_running": False,
        "sequence": sequence,
        "updated_at": datetime.utcnow().isoformat(),
    })
    return {
        "home_team": _BROADCAST_COMPLETED_DEMO_HOME,
        "away_team": _BROADCAST_COMPLETED_DEMO_AWAY,
        "broadcast_demo": {
            "key": _BROADCAST_COMPLETED_DEMO_KEY,
            "completed": True,
            "generated_at": datetime.utcnow().isoformat(),
        },
        "broadcast": broadcast,
        "broadcast_assets": {
            "version": 2,
            "live": {},
            "archive": {},
            "xg_goals": {},
            "dominance": {},
            "last_generated_at": None,
        },
    }


def _advance_completed_broadcast_demo_clock(match_obj: Match, clock_ms: int, sequence: int) -> None:
    """Move the fixture clock without discarding prior immutable captures."""
    metadata = dict(match_obj.metadata_json or {})
    broadcast = _broadcast_state(match_obj)
    broadcast.update({
        "home_label": _BROADCAST_COMPLETED_DEMO_HOME,
        "away_label": _BROADCAST_COMPLETED_DEMO_AWAY,
        "clock_ms": clock_ms,
        "clock_running": False,
        "sequence": sequence,
        "updated_at": datetime.utcnow().isoformat(),
    })
    demo = dict(metadata.get("broadcast_demo") or {})
    demo.update({
        "key": _BROADCAST_COMPLETED_DEMO_KEY,
        "completed": True,
        "generated_at": datetime.utcnow().isoformat(),
    })
    metadata["broadcast"] = broadcast
    metadata["broadcast_demo"] = demo
    match_obj.metadata_json = metadata


def seed_completed_broadcast_demo() -> str:
    """Create a real, fully rendered 90-minute fixture for the public demo.

    This is intentionally an operational command, not a browser mock.  It
    enters staged FLA states/events and invokes the same renderer and storage
    path that regular matches use.  The fixed match row makes re-runs replace
    the existing asset URLs cleanly after a design change.
    """
    db = SessionLocal()
    try:
        match_obj = _completed_broadcast_demo_match(db)
        if not match_obj:
            match_obj = Match(
                name="[DEMO | 90M] 데모 홈 vs 데모 어웨이",
                sport="FOOTBALL",
                competition_class="DEMO",
                round_number=1,
                archived=False,
            )
            db.add(match_obj)
            db.flush()
        else:
            _reset_completed_broadcast_demo_data(match_obj, db)

        match_obj.name = "[DEMO | 90M] 데모 홈 vs 데모 어웨이"
        match_obj.sport = "FOOTBALL"
        match_obj.competition_class = "DEMO"
        match_obj.round_number = 1
        match_obj.archived = False
        match_obj.archived_at = None
        match_obj.metadata_json = _completed_broadcast_demo_metadata(match_obj, 0, 0)
        db.commit()

        possession_rows: list[tuple[int, str, int, int]] = []
        for index, balance in enumerate(_BROADCAST_COMPLETED_DEMO_DOMINANCE):
            start_ms = index * 180_000
            # Keep the possession profile varied but valid for every three-minute bin.
            home_ms = max(18_000, min(162_000, int(90_000 + balance * 60_000)))
            possession_rows.extend(((index, "HOME", start_ms, start_ms + home_ms), (index, "AWAY", start_ms + home_ms, start_ms + 180_000)))

        added_possession: set[tuple[str, int, int]] = set()
        added_attacks: set[tuple[int, str, str]] = set()
        added_shots: set[tuple[int, str, str]] = set()
        halftime_added = False
        started_at = datetime.utcnow()

        for sequence, minute in enumerate(_BROADCAST_COMPLETED_DEMO_POINTS, start=1):
            clock_ms = minute * 60_000
            for _bin, team, start_ms, end_ms in possession_rows:
                key = (team, start_ms, end_ms)
                if end_ms <= clock_ms and key not in added_possession:
                    db.add(PossessionSegment(match_id=match_obj.id, team=team, start_ms=start_ms, end_ms=end_ms))
                    apply_possession_segment(db, match_obj.id, team, start_ms, end_ms)
                    added_possession.add(key)

            for event_minute, team, lane in _BROADCAST_COMPLETED_DEMO_ATTACKS:
                key = (event_minute, team, lane)
                if event_minute * 60_000 <= clock_ms and key not in added_attacks:
                    db.add(Event(
                        id=uuid.uuid4(), match_id=match_obj.id, type="ATTACK_LANE",
                        clock_ms=event_minute * 60_000, team=team, lane=lane,
                        created_at=started_at + timedelta(seconds=event_minute),
                    ))
                    apply_attack_event(db, match_obj.id, team, event_minute * 60_000)
                    added_attacks.add(key)

            for shot in _BROADCAST_COMPLETED_DEMO_SHOTS:
                event_minute, team, xg, xgot, player_name, is_goal, is_on_target, shot_x, shot_y, goalmouth_x, goalmouth_y = shot
                key = (event_minute, team, player_name)
                if event_minute * 60_000 <= clock_ms and key not in added_shots:
                    db.add(Event(
                        id=uuid.uuid4(), match_id=match_obj.id, type="XG",
                        clock_ms=event_minute * 60_000, team=team, xg=xg, xgot=xgot,
                        player_name=player_name, is_goal=is_goal, is_on_target=is_on_target,
                        shot_x=shot_x, shot_y=shot_y, goalmouth_x=goalmouth_x, goalmouth_y=goalmouth_y,
                        shot_pace_band="HIGH" if is_goal else "MID",
                        created_at=started_at + timedelta(seconds=event_minute),
                    ))
                    apply_xg_event(db, match_obj.id, team, event_minute * 60_000, xg)
                    added_shots.add(key)

            if minute >= 45 and not halftime_added:
                db.add(MatchMarker(match_id=match_obj.id, marker_type="HALFTIME_START", clock_ms=45 * 60_000))
                halftime_added = True

            db.add(State(
                id=uuid.uuid4(), match_id=match_obj.id, clock_ms=clock_ms, running=False,
                possession_team="NONE", selected_team="HOME", attack_lr="L2R",
                created_at=started_at + timedelta(seconds=sequence),
            ))
            _advance_completed_broadcast_demo_clock(match_obj, clock_ms, sequence)
            db.commit()
            _broadcast_snapshot_cache.pop(str(match_obj.id), None)
            _refresh_broadcast_assets(match_obj, db, force=True)

        return str(match_obj.id)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _render_latest_broadcast_branding(match_id: UUID) -> None:
    # Open the connection only when the single branding worker takes this job.
    # A team's historical matches must not exhaust the pool used by live APIs.
    db = SessionLocal()
    try:
        match_obj = db.get(Match, match_id)
        if match_obj:
            _rebuild_broadcast_branding_assets(match_obj, db)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


_broadcast_branding_refresh_queue = BrandingRefreshQueue(_render_latest_broadcast_branding)


def _queue_broadcast_branding_refresh(match_id: UUID) -> None:
    """Refresh saved PNGs in the background, coalescing repeated branding edits."""
    _broadcast_branding_refresh_queue.submit(match_id)


def _on_team_branding_changed(match_ids: list[UUID]) -> None:
    _match_response_cache.clear()
    for match_id in match_ids:
        _broadcast_snapshot_cache.pop(str(match_id), None)
        _queue_broadcast_branding_refresh(match_id)


app.include_router(create_team_logo_router(BROADCAST_LOGO_DIR, _on_team_branding_changed))


def _broadcast_manifest_with_combined_urls(manifest: dict, match_id: str) -> dict:
    """Expose a lazy composite for previously saved two-layer archives."""
    def add_url(asset: Any, locator: str) -> Any:
        if not isinstance(asset, dict) or not asset.get("background_url") or not asset.get("asset_url"):
            return asset
        version = quote(str(asset.get("generated_at") or ""), safe="")
        public_base = BroadcastAssetStore().public_base_url
        return {
            **asset,
            "combined_url": asset.get("combined_url") or f"{public_base}/api/broadcast/v1/matches/{match_id}/combined/{locator}?v={version}",
            "overlay_url": f"{public_base}/overlay/{match_id}/{locator}",
        }

    return {
        **manifest,
        "live": {key: add_url(value, f"live/{quote(str(key), safe='')}") for key, value in manifest["live"].items()},
        "archive": {minute: {key: add_url(value, f"archive/{quote(str(minute), safe='')}/{quote(str(key), safe='')}") for key, value in rows.items()} if isinstance(rows, dict) else rows for minute, rows in manifest["archive"].items()},
        "xg_goals": {key: add_url(value, f"xg_goals/{quote(str(key), safe='')}") for key, value in manifest["xg_goals"].items()},
        "dominance": {key: add_url(value, f"dominance/{quote(str(key), safe='')}") for key, value in manifest["dominance"].items()},
    }


def _broadcast_public_match(match_obj: Match, db: Session) -> dict:
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    teams = _team_names_from_match(match_obj)
    latest_state = _latest_state(match_obj.id, db)
    running = _broadcast_is_running(match_obj, db)
    manifest = _broadcast_manifest_with_combined_urls(_broadcast_assets_manifest(match_obj), str(match_obj.id))
    broadcast_state = _broadcast_state(match_obj)
    return {
        "match_id": str(match_obj.id),
        "name": match_obj.name,
        "home_team": teams["HOME"],
        "away_team": teams["AWAY"],
        "competition_class": _normalize_competition_class(match_obj.competition_class),
        "round_number": int(match_obj.round_number or 1),
        "status": "ARCHIVED" if match_obj.archived else "LIVE" if running else "OPEN",
        "clock_ms": int(latest_state.clock_ms) if latest_state else 0,
        "archived": bool(match_obj.archived),
        "assets": manifest,
        "generated_at": manifest.get("last_generated_at"),
        "created_at": match_obj.created_at.isoformat(),
        "branding": {
            "home_logo_url": broadcast_state.get("home_logo_url") or "",
            "away_logo_url": broadcast_state.get("away_logo_url") or "",
            "home_color": broadcast_state.get("home_color"),
            "away_color": broadcast_state.get("away_color"),
        },
    }


def _require_broadcast_ingest_key(x_broadcast_key: str | None = Header(default=None, alias="X-Broadcast-Key")) -> None:
    if not BROADCAST_INGEST_KEY:
        raise HTTPException(status_code=503, detail="BROADCAST_INGEST_KEY is not configured")
    if not x_broadcast_key or not hmac.compare_digest(x_broadcast_key, BROADCAST_INGEST_KEY):
        raise HTTPException(status_code=401, detail="Invalid broadcast ingest key")


def _refresh_all_broadcast_assets() -> None:
    """Run the blocking browser capture work outside the API event loop."""
    db = SessionLocal()
    try:
        match_ids = [
            row.id for row in (
            db.query(Match)
            .filter(Match.archived.is_(False), Match.sport == "FOOTBALL")
            .order_by(Match.created_at.desc())
            .all()
            )
            if not _is_completed_broadcast_demo(row) and _broadcast_graphics_enabled(row)
        ]
    finally:
        db.close()

    def refresh_one(match_id: UUID) -> None:
        session = SessionLocal()
        try:
            match_obj = session.get(Match, match_id)
            if not match_obj:
                return
            if _is_completed_broadcast_demo(match_obj):
                # This fixture is captured at exact staged times by the
                # operational seed command; the regular one-minute worker
                # must not replace those immutable demonstration snapshots.
                return
            try:
                _refresh_broadcast_assets(match_obj, session)
            except Exception as exc:
                # One malformed match or temporary S3 failure must not stop
                # refreshes for every other concurrent live match.
                print(f"broadcast asset refresh failed for {match_obj.id}: {exc}\n{traceback.format_exc()}")
                session.rollback()
        finally:
            session.close()

    # The current small server keeps this at one.  After the planned server
    # upgrade, setting BROADCAST_ASSET_RENDER_CONCURRENCY to 2–4 allows the
    # worker to keep ten active fixtures inside the one-minute refresh window.
    if BROADCAST_ASSET_RENDER_CONCURRENCY == 1 or len(match_ids) <= 1:
        for match_id in match_ids:
            refresh_one(match_id)
        return
    with ThreadPoolExecutor(max_workers=BROADCAST_ASSET_RENDER_CONCURRENCY, thread_name_prefix="broadcast-render") as executor:
        futures = [executor.submit(refresh_one, match_id) for match_id in match_ids]
        for future in as_completed(futures):
            future.result()


async def broadcast_asset_worker(stop_event: asyncio.Event) -> None:
    """Keeps the public latest assets fresh without blocking overlay API reads."""
    while not stop_event.is_set():
        # The capture renderer loads the overlay, which calls this API for its
        # snapshot.  _refresh_broadcast_assets uses synchronous HTTP/browser
        # calls, so keeping it on the event loop would deadlock that request.
        # A short database-pool spike must not terminate this long-running
        # worker.  It will retry on the next interval after request pressure
        # has eased, while the last successful public PNGs remain available.
        try:
            await asyncio.to_thread(_refresh_all_broadcast_assets)
        except Exception as exc:
            print(f"broadcast asset worker iteration failed: {exc}\n{traceback.format_exc()}")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=BROADCAST_ASSET_REFRESH_SECONDS)
        except asyncio.TimeoutError:
            pass


def _require_football_match_for_partner(match_id: UUID, db: Session) -> Match:
    row = db.get(Match, match_id)
    if not row or _normalize_sport(getattr(row, "sport", None)) != "FOOTBALL":
        raise HTTPException(status_code=404, detail="Match not found")
    return row


def _require_basketball_match_for_partner(match_id: UUID, db: Session) -> Match:
    row = db.get(Match, match_id)
    if not row or _normalize_sport(getattr(row, "sport", None)) != "BASKETBALL":
        raise HTTPException(status_code=404, detail="Match not found")
    return row


def _fcm_user_name(db: Session, user_id: str | None) -> str | None:
    if not user_id:
        return None
    user = db.get(User, user_id)
    return (user.name or None) if user else None


def _serialize_fcm_submission(row: FcmSubmission, db: Session) -> dict:
    card_type = "GOALKEEPER" if str(row.card_type or "").upper() == "GOALKEEPER" else "PLAYER"
    selected_stats = list(row.selected_stats or [])
    if card_type == "GOALKEEPER":
        # Reopening an older submission must show the same current values as
        # its PNG export, without rewriting the original submitted record.
        selected_stats = _sync_goalkeeper_card_stats(
            selected_stats, _goalkeeper_fla_shot_events(db, row.match_id, row.team_side)
        )
    return {
        "id": row.id,
        "match_id": row.match_id,
        "competition_class": _normalize_competition_class(row.competition_class),
        "round_number": int(row.round_number or 1),
        "team_side": row.team_side,
        "team_name": row.team_name or "",
        "player_id": row.player_id,
        "player_name": row.player_name or "",
        "selected_stats": selected_stats,
        "card_type": card_type,
        "penalty_shootout": [value for value in list(row.penalty_shootout or []) if str(value).upper() in {"O", "X"}][:10],
        "submitted_by": row.submitted_by,
        # 화면에는 사용자 ID(admin-25bf…) 대신 이름을 보인다. ID 는 그대로 두고 툴팁으로 볼 수 있게.
        "submitted_by_name": _fcm_user_name(db, row.submitted_by),
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _serialize_fpa_saved_log(row: FpaSavedLog | None, match_id: UUID) -> dict:
    if not row:
        return {
            "match_id": str(match_id),
            "logs": [],
            "rows": [],
            "teamid_h": "",
            "teamid_a": "",
            "updated_at": None,
        }
    return {
        "match_id": str(row.match_id),
        "logs": list(row.logs or []),
        "rows": list(row.rows or []),
        "teamid_h": row.teamid_h or "",
        "teamid_a": row.teamid_a or "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _build_fpa_workbook_from_saved_log(row: FpaSavedLog) -> bytes:
    logs = list(row.logs or [])
    if not logs:
        raise HTTPException(status_code=404, detail="No saved FPA logs for this match")
    df = parse_logs_to_dataframe(logs, str(row.match_id), row.teamid_h or "", row.teamid_a or "")
    return build_analysis_workbook(df, scene_rows=list(row.rows or []))


def _goalkeeper_fla_shot_events(db: Session, match_id: UUID, team_side: str) -> list[dict[str, object]] | None:
    """Return all opponent shots, or None when the match has no FLA shot data."""
    opponent_side = "AWAY" if team_side == "HOME" else "HOME"
    events = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.team == opponent_side, Event.type == "XG")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc())
        .all()
    )
    # An opponent with no attempts has real zero totals. A workbook-only match
    # has no FLA source at all: retain its FPA totals and goalkeeper map.
    if not events and db.query(Event.id).filter(Event.match_id == match_id, Event.type == "XG").first() is None:
        return None
    return [
        {
            "is_goal": bool(event.is_goal),
            "is_on_target": bool(event.is_on_target),
            "xg": event.xg,
            "goalmouth_x": event.goalmouth_x,
            "goalmouth_y": event.goalmouth_y,
        }
        for event in events
    ]


def _goalkeeper_fla_save_count(events: list[dict[str, object]]) -> int:
    return sum(1 for event in events if bool(event.get("is_on_target")) and not bool(event.get("is_goal")))


def _goalkeeper_fla_conceded_values(events: list[dict[str, object]]) -> tuple[int, float]:
    return (
        sum(1 for event in events if bool(event.get("is_goal"))),
        sum(float(event.get("xg") or 0) for event in events),
    )


def _sync_goalkeeper_card_stats(
    selected_stats: list[str], events: list[dict[str, object]] | None, *, include_save_candidate: bool = False
) -> list[str]:
    """Use Broadcast's FLA source for saves/goals/xGa, preserving stat selection."""
    if events is None:
        return list(selected_stats)
    save_count = _goalkeeper_fla_save_count(events)
    fla_goals, fla_xg = _goalkeeper_fla_conceded_values(events)
    synced: list[str] = []
    replaced_save = False
    for raw_stat in selected_stats:
        stat = str(raw_stat or "").strip()
        normalized = re.sub(r"\s+", "", stat)
        if normalized.startswith("선방") or normalized.startswith("세이브"):
            label = "세이브" if normalized.startswith("세이브") else "선방"
            # The submitted stat can include keeper-specific context such as
            # ``(승부차기 : 1회)``. FLA is the source of the main save count,
            # but that user-entered context must remain one of the five stats.
            suffix_match = re.search(r"(\([^)]*\))\s*$", stat)
            suffix = f" {suffix_match.group(1)}" if suffix_match else ""
            synced.append(f"{label} : {save_count}회{suffix}")
            replaced_save = True
        elif normalized.startswith("실점"):
            synced.append(f"실점 : {fla_goals}골")
        elif normalized.startswith("기대실점"):
            # A nonzero workbook value may still contain goals only. Always
            # use every opponent FLA shot, just like Broadcast's xG comparison.
            synced.append(f"기대 실점(xG) : {fla_xg:.3f} ({fla_goals}골)")
        else:
            synced.append(stat)
    if include_save_candidate and not replaced_save:
        expected_index = next(
            (index for index, stat in enumerate(synced) if re.sub(r"\s+", "", stat).startswith("기대실점")),
            len(synced) - 1,
        )
        synced.insert(max(0, expected_index + 1), f"선방 : {save_count}회")
    return synced


def _fineplay_job_for_fpa_match(db: Session, match_id: UUID) -> HighlightJob | None:
    """fpa_link.match_id 가 이 매치인 FinePlay 잡(get_fpa_fineplay_lineup 과 같은 기준)."""
    target = str(match_id)
    jobs = (
        db.query(HighlightJob)
        .filter(HighlightJob.mode == "fineplay")
        .order_by(desc(HighlightJob.created_at))
        .all()
    )
    return next(
        (
            j for j in jobs
            if str(
                ((j.job_metadata or {}).get("fpa_link") or {}).get("match_id")
                or (j.job_metadata or {}).get("match_id")
                or ""
            ) == target
        ),
        None,
    )


def _fcm_fineplay_positions(db: Session, match_obj: Match) -> dict[tuple[str, str], str]:
    """FinePlay 신청 라인업의 positionSlot 을 (HOME/AWAY, 등번호) → GK/DF/MF/FW 로 푼다."""
    positions: dict[tuple[str, str], str] = {}
    try:
        job = _fineplay_job_for_fpa_match(db, match_obj.id)
    except Exception:
        return positions
    if job is None:
        return positions
    for side, info in _fineplay_lineup_sides(job).items():
        players = info.get("players") or []
        slots = [str(player.get("positionSlot") or "") for player in players]
        # 포메이션 키가 없을 때 마지막 라인(FW)을 명단의 최대 라인/행으로 정한다.
        lines = [int(found.group(1)) for slot in slots if (found := re.fullmatch(r"player_(\d+)_\d+", slot))]
        custom_rows = [int(found.group(1)) for slot in slots if (found := re.fullmatch(r"c(\d+)_\d+", slot))]
        for player in players:
            position = position_from_slot(
                player.get("positionSlot"),
                formation=str(info.get("formation") or ""),
                max_line=max(lines) if lines else None,
                max_custom_row=max(custom_rows) if custom_rows else None,
            )
            if position:
                positions[(side.upper(), str(player.get("jersey") or "").strip())] = position
    return positions


def _fcm_player_side(team_marker: str, metadata: dict[str, Any]) -> str:
    """분석 결과의 Team 값(home/away 또는 팀명)을 HOME/AWAY 로 맞춘다."""
    marker = team_marker.strip()
    if marker.upper() in {"HOME", "AWAY"}:
        return marker.upper()
    # 옛 FPA 엑셀은 Team 에 팀명이 들어 있다. 매치의 홈/원정 팀명과 같으면 그 사이드다.
    for side, key in (("HOME", "home_team"), ("AWAY", "away_team")):
        name = str(metadata.get(key) or "").strip()
        if name and name == marker:
            return side
    return ""


def _enrich_fcm_analysis_with_lineup(payload: dict[str, Any], match_obj: Match | None, db: Session) -> dict[str, Any]:
    """Attach official lineup and FLA goalkeeper context to an FCM analysis."""
    if not match_obj:
        return payload
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    lineup_teams = ((metadata.get("lineups") or {}).get("teams") or {}) if isinstance(metadata, dict) else {}
    lookup: dict[tuple[str, str], dict[str, str]] = {}
    for side in ("HOME", "AWAY"):
        for entry in lineup_teams.get(side, []) or []:
            if not isinstance(entry, dict):
                continue
            number = str(entry.get("number") or "").strip()
            if number:
                lookup[(side, number)] = {
                    "name": str(entry.get("name") or "").strip(),
                    "position": str(entry.get("position") or "").upper(),
                }
    fineplay_positions: dict[tuple[str, str], str] | None = None

    for player in payload.get("players", []):
        if not isinstance(player, dict):
            continue
        side = _fcm_player_side(str(player.get("team") or ""), metadata)
        player["team_side"] = side
        number = str(player.get("player_id") or "").strip()
        lineup = lookup.get((side, number)) if side else None
        if lineup:
            player["player_name"] = lineup["name"]
            player["is_goalkeeper"] = bool(player.get("is_goalkeeper")) or lineup["position"] == "GK"

        if not bool(player.get("is_goalkeeper")):
            # 포지션 우선순위: 경기 명단(기록지) → FinePlay 신청 라인업 → FPA 액션 위치 추정.
            # 골키퍼 카드는 포지션과 무관하므로 이 조회를 건너뛴다.
            position = normalize_position(lineup["position"]) if lineup else ""
            source = "lineup" if position else ""
            if not position and side:
                if fineplay_positions is None:
                    fineplay_positions = _fcm_fineplay_positions(db, match_obj)
                position = fineplay_positions.get((side, number), "")
                source = "fineplay_lineup" if position else ""
            metrics = player.get("stat_metrics")
            if position:
                player["position"] = position
                player["position_source"] = source
                if isinstance(metrics, dict):
                    # 명단 포지션이 FPA 위치 추정과 다를 수 있으니 규칙 선택을 다시 돈다.
                    selection = select_player_stats(metrics, position)
                    player["candidates"] = selection["candidates"]
                    player["selected_stats"] = selection["selected"]
            continue

        player["position"] = "GK"
        player["position_source"] = "lineup" if lineup and lineup["position"] == "GK" else (player.get("position_source") or "fpa_events")
        # 명단상 GK 인데 FPA 에 선방 액션이 없던 선수도 골키퍼 후보를 쓴다.
        if player.get("goalkeeper_candidates"):
            player["candidates"] = list(player["goalkeeper_candidates"])
        if side in {"HOME", "AWAY"}:
            # Candidate selection and final PNG generation share the same FLA
            # totals. Workbook-only matches retain the FPA candidate values.
            opponent_xg_events = _goalkeeper_fla_shot_events(db, match_obj.id, side)
            player["candidates"] = _sync_goalkeeper_card_stats(
                list(player.get("candidates") or []), opponent_xg_events, include_save_candidate=True
            )
        player["selected_stats"] = list(player.get("candidates") or [])[:5]
    return payload


def _ensure_fpa_match_for_saved_logs(db: Session, match_id: UUID, body: FpaSavedLogsRequest, user: User | None) -> Match:
    match_obj = db.get(Match, match_id)
    home_team = (body.teamid_h or "").strip() or "Home"
    away_team = (body.teamid_a or "").strip() or "Away"
    # 새 화면은 sport를 명시하지만, 배포 전 열어 둔 FPA 탭은 이 필드를 보내지
    # 않을 수 있다. 그 경우 행에 이미 찍힌 Sport가 FUTSAL이면 이를 우선한다.
    # 그래야 이전 클라이언트의 재저장이 풋살 경기를 다시 FOOTBALL로 되돌리지 않는다.
    row_sports = {
        str(row.get("Sport") or "").strip().upper()
        for row in (body.rows or [])
        if isinstance(row, dict)
    }
    sport = "FUTSAL" if "FUTSAL" in row_sports else _normalize_sport(body.sport)
    period_mode = (body.period_mode or ("SINGLE" if sport == "FUTSAL" else "HALVES")).upper()
    match_minutes = int(body.match_minutes or (15 if sport == "FUTSAL" and period_mode == "SINGLE" else (20 if sport == "FUTSAL" else 45)))
    first_half_minutes = match_minutes
    second_half_minutes = 0 if period_mode == "SINGLE" else match_minutes
    if match_obj:
        # 이전 버전은 standalone FPA 경기를 FOOTBALL로 고정 생성했다. 해당 수동
        # 경기에는 저장 시점의 종목을 복구해 FCM/Data Hub의 종목 필터와 일치시킨다.
        metadata = dict(match_obj.metadata_json or {})
        if metadata.get("fpa_manual_match"):
            match_obj.sport = sport
            match_obj.first_half_minutes = first_half_minutes
            match_obj.second_half_minutes = second_half_minutes
            metadata.update({
                "sport": sport,
                "period_mode": period_mode,
                "match_minutes": match_minutes,
                "first_half_minutes": first_half_minutes,
                "second_half_minutes": second_half_minutes,
            })
            match_obj.metadata_json = metadata
            db.flush()
            _match_response_cache.clear()
        return match_obj
    metadata = {
        "sport": sport,
        "home_team": home_team,
        "away_team": away_team,
        "period_mode": period_mode,
        "match_minutes": match_minutes,
        "first_half_minutes": first_half_minutes,
        "second_half_minutes": second_half_minutes,
        "fpa_manual_match": True,
        "source": "fpa_live_logger",
    }
    match_obj = Match(
        id=match_id,
        name=f"[FPA | 1R] {home_team} vs {away_team}",
        sport=sport,
        competition_class="FPA",
        round_number=1,
        first_half_minutes=first_half_minutes,
        second_half_minutes=second_half_minutes,
        archived=True,
        archived_at=datetime.utcnow(),
        metadata_json=metadata,
        operator_id=user.id if user else None,
    )
    db.add(match_obj)
    db.flush()
    _match_response_cache.clear()
    return match_obj


def _serialize_fcm_template(row: FcmTemplate) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "competition_class": _normalize_competition_class(row.competition_class) if row.competition_class else None,
        "match_regex": row.match_regex,
        "image_url": f"/api/fcm/templates/{row.id}/image",
        "card_type": "GOALKEEPER" if str(row.card_type or "").upper() == "GOALKEEPER" else "PLAYER",
        "priority": int(row.priority or 100),
        "active": bool(row.active),
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _validate_fcm_template_competition_class(db: Session, value: str | None) -> str:
    raw_value = (value or "").strip()
    if not raw_value:
        raise HTTPException(status_code=400, detail="Competition class is required")
    normalized = _normalize_competition_class(raw_value)
    if not db.get(CompetitionClass, normalized):
        raise HTTPException(status_code=400, detail="Competition class does not exist")
    return normalized


def _validate_fcm_template_regex(value: str | None) -> str:
    clean_regex = (value or "").strip()
    if not clean_regex:
        raise HTTPException(status_code=400, detail="Template regex is required")
    try:
        re.compile(clean_regex)
    except re.error as ex:
        raise HTTPException(status_code=400, detail=f"Invalid regex: {ex}") from ex
    return clean_regex


def _find_matching_template_path(rows: list[FcmTemplate], team_name: str) -> Path | None:
    for row in rows:
        try:
            if re.search(row.match_regex, team_name or "", flags=re.IGNORECASE):
                path = Path(row.image_path)
                if path.exists():
                    return path
        except re.error:
            continue
    return None


def _find_registered_template_path(db: Session, competition_class: str | None, team_name: str, card_type: str = "PLAYER") -> Path | None:
    normalized_class = _normalize_competition_class(competition_class)
    normalized_card_type = "GOALKEEPER" if str(card_type or "").upper() == "GOALKEEPER" else "PLAYER"
    class_rows = (
        db.query(FcmTemplate)
        .filter(FcmTemplate.active == True)  # noqa: E712
        .filter(FcmTemplate.competition_class == normalized_class)
        .filter(FcmTemplate.card_type == normalized_card_type)
        .order_by(FcmTemplate.priority.asc(), FcmTemplate.created_at.asc())
        .all()
    )
    matched = _find_matching_template_path(class_rows, team_name)
    if matched:
        return matched

    legacy_rows = (
        db.query(FcmTemplate)
        .filter(FcmTemplate.active == True)  # noqa: E712
        .filter(FcmTemplate.competition_class.is_(None))
        .filter(FcmTemplate.card_type == normalized_card_type)
        .order_by(FcmTemplate.priority.asc(), FcmTemplate.created_at.asc())
        .all()
    )
    return _find_matching_template_path(legacy_rows, team_name)


def _fcm_team_logo_path(match_obj: Match, team_side: str) -> Path | None:
    state = _broadcast_state(match_obj)
    key = "home_logo_url" if team_side == "HOME" else "away_logo_url"
    raw_url = str(state.get(key) or "")
    filename = Path(urlsplit(raw_url).path).name
    if not filename:
        return None
    try:
        path = _broadcast_logo_path(filename)
    except HTTPException:
        return None
    return path if path.exists() and path.is_file() else None


def _build_fcm_card_payload(db: Session, row: FcmSubmission, league: str, round_number: int) -> tuple[str, bytes]:
    card_type = "GOALKEEPER" if str(row.card_type or "").upper() == "GOALKEEPER" else "PLAYER"
    registered_template_path = _find_registered_template_path(db, row.competition_class, row.team_name or "", card_type=card_type)
    if card_type == "GOALKEEPER":
        template_path = registered_template_path or GOALKEEPER_TEMPLATE_PATH
    else:
        template_path = registered_template_path or find_template_path(row.team_name or "")
    if not template_path:
        raise ValueError(f"{row.team_name}: 배경 템플릿 없음")

    # 데이터 제출 화면 미리보기(/player-maps)와 같은 파일 선택 규칙(팀별 파일 → 공용 파일).
    workbook_path, _workbook_kind = _fcm_card_workbook_source(row.match_id, row.team_side)
    workbook_bytes = workbook_path.read_bytes() if workbook_path else None

    match_obj = db.get(Match, row.match_id)
    team_logo_path = _fcm_team_logo_path(match_obj, row.team_side) if match_obj and card_type == "GOALKEEPER" else None
    goalkeeper_fla_shots = (
        _goalkeeper_fla_shot_events(db, row.match_id, row.team_side)
        if card_type == "GOALKEEPER"
        else None
    )
    selected_stats = list(row.selected_stats or [])
    if card_type == "GOALKEEPER":
        selected_stats = _sync_goalkeeper_card_stats(selected_stats, goalkeeper_fla_shots)

    card_bytes = build_card_image(
        background_path=template_path,
        player_id=row.player_id,
        player_name=row.player_name or row.player_id,
        selected_stats=selected_stats,
        workbook_bytes=workbook_bytes,
        card_type=card_type,
        penalty_shootout=list(row.penalty_shootout or []),
        team_logo_path=team_logo_path,
        replace_template_logo=card_type == "GOALKEEPER" and registered_template_path is None,
        fla_shot_events=goalkeeper_fla_shots,
        # 같은 등번호가 양 팀에 있으면 등번호만으로는 상대 팀 기록이 섞인다 — 팀+등번호로 거른다.
        team_side=row.team_side,
        team_name=row.team_name,
    )
    filename = f"{league}-{round_number}R-{row.team_name}-{row.player_id}-{row.player_name}.png"
    return filename, card_bytes


def _attachment_header(filename: str, fallback: str = "download") -> str:
    encoded = quote(filename)
    safe_fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", fallback).strip("_") or "download"
    return f"attachment; filename=\"{safe_fallback}\"; filename*=UTF-8''{encoded}"


def _audit(
    db: Session,
    action: str,
    target_type: str,
    *,
    actor: User | None = None,
    target_id: str | None = None,
    match_id: UUID | str | None = None,
    severity: str = "INFO",
    details: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            actor_id=actor.id if actor else None,
            actor_name=actor.name if actor else None,
            actor_role=actor.role if actor else None,
            action=action,
            target_type=target_type,
            target_id=target_id,
            match_id=str(match_id) if match_id else None,
            severity=severity,
            details=details or {},
        )
    )


def _serialize_timeline_item(item: Event | MatchMarker) -> TimelineEditorListItem:
    if isinstance(item, Event):
        return TimelineEditorListItem(
            item_id=str(item.id),
            kind="EVENT",
            type=item.type,
            clock_ms=item.clock_ms,
            team=item.team,
            lane=item.lane,
            xg=item.xg,
            xgot=item.xgot,
            player_name=item.player_name,
            player_number=item.player_number,
            is_goal=bool(item.is_goal),
            is_on_target=bool(item.is_on_target),
            shot_x=item.shot_x,
            shot_y=item.shot_y,
            goalmouth_x=item.goalmouth_x,
            goalmouth_y=item.goalmouth_y,
            is_header=bool(item.is_header),
            is_weak_foot=bool(item.is_weak_foot),
            under_pressure=bool(item.under_pressure),
            one_on_one=bool(item.one_on_one),
            shot_pace_band=item.shot_pace_band,
            created_at=item.created_at.isoformat(),
        )
    return TimelineEditorListItem(
        item_id=str(item.id),
        kind="MARKER",
        type=item.marker_type,
        clock_ms=item.clock_ms,
        created_at=item.created_at.isoformat(),
    )


def _rebuild_match_projections(match_id: UUID, db: Session) -> None:
    db.query(DominanceBin).filter(DominanceBin.match_id == match_id).delete()
    db.flush()

    possession_rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_id)
        .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc(), PossessionSegment.id.asc())
        .all()
    )
    for seg in possession_rows:
        if seg.end_ms is None:
            continue
        apply_possession_segment(db, match_id, seg.team, seg.start_ms, seg.end_ms)

    xg_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc(), Event.id.asc())
        .all()
    )
    goal_boost = float(os.getenv("DOM_GOAL_XG_MULTIPLIER", "2.5"))
    for event in xg_rows:
        dominance_xg = (event.xg or 0.0) * goal_boost if event.is_goal else (event.xg or 0.0)
        apply_xg_event(db, match_id, event.team, event.clock_ms, dominance_xg)

    backfill_attack_scores(db, match_id)


def _apply_editor_item_updates(
    *,
    event: Event | None,
    marker: MatchMarker | None,
    body: TimelineEditorUpsertRequest,
) -> dict | None:
    if body.kind == "EVENT" and body.type == "ATTACK_LANE":
        if body.team is None or body.lane is None:
            raise HTTPException(status_code=400, detail="ATTACK_LANE requires team and lane")
        assert event is not None
        event.type = "ATTACK_LANE"
        event.clock_ms = body.clock_ms
        event.team = body.team
        event.lane = body.lane
        event.xg = None
        event.xgot = None
        event.player_name = None
        event.player_number = None
        event.is_goal = False
        event.is_on_target = False
        event.shot_x = None
        event.shot_y = None
        event.goalmouth_x = None
        event.goalmouth_y = None
        event.is_header = False
        event.is_weak_foot = False
        event.under_pressure = False
        event.one_on_one = False
        event.shot_pace_band = None
        return None

    if body.kind == "EVENT" and body.type == "XG":
        if body.team is None or body.xg is None:
            raise HTTPException(status_code=400, detail="XG event requires team and xg")
        assert event is not None
        xgot_meta = _estimate_xgot(
            body.xg,
            is_on_target=body.is_on_target,
            goalmouth_x=body.goalmouth_x,
            goalmouth_y=body.goalmouth_y,
            is_goal=body.is_goal,
            is_header=body.is_header,
            is_weak_foot=body.is_weak_foot,
            under_pressure=body.under_pressure,
            one_on_one=body.one_on_one,
            shot_pace_band=body.shot_pace_band,
        )
        event.type = "XG"
        event.clock_ms = body.clock_ms
        event.team = body.team
        event.lane = None
        event.xg = body.xg
        event.xgot = xgot_meta["xgot"]
        event.player_name = (body.player_name or "").strip() or None
        event.player_number = (body.player_number or "").strip() or None
        event.is_goal = body.is_goal
        event.is_on_target = body.is_on_target
        event.shot_x = body.shot_x
        event.shot_y = body.shot_y
        event.goalmouth_x = body.goalmouth_x
        event.goalmouth_y = body.goalmouth_y
        event.is_header = body.is_header
        event.is_weak_foot = body.is_weak_foot
        event.under_pressure = body.under_pressure
        event.one_on_one = body.one_on_one
        event.shot_pace_band = body.shot_pace_band
        # 기록 수정 화면은 이 값을 보내지 않는다(None) — 그때는 저장된 자책골 표시를 그대로 둔다.
        if body.is_own_goal is not None:
            event.is_own_goal = body.is_own_goal
        return xgot_meta

    if body.kind == "MARKER" and body.type in {"HALFTIME_START", "EXTRA_TIME_1_START", "EXTRA_TIME_2_START"}:
        assert marker is not None
        marker.marker_type = body.type
        marker.clock_ms = body.clock_ms
        return None

    raise HTTPException(status_code=400, detail="Unsupported timeline item type")


def _match_is_live(match_id: UUID, db: Session) -> bool:
    last_state = _latest_state(match_id, db)
    return bool(last_state and last_state.running)


def _guard_live_dangerous_action(
    match_obj: Match,
    db: Session,
    *,
    confirm_live_action: bool,
    action_label: str,
) -> None:
    if confirm_live_action:
        return
    if _match_is_live(match_obj.id, db):
        raise HTTPException(
            status_code=409,
            detail=f"{action_label} blocked while match clock is running. Retry with explicit live-action confirmation.",
        )


def _enqueue_webhook_fanout(db: Session, kind: str, ref_id: UUID, payload: dict) -> None:
    default_target = os.getenv("WEBHOOK_STATE_URL") if kind == "STATE" else os.getenv("WEBHOOK_EVENT_URL")
    targets: set[str] = set()
    if default_target:
        targets.add(default_target)

    subs = db.query(WebhookSubscription).filter(WebhookSubscription.active.is_(True)).all()
    for sub in subs:
        events = sub.events or []
        if kind in events:
            targets.add(sub.callback_url)

    for target in targets:
        enqueue_outbox(db, kind, ref_id, target, payload)


def _serialize_webhook_subscription(row: WebhookSubscription) -> dict:
    return {
        "id": str(row.id),
        "callback_url": row.callback_url,
        "events": row.events or [],
        "active": row.active,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _basketball_fla_state(match_obj: Match) -> dict:
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    state = metadata.get("basketball_fla") if isinstance(metadata.get("basketball_fla"), dict) else {}
    return state


def _basketball_events(match_obj: Match) -> list[dict]:
    events = _basketball_fla_state(match_obj).get("events")
    return events if isinstance(events, list) else []


def _basketball_lineups(match_obj: Match) -> dict:
    state_lineups = _basketball_fla_state(match_obj).get("lineups")
    if isinstance(state_lineups, dict):
        return {
            "HOME": state_lineups.get("HOME") if isinstance(state_lineups.get("HOME"), list) else [],
            "AWAY": state_lineups.get("AWAY") if isinstance(state_lineups.get("AWAY"), list) else [],
        }
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    teams = metadata.get("lineups", {}).get("teams", {}) if isinstance(metadata.get("lineups"), dict) else {}
    return {
        "HOME": teams.get("HOME") if isinstance(teams.get("HOME"), list) else [],
        "AWAY": teams.get("AWAY") if isinstance(teams.get("AWAY"), list) else [],
    }


def _basketball_timer(match_obj: Match) -> dict:
    state_timer = _basketball_fla_state(match_obj).get("timer")
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    period_count = int(metadata.get("period_count") or 4)
    period_minutes = int(metadata.get("period_minutes") or 10)
    if isinstance(state_timer, dict):
        return {
            "period": int(state_timer.get("period") or 1),
            "clock": str(state_timer.get("clock") or f"{period_minutes:02d}:00"),
            "running": bool(state_timer.get("running") or False),
            "period_count": period_count,
            "period_minutes": period_minutes,
        }
    return {
        "period": 1,
        "clock": f"{period_minutes:02d}:00",
        "running": False,
        "period_count": period_count,
        "period_minutes": period_minutes,
    }


def _basketball_score(events: list[dict]) -> dict:
    if not events:
        return {"home": 0, "away": 0}
    last = events[-1] if isinstance(events[-1], dict) else {}
    return {"home": int(last.get("homeScoreAfter") or 0), "away": int(last.get("awayScoreAfter") or 0)}


def _basketball_rebound_stats(events: list[dict]) -> dict:
    stats = {
        "HOME": {"ar": 0, "dr": 0, "ra": 0},
        "AWAY": {"ar": 0, "dr": 0, "ra": 0},
    }
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "REBOUND":
            continue
        team = event.get("team")
        rebound_type = event.get("reboundType")
        allowed_team = event.get("reboundAllowedTeam")
        if team in stats and rebound_type == "AR":
            stats[team]["ar"] += 1
        if team in stats and rebound_type == "DR":
            stats[team]["dr"] += 1
        if allowed_team in stats:
            stats[allowed_team]["ra"] += 1
    return stats


def _basketball_event_created_at(event: dict) -> str | None:
    raw = event.get("timestamp")
    try:
        return datetime.utcfromtimestamp(float(raw) / 1000.0).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _serialize_basketball_event(match_id: UUID, event: dict, sequence: int) -> dict:
    if not isinstance(event, dict):
        event = {}
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    return {
        "sequence": sequence,
        "event_id": event_id,
        "match_id": str(match_id),
        "sport": "BASKETBALL",
        "type": event_type,
        "team": event.get("team"),
        "player_number": event.get("playerNumber"),
        "period": event.get("period"),
        "clock": event.get("clock"),
        "timestamp": event.get("timestamp"),
        "created_at": _basketball_event_created_at(event),
        "zone_id": event.get("zoneId"),
        "shot_result": event.get("shotResult"),
        "points": event.get("points"),
        "rebound_type": event.get("reboundType"),
        "rebound_allowed_team": event.get("reboundAllowedTeam"),
        "x": event.get("x"),
        "y": event.get("y"),
        "home_score_after": int(event.get("homeScoreAfter") or 0),
        "away_score_after": int(event.get("awayScoreAfter") or 0),
        "margin_after": int(event.get("marginAfter") or 0),
    }


def _build_basketball_state(match_obj: Match) -> dict:
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    events = _basketball_events(match_obj)
    score = _basketball_score(events)
    last_event = _serialize_basketball_event(match_obj.id, events[-1], len(events)) if events else None
    return {
        "match_id": str(match_obj.id),
        "sport": "BASKETBALL",
        "name": match_obj.name,
        "home": {"name": metadata.get("home_team") or "HOME", "score": score["home"]},
        "away": {"name": metadata.get("away_team") or "AWAY", "score": score["away"]},
        "timer": _basketball_timer(match_obj),
        "lineups": _basketball_lineups(match_obj),
        "stats": {"rebounds": _basketball_rebound_stats(events)},
        "event_count": len(events),
        "last_event": last_event,
        "updated_at": _basketball_fla_state(match_obj).get("updated_at"),
        "revision": int(_basketball_fla_state(match_obj).get("revision") or 0),
    }


def _build_basketball_margin_flow(match_obj: Match) -> dict:
    events = _basketball_events(match_obj)
    points = []
    for sequence, event in enumerate(events, start=1):
        if not isinstance(event, dict) or event.get("type") != "SHOT" or event.get("shotResult") != "MADE":
            continue
        points.append(
            {
                "sequence": sequence,
                "event_id": str(event.get("id") or ""),
                "team": event.get("team"),
                "period": event.get("period"),
                "clock": event.get("clock"),
                "points": event.get("points"),
                "home_score_after": int(event.get("homeScoreAfter") or 0),
                "away_score_after": int(event.get("awayScoreAfter") or 0),
                "margin_after": int(event.get("marginAfter") or 0),
                "created_at": _basketball_event_created_at(event),
            }
        )
    return {"match_id": str(match_obj.id), "points": points}


def _build_dominance_annotations(
    rows: list[DominanceBin],
    *,
    goal_rows: list[Event],
    marker_rows: list[MatchMarker],
    bin_seconds: int,
) -> dict[int, dict]:
    bin_size_ms = bin_seconds * 1000
    annotations_by_k: dict[int, dict] = {}

    for event in goal_rows:
        k = event.clock_ms // bin_size_ms
        entry = annotations_by_k.setdefault(k, {"goal_summary": {"home": 0, "away": 0, "total": 0}, "markers": []})
        if event.team == "HOME":
            entry["goal_summary"]["home"] += 1
        elif event.team == "AWAY":
            entry["goal_summary"]["away"] += 1
        entry["goal_summary"]["total"] += 1

    marker_labels = {
        "HALFTIME_START": "HT",
        "EXTRA_TIME_1_START": "ET",
        "EXTRA_TIME_2_START": "ET HT",
    }
    for marker in marker_rows:
        k = marker.clock_ms // bin_size_ms
        entry = annotations_by_k.setdefault(k, {"goal_summary": {"home": 0, "away": 0, "total": 0}, "markers": []})
        label = marker_labels.get(marker.marker_type)
        if label and label not in entry["markers"]:
            entry["markers"].append(label)

    cleaned: dict[int, dict] = {}
    valid_keys = {row.k for row in rows}
    for k, entry in annotations_by_k.items():
        if k not in valid_keys:
            continue
        payload: dict = {}
        if entry["goal_summary"]["total"] > 0:
            payload["goal_summary"] = entry["goal_summary"]
        if entry["markers"]:
            payload["markers"] = entry["markers"]
        if payload:
            cleaned[k] = payload
    return cleaned


def _latest_state(match_id: UUID, db: Session) -> State | None:
    return (
        db.query(State)
        .filter(State.match_id == match_id)
        .order_by(desc(State.created_at))
        .first()
    )


def _build_match_summary(match_id: UUID, db: Session) -> dict:
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")

    last_state = _latest_state(match_id, db)
    current_clock = last_state.clock_ms if last_state else 0

    poss_rows = db.query(PossessionSegment).filter(PossessionSegment.match_id == match_id).all()
    home_ms, away_ms = _accumulate_possession_ms(poss_rows, current_clock)

    poss_total = home_ms + away_ms
    home_pct = (home_ms / poss_total * 100.0) if poss_total else 0.0
    away_pct = (away_ms / poss_total * 100.0) if poss_total else 0.0

    ev_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id)
        .order_by(desc(Event.created_at))
        .limit(50)
        .all()
    )
    lane_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "ATTACK_LANE")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc(), Event.id.asc())
        .all()
    )

    def lane_calc(team: str):
        left = center = right = 0
        team_lane_events = [e for e in lane_rows if e.team == team]
        for ev in team_lane_events:
            if ev.lane == "LEFT":
                left += 1
            elif ev.lane == "CENTER":
                center += 1
            elif ev.lane == "RIGHT":
                right += 1

        total = left + center + right
        return {
            "left_count": left,
            "center_count": center,
            "right_count": right,
            "left_pct": (left / total * 100.0) if total else 0.0,
            "center_pct": (center / total * 100.0) if total else 0.0,
            "right_pct": (right / total * 100.0) if total else 0.0,
            "total_count": total,
            "current_lane": team_lane_events[-1].lane if team_lane_events else None,
        }

    score = _football_score_from_events(match_id, db)
    return {
        "match": {
            "id": str(match_obj.id),
            "name": match_obj.name,
            "hls_url": _normalize_hls_url(match_obj.hls_url),
            "operator_id": match_obj.operator_id,
        },
        "state": {
            "clock_ms": current_clock,
            "running": last_state.running if last_state else False,
            "possession_team": last_state.possession_team if last_state else "NONE",
            "selected_team": last_state.selected_team if last_state else "HOME",
            "attack_lr": last_state.attack_lr if last_state else "L2R",
            **(state_response(last_state, int((match_obj.metadata_json or {}).get('fla_clock_revision') or 0),
                              int((match_obj.metadata_json or {}).get('fla_clock_speed') or 1))['state'] or {}),
        },
        "command_revision": int((match_obj.metadata_json or {}).get('fla_clock_revision') or 0),
        # 매치 컨트롤에 현재 점수가 없었다(골은 최근 기록의 GOAL 표시로만 보였다).
        # 중계 그래픽과 같은 계산(_football_score_from_events)을 써서 두 화면 점수가 어긋나지 않게 한다.
        "score": {"home": score["HOME"], "away": score["AWAY"]},
        "possession": {
            "home_ms": home_ms,
            "away_ms": away_ms,
            "home_pct": home_pct,
            "away_pct": away_pct,
        },
        "lanes": {
            "home": lane_calc("HOME"),
            "away": lane_calc("AWAY"),
        },
        "events": [
            {
                "id": str(e.id),
                "type": e.type,
                "clock_ms": e.clock_ms,
                "team": e.team,
                "lane": e.lane,
                "xg": e.xg,
                "xgot": e.xgot,
                **_event_player_payload(e),
                "is_goal": e.is_goal,
                "is_own_goal": e.is_own_goal,
                "is_on_target": e.is_on_target,
                "shot_x": e.shot_x,
                "shot_y": e.shot_y,
                "goalmouth_x": e.goalmouth_x,
                "goalmouth_y": e.goalmouth_y,
                "is_header": e.is_header,
                "is_weak_foot": e.is_weak_foot,
                "under_pressure": e.under_pressure,
                "one_on_one": e.one_on_one,
                "shot_pace_band": e.shot_pace_band,
                "created_at": e.created_at.isoformat(),
            }
            for e in ev_rows
        ],
    }


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _compute_dominance_value(
    *,
    home_poss_ms: int,
    away_poss_ms: int,
    home_xg: float,
    away_xg: float,
    home_attack_score: float,
    away_attack_score: float,
) -> float:
    poss_total = home_poss_ms + away_poss_ms
    poss_balance = 0.0 if poss_total == 0 else (home_poss_ms - away_poss_ms) / poss_total
    xg_balance = _clamp((home_xg - away_xg) * DOM_XG_SCALE, -1.0, 1.0)
    attack_total = home_attack_score + away_attack_score
    attack_balance = 0.0 if attack_total == 0 else (home_attack_score - away_attack_score) / attack_total
    weight_sum = DOM_POSSESSION_WEIGHT + DOM_XG_WEIGHT + DOM_ATTACK_WEIGHT
    if weight_sum <= 0:
        poss_w = 0.35
        xg_w = 0.65
        attack_w = 0.0
    else:
        poss_w = DOM_POSSESSION_WEIGHT / weight_sum
        xg_w = DOM_XG_WEIGHT / weight_sum
        attack_w = DOM_ATTACK_WEIGHT / weight_sum
    return _clamp(
        poss_w * poss_balance + xg_w * xg_balance + attack_w * attack_balance,
        -1.0,
        1.0,
    )


def _build_split_halves_dominance(match_id: UUID, bin_seconds: int, db: Session) -> dict:
    match_obj = db.get(Match, match_id)
    is_futsal = getattr(match_obj, "sport", None) == "FUTSAL"
    single_period = is_futsal and (match_obj.metadata_json or {}).get("period_mode") == "SINGLE"
    if bin_seconds != 180 and not (is_futsal and bin_seconds == 60):
        raise HTTPException(status_code=400, detail="Supported bins: 180 seconds; futsal also supports 60 seconds")

    bin_size_ms = bin_seconds * 1000
    last_state = _latest_state(match_id, db)
    current_clock_ms = last_state.clock_ms if last_state else 0

    possession_rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_id)
        .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc(), PossessionSegment.id.asc())
        .all()
    )
    xg_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc(), Event.id.asc())
        .all()
    )
    attack_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "ATTACK_LANE")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc(), Event.id.asc())
        .all()
    )
    marker_rows = (
        db.query(MatchMarker)
        .filter(MatchMarker.match_id == match_id)
        .order_by(MatchMarker.clock_ms.asc(), MatchMarker.created_at.asc(), MatchMarker.id.asc())
        .all()
    )

    if single_period:
        marker_rows = []

    max_clock_ms = max(
        [
            current_clock_ms,
            *[seg.end_ms or current_clock_ms for seg in possession_rows],
            *[seg.start_ms for seg in possession_rows],
            *[row.clock_ms for row in xg_rows],
            *[row.clock_ms for row in attack_rows],
            *[row.clock_ms for row in marker_rows],
        ],
        default=0,
    )

    # Period start boundaries from markers, in chronological order:
    # 1H (0) → 2H (HALFTIME_START) → 3H (EXTRA_TIME_1_START) → 4H (EXTRA_TIME_2_START).
    def _marker_ms(marker_type: str) -> int | None:
        m = next((marker for marker in marker_rows if marker.marker_type == marker_type), None)
        return m.clock_ms if m else None

    period_boundaries = [
        (1, 0, None),
        (2, _marker_ms("HALFTIME_START"), "HT"),
        (3, _marker_ms("EXTRA_TIME_1_START"), "ET"),
        (4, _marker_ms("EXTRA_TIME_2_START"), "ET HT"),
    ]
    # Keep the first half plus any later period whose start marker exists and has activity.
    starts: list[tuple[int, int, str | None]] = [(1, 0, None)]
    for period_no, start_ms, label in period_boundaries[1:]:
        if start_ms is None:
            continue
        if start_ms < starts[-1][1]:
            continue
        if max_clock_ms <= start_ms:
            continue
        starts.append((period_no, int(start_ms), label))

    periods: list[dict] = []
    for idx, (period_no, start_ms, break_label) in enumerate(starts):
        end_ms = starts[idx + 1][1] if idx + 1 < len(starts) else max_clock_ms
        periods.append(
            {"period": period_no, "start_ms": start_ms, "end_ms": max(start_ms, end_ms), "break_label": break_label}
        )

    bins: list[dict] = []
    half_gap_ms = bin_size_ms
    chart_cursor_ms = 0
    ht_chart_ms: int | None = None
    breaks: list[dict] = []
    half_payloads: list[dict] = []

    for index, period in enumerate(periods):
        period_start_ms = period["start_ms"]
        period_end_ms = period["end_ms"]
        period_duration_ms = max(0, period_end_ms - period_start_ms)
        half_payloads.append({"period": period["period"], "duration_ms": period_duration_ms})
        if period_duration_ms <= 0:
            if index + 1 < len(periods):
                break_chart_ms = chart_cursor_ms + half_gap_ms // 2
                break_label = periods[index + 1].get("break_label") or "HT"
                breaks.append({"chart_ms": break_chart_ms, "label": break_label})
                if ht_chart_ms is None:
                    ht_chart_ms = break_chart_ms
                chart_cursor_ms += half_gap_ms
            continue

        rel_start_ms = 0
        while rel_start_ms < period_duration_ms:
            rel_end_ms = min(rel_start_ms + bin_size_ms, period_duration_ms)
            abs_start_ms = period_start_ms + rel_start_ms
            abs_end_ms = period_start_ms + rel_end_ms

            home_poss_ms = 0
            away_poss_ms = 0
            for seg in possession_rows:
                seg_end_ms = seg.end_ms if seg.end_ms is not None else current_clock_ms
                overlap = max(0, min(abs_end_ms, seg_end_ms) - max(abs_start_ms, seg.start_ms))
                if overlap <= 0:
                    continue
                if seg.team == "HOME":
                    home_poss_ms += overlap
                elif seg.team == "AWAY":
                    away_poss_ms += overlap

            home_xg = 0.0
            away_xg = 0.0
            for event in xg_rows:
                if abs_start_ms <= event.clock_ms < abs_end_ms:
                    dominance_xg = (event.xg or 0.0) * DOM_GOAL_XG_MULTIPLIER if event.is_goal else (event.xg or 0.0)
                    if event.team == "HOME":
                        home_xg += dominance_xg
                    elif event.team == "AWAY":
                        away_xg += dominance_xg

            home_attack_score = 0.0
            away_attack_score = 0.0
            for event in attack_rows:
                if abs_start_ms <= event.clock_ms < abs_end_ms:
                    if event.team == "HOME":
                        home_attack_score += 1.0
                    elif event.team == "AWAY":
                        away_attack_score += 1.0

            annotations: dict = {}
            home_goals = 0
            away_goals = 0
            for event in xg_rows:
                if event.is_goal and abs_start_ms <= event.clock_ms < abs_end_ms:
                    if event.team == "HOME":
                        home_goals += 1
                    elif event.team == "AWAY":
                        away_goals += 1
            if home_goals or away_goals:
                annotations["goal_summary"] = {
                    "home": home_goals,
                    "away": away_goals,
                    "total": home_goals + away_goals,
                }

            marker_labels = {
                "HALFTIME_START": "HT",
                "EXTRA_TIME_1_START": "ET",
                "EXTRA_TIME_2_START": "ET HT",
            }
            markers: list[str] = []
            for marker in marker_rows:
                if abs_start_ms <= marker.clock_ms < abs_end_ms and marker.marker_type in marker_labels:
                    markers.append(marker_labels[marker.marker_type])
            if markers:
                annotations["markers"] = markers

            chart_start_ms = chart_cursor_ms + rel_start_ms
            chart_end_ms = chart_cursor_ms + rel_end_ms
            payload = {
                "k": len(bins),
                "period": period["period"],
                "start_ms": abs_start_ms,
                "end_ms": abs_end_ms,
                "display_start_ms": rel_start_ms,
                "display_end_ms": rel_end_ms,
                "chart_start_ms": chart_start_ms,
                "chart_end_ms": chart_end_ms,
                "chart_midpoint_ms": chart_start_ms + ((chart_end_ms - chart_start_ms) // 2),
                "home_poss_ms": home_poss_ms,
                "away_poss_ms": away_poss_ms,
                "home_xg": home_xg,
                "away_xg": away_xg,
                "home_attack_score": home_attack_score,
                "away_attack_score": away_attack_score,
                "dominance": _compute_dominance_value(
                    home_poss_ms=home_poss_ms,
                    away_poss_ms=away_poss_ms,
                    home_xg=home_xg,
                    away_xg=away_xg,
                    home_attack_score=home_attack_score,
                    away_attack_score=away_attack_score,
                ),
            }
            if annotations:
                payload["annotations"] = annotations
            bins.append(payload)
            rel_start_ms = rel_end_ms

        chart_cursor_ms += period_duration_ms
        if index + 1 < len(periods):
            break_chart_ms = chart_cursor_ms + half_gap_ms // 2
            break_label = periods[index + 1].get("break_label") or "HT"
            breaks.append({"chart_ms": break_chart_ms, "label": break_label})
            if ht_chart_ms is None:
                ht_chart_ms = break_chart_ms
            chart_cursor_ms += half_gap_ms

    result = {
        "bin_seconds": bin_seconds,
        "split_halves": True,
        "half_gap_ms": half_gap_ms if len(periods) > 1 else 0,
        "halves": half_payloads,
        "breaks": breaks,
        "bins": bins,
    }
    if ht_chart_ms is not None:
        result["ht_chart_ms"] = ht_chart_ms
    return result


def _build_dominance(match_id: UUID, bin_seconds: int, db: Session, *, split_halves: bool = False) -> dict:
    if split_halves:
        return _build_split_halves_dominance(match_id, bin_seconds, db)
    if bin_seconds != 180:
        raise HTTPException(status_code=400, detail="Only 180-second bins are supported in MVP")
    attack_event_count = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "ATTACK_LANE")
        .count()
    )
    rows = (
        db.query(DominanceBin)
        .filter(DominanceBin.match_id == match_id)
        .order_by(DominanceBin.k)
        .all()
    )
    if attack_event_count > 0 and sum(r.home_attack_score + r.away_attack_score for r in rows) == 0:
        backfill_attack_scores(db, match_id)
        db.commit()
        rows = (
            db.query(DominanceBin)
            .filter(DominanceBin.match_id == match_id)
            .order_by(DominanceBin.k)
            .all()
        )
    goal_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG", Event.is_goal.is_(True))
        .order_by(Event.clock_ms.asc(), Event.created_at.asc(), Event.id.asc())
        .all()
    )
    marker_rows = (
        db.query(MatchMarker)
        .filter(MatchMarker.match_id == match_id)
        .order_by(MatchMarker.clock_ms.asc(), MatchMarker.created_at.asc(), MatchMarker.id.asc())
        .all()
    )
    annotations_by_k = _build_dominance_annotations(
        rows,
        goal_rows=goal_rows,
        marker_rows=marker_rows,
        bin_seconds=bin_seconds,
    )
    return {
        "bin_seconds": bin_seconds,
        "bins": [
            {
                "k": r.k,
                "start_ms": r.start_ms,
                "end_ms": r.end_ms,
                "home_poss_ms": r.home_poss_ms,
                "away_poss_ms": r.away_poss_ms,
                "home_xg": r.home_xg,
                "away_xg": r.away_xg,
                "home_attack_score": r.home_attack_score,
                "away_attack_score": r.away_attack_score,
                "dominance": r.dominance,
                **({"annotations": annotations_by_k[r.k]} if r.k in annotations_by_k else {}),
            }
            for r in rows
        ],
    }


def _build_partner_match_result(match_id: UUID, db: Session) -> dict:
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")

    last_state = _latest_state(match_id, db)
    aggregate_clock_ms = last_state.clock_ms if last_state else 0

    poss_rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_id)
        .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc())
        .all()
    )
    home_ms = 0
    away_ms = 0
    for seg in poss_rows:
        end_ms = seg.end_ms if seg.end_ms is not None else aggregate_clock_ms
        dur = max(0, end_ms - seg.start_ms)
        if seg.team == "HOME":
            home_ms += dur
        elif seg.team == "AWAY":
            away_ms += dur
    poss_total = home_ms + away_ms

    lane_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "ATTACK_LANE")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc())
        .all()
    )

    def _lane_payload(team: str) -> dict:
        match_aggregate_clock_ms = _normalize_match_clock_ms(aggregate_clock_ms, _clock_normalization_context(match_id, db))
        team_rows = [r for r in lane_rows if r.team == team]
        left = sum(1 for r in team_rows if r.lane == "LEFT")
        center = sum(1 for r in team_rows if r.lane == "CENTER")
        right = sum(1 for r in team_rows if r.lane == "RIGHT")
        total = left + center + right
        current_lane = team_rows[-1].lane if team_rows else None
        return {
            "match_name": match_obj.name,
            "match_id": str(match_obj.id),
            "aggregate_clock_ms": match_aggregate_clock_ms,
            "aggregate_clock": _fmt_clock_ms(match_aggregate_clock_ms),
            "raw_aggregate_clock_ms": aggregate_clock_ms,
            "raw_aggregate_clock": _fmt_clock_ms(aggregate_clock_ms),
            "team": team,
            "direction": current_lane,
            "direction_ratio": {
                "left_pct": (left / total * 100.0) if total else 0.0,
                "center_pct": (center / total * 100.0) if total else 0.0,
                "right_pct": (right / total * 100.0) if total else 0.0,
                "left_count": left,
                "center_count": center,
                "right_count": right,
                "total_count": total,
            },
        }

    xg_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG")
        .order_by(Event.clock_ms.asc(), Event.created_at.asc())
        .all()
    )

    dom_rows = (
        db.query(DominanceBin)
        .filter(DominanceBin.match_id == match_id)
        .order_by(DominanceBin.k.asc())
        .all()
    )
    marker_rows = (
        db.query(MatchMarker)
        .filter(MatchMarker.match_id == match_id)
        .order_by(MatchMarker.clock_ms.asc(), MatchMarker.created_at.asc(), MatchMarker.id.asc())
        .all()
    )
    goal_rows = [r for r in xg_rows if r.is_goal]
    annotations_by_k = _build_dominance_annotations(
        dom_rows,
        goal_rows=goal_rows,
        marker_rows=marker_rows,
        bin_seconds=180,
    )
    clock_context = _clock_normalization_context(match_id, db)
    match_aggregate_clock_ms = _normalize_match_clock_ms(aggregate_clock_ms, clock_context)

    return {
        "match_name": match_obj.name,
        "match_id": str(match_obj.id),
        "aggregate_clock_ms": match_aggregate_clock_ms,
        "aggregate_clock": _fmt_clock_ms(match_aggregate_clock_ms),
        "raw_aggregate_clock_ms": aggregate_clock_ms,
        "raw_aggregate_clock": _fmt_clock_ms(aggregate_clock_ms),
        "possession": {
            "match_name": match_obj.name,
            "match_id": str(match_obj.id),
            "aggregate_clock_ms": match_aggregate_clock_ms,
            "aggregate_clock": _fmt_clock_ms(match_aggregate_clock_ms),
            "raw_aggregate_clock_ms": aggregate_clock_ms,
            "raw_aggregate_clock": _fmt_clock_ms(aggregate_clock_ms),
            "home_pct": (home_ms / poss_total * 100.0) if poss_total else 0.0,
            "away_pct": (away_ms / poss_total * 100.0) if poss_total else 0.0,
        },
        "attack_direction": [
            _lane_payload("HOME"),
            _lane_payload("AWAY"),
        ],
        "xg": [
            {
                "match_name": match_obj.name,
                "match_id": str(match_obj.id),
                "aggregate_clock_ms": match_aggregate_clock_ms,
                "aggregate_clock": _fmt_clock_ms(match_aggregate_clock_ms),
                "raw_aggregate_clock_ms": aggregate_clock_ms,
                "raw_aggregate_clock": _fmt_clock_ms(aggregate_clock_ms),
                "event_clock_ms": _normalize_match_clock_ms(r.clock_ms, clock_context),
                "event_clock": _fmt_clock_ms(_normalize_match_clock_ms(r.clock_ms, clock_context)),
                "raw_event_clock_ms": r.clock_ms,
                "raw_event_clock": _fmt_clock_ms(r.clock_ms),
                "team": r.team,
                "xg": r.xg,
                "xgot": r.xgot,
                **_event_player_payload(r),
                "is_goal": r.is_goal,
                "is_own_goal": r.is_own_goal,
                "is_on_target": r.is_on_target,
                "shot_x": r.shot_x,
                "shot_y": r.shot_y,
                "goalmouth_x": r.goalmouth_x,
                "goalmouth_y": r.goalmouth_y,
                "is_header": r.is_header,
                "is_weak_foot": r.is_weak_foot,
                "under_pressure": r.under_pressure,
                "one_on_one": r.one_on_one,
                "shot_pace_band": r.shot_pace_band,
                "event_id": str(r.id),
                "created_at": r.created_at.isoformat(),
            }
            for r in xg_rows
        ],
        "match_dominance": {
            "match_name": match_obj.name,
            "match_id": str(match_obj.id),
            "aggregate_clock_ms": match_aggregate_clock_ms,
            "aggregate_clock": _fmt_clock_ms(match_aggregate_clock_ms),
            "raw_aggregate_clock_ms": aggregate_clock_ms,
            "raw_aggregate_clock": _fmt_clock_ms(aggregate_clock_ms),
            "bin_seconds": 180,
            "items": [
                {
                    "base_time_ms": r.start_ms,
                    "base_time": _fmt_clock_ms(r.start_ms),
                    "dominance": r.dominance,
                    **({"annotations": annotations_by_k[r.k]} if r.k in annotations_by_k else {}),
                }
                for r in dom_rows
            ],
        },
    }


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(raw)
    except ValueError as ex:
        raise HTTPException(status_code=400, detail="Invalid 'since' ISO datetime") from ex


def _as_naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _fmt_clock_ms(ms: int) -> str:
    s = max(0, ms // 1000)
    hh = s // 3600
    mm = (s % 3600) // 60
    ss = s % 60
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


def _period_start_marker_ms(match_id: UUID, db: Session, marker_type: str) -> int | None:
    marker = (
        db.query(MatchMarker)
        .filter(MatchMarker.match_id == match_id, MatchMarker.marker_type == marker_type)
        .order_by(MatchMarker.clock_ms.asc(), MatchMarker.created_at.asc(), MatchMarker.id.asc())
        .first()
    )
    return marker.clock_ms if marker else None


def _clock_normalization_context(match_id: UUID, db: Session) -> dict:
    match_obj = db.get(Match, match_id)
    base_first_half = int(match_obj.first_half_minutes if match_obj else 45) * 60_000
    base_second_half = int(match_obj.second_half_minutes if match_obj else 45) * 60_000
    extra_first_half = int(getattr(match_obj, "extra_first_half_minutes", None) or 15) * 60_000
    extra_second_half = int(getattr(match_obj, "extra_second_half_minutes", None) or 15) * 60_000
    return {
        "first_half_ms": base_first_half,
        "second_half_ms": base_second_half,
        "extra_first_half_ms": extra_first_half,
        "extra_second_half_ms": extra_second_half,
        "halftime_start_ms": _period_start_marker_ms(match_id, db, "HALFTIME_START"),
        "extra_time_1_start_ms": _period_start_marker_ms(match_id, db, "EXTRA_TIME_1_START"),
        "extra_time_2_start_ms": _period_start_marker_ms(match_id, db, "EXTRA_TIME_2_START"),
    }


def _normalize_match_clock_ms(clock_ms: int, context: dict) -> int:
    raw_ms = max(0, int(clock_ms or 0))
    first_half_ms = int(context.get("first_half_ms") or 45 * 60_000)
    second_half_ms = int(context.get("second_half_ms") or 45 * 60_000)
    extra_first_half_ms = int(context.get("extra_first_half_ms") or 15 * 60_000)
    extra_second_half_ms = int(context.get("extra_second_half_ms") or 15 * 60_000)
    halftime_start_ms = context.get("halftime_start_ms")
    et1_start_ms = context.get("extra_time_1_start_ms")
    et2_start_ms = context.get("extra_time_2_start_ms")

    # Display base (match-clock offset) at the kickoff of each period.
    base_p2 = first_half_ms
    base_p3 = first_half_ms + second_half_ms
    base_p4 = first_half_ms + second_half_ms + extra_first_half_ms

    if et2_start_ms is not None and raw_ms >= int(et2_start_ms):
        normalized = base_p4 + max(0, raw_ms - int(et2_start_ms))
    elif et1_start_ms is not None and raw_ms >= int(et1_start_ms):
        normalized = base_p3 + max(0, raw_ms - int(et1_start_ms))
    elif halftime_start_ms is not None and raw_ms >= int(halftime_start_ms):
        normalized = base_p2 + max(0, raw_ms - int(halftime_start_ms))
    else:
        normalized = raw_ms

    has_extra_time = et1_start_ms is not None or et2_start_ms is not None
    ceiling = first_half_ms + second_half_ms
    if has_extra_time:
        ceiling += extra_first_half_ms + extra_second_half_ms
    return min(normalized, ceiling)


def _event_player_payload(event: Event) -> dict:
    player_number = (event.player_number or "").strip()
    player_name = (event.player_name or "").strip()
    return {
        "team_side": "H" if event.team == "HOME" else "A" if event.team == "AWAY" else event.team,
        "player_number": player_number or None,
        "player_name": player_name or None,
    }


def _parse_lineup_pdf(file_bytes: bytes, *, first_team_side: str = "AUTO", expected_teams: dict | None = None) -> dict:
    try:
        return parse_lineup_pdf(file_bytes, first_team_side=first_team_side, expected_teams=expected_teams)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _empty_lineup(source: str = "manual") -> dict:
    return {
        "source": source,
        "teams": {
            "HOME": [],
            "AWAY": [],
        },
    }


def _normalize_lineup_player(number: str, name: str, position: str | None = None) -> dict:
    normalized_number = re.sub(r"\D", "", number or "")
    normalized_name = re.sub(r"\s+", " ", name or "").strip()
    normalized_position = (position or "").strip().upper()
    if not normalized_number:
        raise HTTPException(status_code=400, detail="Player number is required")
    if int(normalized_number) < 0:
        raise HTTPException(status_code=400, detail="Invalid player number")
    if not normalized_name:
        raise HTTPException(status_code=400, detail="Player name is required")
    if normalized_position not in {"GK", "DF", "MF", "FW"}:
        normalized_position = ""
    player = {
        "number": normalized_number,
        "name": normalized_name,
        "label": f"No.{normalized_number} {normalized_name}",
    }
    if normalized_position:
        player["position"] = normalized_position
    return player


def _lineup_sort_key(player: dict) -> tuple[int, str]:
    number = re.sub(r"\D", "", str(player.get("number") or ""))
    return (int(number) if number else 999, str(player.get("name") or ""))


def _upsert_manual_lineup_player(match_obj: Match, body: LineupManualPlayerRequest) -> dict:
    metadata = dict(match_obj.metadata_json or {})
    lineup = dict(metadata.get("lineups") or _empty_lineup())
    teams = dict(lineup.get("teams") or {})
    for side in ("HOME", "AWAY"):
        teams[side] = list(teams.get(side) or [])

    player = _normalize_lineup_player(body.number, body.name, body.position)
    side_players = [item for item in teams[body.side] if str(item.get("number") or "") != player["number"]]
    side_players.append(player)
    teams[body.side] = sorted(side_players, key=_lineup_sort_key)
    lineup["teams"] = teams
    if lineup.get("source") not in {"match_record_pdf", "manual", "manual_or_pdf"}:
        lineup["source"] = "manual"
    elif lineup.get("source") == "match_record_pdf":
        lineup["source"] = "manual_or_pdf"
    metadata["lineups"] = lineup
    metadata["lineup_manual_updated_at"] = datetime.utcnow().isoformat()
    match_obj.metadata_json = metadata
    return lineup


def _delete_manual_lineup_player(match_obj: Match, body: LineupManualPlayerDeleteRequest) -> dict:
    metadata = dict(match_obj.metadata_json or {})
    lineup = dict(metadata.get("lineups") or _empty_lineup())
    teams = dict(lineup.get("teams") or {})
    for side in ("HOME", "AWAY"):
        teams[side] = list(teams.get(side) or [])

    normalized_number = re.sub(r"\D", "", body.number or "")
    if not normalized_number:
        raise HTTPException(status_code=400, detail="Player number is required")
    teams[body.side] = [item for item in teams[body.side] if str(item.get("number") or "") != normalized_number]
    lineup["teams"] = teams
    metadata["lineups"] = lineup
    metadata["lineup_manual_updated_at"] = datetime.utcnow().isoformat()
    match_obj.metadata_json = metadata
    return lineup


def _swap_lineup_sides(match_obj: Match) -> dict:
    metadata = dict(match_obj.metadata_json or {})
    lineup = dict(metadata.get("lineups") or _empty_lineup())
    teams = dict(lineup.get("teams") or {})
    home_players = list(teams.get("HOME") or [])
    away_players = list(teams.get("AWAY") or [])
    if not home_players and not away_players:
        raise HTTPException(status_code=400, detail="No lineup players to swap")

    teams["HOME"] = sorted(away_players, key=_lineup_sort_key)
    teams["AWAY"] = sorted(home_players, key=_lineup_sort_key)
    lineup["teams"] = teams
    lineup["detected_by"] = "manual"
    for key in ("team_names", "uniforms"):
        if isinstance(lineup.get(key), dict):
            values = lineup[key]
            lineup[key] = {"HOME": values.get("AWAY"), "AWAY": values.get("HOME")}
    if isinstance(metadata.get("lineup_team_info"), dict):
        info = metadata["lineup_team_info"]
        metadata["lineup_team_info"] = {"HOME": info.get("AWAY"), "AWAY": info.get("HOME")}
    first_side = str(lineup.get("first_team_side") or "").upper()
    if first_side in {"HOME", "AWAY"}:
        lineup["first_team_side"] = "AWAY" if first_side == "HOME" else "HOME"
    metadata["lineups"] = lineup
    metadata["lineup_manual_updated_at"] = datetime.utcnow().isoformat()
    match_obj.metadata_json = metadata
    return lineup


def _accumulate_possession_ms(poss_rows: list[PossessionSegment], current_clock_ms: int) -> tuple[int, int]:
    home_ms = 0
    away_ms = 0
    ordered_rows = sorted(poss_rows, key=lambda seg: (seg.start_ms, seg.created_at, seg.id))

    for idx, seg in enumerate(ordered_rows):
        end_ms = seg.end_ms if seg.end_ms is not None else current_clock_ms
        if idx + 1 < len(ordered_rows):
            end_ms = min(end_ms, ordered_rows[idx + 1].start_ms)
        dur = max(0, end_ms - seg.start_ms)
        if seg.team == "HOME":
            home_ms += dur
        elif seg.team == "AWAY":
            away_ms += dur

    return home_ms, away_ms


def _normalize_stale_open_possession_segments(match_id: UUID, db: Session) -> None:
    poss_rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_id)
        .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc(), PossessionSegment.id.asc())
        .all()
    )

    for idx, seg in enumerate(poss_rows[:-1]):
        if seg.end_ms is not None:
            continue
        next_start_ms = poss_rows[idx + 1].start_ms
        if next_start_ms < seg.start_ms:
            continue
        seg.end_ms = next_start_ms
        apply_possession_segment(db, match_id, seg.team, seg.start_ms, seg.end_ms)


def _csv_safe(value: object | None) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


def _build_match_export_csv(match_id: UUID, db: Session) -> tuple[str, str]:
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")

    last_state = _latest_state(match_id, db)
    current_clock_ms = last_state.clock_ms if last_state else 0
    exported_at = datetime.utcnow().isoformat()

    event_rows = (
        db.query(Event)
        .filter(Event.match_id == match_id)
        .order_by(Event.clock_ms.asc(), Event.created_at.asc(), Event.id.asc())
        .all()
    )
    possession_rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_id)
        .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc(), PossessionSegment.id.asc())
        .all()
    )
    dominance_rows = (
        db.query(DominanceBin)
        .filter(DominanceBin.match_id == match_id)
        .order_by(DominanceBin.k.asc())
        .all()
    )

    headers = [
        "record_type",
        "match_id",
        "match_name",
        "exported_at",
        "match_created_at",
        "operator_id",
        "current_clock_ms",
        "current_clock_label",
        "event_id",
        "event_type",
        "event_created_at",
        "event_clock_ms",
        "event_clock_label",
        "team",
        "team_side",
        "player_number",
        "player_name",
        "lane",
        "xg",
        "xgot",
        "is_goal",
        "is_on_target",
        "shot_x",
        "shot_y",
        "goalmouth_x",
        "goalmouth_y",
        "is_header",
        "is_weak_foot",
        "under_pressure",
        "one_on_one",
        "shot_pace_band",
        "segment_id",
        "segment_start_ms",
        "segment_start_label",
        "segment_end_ms",
        "segment_end_label",
        "segment_duration_ms",
        "bin_k",
        "bin_start_ms",
        "bin_start_label",
        "bin_end_ms",
        "bin_end_label",
        "home_poss_ms",
        "away_poss_ms",
        "home_xg",
        "away_xg",
        "dominance",
    ]

    base_row = {
        "match_id": str(match_obj.id),
        "match_name": match_obj.name,
        "exported_at": exported_at,
        "match_created_at": match_obj.created_at.isoformat(),
        "operator_id": match_obj.operator_id or "",
        "current_clock_ms": current_clock_ms,
        "current_clock_label": _fmt_clock_ms(current_clock_ms),
    }

    records: list[dict[str, object | None]] = [
        {
            **base_row,
            "record_type": "MATCH_META",
        }
    ]

    for event in event_rows:
        records.append(
            {
                **base_row,
                "record_type": "XG_EVENT" if event.type == "XG" else "ATTACK_LANE_EVENT",
                "event_id": str(event.id),
                "event_type": event.type,
                "event_created_at": event.created_at.isoformat(),
                "event_clock_ms": event.clock_ms,
                "event_clock_label": _fmt_clock_ms(event.clock_ms),
                "team": event.team,
                "lane": event.lane,
                "xg": event.xg,
                "xgot": event.xgot,
                "team_side": "H" if event.team == "HOME" else "A" if event.team == "AWAY" else event.team,
                "player_number": event.player_number or "",
                "player_name": event.player_name or "",
                "is_goal": event.is_goal,
                "is_on_target": event.is_on_target,
                "shot_x": event.shot_x,
                "shot_y": event.shot_y,
                "goalmouth_x": event.goalmouth_x,
                "goalmouth_y": event.goalmouth_y,
                "is_header": event.is_header,
                "is_weak_foot": event.is_weak_foot,
                "under_pressure": event.under_pressure,
                "one_on_one": event.one_on_one,
                "shot_pace_band": event.shot_pace_band,
            }
        )

    for segment in possession_rows:
        segment_end_ms = segment.end_ms if segment.end_ms is not None else current_clock_ms
        records.append(
            {
                **base_row,
                "record_type": "POSSESSION_SEGMENT",
                "segment_id": str(segment.id),
                "team": segment.team,
                "segment_start_ms": segment.start_ms,
                "segment_start_label": _fmt_clock_ms(segment.start_ms),
                "segment_end_ms": segment_end_ms,
                "segment_end_label": _fmt_clock_ms(segment_end_ms),
                "segment_duration_ms": max(0, segment_end_ms - segment.start_ms),
            }
        )

    for bin_row in dominance_rows:
        records.append(
            {
                **base_row,
                "record_type": "DOMINANCE_BIN",
                "bin_k": bin_row.k,
                "bin_start_ms": bin_row.start_ms,
                "bin_start_label": _fmt_clock_ms(bin_row.start_ms),
                "bin_end_ms": bin_row.end_ms,
                "bin_end_label": _fmt_clock_ms(bin_row.end_ms),
                "home_poss_ms": bin_row.home_poss_ms,
                "away_poss_ms": bin_row.away_poss_ms,
                "home_xg": bin_row.home_xg,
                "away_xg": bin_row.away_xg,
                "dominance": bin_row.dominance,
            }
        )

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=headers, extrasaction="ignore")
    writer.writeheader()
    for record in records:
        writer.writerow({key: _csv_safe(record.get(key)) for key in headers})

    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"match_export_{match_obj.id}_{timestamp}.csv"
    return output.getvalue(), filename


def _require_partner_auth(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    required = os.getenv("PARTNER_API_KEY", "").strip()
    if not required:
        return
    if x_api_key != required:
        raise HTTPException(status_code=401, detail="Invalid API key")


@app.get("/health")
def health() -> dict:
    from .outbox_delivery import HEALTH
    return {"ok": True, "time": datetime.utcnow().isoformat(), "workers": {"outbox": {
        **HEALTH, "task_alive": bool(worker_task and not worker_task.done()),
    }}}


@app.post("/api/xg/estimate")
def estimate_xg(body: XGEstimateRequest):
    return _estimate_xg(
        body.team,
        body.attack_lr,
        body.start_x,
        body.start_y,
        body.is_header,
        body.is_weak_foot,
    )


@app.post("/api/xgot/estimate")
def estimate_xgot(body: XGOTEstimateRequest):
    return _estimate_xgot(
        body.xg,
        is_on_target=body.is_on_target,
        goalmouth_x=body.goalmouth_x,
        goalmouth_y=body.goalmouth_y,
        is_goal=body.is_goal,
        is_header=body.is_header,
        is_weak_foot=body.is_weak_foot,
        under_pressure=body.under_pressure,
        one_on_one=body.one_on_one,
        shot_pace_band=body.shot_pace_band,
    )


def _normalize_fpa_model_room_slot(slot: str) -> str:
    normalized = (slot or "").strip().lower().replace("-", "_")
    if normalized == "pitchcontrol":
        normalized = "pitch_control"
    if normalized not in FPA_MODEL_ROOM_SLOTS:
        raise HTTPException(status_code=404, detail="Unknown FPA model slot")
    return normalized


def _fpa_model_room_index_path(slot: str) -> Path:
    return FPA_MODEL_ROOM_DIR / slot / "index.json"


def _safe_fpa_model_filename(filename: str | None) -> str:
    raw_name = Path(filename or "model.bin").name
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_name).strip("._")
    return safe_name or "model.bin"


def _read_fpa_model_room_slot(slot: str) -> dict[str, Any]:
    slot = _normalize_fpa_model_room_slot(slot)
    index_path = _fpa_model_room_index_path(slot)
    slot_config = FPA_MODEL_ROOM_SLOTS[slot]
    payload = {
        "key": slot,
        "label": slot_config["label"],
        "description": slot_config["description"],
        "active_model_id": None,
        "models": [],
    }
    if not index_path.exists():
        return payload
    try:
        stored = json.loads(index_path.read_text(encoding="utf-8"))
    except Exception:
        return payload
    models = stored.get("models") if isinstance(stored, dict) else []
    payload["active_model_id"] = stored.get("active_model_id") if isinstance(stored, dict) else None
    payload["models"] = models if isinstance(models, list) else []
    return payload


def _write_fpa_model_room_slot(slot: str, payload: dict[str, Any]) -> None:
    slot = _normalize_fpa_model_room_slot(slot)
    index_path = _fpa_model_room_index_path(slot)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _fpa_model_room_histogram(values: list[float], bin_count: int = 10) -> list[dict[str, float | int]]:
    if not values:
        return []
    min_value = min(values)
    max_value = max(values)
    if min_value == max_value:
        return [{"start": round(min_value, 4), "end": round(max_value, 4), "count": len(values)}]

    width = (max_value - min_value) / bin_count
    buckets = [0 for _ in range(bin_count)]
    for value in values:
        index = min(bin_count - 1, max(0, int((value - min_value) / width)))
        buckets[index] += 1
    return [
        {
            "start": round(min_value + width * index, 4),
            "end": round(min_value + width * (index + 1), 4),
            "count": count,
        }
        for index, count in enumerate(buckets)
    ]


def _fpa_model_room_quantile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    index = int(round((len(sorted_values) - 1) * q))
    return round(sorted_values[index], 4)


def _fpa_model_room_stats(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "min": None, "max": None, "mean": None, "p10": None, "p50": None, "p90": None}
    sorted_values = sorted(values)
    return {
        "count": len(values),
        "min": round(sorted_values[0], 4),
        "max": round(sorted_values[-1], 4),
        "mean": round(sum(sorted_values) / len(sorted_values), 4),
        "p10": _fpa_model_room_quantile(sorted_values, 0.1),
        "p50": _fpa_model_room_quantile(sorted_values, 0.5),
        "p90": _fpa_model_room_quantile(sorted_values, 0.9),
    }


def _fpa_model_room_dataframe(file_bytes: bytes, filename: str) -> pd.DataFrame | None:
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(io.BytesIO(file_bytes))
    if suffix in {".xlsx", ".xls"}:
        return pd.read_excel(io.BytesIO(file_bytes))
    if suffix == ".json":
        data = json.loads(file_bytes.decode("utf-8"))
        if isinstance(data, dict):
            rows = data.get("points") or data.get("rows") or data.get("data") or data.get("values")
            if rows is None:
                rows = [data]
        else:
            rows = data
        return pd.DataFrame(rows)
    return None


def _find_fpa_model_value_column(df: pd.DataFrame, slot: str, excluded_columns: set[Any]) -> Any | None:
    lower_to_column = {str(column).strip().lower(): column for column in df.columns}
    preferred_columns = {
        "xg": ["xg", "xg_value", "expected_goals", "probability", "value", "score"],
        "xgot": ["xgot", "xgot_value", "expected_goals_on_target", "probability", "value", "score"],
        "epv": ["epv", "epv_delta", "epv_value", "value_delta", "value", "score"],
        "pitch_control": ["pitch_control", "pitchcontrol", "pc", "pc_delta", "control", "value", "score"],
        "xfp_weights": ["xfp_weight", "xfp_weights", "weight", "weights", "coefficient", "coef", "value", "score"],
    }.get(slot, ["value", "score"])
    for candidate in preferred_columns:
        if candidate in lower_to_column and lower_to_column[candidate] not in excluded_columns:
            return lower_to_column[candidate]

    for column in df.columns:
        if column in excluded_columns:
            continue
        numeric = pd.to_numeric(df[column], errors="coerce")
        if int(numeric.notna().sum()) > 0:
            return column
    return None


def _find_fpa_model_coord_columns(df: pd.DataFrame) -> tuple[Any | None, Any | None]:
    lower_to_column = {str(column).strip().lower(): column for column in df.columns}
    pairs = [
        ("meter_x", "meter_y"),
        ("start_x", "start_y"),
        ("startx", "starty"),
        ("x_start", "y_start"),
        ("event_x", "event_y"),
        ("shot_x", "shot_y"),
        ("loc_x", "loc_y"),
        ("x", "y"),
    ]
    for x_key, y_key in pairs:
        if x_key in lower_to_column and y_key in lower_to_column:
            return lower_to_column[x_key], lower_to_column[y_key]
    return None, None


def _find_fpa_model_goalmouth_columns(df: pd.DataFrame) -> tuple[Any | None, Any | None]:
    lower_to_column = {str(column).strip().lower(): column for column in df.columns}
    pairs = [
        ("goalmouth_x", "goalmouth_y"),
        ("goalmouth_x", "goalmouth_z"),
        ("goal_x", "goal_y"),
        ("goal_x", "goal_z"),
        ("goal_width_x", "goal_height_z"),
        ("ball_final_x", "ball_final_y"),
        ("ball_final_x", "ball_final_z"),
        ("final_x", "final_y"),
        ("final_x", "final_z"),
        ("x", "z"),
    ]
    for x_key, y_key in pairs:
        if x_key in lower_to_column and y_key in lower_to_column:
            return lower_to_column[x_key], lower_to_column[y_key]
    return None, None


def _normalize_fpa_model_point(x_value: float, y_value: float, max_x: float, max_y: float) -> tuple[float, float]:
    x = x_value
    y = y_value
    if max_x <= 1.5 and max_y <= 1.5:
        x *= 105
        y *= 68
    elif max_x <= 100.5 and max_y <= 100.5:
        x = x / 100 * 105
        y = y / 100 * 68
    return max(0.0, min(105.0, x)), max(0.0, min(68.0, y))


def _normalize_fpa_goalmouth_point(x_value: float, y_value: float) -> tuple[float, float]:
    x = x_value
    y = y_value
    if 30.0 <= x <= 38.0:
        x = (x - 30.34) / 7.32
    elif x > 2.5:
        x = x / 7.32 if x <= 7.5 else x / 100.0
    if y > 2.5:
        y = y / 100.0
    elif y > 1.5:
        y = y / 2.44
    return max(0.0, min(1.0, x)), max(0.0, min(1.0, y))


def _extract_fpa_goalmouth_points_from_df(
    df: pd.DataFrame,
    slot: str,
    value_column: Any | None,
) -> list[dict[str, float]]:
    if slot != "xgot" or value_column is None:
        return []
    x_column, y_column = _find_fpa_model_goalmouth_columns(df)
    if x_column is None or y_column is None:
        return []
    x_series = pd.to_numeric(df[x_column], errors="coerce")
    y_series = pd.to_numeric(df[y_column], errors="coerce")
    value_series = pd.to_numeric(df[value_column], errors="coerce")
    points: list[dict[str, float]] = []
    for x_value, y_value, model_value in zip(x_series.tolist(), y_series.tolist(), value_series.tolist()):
        x_number = _finite_float(x_value)
        y_number = _finite_float(y_value)
        value_number = _finite_float(model_value)
        if x_number is None or y_number is None or value_number is None:
            continue
        point_x, point_y = _normalize_fpa_goalmouth_point(x_number, y_number)
        points.append({"x": round(point_x, 4), "y": round(point_y, 4), "value": round(value_number, 4)})
        if len(points) >= 3000:
            break
    return points


def _record_float(record: dict[str, Any], keys: list[str]) -> float | None:
    lower_record = {str(key).strip().lower(): value for key, value in record.items()}
    for key in keys:
        value = lower_record.get(key)
        number = _finite_float(value)
        if number is not None:
            return number
    return None


def _record_text(record: dict[str, Any], keys: list[str]) -> str | None:
    lower_record = {str(key).strip().lower(): value for key, value in record.items()}
    for key in keys:
        value = lower_record.get(key)
        if value is None:
            continue
        text_value = str(value).strip()
        if text_value and text_value.lower() != "nan":
            return text_value
    return None


def _extract_fpa_matrix_cells_from_df(df: pd.DataFrame, slot: str, value_column: Any | None) -> list[dict[str, Any]]:
    if slot != "xfp_weights" or value_column is None:
        return []
    cells: list[dict[str, Any]] = []
    for record in df.to_dict(orient="records"):
        row_label = _record_text(record, ["role_name", "role", "axis_name", "position_group"])
        column_label = _record_text(record, ["action_id", "action_code", "action_key", "action", "metric"])
        value_number = _record_float(record, [str(value_column), "value", "weight", "score", "coefficient", "coef"])
        if row_label is None or column_label is None or value_number is None:
            continue
        cells.append(
            {
                "row": row_label,
                "column": column_label,
                "value": round(value_number, 4),
                "row_group": _record_text(record, ["role_group", "position_group", "role_family"]) or "",
                "detail": _record_text(record, ["action_key", "legacy_action_code", "action_code", "role_family"]) or "",
            }
        )
        if len(cells) >= 1600:
            break
    return cells


def _extract_fpa_goalmouth_points_from_json_payload(payload: Any, slot: str) -> list[dict[str, float]]:
    if slot != "xgot" or not isinstance(payload, dict):
        return []
    rows = payload.get("goalmouth_points") or payload.get("goalmap_points") or payload.get("goal_mouth_points")
    if not isinstance(rows, list):
        return []
    points: list[dict[str, float]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        x_number = _record_float(row, ["x", "goalmouth_x", "goal_x", "goal_width_x", "ball_final_x", "final_x"])
        y_number = _record_float(row, ["y", "z", "goalmouth_y", "goalmouth_z", "goal_y", "goal_z", "goal_height_z", "ball_final_y", "ball_final_z", "final_y", "final_z"])
        value_number = _record_float(row, ["value", "xgot", "xgot_value", "score"])
        if x_number is None or y_number is None or value_number is None:
            continue
        point_x, point_y = _normalize_fpa_goalmouth_point(x_number, y_number)
        points.append({"x": round(point_x, 4), "y": round(point_y, 4), "value": round(value_number, 4)})
        if len(points) >= 3000:
            break
    return points


def _extract_fpa_model_distribution(file_bytes: bytes, filename: str, slot: str) -> dict[str, Any]:
    suffix = Path(filename).suffix.lower()
    if suffix not in {".csv", ".json", ".xlsx", ".xls"}:
        return {
            "parse_status": "unsupported_preview",
            "message": "Preview supports CSV, JSON, and Excel tables. Binary model files are stored without distribution parsing.",
            "stats": _fpa_model_room_stats([]),
            "histogram": [],
            "points": [],
            "goalmouth_points": [],
            "matrix_cells": [],
        }

    json_payload: Any = None
    try:
        if suffix == ".json":
            json_payload = json.loads(file_bytes.decode("utf-8"))
        df = _fpa_model_room_dataframe(file_bytes, filename)
    except Exception as ex:
        return {
            "parse_status": "parse_failed",
            "message": str(ex),
            "stats": _fpa_model_room_stats([]),
            "histogram": [],
            "points": [],
            "goalmouth_points": [],
            "matrix_cells": [],
        }
    goalmouth_points = _extract_fpa_goalmouth_points_from_json_payload(json_payload, slot)
    if df is None or df.empty:
        goalmouth_values = [point["value"] for point in goalmouth_points]
        return {
            "parse_status": "ok" if goalmouth_points else "empty",
            "message": "" if goalmouth_points else "No rows found in uploaded model table.",
            "stats": _fpa_model_room_stats(goalmouth_values),
            "histogram": _fpa_model_room_histogram(goalmouth_values),
            "points": [],
            "goalmouth_points": goalmouth_points,
            "matrix_cells": [],
        }

    x_column, y_column = _find_fpa_model_coord_columns(df)
    excluded = {column for column in [x_column, y_column] if column is not None}
    value_column = _find_fpa_model_value_column(df, slot, excluded)
    if value_column is None:
        goalmouth_values = [point["value"] for point in goalmouth_points]
        if goalmouth_points:
            return {
                "parse_status": "ok",
                "value_column": "goalmouth_points.value",
                "x_column": None,
                "y_column": None,
                "stats": _fpa_model_room_stats(goalmouth_values),
                "histogram": _fpa_model_room_histogram(goalmouth_values),
                "points": [],
                "goalmouth_points": goalmouth_points,
                "matrix_cells": [],
            }
        return {
            "parse_status": "no_numeric_value",
            "message": "No numeric value column was found for preview.",
            "stats": _fpa_model_room_stats([]),
            "histogram": [],
            "points": [],
            "goalmouth_points": [],
            "matrix_cells": [],
        }

    value_series = pd.to_numeric(df[value_column], errors="coerce")
    values = [_finite_float(value) for value in value_series.tolist()]
    clean_values = [value for value in values if value is not None]
    points: list[dict[str, float]] = []
    matrix_cells = _extract_fpa_matrix_cells_from_df(df, slot, value_column)

    if x_column is not None and y_column is not None:
        x_series = pd.to_numeric(df[x_column], errors="coerce")
        y_series = pd.to_numeric(df[y_column], errors="coerce")
        clean_x = [value for value in (_finite_float(value) for value in x_series.tolist()) if value is not None]
        clean_y = [value for value in (_finite_float(value) for value in y_series.tolist()) if value is not None]
        max_x = max(clean_x) if clean_x else 105.0
        max_y = max(clean_y) if clean_y else 68.0
        for x_value, y_value, model_value in zip(x_series.tolist(), y_series.tolist(), values):
            x_number = _finite_float(x_value)
            y_number = _finite_float(y_value)
            if x_number is None or y_number is None or model_value is None:
                continue
            point_x, point_y = _normalize_fpa_model_point(x_number, y_number, max_x, max_y)
            points.append({"x": round(point_x, 3), "y": round(point_y, 3), "value": round(model_value, 4)})
            if len(points) >= 3000:
                break
    if not goalmouth_points:
        goalmouth_points = _extract_fpa_goalmouth_points_from_df(df, slot, value_column)

    return {
        "parse_status": "ok",
        "value_column": str(value_column),
        "x_column": str(x_column) if x_column is not None else None,
        "y_column": str(y_column) if y_column is not None else None,
        "stats": _fpa_model_room_stats(clean_values),
        "histogram": _fpa_model_room_histogram(clean_values),
        "points": points,
        "goalmouth_points": goalmouth_points,
        "matrix_cells": matrix_cells,
    }


def _store_fpa_model_room_model(
    *,
    slot: str,
    file_bytes: bytes,
    filename: str,
    label: str,
    notes: str = "",
    activate: bool = True,
    reuse_existing: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    slot = _normalize_fpa_model_room_slot(slot)
    safe_filename = _safe_fpa_model_filename(filename)
    file_sha256 = hashlib.sha256(file_bytes).hexdigest()
    payload = _read_fpa_model_room_slot(slot)

    if reuse_existing:
        for existing_model in payload.get("models", []):
            if existing_model.get("filename") != safe_filename:
                continue
            existing_hash = existing_model.get("file_sha256")
            if not existing_hash:
                existing_id = str(existing_model.get("id") or "")
                existing_path = FPA_MODEL_ROOM_DIR / slot / existing_id / safe_filename
                if existing_path.is_file():
                    existing_hash = hashlib.sha256(existing_path.read_bytes()).hexdigest()
                    existing_model["file_sha256"] = existing_hash
            if existing_hash == file_sha256:
                if activate:
                    payload["active_model_id"] = existing_model.get("id")
                _write_fpa_model_room_slot(slot, payload)
                return payload, existing_model

    model_id = uuid.uuid4().hex[:12]
    model_dir = FPA_MODEL_ROOM_DIR / slot / model_id
    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / safe_filename
    model_path.write_bytes(file_bytes)

    distribution = _extract_fpa_model_distribution(file_bytes, safe_filename, slot)
    uploaded_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    model = {
        "id": model_id,
        "slot": slot,
        "label": label.strip() or Path(safe_filename).stem,
        "filename": safe_filename,
        "file_size": len(file_bytes),
        "file_sha256": file_sha256,
        "uploaded_at": uploaded_at,
        "notes": notes.strip(),
        "distribution": distribution,
    }

    payload["models"] = [model, *payload.get("models", [])]
    if activate:
        payload["active_model_id"] = model_id
    _write_fpa_model_room_slot(slot, payload)
    return payload, model


def _list_fpa_model_room() -> dict[str, Any]:
    return {"slots": [_read_fpa_model_room_slot(slot) for slot in FPA_MODEL_ROOM_SLOTS.keys()]}


def _read_fpa_model_room_seed_artifacts() -> dict[str, dict[str, Any]]:
    seed_dir = FPA_MODEL_ROOM_DIR / "_baseline_seed"
    artifacts: dict[str, dict[str, Any]] = {}
    for slot, (filename, label, notes) in FPA_MODEL_ROOM_BASELINE_SEED_FILES.items():
        seed_path = seed_dir / filename
        source_filename = filename
        if slot == "xfp_weights" and not seed_path.is_file():
            legacy_path = seed_dir / "fineplay_xfp_weights_v0_2_config_pack.json"
            if legacy_path.is_file():
                seed_path = legacy_path
                source_filename = filename
        if not seed_path.is_file():
            return {}
        file_bytes = seed_path.read_bytes()
        if slot == "xfp_weights":
            try:
                seed_payload = json.loads(file_bytes.decode("utf-8"))
                file_bytes = json.dumps(
                    canonicalize_xfp_weights_payload(seed_payload),
                    ensure_ascii=False,
                    indent=2,
                ).encode("utf-8")
            except Exception:
                pass
        artifacts[slot] = {
            "filename": source_filename,
            "label": label,
            "notes": notes,
            "file_bytes": file_bytes,
        }
    return artifacts


@app.get("/api/fpa/model-room")
def get_fpa_model_room(_user: User = Depends(_require_session_user)):
    return _list_fpa_model_room()


@app.post("/api/fpa/model-room/bootstrap")
def bootstrap_fpa_model_room(_user: User = Depends(_require_session_user)):
    try:
        artifacts = _read_fpa_model_room_seed_artifacts() or build_fpa_model_room_baseline_artifacts()
    except Exception as ex:
        raise HTTPException(status_code=500, detail=f"Failed to build baseline models: {ex}") from ex

    models: list[dict[str, Any]] = []
    for slot, artifact in artifacts.items():
        _payload, model = _store_fpa_model_room_model(
            slot=slot,
            file_bytes=artifact["file_bytes"],
            filename=artifact["filename"],
            label=artifact["label"],
            notes=artifact.get("notes", ""),
            activate=True,
            reuse_existing=True,
        )
        models.append(model)
    return {"models": models, **_list_fpa_model_room()}


@app.get("/api/fpa/model-room/{slot}/download/{model_id}")
def download_fpa_model_room_file(slot: str, model_id: str, _user: User = Depends(_require_session_user)):
    slot = _normalize_fpa_model_room_slot(slot)
    payload = _read_fpa_model_room_slot(slot)
    model = next((item for item in payload.get("models", []) if item.get("id") == model_id), None)
    if not model:
        raise HTTPException(status_code=404, detail="Model version not found")
    filename = _safe_fpa_model_filename(model.get("filename"))
    model_path = FPA_MODEL_ROOM_DIR / slot / model_id / filename
    if not model_path.is_file():
        raise HTTPException(status_code=404, detail="Model file not found")
    return FileResponse(
        str(model_path),
        media_type="application/octet-stream",
        headers={"Content-Disposition": _attachment_header(filename, "fpa_model.json")},
    )


@app.post("/api/fpa/model-room/{slot}/upload")
async def upload_fpa_model_room_file(
    slot: str,
    file: UploadFile = File(...),
    version_label: str = Form(default=""),
    notes: str = Form(default=""),
    _user: User = Depends(_require_session_user),
):
    slot = _normalize_fpa_model_room_slot(slot)
    safe_filename = _safe_fpa_model_filename(file.filename)
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded model file is empty")

    label = version_label.strip() or Path(safe_filename).stem
    payload, model = _store_fpa_model_room_model(
        slot=slot,
        file_bytes=file_bytes,
        filename=safe_filename,
        label=label,
        notes=notes,
    )
    return {"slot": payload, "model": model}


@app.post("/api/fpa/model-room/{slot}/activate/{model_id}")
def activate_fpa_model_room_file(slot: str, model_id: str, _user: User = Depends(_require_session_user)):
    slot = _normalize_fpa_model_room_slot(slot)
    payload = _read_fpa_model_room_slot(slot)
    if not any(model.get("id") == model_id for model in payload.get("models", [])):
        raise HTTPException(status_code=404, detail="Model version not found")
    payload["active_model_id"] = model_id
    _write_fpa_model_room_slot(slot, payload)
    return {"slot": payload}


@app.post("/api/fpa/logs/generate", response_model=FpaGenerateLogResponse)
def generate_fpa_log(body: FpaGenerateLogRequest):
    try:
        return generate_log_entry(
            stat_input=body.stat_input,
            dots=[dot.model_dump() for dot in body.dots],
            half=body.half,
            team=body.team,
            direction=body.direction,
            timeline=body.timeline,
            dual_pitch=body.dual_pitch.model_dump() if body.dual_pitch else None,
            sport=body.sport,
        )
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex)) from ex


@app.get('/api/fpa/workbench/capabilities')
def fpa_workbench_capabilities(_user: User = Depends(_require_session_user)):
    return {'mode':'console','canSaveMatch':False}


@app.post('/api/fpa/workbench/{operation}')
async def fpa_workbench_operation(operation: str, request: Request, _user: User = Depends(_require_session_user)):
    from . import fpa_workbench
    from starlette.concurrency import run_in_threadpool
    if operation not in {'normalize','describe','edit','match','import','export'}:
        raise HTTPException(status_code=404,detail='Unknown FPA operation')
    content=await request.body()
    if len(content)>16*1024*1024:
        raise HTTPException(status_code=413,detail='FPA request exceeds 16MB')
    try:
        if operation=='import':return await run_in_threadpool(fpa_workbench.import_workbook,content)
        payload=json.loads(content)
        if operation=='export':
            workbook=await run_in_threadpool(fpa_workbench.export_workbook,payload)
            return Response(content=workbook,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        return await run_in_threadpool(fpa_workbench.dispatch,operation,payload)
    except (ValueError,KeyError,TypeError) as ex:
        raise HTTPException(status_code=400,detail=str(ex)) from ex


@app.post("/api/fpa/analyze/export")
def export_fpa_logs(body: FpaExportLogsRequest):
    if not body.logs:
        raise HTTPException(status_code=400, detail="No logs to process")
    try:
        df = parse_logs_to_dataframe(body.logs, body.match_id, body.teamid_h, body.teamid_a, body.sport)
        workbook = build_analysis_workbook(df, scene_rows=body.rows)
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex)) from ex

    headers = {"Content-Disposition": 'attachment; filename="fpa_live_analyzed_data.xlsx"'}
    return Response(
        content=workbook,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@app.post("/api/fpa/analyze/upload")
async def analyze_fpa_file(file: UploadFile = File(...)):
    try:
        workbook = build_analysis_workbook(await file.read())
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex)) from ex

    filename = (file.filename or "uploaded").rsplit(".", 1)[0]
    headers = {"Content-Disposition": f'attachment; filename="{filename}_analyzed.xlsx"'}
    return Response(
        content=workbook,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@app.post("/api/fpa/players/extract", response_model=FpaPlayersResponse)
async def extract_fpa_players(file: UploadFile = File(...)):
    try:
        return {"players": extract_players(await file.read())}
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex)) from ex
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex)) from ex


@app.post("/api/fpa/logs/import", response_model=FpaImportLogsResponse)
async def import_fpa_logs(file: UploadFile = File(...)):
    try:
        return import_logs_from_workbook(await file.read())
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex)) from ex


@app.get("/api/fpa/matches/{match_id}/logs", response_model=FpaSavedLogsResponse)
def get_fpa_saved_logs(match_id: UUID, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    if not db.get(Match, match_id):
        raise HTTPException(status_code=404, detail="Match not found")
    return _serialize_fpa_saved_log(db.get(FpaSavedLog, match_id), match_id)


@app.get("/api/fpa/matches/{match_id}/fineplay-lineup")
def get_fpa_fineplay_lineup(match_id: UUID, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    """이 FPA 매치에 연결된 FinePlay 신청의 라인업 — dual 태깅 등번호 검증용.

    fpa_link.match_id 가 이 매치인 fineplay 잡을 찾아 사이드별 등번호 명단을 준다.
    연결 잡이 없으면 linked=false (화면은 라인업 패널·경고를 끈다).
    """
    target = str(match_id)
    jobs = (
        db.query(HighlightJob)
        .filter(HighlightJob.mode == "fineplay")
        .order_by(desc(HighlightJob.created_at))
        .all()
    )
    job = next(
        (
            j for j in jobs
            if str(
                ((j.job_metadata or {}).get("fpa_link") or {}).get("match_id")
                or (j.job_metadata or {}).get("match_id")
                or ""
            ) == target
        ),
        None,
    )
    if job is None:
        return {"linked": False, "sides": {}}
    return {
        "linked": True,
        "job_id": job.id,
        "standalone": bool((job.job_metadata or {}).get("standalone")),
        "sides": _fineplay_lineup_sides(job),
    }


@app.post("/api/fpa/matches/{match_id}/fineplay-lineup/player")
def add_fpa_fineplay_lineup_player(
    match_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """이 매치의 FinePlay 잡 라인업에 선수 1명(등번호+이름)을 추가한다.

    매치의 모든 클립이 이 잡 하나를 공유하므로(HighlightClip.job_id), 여기 넣으면
    그 매치 전 클립의 명단 탭에 바로 보인다. claim 잡은 manifest.lineup(우리 사이드),
    사전 작업 잡은 links.{side}.lineup 에 쌓는다 — _fineplay_lineup_sides 소비 위치와 1:1.
    body: {side: home|away, jerseyNumber|number, name}
    """
    side = str(body.get("side") or "").strip().lower()
    jersey = str(body.get("jerseyNumber") or body.get("number") or "").strip()
    name = str(body.get("name") or "").strip()
    if side not in ("home", "away"):
        raise HTTPException(status_code=400, detail="side 는 home 또는 away 여야 합니다.")
    if not jersey or not name:
        raise HTTPException(status_code=400, detail="등번호와 이름이 필요합니다.")

    target = str(match_id)
    jobs = (
        db.query(HighlightJob)
        .filter(HighlightJob.mode == "fineplay")
        .order_by(desc(HighlightJob.created_at))
        .all()
    )
    job = next(
        (
            j for j in jobs
            if str(
                ((j.job_metadata or {}).get("fpa_link") or {}).get("match_id")
                or (j.job_metadata or {}).get("match_id")
                or ""
            ) == target
        ),
        None,
    )
    if job is None:
        raise HTTPException(status_code=404, detail="이 매치에 연결된 FinePlay 잡이 없습니다.")

    metadata = dict(job.job_metadata or {})
    our_side = str((metadata.get("fpa_link") or {}).get("our_side") or "home").strip().lower()
    manifest = dict(metadata.get("manifest") or {})
    # claim 잡의 우리 사이드는 manifest.lineup, 그 외(상대 사이드·사전작업)는 links.{side}.lineup.
    use_manifest = side == our_side and isinstance(manifest.get("lineup"), list) and bool(manifest.get("lineup"))
    links = dict(metadata.get("links") or {})
    link = dict(links.get(side) or {})
    lineup = list((manifest.get("lineup") if use_manifest else link.get("lineup")) or [])

    for e in lineup:
        if isinstance(e, dict) and str(e.get("jerseyNumber") or "").strip() == jersey:
            raise HTTPException(status_code=400, detail=f"등번호 {jersey} 는 이미 명단에 있습니다.")

    # 포지션 슬롯이 없으므로 교체 명단으로 들어간다(선발 포메이션을 흐트러뜨리지 않게). 수기 추가 표시.
    lineup.append({"jerseyNumber": jersey, "name": name, "isSubstitute": True, "manualAdded": True})

    _store_job_lineup(db, job, side, lineup, use_manifest=use_manifest)
    _audit(
        db, "FINEPLAY_LINEUP_PLAYER_ADDED", "highlight_job",
        actor=user, target_id=job.id,
        details={"side": side, "jersey": jersey, "name": name},
    )
    db.commit()
    return {"ok": True, "side": side, "jerseyNumber": jersey, "name": name}


def _store_job_lineup(db: Session, job: HighlightJob, side: str, lineup: list, *, use_manifest: bool) -> None:
    """잡 라인업을 저장한다 — claim 잡의 우리 사이드는 manifest.lineup, 그 외는 links.{side}.lineup.

    명단 탭 "선수 추가"와 '팀원 N' 채우기가 같이 쓴다(_fineplay_lineup_sides 가 읽는 자리와 1:1).
    잡 하나를 그 매치의 모든 클립이 같이 쓰므로 여기 넣으면 어느 클립·어느 작업자에게도 같게 보인다."""
    metadata = dict(job.job_metadata or {})
    if use_manifest:
        manifest = dict(metadata.get("manifest") or {})
        manifest["lineup"] = lineup
        metadata["manifest"] = manifest
    else:
        links = dict(metadata.get("links") or {})
        link = dict(links.get(side) or {})
        link["lineup"] = lineup
        links[side] = link
        metadata["links"] = links
    update_job(db, job.id, job_metadata=metadata)


@app.post("/api/highlight/fineplay-jobs/{job_id}/lineup/fill-members")
def fill_fineplay_lineup_members(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """신청 팀 선발 중 번호 없는 자리('정보 없는 선수')를 그 자리 그대로 '팀원 1, 팀원 2 …'(101, 102 …)로 바꾸고,
    선발이 정원(11명)보다 적으면 모자란 만큼 더 넣는다.

    신청·태깅 화면이 작업을 열 때 부른다. 이미 바꿨으면 아무것도 안 바꾼다(여러 번 불러도 한 번).
    잡 매니페스트에 저장해 모든 클립·작업자에게 같게 보인다. fineplay_lineup_fill 참고.
    starters 는 **번호 있는** 선발 수다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업을 찾을 수 없습니다.")
    metadata = job.job_metadata or {}
    manifest = metadata.get("manifest") or {}
    our_side = str((metadata.get("fpa_link") or {}).get("our_side") or "home").strip().lower()
    # 신청 매니페스트가 없는 작업(사전 작업 등)은 신청 팀 라인업이 따로 없다.
    if not manifest.get("team"):
        return {"ok": True, "side": our_side, "added": [], "starters": 0, "target": 0}
    lineup = [e for e in (manifest.get("lineup") or []) if isinstance(e, dict)]
    formation = str(manifest.get("formation") or "").strip()
    new_lineup, added = fineplay_lineup_fill.apply_member_fill(lineup, formation)
    target = fineplay_lineup_fill.starter_target(formation)
    starters = sum(1 for e in lineup if fineplay_lineup_fill.is_starter(e) and str(e.get("jerseyNumber") or "").strip())
    if added:
        _store_job_lineup(db, job, our_side, new_lineup, use_manifest=True)
        _audit(
            db, "FINEPLAY_LINEUP_MEMBERS_FILLED", "highlight_job",
            actor=user, target_id=job.id,
            details={"side": our_side, "starters": starters, "target": target,
                     "added": [{"jersey": e["jerseyNumber"], "name": e["name"]} for e in added]},
        )
        db.commit()
    stored = new_lineup if added else lineup
    return {
        "ok": True,
        "side": our_side,
        "starters": starters,
        "target": target,
        "added": [{"jerseyNumber": e["jerseyNumber"], "name": e["name"]} for e in added],
        # 지금 라인업의 '팀원' 전부 — 화면이 번호 규칙(101~)을 늘 보여 주는 데 쓴다(다시 열어도).
        "members": [
            {"jerseyNumber": str(e.get("jerseyNumber") or ""), "name": str(e.get("name") or ""),
             "positionSlot": str(e.get("positionSlot") or "")}
            for e in stored if e.get("memberFill")
        ],
    }


@app.put("/api/fpa/matches/{match_id}/logs", response_model=FpaSavedLogsResponse)
def save_fpa_logs(
    match_id: UUID,
    body: FpaSavedLogsRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    _ensure_fpa_match_for_saved_logs(db, match_id, body, user)
    row = db.get(FpaSavedLog, match_id)
    if not row:
        row = FpaSavedLog(match_id=match_id)
        db.add(row)
    row.logs = list(body.logs or [])
    row.rows = list(body.rows or [])
    row.teamid_h = body.teamid_h.strip()
    row.teamid_a = body.teamid_a.strip()
    row.saved_by = user.id
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _serialize_fpa_saved_log(row, match_id)


@app.get("/api/fpa/matches/{match_id}/logs/export.xlsx")
def export_fpa_saved_logs(match_id: UUID, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    row = db.get(FpaSavedLog, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="No saved FPA logs for this match")
    workbook = _build_fpa_workbook_from_saved_log(row)
    headers = {"Content-Disposition": _attachment_header(f"fpa_{match_id}_analyzed.xlsx", "fpa_analyzed.xlsx")}
    return Response(
        content=workbook,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


@app.get("/api/data-hub/matches")
def list_data_hub_matches(sport: str | None = Query(default=None), db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    query = db.query(Match)
    if sport:
        query = query.filter(Match.sport == _normalize_sport(sport))
    matches = query.order_by(desc(Match.created_at)).all()
    fpa_ids = {str(row.match_id) for row in db.query(FpaSavedLog).all() if row.logs}
    return [
        {
            **_serialize_match(match),
            "has_fla_data": True,
            "has_fpa_logs": str(match.id) in fpa_ids,
        }
        for match in matches
    ]


@app.post("/api/fcm/analyze", response_model=FcmAnalyzeWorkbookResponse)
async def analyze_fcm_workbook(
    file: UploadFile = File(...),
    match_id: UUID | None = Form(default=None),
    team_side: str | None = Form(default=None),
    db: Session = Depends(get_db),
):
    try:
        file_bytes = await file.read()
        if match_id:
            _store_fcm_uploaded_workbook(match_id, file_bytes, team_side, file.filename)
        match_obj = db.get(Match, match_id) if match_id else None
        return _enrich_fcm_analysis_with_lineup(analyze_card_workbook(file_bytes), match_obj, db)
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex)) from ex
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex)) from ex


@app.post("/api/fcm/matches/{match_id}/analyze-fpa-logs", response_model=FcmAnalyzeWorkbookResponse)
def analyze_fcm_from_saved_fpa_logs(
    match_id: UUID,
    team_side: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    row = db.get(FpaSavedLog, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="No saved FPA logs for this match")
    normalized_side = _normalize_fcm_team_side(team_side) if team_side else None
    try:
        workbook = _build_fpa_workbook_from_saved_log(row)
        # 선택 팀(team_side)이 오면 그 팀의 팀별 파일도 바꾼다. 없으면 예전처럼 공용 파일만.
        _store_fcm_fpa_log_workbook(match_id, workbook, normalized_side)
        return _enrich_fcm_analysis_with_lineup(analyze_card_workbook(workbook), db.get(Match, match_id), db)
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex)) from ex
    except HTTPException:
        raise
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex)) from ex



@app.get("/api/fcm/matches/{match_id}/player-maps")
def get_fcm_player_maps(
    match_id: UUID,
    team_side: str = Query(...),
    player_id: str = Query(...),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    """데이터 제출 화면의 히트맵·패스맵 미리보기 — 카드뉴스와 같은 파일·같은 그리기."""
    side = _normalize_fcm_team_side(team_side)
    clean_player = player_id.strip()
    if not clean_player:
        raise HTTPException(status_code=400, detail="player_id is required")
    match_obj = db.get(Match, match_id)
    metadata = match_obj.metadata_json if match_obj and isinstance(match_obj.metadata_json, dict) else {}
    team_name = str(metadata.get("home_team" if side == "HOME" else "away_team") or "").strip()
    payload = _fcm_player_maps_payload(match_id, side, clean_player, team_name)
    return {**payload, "team_side": side, "team_name": team_name, "player_id": clean_player}


@app.get("/api/fcm/submissions", response_model=list[FcmSubmissionResponse])
def list_fcm_submissions(db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    rows = db.query(FcmSubmission).order_by(desc(FcmSubmission.updated_at)).all()
    return [_serialize_fcm_submission(row, db) for row in rows]


@app.get("/api/fcm/templates", response_model=list[FcmTemplateResponse])
def list_fcm_templates(db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    rows = db.query(FcmTemplate).order_by(FcmTemplate.priority.asc(), FcmTemplate.created_at.asc()).all()
    return [_serialize_fcm_template(row) for row in rows]


@app.post("/api/fcm/templates", response_model=FcmTemplateResponse)
async def create_fcm_template(
    name: str = Form(...),
    competition_class: str = Form(...),
    match_regex: str = Form(...),
    card_type: str = Form(default="PLAYER"),
    priority: int = Form(default=100),
    active: bool = Form(default=True),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    clean_name = name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Template name is required")
    clean_class = _validate_fcm_template_competition_class(db, competition_class)
    clean_regex = _validate_fcm_template_regex(match_regex)
    normalized_card_type = "GOALKEEPER" if card_type.strip().upper() == "GOALKEEPER" else "PLAYER"

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg"}:
        raise HTTPException(status_code=400, detail="Template image must be PNG or JPG")

    FCM_TEMPLATE_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    template_id = uuid.uuid4()
    image_path = FCM_TEMPLATE_RUNTIME_DIR / f"{template_id}{suffix}"
    image_bytes = await file.read()
    try:
        Image.open(io.BytesIO(image_bytes)).verify()
    except Exception as ex:
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid image") from ex
    image_path.write_bytes(image_bytes)

    row = FcmTemplate(
        id=template_id,
        name=clean_name,
        competition_class=clean_class,
        match_regex=clean_regex,
        image_path=str(image_path),
        card_type=normalized_card_type,
        priority=max(1, priority),
        active=active,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_fcm_template(row)


@app.put("/api/fcm/templates/{template_id}", response_model=FcmTemplateResponse)
def update_fcm_template(
    template_id: UUID,
    body: FcmTemplateUpdateRequest,
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    row = db.get(FcmTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail="Template not found")

    clean_name = body.name.strip()
    if not clean_name:
        raise HTTPException(status_code=400, detail="Template name is required")

    row.name = clean_name
    row.competition_class = _validate_fcm_template_competition_class(db, body.competition_class)
    row.match_regex = _validate_fcm_template_regex(body.match_regex)
    row.card_type = "GOALKEEPER" if body.card_type == "GOALKEEPER" else "PLAYER"
    row.priority = max(1, int(body.priority or 1))
    row.active = bool(body.active)
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _serialize_fcm_template(row)


@app.get("/api/fcm/templates/{template_id}/image")
def get_fcm_template_image(template_id: UUID, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    row = db.get(FcmTemplate, template_id)
    if not row:
        raise HTTPException(status_code=404, detail="Template not found")
    path = Path(row.image_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Template image not found")
    media_type = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return Response(content=path.read_bytes(), media_type=media_type)


@app.get("/api/fcm/generate")
def generate_fcm_cards(
    league: str = Query(...),
    round: int = Query(..., ge=1, le=99),
    match_id: UUID | None = Query(default=None),
    team_side: str | None = Query(default=None),
    targets: str | None = Query(default=None, max_length=8000),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    normalized_league = _normalize_competition_class(league)
    # 체크한 팀만 받기: "경기ID:HOME,경기ID:AWAY,…". 없으면 예전처럼 라운드 전체.
    selected_keys: set[tuple[UUID, str]] | None = None
    if targets is not None and not (match_id and team_side):
        selected_keys = set()
        for raw in targets.split(","):
            raw = raw.strip()
            if not raw:
                continue
            target_match, _, target_side = raw.partition(":")
            try:
                selected_keys.add((UUID(target_match), _normalize_fcm_team_side(target_side)))
            except (ValueError, HTTPException) as ex:
                raise HTTPException(status_code=400, detail=f"Invalid card target: {raw}") from ex
        if not selected_keys:
            raise HTTPException(status_code=400, detail="No card targets selected")
        if len(selected_keys) > 200:
            raise HTTPException(status_code=400, detail="Too many card targets")
    query = db.query(FcmSubmission).filter(
        FcmSubmission.competition_class == normalized_league,
        FcmSubmission.round_number == round,
    )
    if match_id:
        query = query.filter(FcmSubmission.match_id == match_id)
    normalized_side = None
    if team_side:
        normalized_side = _normalize_fcm_team_side(team_side)
        query = query.filter(FcmSubmission.team_side == normalized_side)

    rows = query.order_by(FcmSubmission.match_id.asc(), FcmSubmission.team_side.asc(), desc(FcmSubmission.updated_at)).all()

    if match_id and normalized_side:
        row = rows[0] if rows else None
        if not row:
            raise HTTPException(status_code=404, detail="FCM submission not found")
        try:
            filename, card_bytes = _build_fcm_card_payload(db, row, normalized_league, round)
        except ValueError as ex:
            raise HTTPException(status_code=409, detail=str(ex)) from ex
        except Exception as ex:
            raise HTTPException(status_code=500, detail=str(ex)) from ex
        return Response(
            content=card_bytes,
            media_type="image/png",
            headers={"Content-Disposition": _attachment_header(filename, "fcm_card.png")},
        )

    latest_rows: dict[tuple[UUID, str], FcmSubmission] = {}
    for row in rows:
        key = (row.match_id, row.team_side)
        if selected_keys is not None and key not in selected_keys:
            continue
        if key not in latest_rows:
            latest_rows[key] = row

    generated_cards: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    if selected_keys is not None:
        skipped.extend(f"{key[0]}:{key[1]}: FCM submission not found" for key in selected_keys - latest_rows.keys())

    for row in latest_rows.values():
        try:
            generated_cards.append(_build_fcm_card_payload(db, row, normalized_league, round))
        except Exception as ex:
            skipped.append(f"{row.team_name}: {ex}")

    if not generated_cards:
        detail = "생성 가능한 카드가 없습니다."
        if skipped:
            detail = f"{detail} {' / '.join(skipped[:3])}"
        raise HTTPException(status_code=409, detail=detail)

    zip_bytes = build_cards_zip(generated_cards)
    zip_name = f"{normalized_league}-{round}R_{'selected_' if selected_keys is not None else ''}cards.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": _attachment_header(zip_name, zip_name)},
    )


@app.get("/api/fcm/matches/{match_id}/submissions", response_model=list[FcmSubmissionResponse])
def get_fcm_submissions(match_id: UUID, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    rows = (
        db.query(FcmSubmission)
        .filter(FcmSubmission.match_id == match_id)
        .order_by(FcmSubmission.team_side.asc(), desc(FcmSubmission.updated_at))
        .all()
    )
    return [_serialize_fcm_submission(row, db) for row in rows]


@app.get("/api/fcm/matches/{match_id}/submission", response_model=FcmSubmissionResponse)
def get_fcm_submission(
    match_id: UUID,
    team_side: str = Query(default="HOME"),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    normalized_side = team_side.strip().upper()
    if normalized_side not in {"HOME", "AWAY"}:
        raise HTTPException(status_code=400, detail="team_side must be HOME or AWAY")
    row = (
        db.query(FcmSubmission)
        .filter(FcmSubmission.match_id == match_id, FcmSubmission.team_side == normalized_side)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="FCM submission not found")
    return _serialize_fcm_submission(row, db)


@app.post("/api/fcm/matches/{match_id}/submission", response_model=FcmSubmissionResponse)
def upsert_fcm_submission(
    match_id: UUID,
    body: FcmSubmissionUpsertRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    match_row = db.get(Match, match_id)
    if not match_row:
        raise HTTPException(status_code=404, detail="Match not found")
    if not match_row.archived:
        raise HTTPException(status_code=409, detail="FCM submissions are available for archived matches only")

    selected_stats = [item.strip() for item in body.selected_stats if item and item.strip()]
    if not selected_stats:
        raise HTTPException(status_code=400, detail="At least one stat must be selected")
    if len(selected_stats) > 5:
        raise HTTPException(status_code=400, detail="You can submit at most 5 stats")

    card_type = "GOALKEEPER" if body.card_type == "GOALKEEPER" else "PLAYER"
    penalty_shootout = [value for value in body.penalty_shootout if value in {"O", "X"}][:10]

    normalized_side = _normalize_fcm_team_side(body.team_side)

    row = (
        db.query(FcmSubmission)
        .filter(FcmSubmission.match_id == match_id, FcmSubmission.team_side == normalized_side)
        .first()
    )
    if not row:
        row = FcmSubmission(
            match_id=match_id,
            competition_class=_normalize_competition_class(match_row.competition_class),
            round_number=int(match_row.round_number or 1),
            team_side=normalized_side,
        )
        db.add(row)

    metadata = match_row.metadata_json or {}
    row.competition_class = _normalize_competition_class(match_row.competition_class)
    row.round_number = int(match_row.round_number or 1)
    row.team_side = normalized_side
    row.team_name = body.team_name.strip() or ""
    row.player_id = body.player_id.strip()
    row.player_name = body.player_name.strip()
    row.selected_stats = selected_stats
    row.card_type = card_type
    row.penalty_shootout = penalty_shootout if card_type == "GOALKEEPER" else []
    row.submitted_by = user.id
    row.updated_at = datetime.utcnow()

    db.commit()
    db.refresh(row)

    _audit(
        db,
        "FCM_SUBMISSION_UPSERT",
        "FCM_SUBMISSION",
        actor=user,
        target_id=str(row.id),
        match_id=str(match_id),
        details={
            "competition_class": row.competition_class,
            "round_number": row.round_number,
            "team_side": row.team_side,
            "team_name": row.team_name,
            "player_id": row.player_id,
            "player_name": row.player_name,
            "selected_stats": selected_stats,
            "card_type": card_type,
            "penalty_shootout": row.penalty_shootout,
            "home_team": metadata.get("home_team"),
            "away_team": metadata.get("away_team"),
        },
    )
    db.commit()
    return _serialize_fcm_submission(row, db)


@app.post("/api/fpa/analyze/visualize", response_model=FpaVisualizeResponse)
async def visualize_fpa_file(file: UploadFile = File(...), player_id: str = Form(...), report_title: str = Form(default="FPA Visual Reports")):
    try:
        return build_visual_reports(await file.read(), player_id, report_title=report_title)
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex)) from ex


@app.post("/api/fpa/analyze/visualize/archive")
async def download_fpa_visual_archive(file: UploadFile = File(...), report_title: str = Form(default="FPA Visual Reports")):
    try:
        archive_bytes = build_visual_reports_archive(await file.read(), report_title=report_title)
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex)) from ex
    except Exception as ex:
        raise HTTPException(status_code=500, detail=str(ex)) from ex

    raw_title = (report_title or "").strip()
    fallback_stem = (file.filename or "fpa").rsplit(".", 1)[0]
    base_stem = raw_title if raw_title else fallback_stem
    safe_ascii_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", base_stem)
    safe_ascii_stem = safe_ascii_stem.strip("_") or "fpa"
    utf8_stem = base_stem
    encoded_utf8 = quote(f"{utf8_stem}_visual_reports.zip")
    headers = {
        "Content-Disposition": (
            f'attachment; filename="{safe_ascii_stem}_visual_reports.zip"; '
            f"filename*=UTF-8''{encoded_utf8}"
        )
    }
    return Response(content=archive_bytes, media_type="application/zip", headers=headers)


@app.get("/api/competition-classes", response_model=list[CompetitionClassResponse])
def list_competition_classes(response: Response, db: Session = Depends(get_db)):
    # This endpoint is already public and changes infrequently. A short shared
    # cache removes a cross-region round trip without involving session data.
    response.headers["Cache-Control"] = "public, max-age=60, s-maxage=300"
    rows = db.query(CompetitionClass).order_by(CompetitionClass.code.asc()).all()
    return [_serialize_competition_class(row) for row in rows]


@app.get("/api/competition-classes/{code}/teams.csv")
def download_competition_class_teams(code: str, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    normalized_code = _normalize_competition_class(code)
    row = db.get(CompetitionClass, normalized_code)
    if not row:
        raise HTTPException(status_code=404, detail="Competition class not found")

    filename = f"{normalized_code}_teams.csv"
    return Response(
        content=f"\ufeff{_competition_team_csv(row)}",
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.post("/api/competition-classes/{code}/teams/import-csv")
async def import_competition_class_teams(
    code: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    normalized_code = _normalize_competition_class(code)
    row = db.get(CompetitionClass, normalized_code)
    if not row:
        raise HTTPException(status_code=404, detail="Competition class not found")

    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="CSV 파일이 비어 있습니다.")

    teams = _parse_competition_team_csv(raw_bytes)
    if not teams:
        raise HTTPException(status_code=400, detail="등록할 팀명이 없습니다. '팀명' 또는 '홈팀/어웨이팀' 컬럼을 확인하세요.")

    row.team_options = teams
    db.commit()
    db.refresh(row)
    return {"ok": True, "code": row.code, "team_count": len(teams), "teams": teams}


@app.get("/api/schedule-entries", response_model=list[ScheduleEntryResponse])
def list_schedule_entries(
    date: str | None = Query(default=None),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    query = db.query(ScheduleEntry)
    if date:
        query = query.filter(ScheduleEntry.match_date == _validate_schedule_date(date))
    if start_date:
        query = query.filter(ScheduleEntry.match_date >= _validate_schedule_date(start_date))
    if end_date:
        query = query.filter(ScheduleEntry.match_date <= _validate_schedule_date(end_date))
    rows = query.order_by(ScheduleEntry.match_date.asc(), ScheduleEntry.kickoff_time.asc(), ScheduleEntry.home_team.asc()).all()
    return [_serialize_schedule_entry(row) for row in rows]


@app.post("/api/schedule-entries", response_model=ScheduleEntryResponse)
def create_schedule_entry(body: ScheduleEntryRequest, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    payload = _normalize_schedule_entry(body)
    row = ScheduleEntry(**payload)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_schedule_entry(row)


@app.put("/api/schedule-entries/{entry_id}", response_model=ScheduleEntryResponse)
def update_schedule_entry(entry_id: UUID, body: ScheduleEntryRequest, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    row = db.get(ScheduleEntry, entry_id)
    if not row:
        raise HTTPException(status_code=404, detail="Schedule entry not found")
    payload = _normalize_schedule_entry(body)
    for key, value in payload.items():
        setattr(row, key, value)
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _serialize_schedule_entry(row)


@app.delete("/api/schedule-entries/{entry_id}")
def delete_schedule_entry(entry_id: UUID, db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    row = db.get(ScheduleEntry, entry_id)
    if not row:
        raise HTTPException(status_code=404, detail="Schedule entry not found")
    db.delete(row)
    db.commit()
    return {"ok": True}


@app.post("/api/schedule-entries/import-csv", response_model=ScheduleImportResponse)
async def import_schedule_entries_csv(
    file: UploadFile = File(...),
    replace_existing: bool = Query(default=False),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="CSV 파일이 비어 있습니다.")

    rows, errors = _parse_schedule_csv(raw_bytes)
    if not rows:
        raise HTTPException(status_code=400, detail="저장할 일정 행이 없습니다.")

    if replace_existing:
        # 축구(K3 등)와 농구(KBL)가 같은 일정표를 쓴다. 교체는 올린 CSV 에 있는 리그만 지운다 —
        # KBL 일정표를 교체로 올렸다고 축구 일정이 통째로 사라지면 안 된다.
        replaced_leagues = sorted({payload["league"] for payload in rows})
        db.query(ScheduleEntry).filter(ScheduleEntry.league.in_(replaced_leagues)).delete(synchronize_session=False)
        db.flush()
    existing_by_key: dict[tuple[str, str, str, str], ScheduleEntry] = {
        _schedule_key(
            {
                "match_date": item.match_date,
                "kickoff_time": item.kickoff_time,
                "home_team": item.home_team,
                "away_team": item.away_team,
            }
        ): item
        for item in db.query(ScheduleEntry).all()
    }

    created = 0
    updated = 0
    for payload in rows:
        key = _schedule_key(payload)
        existing = existing_by_key.get(key)
        if existing:
            for field, value in payload.items():
                setattr(existing, field, value)
            existing.updated_at = datetime.utcnow()
            updated += 1
            continue
        row = ScheduleEntry(**payload)
        db.add(row)
        existing_by_key[key] = row
        created += 1

    db.commit()
    return {
        "ok": True,
        "imported": len(rows),
        "created": created,
        "updated": updated,
        "replaced": replace_existing,
        "errors": errors[:20],
    }


@app.get("/api/basketball/court.svg")
def basketball_court_svg(
    court_type: str = Query(default="nba", pattern="^(nba|wnba|ncaa|fiba)$"),
    orientation: str = Query(default="vu", pattern="^(v|h|hl|hr|vu|vd)$"),
):
    try:
        import matplotlib

        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
        from mplbasketball import Court
    except Exception as ex:
        raise HTTPException(status_code=500, detail=f"mplbasketball unavailable: {ex}") from ex

    court = Court(court_type=court_type, origin="top-left", units="ft")
    fig, ax = court.draw(
        orientation=orientation,
        showaxis=False,
        court_color="#d6a24f",
        paint_color="none",
        line_color="white",
        line_width=0.22,
        pad=0,
    )
    fig.patch.set_alpha(0)
    ax.set_facecolor("none")
    output = io.StringIO()
    fig.savefig(output, format="svg", bbox_inches="tight", pad_inches=0, transparent=True)
    plt.close(fig)
    svg = output.getvalue()
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/api/matches/{match_id}/basketball-state")
def get_basketball_state(
    match_id: UUID,
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    require_sport(match_obj, 'BASKETBALL')
    metadata = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    state = metadata.get("basketball_fla") if isinstance(metadata.get("basketball_fla"), dict) else {}
    return {
        "events": state.get("events") if isinstance(state.get("events"), list) else [],
        "lineups": state.get("lineups") if isinstance(state.get("lineups"), dict) else None,
        "timer": state.get("timer") if isinstance(state.get("timer"), dict) else None,
        "updated_at": state.get("updated_at"),
        "revision": int(state.get("revision") or 0),
    }


@app.put("/api/matches/{match_id}/basketball-state")
def put_basketball_state(
    match_id: UUID,
    body: dict[str, Any] = Body(default_factory=dict),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    match_obj = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    require_sport(match_obj, 'BASKETBALL')
    _require_match_not_archived(match_obj)
    _require_write_lock(match_obj, user)

    previous_state, state, result = apply_basketball_patch(match_obj, body)
    if result.get('idempotent'):
        return result
    events = state.get('events') or []
    previous_events = {str(e.get('id')): e for e in previous_state.get('events', []) if isinstance(e, dict)}
    current_events = {str(e.get('id')): e for e in events if isinstance(e, dict)}
    for sequence, event in enumerate(events, start=1):
        if str(event.get('id')) in previous_events:
            continue
        try:
            ref_id = UUID(str(event.get('id')))
        except ValueError:
            ref_id = uuid.uuid4()
        event_payload = _serialize_basketball_event(match_obj.id, event, sequence)
        event_payload['revision'] = state['revision']
        _enqueue_webhook_fanout(db, 'BASKETBALL_EVENT', ref_id, event_payload)
    # Existing create-event consumers retain their contract. State consumers
    # receive an authoritative versioned snapshot on edits and deletions too.
    if previous_events != current_events or previous_state.get('lineups') != state.get('lineups') or previous_state.get('timer') != state.get('timer'):
        snapshot = _build_basketball_state(match_obj)
        snapshot.update(schema='fpc-basketball-state/v2', revision=state['revision'],
                        event_changes={'upsert':[e for key,e in current_events.items() if previous_events.get(key)!=e],
                                       'deleted':[key for key in previous_events if key not in current_events]},
                        resync_url=f'/api/v1/basketball/matches/{match_obj.id}/snapshot')
        _enqueue_webhook_fanout(db, 'BASKETBALL_STATE', match_obj.id, snapshot)
    db.commit()
    return {**result, 'match_id':str(match_obj.id), 'event_count':len(events)}


@app.post("/api/competition-classes", response_model=CompetitionClassResponse)
def create_competition_class(body: CompetitionClassCreateRequest, db: Session = Depends(get_db)):
    code = _normalize_competition_class(body.code)
    name = body.name.strip()
    if not COMPETITION_CODE_PATTERN.fullmatch(code):
        raise HTTPException(status_code=400, detail="Competition class code can use Korean, A-Z, 0-9, and '-' only")
    if not name:
        raise HTTPException(status_code=422, detail="Competition class name is required")

    existing = db.get(CompetitionClass, code)
    if existing:
        raise HTTPException(status_code=409, detail="Competition class already exists")

    row = CompetitionClass(
        code=code,
        name=name,
        first_half_minutes=body.first_half_minutes,
        second_half_minutes=body.second_half_minutes,
        extra_first_half_minutes=body.extra_first_half_minutes,
        extra_second_half_minutes=body.extra_second_half_minutes,
        team_options=_normalize_team_options(body.team_options),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_competition_class(row)


@app.put("/api/competition-classes/{code}", response_model=CompetitionClassResponse)
def update_competition_class(code: str, body: CompetitionClassUpdateRequest, db: Session = Depends(get_db)):
    normalized_code = _normalize_competition_class(code)
    row = db.get(CompetitionClass, normalized_code)
    if not row:
        raise HTTPException(status_code=404, detail="Competition class not found")

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Competition class name is required")
    row.name = name
    row.first_half_minutes = body.first_half_minutes
    row.second_half_minutes = body.second_half_minutes
    row.extra_first_half_minutes = body.extra_first_half_minutes
    row.extra_second_half_minutes = body.extra_second_half_minutes
    db.commit()
    db.refresh(row)
    return _serialize_competition_class(row)


@app.delete("/api/competition-classes/{code}")
def delete_competition_class(code: str, db: Session = Depends(get_db), _user: User = Depends(_require_superuser)):
    normalized_code = _normalize_competition_class(code)
    row = db.get(CompetitionClass, normalized_code)
    if not row:
        raise HTTPException(status_code=404, detail="Competition class not found")

    # Matches only keep the class code as a string, so deleting an in-use class
    # would leave them pointing at nothing — refuse instead.
    match_count = db.query(Match).filter(Match.competition_class == normalized_code).count()
    if match_count:
        raise HTTPException(status_code=409, detail=f"Competition class is used by {match_count} match(es)")

    db.delete(row)
    db.commit()
    return {"ok": True, "code": normalized_code}


@app.post("/api/matches", response_model=MatchResponse)
def create_match(body: CreateMatchRequest, db: Session = Depends(get_db), user: User | None = Depends(_get_session_user)):
    sport = _normalize_sport(body.sport)
    normalized_class = _normalize_competition_class(body.competition_class)
    competition = db.get(CompetitionClass, normalized_class)
    if sport == "FOOTBALL" and not competition:
        raise HTTPException(status_code=400, detail="Unknown competition class")

    name_match = MATCH_NAME_PATTERN.match(body.name.strip())
    if name_match:
        if name_match.group("class") != normalized_class:
            raise HTTPException(status_code=400, detail="Competition class does not match match name format")
        if int(name_match.group("round")) != body.round_number:
            raise HTTPException(status_code=400, detail="Round number does not match match name format")
        home_team = name_match.group("home").strip()
        away_team = name_match.group("away").strip()
    elif sport in {"BASKETBALL", "FUTSAL"}:
        raw_teams = body.name.strip().split(" vs ")
        if len(raw_teams) != 2 or not raw_teams[0].strip() or not raw_teams[1].strip():
            raise HTTPException(status_code=400, detail=f"{sport.title()} match name must include 'HOME vs AWAY'")
        home_team = raw_teams[0].strip()
        away_team = raw_teams[1].strip()
    else:
        raise HTTPException(status_code=400, detail="Match name must follow '[CLASS | 1R] HOME vs AWAY' format")

    first_half_minutes = body.first_half_minutes or (competition.first_half_minutes if competition else int((body.metadata or {}).get("period_minutes", 10)))
    second_half_minutes = body.second_half_minutes or (competition.second_half_minutes if competition else int((body.metadata or {}).get("period_minutes", 10)))
    extra_first_half_minutes = int(getattr(competition, "extra_first_half_minutes", None) or 15) if competition else 15
    extra_second_half_minutes = int(getattr(competition, "extra_second_half_minutes", None) or 15) if competition else 15
    metadata = dict(body.metadata or {})
    if sport == "FUTSAL" and metadata.get("period_mode") == "SINGLE":
        # Use existing metadata and response fields; no broadcast schema change.
        second_half_minutes = 0
        metadata["match_minutes"] = first_half_minutes
    metadata["sport"] = sport
    if sport == "FOOTBALL":
        # New football matches opt in by default; an explicit false is the
        # lightweight per-match switch that keeps Chromium rendering idle.
        metadata["broadcast_enabled"] = metadata.get("broadcast_enabled") is not False
    metadata["stream_mode"] = body.stream_mode
    metadata["home_team"] = home_team
    metadata["away_team"] = away_team
    metadata["first_half_minutes"] = first_half_minutes
    metadata["second_half_minutes"] = second_half_minutes
    metadata["extra_first_half_minutes"] = extra_first_half_minutes
    metadata["extra_second_half_minutes"] = extra_second_half_minutes
    row = Match(
        id=uuid.uuid4(),
        name=body.name,
        sport=sport,
        competition_class=normalized_class,
        round_number=body.round_number,
        first_half_minutes=first_half_minutes,
        second_half_minutes=second_half_minutes,
        extra_first_half_minutes=extra_first_half_minutes,
        extra_second_half_minutes=extra_second_half_minutes,
        hls_url=body.hls_url,
        metadata_json=metadata,
        operator_id=user.id if user and body.assign_operator else None,
    )

    ingest_url, ingest_protocol = _resolve_ingest_fields(body.ingest_url, body.srt_url, body.ingest_protocol)
    if ingest_protocol:
        metadata["ingest_protocol"] = ingest_protocol
    if ingest_url:
        metadata["ingest_url"] = ingest_url

    if sport == "FOOTBALL" and body.stream_mode == "STREAM" and (ingest_url or ingest_protocol == "RTMP"):
        try:
            start_data = _gateway_start_stream(row.id, ingest_url, ingest_protocol)
            row.hls_url = _normalize_hls_url(start_data["hls_url"])
            metadata["ingest_protocol"] = start_data.get("ingest_protocol") or ingest_protocol
            metadata["ingest_url"] = start_data.get("source_url") or ingest_url
            if start_data.get("rtmp"):
                metadata["rtmp"] = start_data["rtmp"]
            metadata.pop("stream_attach_error", None)
        except HTTPException as ex:
            # Match creation must not fail even when gateway attachment fails.
            # Operator can retry via the match page Attach RTMP/SRT controls.
            metadata["stream_attach_error"] = str(ex.detail)

    row.metadata_json = metadata
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_match(row)


@app.post("/api/matches/{match_id}/stream/srt")
def attach_srt_stream(match_id: UUID, body: AttachSrtRequest, db: Session = Depends(get_db)):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    if (row.metadata_json or {}).get("stream_mode") == "MANUAL":
        raise HTTPException(status_code=409, detail="Manual matches do not use streaming")

    start_data = _gateway_start_stream(match_id, body.srt_url, "SRT")
    metadata = dict(row.metadata_json or {})
    metadata["ingest_protocol"] = "SRT"
    metadata["ingest_url"] = body.srt_url
    row.metadata_json = metadata
    row.hls_url = _normalize_hls_url(start_data["hls_url"])
    db.commit()
    db.refresh(row)
    return {
        "ok": True,
        "match_id": str(row.id),
        "ingest_url": body.srt_url,
        "ingest_protocol": "SRT",
        "hls_url": _normalize_hls_url(row.hls_url),
    }


@app.post("/api/matches/{match_id}/stream")
def attach_ingest_stream(match_id: UUID, body: AttachIngestRequest, db: Session = Depends(get_db)):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    if (row.metadata_json or {}).get("stream_mode") == "MANUAL":
        raise HTTPException(status_code=409, detail="Manual matches do not use streaming")

    ingest_url, ingest_protocol = _resolve_ingest_fields(body.ingest_url, body.srt_url, body.ingest_protocol)
    if not ingest_url and ingest_protocol != "RTMP":
        raise HTTPException(status_code=400, detail="ingest_url is required unless ingest_protocol is RTMP")

    start_data = _gateway_start_stream(match_id, ingest_url, ingest_protocol)
    metadata = dict(row.metadata_json or {})
    metadata["ingest_protocol"] = start_data.get("ingest_protocol") or ingest_protocol
    metadata["ingest_url"] = start_data.get("source_url") or ingest_url
    if start_data.get("rtmp"):
        metadata["rtmp"] = start_data["rtmp"]
    row.metadata_json = metadata
    row.hls_url = _normalize_hls_url(start_data["hls_url"])
    db.commit()
    db.refresh(row)
    return {
        "ok": True,
        "match_id": str(row.id),
        "ingest_protocol": metadata.get("ingest_protocol"),
        "ingest_url": metadata.get("ingest_url"),
        "hls_url": _normalize_hls_url(row.hls_url),
        "rtmp": metadata.get("rtmp"),
    }


@app.post("/api/matches/{match_id}/stream/clear")
def clear_match_stream(match_id: UUID, db: Session = Depends(get_db), user: User | None = Depends(_get_session_user)):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    if (row.metadata_json or {}).get("stream_mode") == "MANUAL":
        raise HTTPException(status_code=409, detail="Manual matches do not use streaming")
    _gateway_clear_stream(match_id)
    _audit(db, "STREAM_CLEAR", "match", actor=user, target_id=str(row.id), match_id=row.id, severity="WARN")
    db.commit()
    return {"ok": True, "match_id": str(row.id)}


@app.post("/api/matches/{match_id}/stream/stop")
def stop_match_stream(match_id: UUID, db: Session = Depends(get_db), user: User | None = Depends(_get_session_user)):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    if (row.metadata_json or {}).get("stream_mode") == "MANUAL":
        raise HTTPException(status_code=409, detail="Manual matches do not use streaming")

    gateway_base = os.getenv("GATEWAY_API_BASE", "http://host.docker.internal:8090").rstrip("/")
    if not gateway_base:
        raise HTTPException(status_code=500, detail="GATEWAY_API_BASE not configured")

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(f"{gateway_base}/matches/{match_id}/stop")
            resp.raise_for_status()
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"gateway stop failed: {ex}") from ex

    _audit(db, "STREAM_STOP", "match", actor=user, target_id=str(row.id), match_id=row.id, severity="WARN")
    db.commit()
    return {"ok": True, "match_id": str(row.id)}


@app.post("/api/matches/{match_id}/possession/reset")
def reset_match_possession(
    match_id: UUID,
    body: PossessionResetRequest,
    confirm_live_action: bool = Query(default=False),
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    row = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    _guard_live_dangerous_action(row, db, confirm_live_action=confirm_live_action, action_label="Possession reset")
    resolved_user_id = _resolve_user_id(body.user_id, session_user)
    _require_write_lock(row, session_user)

    db.query(PossessionSegment).filter(PossessionSegment.match_id == match_id).delete(synchronize_session=False)

    bins = db.query(DominanceBin).filter(DominanceBin.match_id == match_id).all()
    for b in bins:
        b.home_poss_ms = 0
        b.away_poss_ms = 0
        recompute_dominance(b)

    db.commit()
    _audit(
        db,
        "POSSESSION_RESET",
        "match",
        actor=session_user,
        target_id=str(row.id),
        match_id=row.id,
        severity="WARN",
        details={"confirmed_live_action": confirm_live_action, "requested_by": resolved_user_id},
    )
    db.commit()
    return {"ok": True, "match_id": str(row.id)}


@app.post("/api/matches/{match_id}/events/reset")
def reset_match_events(
    match_id: UUID,
    body: EventsResetRequest,
    confirm_live_action: bool = Query(default=False),
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    row = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    _guard_live_dangerous_action(row, db, confirm_live_action=confirm_live_action, action_label="Event reset")
    resolved_user_id = _resolve_user_id(body.user_id, session_user)
    _require_write_lock(row, session_user)

    event_count = db.query(Event).filter(Event.match_id == match_id).delete(synchronize_session=False)
    db.query(LaneSegment).filter(LaneSegment.match_id == match_id).delete(synchronize_session=False)

    bins = db.query(DominanceBin).filter(DominanceBin.match_id == match_id).all()
    for b in bins:
        b.home_xg = 0.0
        b.away_xg = 0.0
        b.home_attack_score = 0.0
        b.away_attack_score = 0.0
        recompute_dominance(b)

    db.commit()
    _audit(
        db,
        "EVENTS_RESET",
        "match",
        actor=session_user,
        target_id=str(row.id),
        match_id=row.id,
        severity="WARN",
        details={"confirmed_live_action": confirm_live_action, "deleted_events": event_count, "requested_by": resolved_user_id},
    )
    db.commit()
    return {"ok": True, "match_id": str(row.id), "deleted_events": event_count}


@app.get("/api/matches/{match_id}/stream/rtmp-info")
def get_rtmp_info(match_id: UUID, db: Session = Depends(get_db)):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    return _gateway_rtmp_info(match_id)


@app.get("/api/matches")
def list_matches(
    response: Response,
    sport: str | None = Query(default=None),
    include_fpa_manual: bool = Query(default=True),
    compact: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    # Match list has long been a public read endpoint. Cache compact list
    # variants briefly at the edge; write paths and authenticated endpoints are
    # deliberately excluded from CloudFront cache behaviours.
    response.headers["Cache-Control"] = "public, max-age=15, s-maxage=30"
    cache_key = ("list_matches", _normalize_sport(sport) if sport else "", include_fpa_manual, compact)
    cached = _cache_get(_match_response_cache, cache_key)
    if cached is not None:
        return cached
    query = db.query(Match)
    if sport:
        query = query.filter(Match.sport == _normalize_sport(sport))
    if not include_fpa_manual:
        query = query.filter(Match.competition_class != "FPA")
    rows = query.order_by(desc(Match.created_at)).all()
    return _cache_set(_match_response_cache, cache_key, [_serialize_match(r, compact=compact) for r in rows])


@app.get("/api/dashboard/matches")
def list_dashboard_matches(
    sport: str = Query(default="FOOTBALL"),
    archived: bool = Query(default=False),
    competition_class: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=7, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    """Dashboard list paging, avoiding a full historical match download on every refresh."""
    sport_code = _normalize_sport(sport)
    class_code = (competition_class or "").strip().upper()
    scope = db.query(Match).filter(
        Match.sport == sport_code,
        Match.competition_class != "FPA",
    )
    active_scope = scope.filter(Match.archived.is_(False))
    archived_scope = scope.filter(Match.archived.is_(True))
    page_scope = archived_scope if archived else active_scope
    if class_code:
        page_scope = page_scope.filter(Match.competition_class == class_code)
    # 경기 검색 — 목록이 7개씩 서버에서 나뉘어 와서, 화면에서만 거르면 지금 쪽 안에서만 찾게 된다.
    # 경기 이름(`[대회 | 29R] 홈 vs 원정`)에서 띄어쓰기를 무시하고 찾는다("FC 강릉" → "FC강릉").
    needle = re.sub(r"\s+", "", q or "")
    if needle:
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        page_scope = page_scope.filter(
            func.replace(Match.name, " ", "").ilike(f"%{escaped}%", escape="\\")
        )

    # These inexpensive aggregate counts keep the existing overview cards
    # accurate without forcing the browser to receive every historical row.
    active_total = active_scope.order_by(None).count()
    archived_total = archived_scope.order_by(None).count()
    assigned_total = active_scope.filter(Match.operator_id.isnot(None)).order_by(None).count()
    rtmp_total = active_scope.filter(
        Match.metadata_json["ingest_protocol"].astext == "RTMP"
    ).order_by(None).count()
    total = page_scope.order_by(None).count()
    rows = page_scope.order_by(desc(Match.created_at)).offset(offset).limit(limit).all()
    class_rows = (
        scope.with_entities(Match.competition_class)
        .distinct()
        .order_by(Match.competition_class)
        .all()
    )
    return {
        "items": [_serialize_match(row, compact=True) for row in rows],
        "total": total,
        "active_total": active_total,
        "archived_total": archived_total,
        "assigned_total": assigned_total,
        "rtmp_total": rtmp_total,
        "class_options": [str(row[0]) for row in class_rows if row[0]],
    }


def _dashboard_bootstrap_payload(
    *,
    sport: str,
    archived: bool,
    competition_class: str | None,
    limit: int,
    offset: int,
    db: Session,
) -> dict:
    """Build the dashboard's current page and summary values in one place."""
    sport_code = _normalize_sport(sport)
    class_code = (competition_class or "").strip().upper()
    scope = db.query(Match).filter(Match.sport == sport_code, Match.competition_class != "FPA")
    active_scope = scope.filter(Match.archived.is_(False))
    archived_scope = scope.filter(Match.archived.is_(True))
    page_scope = archived_scope if archived else active_scope
    if class_code:
        page_scope = page_scope.filter(Match.competition_class == class_code)
    class_rows = scope.with_entities(Match.competition_class).distinct().order_by(Match.competition_class).all()
    return {
        "items": [_serialize_match(row, compact=True) for row in page_scope.order_by(desc(Match.created_at)).offset(offset).limit(limit).all()],
        "total": page_scope.order_by(None).count(),
        "active_total": active_scope.order_by(None).count(),
        "archived_total": archived_scope.order_by(None).count(),
        "assigned_total": active_scope.filter(Match.operator_id.isnot(None)).order_by(None).count(),
        "rtmp_total": active_scope.filter(Match.metadata_json["ingest_protocol"].astext == "RTMP").order_by(None).count(),
        "class_options": [str(row[0]) for row in class_rows if row[0]],
    }


@app.get("/api/dashboard/bootstrap")
def get_dashboard_bootstrap(
    sport: str = Query(default="FOOTBALL"),
    archived: bool = Query(default=False),
    competition_class: str | None = Query(default=None),
    limit: int = Query(default=7, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """One startup request for the console dashboard, instead of five round trips."""
    try:
        stream_status = _gateway_status()
    except HTTPException as ex:
        stream_status = {"ok": False, "lines": [], "running_match_ids": [], "detail": ex.detail}
    schedule_rows = db.query(ScheduleEntry).order_by(
        ScheduleEntry.match_date.asc(), ScheduleEntry.kickoff_time.asc(), ScheduleEntry.home_team.asc()
    ).all()
    class_rows = db.query(CompetitionClass).order_by(CompetitionClass.code.asc()).all()
    return {
        "user": {"id": user.id, "name": user.name, "role": user.role},
        "matches": _dashboard_bootstrap_payload(
            sport=sport, archived=archived, competition_class=competition_class,
            limit=limit, offset=offset, db=db,
        ),
        "competition_classes": [_serialize_competition_class(row) for row in class_rows],
        "schedule_entries": [_serialize_schedule_entry(row) for row in schedule_rows],
        "stream_status": stream_status,
    }


@app.get("/api/matches/page")
def list_match_page(
    sport: str = Query(default="FOOTBALL"),
    archived: bool | None = Query(default=None),
    q: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    compact: bool = Query(default=True),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    """General paged match list for non-dashboard tools; never download history by default."""
    query = db.query(Match).filter(Match.sport == _normalize_sport(sport))
    if archived is not None:
        query = query.filter(Match.archived.is_(archived))
    needle = re.sub(r"\s+", "", q or "")
    if needle:
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        filters = [func.replace(Match.name, " ", "").ilike(f"%{escaped}%", escape="\\")]
        if re.fullmatch(r"[\d.\-]+", needle):
            date_needle = escaped.replace(".", "-")
            filters.extend(Match.metadata_json[key].astext.ilike(f"%{date_needle}%", escape="\\") for key in ("match_date", "game_date", "scheduled_at", "kickoff_at", "date"))
        query = query.filter(or_(*filters))
    total = query.order_by(None).count()
    rows = query.order_by(desc(Match.created_at), desc(Match.id)).offset(offset).limit(limit).all()
    return {"items": [_serialize_match(row, compact=compact) for row in rows], "total": total, "limit": limit, "offset": offset}


@app.get("/api/fpa/replay-matches")
def list_fpa_replay_matches(db: Session = Depends(get_db), _user: User = Depends(_require_session_user)):
    """Return only active Football matches that actually contain a persisted dual replay scene.

    The old client loaded every football match then issued one saved-log request
    per match. This server-side join collapses hundreds of high-latency calls
    into one small response.
    """
    rows = (
        db.query(FpaSavedLog, Match)
        .join(Match, Match.id == FpaSavedLog.match_id)
        .filter(Match.sport == "FOOTBALL", Match.archived.is_(False))
        .order_by(desc(Match.created_at))
        .all()
    )
    items = []
    for saved, match in rows:
        saved_rows = list(saved.rows or [])
        saved_logs = list(saved.logs or [])
        has_replay = any(
            isinstance(row, dict) and (row.get("SceneIndex") or row.get("SceneState") or row.get("DualState"))
            for row in saved_rows
        ) or any("DualState" in str(log) for log in saved_logs)
        if has_replay:
            items.append({"match": _serialize_match(match, compact=True), "saved": _serialize_fpa_saved_log(saved, match.id)})
    return {"items": items}


@app.get("/api/fpa/matches")
def list_fpa_matches(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    competition_class: str | None = Query(default=None),
    round_number: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, max_length=80),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    """FPA 경기 선택기 전용 페이지 조회.

    일반 /matches는 다른 화면의 전체 목록 호환성을 위해 유지한다. FPA는 경기 수가
    쌓여도 필요한 30건만 받아야 하므로, 서버에서 필터·검색·페이지를 처리한다.
    """
    base_query = db.query(Match)
    class_code = (competition_class or "").strip().upper()
    if class_code:
        base_query = base_query.filter(Match.competition_class == class_code)
    if round_number is not None:
        base_query = base_query.filter(Match.round_number == round_number)
    search_text = (search or "").strip()
    if search_text:
        base_query = base_query.filter(Match.name.ilike(f"%{search_text}%"))

    total = base_query.order_by(None).count()
    rows = (
        base_query
        .order_by(desc(Match.created_at))
        .offset(offset)
        .limit(limit)
        .all()
    )

    # 드롭다운 값은 현재 30건이 아니라 전체 경기 기준으로 제공한다. 대회를 먼저
    # 고르고 라운드를 좁혀도 페이지 밖의 경기를 놓치지 않는다.
    class_rows = db.query(Match.competition_class).distinct().order_by(Match.competition_class).all()
    round_query = db.query(Match.round_number)
    if class_code:
        round_query = round_query.filter(Match.competition_class == class_code)
    round_rows = round_query.distinct().order_by(Match.round_number).all()
    return {
        "items": [_serialize_match(row, compact=True) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
        "class_options": [str(row[0]) for row in class_rows if row[0]],
        "round_options": [int(row[0]) for row in round_rows if row[0] is not None],
    }


@app.get("/api/broadcast/matches/{match_id}/state")
def get_broadcast_state(match_id: UUID, db: Session = Depends(get_db)):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    return _broadcast_state(match_obj)


@app.post("/api/broadcast/matches/{match_id}/state")
def put_broadcast_state(
    match_id: UUID,
    body: dict = Body(default_factory=dict),
    db: Session = Depends(get_db),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    metadata = dict(match_obj.metadata_json or {})
    previous = _broadcast_state(match_obj, include_branding_sources=True)
    allowed_graphics = {None, "ATTACK_DIRECTION_HOME", "ATTACK_DIRECTION_AWAY", "XG"}
    allowed_events = {None, "GOAL", "YELLOW_CARD", "RED_CARD", "SUBSTITUTION"}
    allowed_fullscreen = {None, "LINEUP", "HALFTIME", "FULLTIME", "MATCH_DOMINANCE"}
    next_state = {
        **previous,
        "scoreboard_visible": bool(body.get("scoreboard_visible", previous["scoreboard_visible"])),
        "possession_visible": bool(body.get("possession_visible", previous.get("possession_visible"))),
        "active_graphic": body.get("active_graphic", previous.get("active_graphic")),
        "selected_xg_event_id": body.get("selected_xg_event_id", previous.get("selected_xg_event_id")),
        "event_graphic": body.get("event_graphic", previous.get("event_graphic")),
        "fullscreen_graphic": body.get("fullscreen_graphic", previous.get("fullscreen_graphic")),
        "fullscreen_image_urls": previous.get("fullscreen_image_urls") if isinstance(previous.get("fullscreen_image_urls"), dict) else {},
        "theme_id": str(body.get("theme_id", previous.get("theme_id") or "fineplay_dark")),
        "home_label": str(body.get("home_label", previous.get("home_label") or "Home")).strip()[:20] or "Home",
        "away_label": str(body.get("away_label", previous.get("away_label") or "Away")).strip()[:20] or "Away",
        "home_color": str(body.get("home_color", previous.get("home_color") or "#ff7900")).strip(),
        "away_color": str(body.get("away_color", previous.get("away_color") or "#3d22f3")).strip(),
        # Logo files are managed by the dedicated upload endpoint below.  A
        # state-control request must never clear an existing logo merely
        # because a stale client submits an empty field.
        "home_logo_url": (
            str(body.get("home_logo_url")).strip()[:500]
            if str(body.get("home_logo_url") or "").strip()
            else previous.get("home_logo_url") or ""
        ),
        "away_logo_url": (
            str(body.get("away_logo_url")).strip()[:500]
            if str(body.get("away_logo_url") or "").strip()
            else previous.get("away_logo_url") or ""
        ),
        "home_score": body.get("home_score", previous.get("home_score")),
        "away_score": body.get("away_score", previous.get("away_score")),
        "event_payload": body.get("event_payload", previous.get("event_payload")),
        "sequence": int(previous.get("sequence") or 0) + 1,
        "updated_at": datetime.utcnow().isoformat(),
    }
    clock_action = body.get("clock_action")
    if clock_action:
        current_clock_ms = _broadcast_clock_ms(previous)
        if clock_action == "start":
            next_state["clock_ms"] = current_clock_ms
            next_state["clock_running"] = True
            next_state["clock_started_at"] = datetime.utcnow().isoformat()
        elif clock_action == "pause":
            next_state["clock_ms"] = current_clock_ms
            next_state["clock_running"] = False
            next_state["clock_started_at"] = None
        elif clock_action == "reset":
            next_state["clock_ms"] = 0
            next_state["clock_running"] = False
            next_state["clock_started_at"] = None
        else:
            raise HTTPException(status_code=400, detail="Unsupported clock_action")
    if "clock_ms" in body:
        next_state["clock_ms"] = max(0, int(body.get("clock_ms") or 0))
        next_state["clock_started_at"] = datetime.utcnow().isoformat() if next_state.get("clock_running") else None
    if next_state["active_graphic"] not in allowed_graphics:
        raise HTTPException(status_code=400, detail="Unsupported active_graphic")
    if next_state["event_graphic"] not in allowed_events:
        raise HTTPException(status_code=400, detail="Unsupported event_graphic")
    if next_state["fullscreen_graphic"] not in allowed_fullscreen:
        raise HTTPException(status_code=400, detail="Unsupported fullscreen_graphic")
    for key in ("home_color", "away_color"):
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(next_state.get(key) or "")):
            raise HTTPException(status_code=400, detail=f"Unsupported {key}")
    for key in ("home_score", "away_score"):
        if next_state.get(key) is not None:
            next_state[key] = max(0, int(next_state.get(key) or 0))
    next_state = mark_manual_branding(next_state, body)
    metadata["broadcast"] = next_state
    if body.get("branding_reset") is True:
        metadata = reset_branding(metadata)
        next_state = {**metadata["broadcast"], **resolve_branding(metadata, team_logo_urls(match_obj, db))}
        metadata["broadcast"] = next_state
    match_obj.metadata_json = metadata
    db.commit()
    _broadcast_snapshot_cache.pop(str(match_id), None)
    if any(key in body for key in {"home_label", "away_label", "home_color", "away_color", "home_logo_url", "away_logo_url", "branding_reset"}):
        _queue_broadcast_branding_refresh(match_id)
    return {key: value for key, value in next_state.items() if key != "branding_sources"}


@app.post("/api/broadcast/matches/{match_id}/logo")
async def upload_broadcast_logo(
    match_id: UUID,
    team: str = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    team_key = team.upper()
    if team_key not in {"HOME", "AWAY"}:
        raise HTTPException(status_code=400, detail="Unsupported team")
    original_suffix = Path(file.filename or "").suffix.lower()
    suffix = original_suffix if original_suffix in {".png", ".jpg", ".jpeg", ".webp"} else ".png"
    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=400, detail="Empty logo file")
    if len(payload) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Logo file is too large")
    try:
        with Image.open(io.BytesIO(payload)) as image:
            image.verify()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Unsupported logo image") from exc

    BROADCAST_LOGO_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{match_id}_{team_key.lower()}_{uuid.uuid4().hex[:8]}{suffix}"
    path = _broadcast_logo_path(filename)
    path.write_bytes(payload)

    metadata = dict(match_obj.metadata_json or {})
    previous = _broadcast_state(match_obj, include_branding_sources=True)
    next_state = {
        **previous,
        f"{team_key.lower()}_logo_url": f"/api/broadcast/assets/logos/{filename}",
        "sequence": int(previous.get("sequence") or 0) + 1,
        "updated_at": datetime.utcnow().isoformat(),
    }
    next_state = mark_manual_branding(next_state, {f"{team_key.lower()}_logo_url": next_state[f"{team_key.lower()}_logo_url"]})
    metadata["broadcast"] = next_state
    match_obj.metadata_json = metadata
    db.commit()
    _broadcast_snapshot_cache.pop(str(match_id), None)
    _queue_broadcast_branding_refresh(match_id)
    return {key: value for key, value in next_state.items() if key != "branding_sources"}


@app.post("/api/broadcast/matches/{match_id}/fullscreen-image")
async def upload_broadcast_fullscreen_image(
    match_id: UUID,
    scene: str = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    scene_key = scene.upper()
    if scene_key not in {"LINEUP", "HALFTIME", "FULLTIME", "MATCH_DOMINANCE"}:
        raise HTTPException(status_code=400, detail="Unsupported fullscreen scene")
    original_suffix = Path(file.filename or "").suffix.lower()
    suffix = original_suffix if original_suffix in {".png", ".jpg", ".jpeg", ".webp"} else ".png"
    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=400, detail="Empty fullscreen image")
    if len(payload) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Fullscreen image is too large")
    try:
        with Image.open(io.BytesIO(payload)) as image:
            image.verify()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Unsupported fullscreen image") from exc

    BROADCAST_LOGO_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{match_id}_fullscreen_{scene_key.lower()}_{uuid.uuid4().hex[:8]}{suffix}"
    path = _broadcast_logo_path(filename)
    path.write_bytes(payload)

    metadata = dict(match_obj.metadata_json or {})
    previous = _broadcast_state(match_obj, include_branding_sources=True)
    fullscreen_image_urls = dict(previous.get("fullscreen_image_urls") or {})
    fullscreen_image_urls[scene_key] = f"/api/broadcast/assets/logos/{filename}"
    next_state = {
        **previous,
        "fullscreen_image_urls": fullscreen_image_urls,
        "sequence": int(previous.get("sequence") or 0) + 1,
        "updated_at": datetime.utcnow().isoformat(),
    }
    metadata["broadcast"] = next_state
    match_obj.metadata_json = metadata
    db.commit()
    _broadcast_snapshot_cache.pop(str(match_id), None)
    return {key: value for key, value in next_state.items() if key != "branding_sources"}


@app.get("/api/broadcast/assets/logos/{filename}")
def get_broadcast_logo(filename: str):
    path = _broadcast_logo_path(filename)
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Logo not found")
    return FileResponse(str(path))


@app.get("/api/broadcast/matches/{match_id}/snapshot")
def get_broadcast_snapshot(match_id: UUID, view: str | None = Query(default=None), db: Session = Depends(get_db)):
    if view == "scoreboard":
        match_obj = db.get(Match, match_id)
        if not match_obj:
            raise HTTPException(status_code=404, detail="Match not found")
        return _build_scoreboard_broadcast_snapshot(match_obj, db)
    now = time.monotonic()
    cache_key = str(match_id)
    cached = _broadcast_snapshot_cache.get(cache_key)
    if cached and now - cached[0] < BROADCAST_SNAPSHOT_CACHE_TTL_SECONDS:
        return cached[1]
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    snapshot = _build_broadcast_snapshot(match_obj, db)
    _broadcast_snapshot_cache[cache_key] = (now, snapshot)
    return snapshot


@app.get("/api/broadcast/v1/live-matches")
def list_broadcast_live_matches(
    competition_class: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
):
    """Public showroom index with FPC-style competition filtering and paging.

    Current matches remain at the top, while a match that was genuinely used
    for broadcast stays visible after FPC archives it.  Old non-broadcast
    archive records are deliberately excluded so the showroom does not become
    a general match database.
    """
    rows = (
        db.query(Match)
        .filter(Match.sport == "FOOTBALL")
        .order_by(Match.created_at.desc())
        .all()
    )
    # The completed 90-minute fixture is linked from the demo room and should
    # not look like an operator-created live fixture in the normal index.
    rows = [
        row for row in rows
        if not _is_completed_broadcast_demo(row)
        and _broadcast_graphics_enabled(row)
        and (not row.archived or any(_broadcast_assets_manifest(row).get(key) for key in ("live", "archive", "xg_goals", "dominance")))
    ]
    rows.sort(
        key=lambda row: (
            bool(row.archived),
            -(row.archived_at or row.created_at).timestamp(),
        )
    )
    competition_classes = sorted({_normalize_competition_class(row.competition_class) for row in rows})
    selected_class = _normalize_competition_class(competition_class) if competition_class else None
    if selected_class:
        rows = [row for row in rows if _normalize_competition_class(row.competition_class) == selected_class]
    total = len(rows)
    page_rows = rows[(page - 1) * page_size:page * page_size]
    return {
        "generated_at": datetime.utcnow().isoformat(),
        "matches": [_broadcast_public_match(row, db) for row in page_rows],
        "competition_classes": competition_classes,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": max(1, math.ceil(total / page_size)),
        },
    }


@app.get("/api/broadcast/v1/demo-90m")
def get_completed_broadcast_demo(db: Session = Depends(get_db)):
    """Return the persisted fixture used by the public completed-match room."""
    row = _completed_broadcast_demo_match(db)
    if not row:
        raise HTTPException(status_code=404, detail="Completed broadcast demo has not been rendered yet")
    return _broadcast_public_match(row, db)


@app.get('/api/broadcast/v1/channels/uccc')
def get_uccc_broadcast_channel(response: Response, db: Session = Depends(get_db)):
    """Public OBS readers see only the currently selected broadcast match."""
    response.headers['Cache-Control'] = 'no-store'
    channel = db.get(BroadcastChannel, 'uccc')
    match = db.get(Match, channel.match_id) if channel and channel.match_id else None
    if match and not _broadcast_graphics_enabled(match):
        match = None
    return {'match': _broadcast_public_match(match, db) if match else None}


@app.post('/api/broadcast/v1/channels/uccc/select')
def select_uccc_broadcast_match(body: dict = Body(...), db: Session = Depends(get_db), user: User = Depends(_require_session_user)):
    """Explicit compare-and-swap prevents a stale page switching the wrong match."""
    if 'expected_match_id' not in body:
        raise HTTPException(status_code=400, detail='현재 연결 경기를 다시 확인해 주세요.')
    try:
        match_id = UUID(str(body.get('match_id')))
        expected = UUID(str(body['expected_match_id'])) if body['expected_match_id'] is not None else None
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail='경기 정보가 올바르지 않습니다.')
    match = db.get(Match, match_id)
    if not match:
        raise HTTPException(status_code=404, detail='경기를 찾을 수 없습니다.')
    _require_match_not_archived(match)
    _require_write_lock(match, user)
    if _normalize_sport(match.sport) != 'FOOTBALL' or _normalize_competition_class(match.competition_class) != 'UCCC' or not _broadcast_graphics_enabled(match):
        raise HTTPException(status_code=409, detail='방송 그래픽을 사용하는 UCCC 축구 경기만 연결할 수 있습니다.')
    channel = db.query(BroadcastChannel).filter_by(id='uccc').with_for_update().first()
    previous = channel.match_id if channel else None
    if previous != expected:
        raise HTTPException(status_code=409, detail='다른 운영자가 연결 경기를 변경했습니다. 현재 연결을 다시 확인해 주세요.')
    if not channel:
        channel = BroadcastChannel(id='uccc')
        db.add(channel)
    channel.match_id = match_id
    channel.updated_at = datetime.utcnow()
    channel.updated_by = user.id
    db.add(AuditLog(actor_id=user.id, actor_name=user.name, actor_role=user.role, action='BROADCAST_CHANNEL_SELECT', target_type='broadcast_channel', target_id='uccc', match_id=str(match_id), details={'previous_match_id': str(previous) if previous else None}))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail='다른 운영자가 연결 경기를 변경했습니다. 현재 연결을 다시 확인해 주세요.') from exc
    return {'match': _broadcast_public_match(match, db)}


@app.get("/api/broadcast/v1/matches/{match_id}")
def get_broadcast_showroom_match(match_id: UUID, db: Session = Depends(get_db)):
    row = _require_football_match_for_partner(match_id, db)
    if not _broadcast_graphics_enabled(row):
        raise HTTPException(status_code=404, detail="Broadcast graphics are disabled for this match")
    return _broadcast_public_match(row, db)


@app.get("/api/broadcast/v1/matches/{match_id}/combined/{locator:path}")
def get_legacy_broadcast_combined(match_id: UUID, locator: str, db: Session = Depends(get_db)):
    """Combine the saved layers for cards created before combined PNGs existed."""
    match = _require_football_match_for_partner(match_id, db)
    if not _broadcast_graphics_enabled(match):
        raise HTTPException(status_code=404, detail="Broadcast graphics are disabled for this match")
    parts = locator.split("/")
    if not (len(parts) == 2 and parts[0] in ("live", "xg_goals", "dominance") or len(parts) == 3 and parts[0] == "archive"):
        raise HTTPException(status_code=404, detail="Broadcast graphic not found")
    asset: Any = _broadcast_assets_manifest(match)
    for part in parts:
        asset = asset.get(part) if isinstance(asset, dict) else None
    if not isinstance(asset, dict) or not asset.get("background_url") or not asset.get("asset_url"):
        raise HTTPException(status_code=404, detail="Broadcast graphic not found")
    store = BroadcastAssetStore()
    try:
        png = composite_asset_pair(store.read_asset_url(asset["background_url"], str(match_id)), store.read_asset_url(asset["asset_url"], str(match_id)))
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(status_code=404, detail="Saved broadcast layers are unavailable") from exc
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=55, must-revalidate" if parts[0] == "live" else "public, max-age=31536000, immutable"})


@app.post("/api/broadcast/v1/matches/{match_id}/refresh")
def refresh_broadcast_assets(
    match_id: UUID,
    finalize: bool = Query(default=False),
    _auth: None = Depends(_require_broadcast_ingest_key),
    db: Session = Depends(get_db),
):
    """FPC can call this after pushing new data instead of waiting for the minute worker."""
    row = _require_football_match_for_partner(match_id, db)
    if not _broadcast_graphics_enabled(row):
        raise HTTPException(status_code=409, detail="Broadcast graphics are disabled for this match")
    manifest = _refresh_broadcast_assets(row, db, force=finalize)
    if manifest is None:
        raise HTTPException(status_code=409, detail="Match has not started; use finalize=true only after the final data write")
    return {"ok": True, "match_id": str(match_id), "assets": manifest}


@app.get("/api/broadcast/assets/{asset_path:path}")
def get_broadcast_asset(asset_path: str):
    """Development fallback. Production returns the CDN URL directly from manifests."""
    store = BroadcastAssetStore()
    try:
        path = store.resolve_local(asset_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid asset path") from exc
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Asset is served from configured CDN")
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Broadcast asset not found")
    suffix = path.suffix.lower()
    media_type = "image/webp" if suffix == ".webp" else "image/png"
    is_latest = "/live/" in f"/{asset_path}" and "/latest/" in f"/{asset_path}" and path.name in ("asset.png", "combined.png")
    cache_control = "public, max-age=55, must-revalidate" if is_latest else "public, max-age=31536000, immutable"
    return FileResponse(str(path), media_type=media_type, headers={"Cache-Control": cache_control})


@app.post("/api/matches/{match_id}/archive")
def archive_match(
    match_id: UUID,
    body: ArchiveMatchRequest,
    confirm_live_action: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User | None = Depends(_get_session_user),
):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")

    if body.archived:
        _guard_live_dangerous_action(row, db, confirm_live_action=confirm_live_action, action_label="Archive")
        # Capture the final 90-minute slot before the match leaves the minute
        # worker's active set.  If the asset origin is unavailable, do not
        # silently archive a match without its promised public deliverables.
        _refresh_broadcast_assets(row, db, force=True)
        if body.stop_stream:
            _gateway_stop_stream(match_id)
        row.archived = True
        row.archived_at = datetime.utcnow()
        row.operator_id = None
    else:
        row.archived = False
        row.archived_at = None

    db.commit()
    db.refresh(row)
    _audit(
        db,
        "MATCH_ARCHIVE" if body.archived else "MATCH_RESTORE",
        "match",
        actor=user,
        target_id=str(row.id),
        match_id=row.id,
        severity="WARN" if body.archived else "INFO",
        details={"confirmed_live_action": confirm_live_action, "stop_stream": body.stop_stream},
    )
    db.commit()
    return _serialize_match(row)


@app.get("/api/admin/streams/status")
def get_admin_stream_status():
    # 대시보드에선 gateway 미가동이 정상적인 운영 상태일 수 있다. 5xx로 렌더를 실패시키지
    # 않고, 명시적인 offline 상태를 돌려줘 목록·일정 등 나머지 기능은 계속 사용 가능하게 한다.
    try:
        return _gateway_status()
    except HTTPException as ex:
        return {
            "ok": False,
            "lines": [],
            "running_match_ids": [],
            "detail": ex.detail,
        }


@app.get("/api/admin/schedule-slack/status")
def get_schedule_slack_status(db: Session = Depends(get_db), _user: User = Depends(_require_superuser)):
    today = datetime.now(KST).strftime("%Y-%m-%d")
    today_count = db.query(ScheduleEntry).filter(ScheduleEntry.match_date == today).count()
    recent_logs = (
        db.query(ScheduleNotificationLog)
        .order_by(ScheduleNotificationLog.sent_at.desc())
        .limit(10)
        .all()
    )
    return {
        "enabled": SCHEDULE_SLACK_ENABLED,
        "webhook_configured": bool(SCHEDULE_SLACK_WEBHOOK_URL),
        "google_chat_configured": bool(GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL),
        "slack_until": NOTIFY_SLACK_UNTIL.isoformat() if NOTIFY_SLACK_UNTIL else None,
        "slack_active": _schedule_slack_active(datetime.now(KST)),
        "daily_time_kst": f"{SCHEDULE_SLACK_DAILY_HOUR:02d}:{SCHEDULE_SLACK_DAILY_MINUTE:02d}",
        "reminder_minutes": SCHEDULE_SLACK_REMINDER_MINUTES,
        "check_seconds": SCHEDULE_SLACK_CHECK_SECONDS,
        "post_empty_daily": SCHEDULE_SLACK_POST_EMPTY_DAILY,
        "mention_map_configured": bool(_schedule_slack_mention_map()),
        "today": today,
        "today_match_count": today_count,
        "recent_notifications": [
            {
                "kind": row.kind,
                "target_date": row.target_date,
                "schedule_entry_id": row.schedule_entry_id,
                "sent_at": row.sent_at.isoformat(),
                "message_preview": row.message_preview,
            }
            for row in recent_logs
        ],
    }


@app.post("/api/admin/schedule-slack/send-daily")
async def send_schedule_slack_daily_now(
    target_date: str | None = Query(default=None),
    force: bool = Query(default=True),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    channels = _schedule_channels(datetime.now(KST))
    if not channels:
        raise HTTPException(status_code=400, detail="SCHEDULE_SLACK_WEBHOOK_URL / GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL is not configured")
    date_key = _validate_schedule_date(target_date or datetime.now(KST).strftime("%Y-%m-%d"))
    rows = _schedule_entries_for_date(db, date_key)
    if not rows and not SCHEDULE_SLACK_POST_EMPTY_DAILY and not force:
        return {"ok": True, "sent": False, "reason": "no matches", "target_date": date_key, "match_count": 0}

    now_kst = datetime.now(KST)
    message = _build_schedule_daily_message(date_key, rows, now_kst)
    dedupe_key = f"schedule-daily-manual:{date_key}:{uuid.uuid4()}" if force else f"schedule-daily:{date_key}"
    if not force:
        channels = _schedule_pending_channels(db, dedupe_key, now_kst)
        if not channels:
            return {"ok": True, "sent": False, "reason": "already sent", "target_date": date_key, "match_count": len(rows)}

    sent = await _deliver_schedule_notice(
        db, channels, message, kind="DAILY_MANUAL" if force else "DAILY", dedupe_key=dedupe_key,
        target_date=date_key, schedule_entry_id=None, thread_key=f"schedule-{date_key}",
    )
    return {"ok": True, "sent": sent, "target_date": date_key, "match_count": len(rows)}


@app.get("/api/admin/system")
def get_admin_system(db: Session = Depends(get_db), _user: User = Depends(_require_superuser)):
    try:
        gateway_status = _gateway_status()
    except HTTPException:
        gateway_status = {"ok": False, "lines": [], "running_match_ids": []}
    app_server = _local_resource_status()
    media_server = _media_control_status()
    highlight_worker = _highlight_worker_control_status()
    active_highlight_jobs = (
        db.query(HighlightJob)
        .filter(HighlightJob.status.in_(["queued", "processing"]))
        .count()
    )

    matches = db.query(Match).all()
    active_matches = [row for row in matches if not row.archived]
    streaming_matches = [row for row in active_matches if (row.metadata_json or {}).get("stream_mode") != "MANUAL"]
    manual_matches = [row for row in active_matches if (row.metadata_json or {}).get("stream_mode") == "MANUAL"]
    live_matches = [row for row in active_matches if _match_is_live(row.id, db)]

    alerts: list[dict] = []
    if not gateway_status.get("ok"):
        alerts.append({"severity": "HIGH", "title": "Gateway offline", "message": "Media page에서 gateway 상태와 HLS probe를 먼저 확인하세요."})
    if gateway_status.get("running_match_ids") and not streaming_matches:
        alerts.append({"severity": "MEDIUM", "title": "Orphan stream risk", "message": "실행 중 스트림은 있는데 활성 STREAM 매치 목록이 비어 있습니다."})
    if manual_matches and not streaming_matches:
        alerts.append({"severity": "INFO", "title": "Manual-only day candidate", "message": "현재 MANUAL 매치만 남아 있으면 media 서버 종료 검토가 가능합니다."})
    media_cpu = (media_server.get("metrics") or {}).get("cpu_average_percent")
    app_cpu = (app_server.get("metrics") or {}).get("cpu_average_percent")
    if isinstance(media_cpu, (int, float)) and media_cpu >= 80:
        alerts.append({"severity": "HIGH", "title": "Media CPU high", "message": f"Media 서버 CPU가 {media_cpu:.1f}%입니다. 10경기 운영 중이면 stream 수와 ffmpeg 상태를 확인하세요."})
    if isinstance(app_cpu, (int, float)) and app_cpu >= 80:
        alerts.append({"severity": "HIGH", "title": "App CPU high", "message": f"App 서버 CPU가 {app_cpu:.1f}%입니다. API 응답과 DB 상태를 확인하세요."})

    recent_audits = (
        db.query(AuditLog)
        .order_by(desc(AuditLog.created_at))
        .limit(12)
        .all()
    )

    return {
        "ok": True,
        "time": datetime.utcnow().isoformat(),
        "streams_enabled": bool(os.getenv("GATEWAY_API_BASE", "").strip()),
        "gateway_base": os.getenv("GATEWAY_API_BASE", "").strip() or None,
        "public_hls_base": PUBLIC_HLS_BASE,
        "system_monitor": {
            "enabled": SYSTEM_MONITOR_ENABLED,
            "slack_configured": bool(SYSTEM_MONITOR_SLACK_WEBHOOK_URL),
            "schedule_configured": bool(SYSTEM_MONITOR_SCHEDULE_CSV_URL),
            "prematch_minutes": SYSTEM_MONITOR_PREMATCH_MINUTES,
            "postmatch_minutes": SYSTEM_MONITOR_POSTMATCH_MINUTES,
            "active_check_seconds": SYSTEM_MONITOR_ACTIVE_CHECK_SECONDS,
            "idle_check_seconds": SYSTEM_MONITOR_IDLE_CHECK_SECONDS,
        },
        "schedule_slack": {
            "enabled": SCHEDULE_SLACK_ENABLED,
            "webhook_configured": bool(SCHEDULE_SLACK_WEBHOOK_URL),
            "google_chat_configured": bool(GOOGLE_CHAT_SCHEDULE_WEBHOOK_URL),
            "slack_until": NOTIFY_SLACK_UNTIL.isoformat() if NOTIFY_SLACK_UNTIL else None,
            "daily_time_kst": f"{SCHEDULE_SLACK_DAILY_HOUR:02d}:{SCHEDULE_SLACK_DAILY_MINUTE:02d}",
            "reminder_minutes": SCHEDULE_SLACK_REMINDER_MINUTES,
            "check_seconds": SCHEDULE_SLACK_CHECK_SECONDS,
            "mention_map_configured": bool(_schedule_slack_mention_map()),
        },
        "app_server": app_server,
        "media_server": media_server,
        "highlight_worker": {
            **highlight_worker,
            "active_jobs": active_highlight_jobs,
        },
        "gpu_auto_stop": gpu_auto_stop.status_payload(db, datetime.utcnow(), gpu_auto_stop.Settings.from_env()),
        "gpu_cost": gpu_cost.summary_or_none(db, datetime.utcnow()),
        "media_auto_stop": media_auto_stop.status_payload(db, datetime.utcnow(), media_auto_stop.Settings.from_env()),
        "health": {
            "gateway_ok": bool(gateway_status.get("ok")),
            "running_streams": len(gateway_status.get("running_match_ids") or []),
            "active_matches": len(active_matches),
            "live_matches": len(live_matches),
            "streaming_matches": len(streaming_matches),
            "manual_matches": len(manual_matches),
            "active_highlight_jobs": active_highlight_jobs,
        },
        "alerts": alerts,
        "recent_audits": [
            {
                "id": str(item.id),
                "actor_id": item.actor_id,
                "actor_name": item.actor_name,
                "actor_role": item.actor_role,
                "action": item.action,
                "target_type": item.target_type,
                "target_id": item.target_id,
                "match_id": item.match_id,
                "severity": item.severity,
                "details": item.details or {},
                "created_at": item.created_at.isoformat(),
            }
            for item in recent_audits
        ],
    }


app.include_router(media_auto_stop.build_router(_require_superuser, get_db))


@app.get("/api/admin/ec2/media-status")
def get_media_server_status(_user: User = Depends(_require_superuser)):
    return {
        "ok": True,
        "media_server": _media_control_status(),
    }


@app.post("/api/admin/ec2/media-start")
def start_media_server(db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    data = _media_control_request("start")
    media_auto_stop.note_manual_start(db, datetime.utcnow())
    _audit(
        db,
        "MEDIA_EC2_START",
        "system",
        actor=user,
        target_id=MEDIA_INSTANCE_ID or MEDIA_INSTANCE_NAME,
        severity="WARN",
        details=data,
    )
    db.commit()
    return {
        "ok": True,
        "media_server": _media_control_status(),
        "result": data,
    }


@app.post("/api/admin/ec2/media-stop")
def stop_media_server(confirm_live_action: bool = Query(default=False), db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    try:
        gateway_status = _gateway_status()
    except HTTPException:
        gateway_status = {"ok": False, "lines": [], "running_match_ids": []}

    active_matches = db.query(Match).all()
    streaming_matches = [
        row for row in active_matches
        if (not row.archived) and (row.metadata_json or {}).get("stream_mode") != "MANUAL"
    ]
    running_streams = gateway_status.get("running_match_ids") or []

    if (running_streams or streaming_matches) and not confirm_live_action:
        raise HTTPException(
            status_code=409,
            detail="Media server stop blocked while running streams or active STREAM matches exist. Retry with explicit live-action confirmation.",
        )

    data = _media_control_request("stop", confirmed_live_action=confirm_live_action)
    media_auto_stop.note_manual_stop(db, datetime.utcnow())
    _audit(
        db,
        "MEDIA_EC2_STOP",
        "system",
        actor=user,
        target_id=MEDIA_INSTANCE_ID or MEDIA_INSTANCE_NAME,
        severity="WARN",
        details={
            **data,
            "confirmed_live_action": confirm_live_action,
            "running_streams": len(running_streams),
            "streaming_matches": len(streaming_matches),
        },
    )
    db.commit()
    return {
        "ok": True,
        "media_server": _media_control_status(),
        "result": data,
    }


@app.get("/api/admin/ec2/highlight-worker-status")
def get_highlight_worker_status(db: Session = Depends(get_db), _user: User = Depends(_require_superuser)):
    active_jobs = (
        db.query(HighlightJob)
        .filter(HighlightJob.status.in_(["queued", "processing"]))
        .count()
    )
    return {
        "ok": True,
        "highlight_worker": {
            **_highlight_worker_control_status(),
            "active_jobs": active_jobs,
        },
    }


@app.post("/api/admin/ec2/highlight-worker-start")
def start_highlight_worker(db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    data = _highlight_worker_control_request("start")
    # 자동 종료가 방금 켠 서버를 예전 유휴 기록으로 바로 끄지 않게 시계를 다시 맞춘다.
    gpu_auto_stop.note_manual_start(db, datetime.utcnow())
    _audit(
        db,
        "HIGHLIGHT_WORKER_EC2_START",
        "system",
        actor=user,
        target_id=HIGHLIGHT_WORKER_INSTANCE_ID or HIGHLIGHT_WORKER_INSTANCE_NAME,
        severity="WARN",
        details=data,
    )
    db.commit()
    return {
        "ok": True,
        "highlight_worker": _highlight_worker_control_status(),
        "result": data,
    }


@app.post("/api/admin/ec2/highlight-worker-stop")
def stop_highlight_worker(confirm_live_action: bool = Query(default=False), db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    active_jobs = (
        db.query(HighlightJob)
        .filter(HighlightJob.status.in_(["queued", "processing"]))
        .count()
    )
    # 자동 종료와 같은 판정(FHL·방송 그래픽·FPA·코트사이드 T4 작업)으로 진행 중인 일을 찾는다.
    blockers = gpu_auto_stop.manual_stop_blockers(db, datetime.utcnow(), gpu_auto_stop.Settings.from_env())
    if (active_jobs or blockers) and not confirm_live_action:
        raise HTTPException(
            status_code=409,
            detail=f"GPU 작업이 진행 중입니다({', '.join(blockers) or f'FHL 작업 {active_jobs}건'}). 그래도 끄려면 확인 후 다시 요청하세요.",
        )

    data = _highlight_worker_control_request("stop", confirmed_live_action=confirm_live_action)
    gpu_auto_stop.note_manual_stop(db, datetime.utcnow())
    _audit(
        db,
        "HIGHLIGHT_WORKER_EC2_STOP",
        "system",
        actor=user,
        target_id=HIGHLIGHT_WORKER_INSTANCE_ID or HIGHLIGHT_WORKER_INSTANCE_NAME,
        severity="WARN",
        details={
            **data,
            "confirmed_live_action": confirm_live_action,
            "active_highlight_jobs": active_jobs,
            "active_gpu_work": blockers,
        },
    )
    db.commit()
    return {
        "ok": True,
        "highlight_worker": _highlight_worker_control_status(),
        "result": data,
    }


@app.get("/api/admin/gpu-auto-stop")
def get_gpu_auto_stop(db: Session = Depends(get_db), _user: User = Depends(_require_superuser)):
    return {"ok": True, "gpu_auto_stop": gpu_auto_stop.status_payload(db, datetime.utcnow(), gpu_auto_stop.Settings.from_env())}


@app.post("/api/admin/gpu-auto-stop/skip-today")
def set_gpu_auto_stop_skip_today(body: dict = Body(default={}), db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    # "오늘 자동 종료 안 함" — 긴 작업을 띄워 둔 날 GPU가 중간에 꺼지지 않게 하는 수동 예외.
    # 한국 날짜 기준으로 저장해 다음 날 0시(KST)에 저절로 풀린다.
    skip = body.get("skip")
    if not isinstance(skip, bool):
        raise HTTPException(status_code=400, detail="skip 은 true/false 로 보내 주세요.")
    now = datetime.utcnow()
    state = gpu_auto_stop.set_skip_today(db, now, skip, user.name or user.id)
    _audit(
        db,
        "GPU_AUTO_STOP_SKIP_TODAY",
        "system",
        actor=user,
        target_id=gpu_auto_stop.STATE_ID,
        severity="INFO",
        details={"skip": skip, "date_kst": state.skip_date or gpu_auto_stop.kst_date(now)},
    )
    db.commit()
    return {"ok": True, "gpu_auto_stop": gpu_auto_stop.status_payload(db, now, gpu_auto_stop.Settings.from_env())}


@app.post("/api/admin/gpu-auto-stop/hold")
def set_gpu_auto_stop_hold(body: dict = Body(default={}), db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    # "자동 종료 잠시 끄기" — 긴 GPU 작업이나 화면 검토가 이어질 때 정한 시간 동안 끄지 않는다.
    # 시간이 지나면 저절로 풀린다(최대 12시간). minutes·untilMidnight 둘 다 없으면 바로 푼다.
    minutes = body.get("minutes")
    until_midnight = body.get("untilMidnight") is True
    reason = body.get("reason") or ""
    until_raw = body.get("until")
    until_at = None
    if until_raw is not None:
        try:
            parsed = datetime.fromisoformat(str(until_raw).replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(status_code=400, detail="끝 시각 형식을 확인해 주세요.") from None
        if parsed.tzinfo is None:
            raise HTTPException(status_code=400, detail="끝 시각에 시간대를 넣어 보내 주세요.")
        until_at = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, int) or minutes <= 0):
        raise HTTPException(status_code=400, detail="minutes 는 양의 정수로 보내 주세요.")
    if not isinstance(reason, str):
        raise HTTPException(status_code=400, detail="사유는 글자로 보내 주세요.")
    turning_on = bool(minutes) or until_midnight or until_at is not None
    if turning_on and not reason.strip():
        raise HTTPException(status_code=400, detail="어떤 작업 때문에 끄는지 사유를 적어 주세요.")
    now = datetime.utcnow()
    try:
        state = gpu_auto_stop.set_hold(db, now, minutes=minutes, until_midnight=until_midnight, reason=reason,
                                       actor=user.name or user.id, until=until_at)
    except ValueError:
        raise HTTPException(status_code=400, detail="끝 시각은 지금부터 10분 뒤 이후로 골라 주세요.") from None
    _audit(
        db,
        "GPU_AUTO_STOP_HOLD",
        "system",
        actor=user,
        target_id=gpu_auto_stop.STATE_ID,
        severity="INFO",
        details={"on": turning_on, "until": state.hold_until.isoformat() + "Z" if state.hold_until else None,
                 "reason": state.hold_reason},
    )
    db.commit()
    return {"ok": True, "gpu_auto_stop": gpu_auto_stop.status_payload(db, now, gpu_auto_stop.Settings.from_env())}


@app.get("/api/admin/media")
def get_admin_media(db: Session = Depends(get_db), _user: User = Depends(_require_superuser)):
    rows = db.query(Match).order_by(desc(Match.created_at)).all()
    try:
        stream_status = _gateway_status()
    except HTTPException:
        stream_status = {
            "ok": False,
            "lines": [],
            "running_match_ids": [],
        }

    matches_payload: list[dict] = []
    for row in rows:
        serialized = _serialize_match(row)
        metadata = dict(serialized.get("metadata") or {})
        if not row.archived and metadata.get("stream_mode") != "MANUAL":
            metadata["hls_probe"] = _probe_hls_url(row.hls_url)
        serialized["metadata"] = metadata
        matches_payload.append(serialized)

    return {
        "ok": True,
        "time": datetime.utcnow().isoformat(),
        "gateway": {
            "configured": bool(os.getenv("GATEWAY_API_BASE", "").strip()),
            "base": os.getenv("GATEWAY_API_BASE", "").strip() or None,
            "status_ok": bool(stream_status.get("ok")),
            "lines": stream_status.get("lines") or [],
            "running_match_ids": stream_status.get("running_match_ids") or [],
        },
        "matches": matches_payload,
    }


@app.post("/api/admin/media/stop-all")
def stop_all_media_streams(confirm_live_action: bool = Query(default=False), db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    try:
        stream_status = _gateway_status()
    except HTTPException as ex:
        raise HTTPException(status_code=502, detail=f"gateway status failed: {ex.detail}") from ex

    if (stream_status.get("running_match_ids") or []) and not confirm_live_action:
        raise HTTPException(status_code=409, detail="Stop All Streams blocked while live streams exist. Retry with explicit live-action confirmation.")

    stopped_match_ids: list[str] = []
    for raw_match_id in stream_status.get("running_match_ids") or []:
        try:
            match_id = UUID(raw_match_id)
        except Exception:
            continue
        _gateway_stop_stream(match_id)
        stopped_match_ids.append(str(match_id))

    _audit(
        db,
        "STREAM_STOP_ALL",
        "system",
        actor=user,
        target_id="gateway",
        severity="WARN",
        details={"count": len(stopped_match_ids), "confirmed_live_action": confirm_live_action},
    )
    db.commit()
    return {
        "ok": True,
        "stopped_match_ids": stopped_match_ids,
        "count": len(stopped_match_ids),
    }


@app.post("/api/admin/media/{match_id}/reattach")
def reattach_media_stream(match_id: UUID, db: Session = Depends(get_db), _user: User = Depends(_require_superuser)):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)

    metadata = dict(row.metadata_json or {})
    if metadata.get("stream_mode") == "MANUAL":
        raise HTTPException(status_code=409, detail="Manual matches do not use streaming")

    ingest_protocol = metadata.get("ingest_protocol")
    ingest_url = metadata.get("ingest_url")
    if not ingest_protocol:
        raise HTTPException(status_code=400, detail="No ingest protocol stored for this match")
    if ingest_protocol != "RTMP" and not ingest_url:
        raise HTTPException(status_code=400, detail="No ingest URL stored for this match")

    # Re-attach must force a fresh ffmpeg process because the gateway start
    # script intentionally reuses an existing match PID when one is already running.
    _gateway_stop_stream(row.id)
    start_data = _gateway_start_stream(row.id, ingest_url, ingest_protocol)
    metadata["ingest_protocol"] = start_data.get("ingest_protocol") or ingest_protocol
    metadata["ingest_url"] = start_data.get("source_url") or ingest_url
    if start_data.get("rtmp"):
        metadata["rtmp"] = start_data["rtmp"]
    metadata.pop("stream_attach_error", None)
    row.metadata_json = metadata
    row.hls_url = _normalize_hls_url(start_data.get("hls_url"))
    db.commit()
    db.refresh(row)
    _audit(db, "STREAM_REATTACH", "match", actor=_user, target_id=str(row.id), match_id=row.id, severity="WARN")
    db.commit()

    return {
        "ok": True,
        "match": _serialize_match(row),
    }


@app.post("/api/admin/media/seed-demo")
def seed_demo_media_matches(db: Session = Depends(get_db), user: User = Depends(_require_superuser)):
    demo_matches = [
        {
            "name": "Demo Stream | RTMP 정상 예시",
            "competition_class": "K3",
            "round_number": 1,
            "metadata": {
                "stream_mode": "STREAM",
                "ingest_protocol": "RTMP",
                "rtmp": {
                    "server_url": "rtmp://rtmp.yourdomain.com/live",
                    "stream_key": "demo-rtmp-ok",
                    "push_url": "rtmp://rtmp.yourdomain.com/live/demo-rtmp-ok",
                },
            },
            "hls_url": f"{PUBLIC_HLS_BASE}/hls/demo-rtmp-ok/stream.m3u8",
        },
        {
            "name": "Demo Stream | HLS 200 실패 예시",
            "competition_class": "K3",
            "round_number": 1,
            "metadata": {
                "stream_mode": "STREAM",
                "ingest_protocol": "SRT",
                "ingest_url": "srt://demo-source",
                "stream_attach_error": "최근 attach 이후 HLS 200 OK가 안 뜬 상황 예시",
            },
            "hls_url": f"{PUBLIC_HLS_BASE}/hls/demo-hls-fail/stream.m3u8",
        },
        {
            "name": "Demo Manual | 현장 수동 운영",
            "competition_class": "K3",
            "round_number": 1,
            "metadata": {
                "stream_mode": "MANUAL",
                "demo_media": True,
            },
            "hls_url": None,
        },
    ]

    created_ids: list[str] = []
    for item in demo_matches:
        existing = db.query(Match).filter(Match.name == item["name"]).first()
        if existing:
            continue
        row = Match(
            id=uuid.uuid4(),
            name=item["name"],
            competition_class=item["competition_class"],
            round_number=item["round_number"],
            hls_url=item["hls_url"],
            metadata_json=item["metadata"],
            operator_id=user.id,
        )
        db.add(row)
        created_ids.append(str(row.id))

    db.commit()
    _audit(db, "DEMO_MATCHES_SEEDED", "system", actor=user, target_id="demo-media", severity="INFO", details={"count": len(created_ids)})
    db.commit()
    return {
        "ok": True,
        "created_ids": created_ids,
        "count": len(created_ids),
    }


@app.get("/api/matches/{match_id}")
def get_match(match_id: UUID, db: Session = Depends(get_db)):
    cache_key = ("get_match", str(match_id))
    cached = _cache_get(_match_response_cache, cache_key)
    if cached is not None:
        return cached
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    return _cache_set(_match_response_cache, cache_key, _serialize_match(row))


def _matchday_match(db: Session, match_id: UUID, *, lock: bool = False) -> Match:
    query = db.query(Match).filter(Match.id == match_id)
    row = query.with_for_update().first() if lock else query.first()
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    if _normalize_sport(row.sport) != 'FOOTBALL' or _normalize_competition_class(row.competition_class) != 'UCCC':
        raise HTTPException(status_code=409, detail='매치데이 연동은 UCCC 축구 경기에서 사용할 수 있습니다.')
    return row


def _matchday_data(matchday_id: int, refresh: bool = False):
    try:
        fixture = next((item for item in matchday_client.fixtures(refresh=refresh) if item['matchId'] == matchday_id), None)
        if not fixture:
            raise HTTPException(status_code=404, detail='UCCC 경기 목록에서 해당 경기를 찾을 수 없습니다.')
        teams, errors = matchday_client.roster(matchday_id)
        return fixture, teams, errors
    except matchday_client.MatchdayError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _matchday_preview(db: Session, row: Match, fixture: dict, teams: dict, errors: list) -> dict:
    metadata = row.metadata_json or {}
    current = ((metadata.get('lineups') or {}).get('teams') or {})
    current = {side: current.get(side) or [] for side in ('HOME', 'AWAY')}
    names = _team_names_from_match(row)
    incoming_names = {'HOME': fixture.get('homeTeamName'), 'AWAY': fixture.get('awayTeamName')}
    teams_known = all(isinstance(incoming_names[side], str) and incoming_names[side].strip() for side in ('HOME', 'AWAY'))
    names_changed = bool(teams_known and any(names[side] != incoming_names[side].strip() for side in ('HOME', 'AWAY')))
    has_records = any(db.query(model).filter(model.match_id == row.id).first() is not None for model in (Event, PossessionSegment, LaneSegment, MatchMarker, DominanceBin, MatchHighlight))
    has_records = has_records or db.query(State).filter(State.match_id == row.id, or_(State.clock_ms > 0, State.running.is_(True))).first() is not None
    linked = (metadata.get('matchday') or {}).get('match_id')
    roster_ready = bool(teams_known and teams['HOME'] and teams['AWAY'] and not errors)
    result = {'fixture': fixture, 'teams': teams, 'current_teams': current, 'current_names': names,
              'teams_known': bool(teams_known), 'names_changed': names_changed, 'has_records': bool(has_records),
              'linked_match_id': linked, 'roster_ready': roster_ready, 'errors': errors}
    result['fingerprint'] = matchday_client.fingerprint(result)
    return result


@app.get('/api/matches/{match_id}/matchday/fixtures')
def list_uccc_matchday_fixtures(match_id: UUID, refresh: bool = False, db: Session = Depends(get_db), session_user: User = Depends(_require_session_user)):
    _matchday_match(db, match_id)
    try:
        return {'fixtures': matchday_client.fixtures(refresh=refresh)}
    except matchday_client.MatchdayError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get('/api/matches/{match_id}/matchday/fixtures/{matchday_id}/preview')
def preview_uccc_matchday(match_id: UUID, matchday_id: int, db: Session = Depends(get_db), session_user: User = Depends(_require_session_user)):
    row = _matchday_match(db, match_id)
    fixture, teams, errors = _matchday_data(matchday_id, refresh=True)
    return _matchday_preview(db, row, fixture, teams, errors)


@app.post('/api/matches/{match_id}/matchday/apply')
def apply_uccc_matchday(match_id: UUID, body: dict = Body(...), db: Session = Depends(get_db), session_user: User = Depends(_require_session_user)):
    matchday_id, expected = body.get('match_id'), body.get('fingerprint')
    if type(matchday_id) is not int or matchday_id <= 0 or not isinstance(expected, str):
        raise HTTPException(status_code=400, detail='경기를 다시 선택해 주세요.')
    row = _matchday_match(db, match_id)
    _require_match_not_archived(row)
    _require_write_lock(row, session_user)
    fixture, teams, errors = _matchday_data(matchday_id, refresh=True)
    # Reload under a row lock after the network request so the reviewed state cannot
    # be silently overwritten by another operator while the request was in flight.
    db.expire(row)
    row = _matchday_match(db, match_id, lock=True)
    _require_match_not_archived(row)
    _require_write_lock(row, session_user)
    preview = _matchday_preview(db, row, fixture, teams, errors)
    if preview['fingerprint'] != expected:
        raise HTTPException(status_code=409, detail='경기 또는 명단이 변경됐습니다. 다시 조회하고 확인해 주세요.')
    if preview['has_records'] and (preview['names_changed'] or (preview['linked_match_id'] and preview['linked_match_id'] != matchday_id)):
        raise HTTPException(status_code=409, detail='이미 경기 기록이 있어 다른 홈·어웨이 경기로 변경할 수 없습니다.')
    if preview['names_changed'] and any(preview['current_teams'].values()) and not preview['roster_ready']:
        raise HTTPException(status_code=409, detail='기존 명단이 있어 새 팀의 명단이 준비되기 전에는 팀을 변경할 수 없습니다.')
    metadata = dict(row.metadata_json or {})
    now = datetime.now(timezone.utc).isoformat()
    previous_link = metadata.get('matchday') or {}
    metadata['matchday'] = {'competition_id': matchday_client.COMPETITION_ID, 'match_id': matchday_id, 'linked_at': previous_link.get('linked_at', now) if previous_link.get('match_id') == matchday_id else now,
                            'roster_imported_at': now if preview['roster_ready'] else (previous_link.get('roster_imported_at') if previous_link.get('match_id') == matchday_id else None)}
    if preview['teams_known']:
        home, away = fixture['homeTeamName'].strip(), fixture['awayTeamName'].strip()
        metadata['home_team'], metadata['away_team'] = home, away
        row.name = f'[{row.competition_class} | {row.round_number}R] {home} vs {away}'
    if preview['roster_ready']:
        lineup = dict(metadata.get('lineups') or {})
        if preview['names_changed']:
            lineup.pop('uniforms', None)
        lineup.update(source='matchday', teams=teams, team_names={'HOME': fixture['homeTeamName'], 'AWAY': fixture['awayTeamName']})
        metadata['lineups'] = lineup
        metadata['lineup_team_info'] = {side: {'name': name} for side, name in lineup['team_names'].items()}
        metadata['lineup_matchday_updated_at'] = now
    row.metadata_json = metadata
    db.commit()
    db.refresh(row)
    if preview['names_changed']:
        _on_team_branding_changed([match_id])
    else:
        _match_response_cache.clear()
    return {'match': _serialize_match(row), 'roster_imported': preview['roster_ready']}


@app.post("/api/matches/{match_id}/lineup/pdf")
async def upload_match_lineup_pdf(
    match_id: UUID,
    file: UploadFile = File(...),
    first_team_side: str = Form(default="AUTO"),
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _require_write_lock(match_obj, session_user)
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Lineup upload must be a PDF")

    lineup = await run_in_threadpool(_parse_lineup_pdf, await file.read(20 * 1024 * 1024 + 1), first_team_side=first_team_side, expected_teams=_team_names_from_match(match_obj))
    metadata = dict(match_obj.metadata_json or {})
    metadata["lineups"] = lineup
    metadata["lineup_team_info"] = {side: {"name": name} for side, name in lineup["team_names"].items()}
    metadata["lineup_pdf_filename"] = file.filename or ""
    metadata["lineup_pdf_uploaded_at"] = datetime.utcnow().isoformat()
    match_obj.metadata_json = metadata
    db.commit()
    db.refresh(match_obj)
    _on_team_branding_changed([match_id])
    return {
        "ok": True,
        "lineups": lineup,
        "match": _serialize_match(match_obj),
    }


@app.post("/api/matches/{match_id}/lineup/record-sheet")
async def upload_match_lineup_record_sheet(
    match_id: UUID,
    file: UploadFile = File(...),
    first_team_side: str = Form(default="HOME"),
    db: Session = Depends(get_db),
    session_user: User | None = Depends(_get_session_user),
):
    """FLA 경기 상세에서 815 엑셀 명단 한 건을 홈/어웨이에 반영한다.

    경기 생성 후 업로드하는 흐름이므로, 작성 가이드 탭을 제외한 실제 경기 시트는
    정확히 한 개여야 한다. 파일 안의 첫 번째 팀을 FLA HOME/AWAY 어디에 넣을지만
    first_team_side 로 선택한다.
    """
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _require_write_lock(match_obj, session_user)

    filename = file.filename or ""
    if not filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Lineup record sheet must be an Excel file (.xlsx or .xlsm)")

    try:
        sheets = await run_in_threadpool(record_sheet.parse_workbook, await file.read())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    usable = [sheet for sheet in sheets if not sheet.get("error") and sheet.get("usable")]
    if not usable:
        raise HTTPException(status_code=400, detail="엑셀에서 홈/어웨이 선수명단을 찾지 못했습니다.")
    if len(usable) != 1:
        raise HTTPException(
            status_code=400,
            detail="FLA 경기 상세 업로드는 경기당 파일 1개입니다. 실제 경기 시트가 하나만 남도록 업로드해 주세요.",
        )

    first_side = first_team_side.strip().upper()
    if first_side not in {"HOME", "AWAY"}:
        first_side = "HOME"
    second_side = "AWAY" if first_side == "HOME" else "HOME"
    parsed_sheet = usable[0]

    def _players(parsed_team: dict) -> list[dict]:
        players: list[dict] = []
        seen: set[str] = set()
        for player in parsed_team.get("players") or []:
            number = re.sub(r"\D", "", str(player.get("jerseyNumber") or ""))
            name = str(player.get("name") or "").strip()
            if not number or not name or number in seen:
                continue
            seen.add(number)
            item = _normalize_lineup_player(number, name, str(player.get("position") or ""))
            if player.get("isSubstitute"):
                item["isSubstitute"] = True
            players.append(item)
        return sorted(players, key=_lineup_sort_key)

    source_by_destination = {
        first_side: parsed_sheet["home"],
        second_side: parsed_sheet["away"],
    }
    teams = {side: _players(source_by_destination[side]) for side in ("HOME", "AWAY")}
    if not teams["HOME"] or not teams["AWAY"]:
        raise HTTPException(status_code=400, detail="홈과 원정팀 명단이 모두 필요합니다.")

    metadata = dict(match_obj.metadata_json or {})
    metadata["lineups"] = {
        "source": "match_record_sheet",
        "first_team_side": first_side,
        "teams": teams,
    }
    metadata["lineup_record_sheet"] = {
        "filename": filename,
        "sheet": parsed_sheet.get("sheet", ""),
        "match_no": parsed_sheet.get("matchNo", ""),
        "date": parsed_sheet.get("date", ""),
        "venue": parsed_sheet.get("venue", ""),
        "uploaded_at": datetime.utcnow().isoformat(),
    }
    metadata["lineup_team_info"] = {
        side: {
            "name": source_by_destination[side].get("team", ""),
            "formation": source_by_destination[side].get("formation", ""),
            "coach": source_by_destination[side].get("coach", ""),
        }
        for side in ("HOME", "AWAY")
    }
    metadata["lineup_record_sheet_uploaded_at"] = datetime.utcnow().isoformat()
    match_obj.metadata_json = metadata
    db.commit()
    db.refresh(match_obj)
    _match_response_cache.clear()
    return {
        "ok": True,
        "lineups": metadata["lineups"],
        "teams": metadata["lineup_team_info"],
        "match": _serialize_match(match_obj),
    }


@app.post("/api/matches/{match_id}/lineup/manual/player")
def upsert_match_lineup_manual_player(
    match_id: UUID,
    body: LineupManualPlayerRequest,
    db: Session = Depends(get_db),
    session_user: User | None = Depends(_get_session_user),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _require_write_lock(match_obj, session_user)

    lineup = _upsert_manual_lineup_player(match_obj, body)
    db.commit()
    db.refresh(match_obj)
    return {
        "ok": True,
        "lineups": lineup,
        "match": _serialize_match(match_obj),
    }


@app.post("/api/matches/{match_id}/lineup/manual/player/delete")
def delete_match_lineup_manual_player(
    match_id: UUID,
    body: LineupManualPlayerDeleteRequest,
    db: Session = Depends(get_db),
    session_user: User | None = Depends(_get_session_user),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _require_write_lock(match_obj, session_user)

    lineup = _delete_manual_lineup_player(match_obj, body)
    db.commit()
    db.refresh(match_obj)
    return {
        "ok": True,
        "lineups": lineup,
        "match": _serialize_match(match_obj),
    }


@app.post("/api/matches/{match_id}/lineup/swap")
def swap_match_lineup_sides(
    match_id: UUID,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _require_write_lock(match_obj, session_user)

    lineup = _swap_lineup_sides(match_obj)
    db.commit()
    db.refresh(match_obj)
    _on_team_branding_changed([match_id])
    return {
        "ok": True,
        "lineups": lineup,
        "match": _serialize_match(match_obj),
    }


@app.get("/api/matches/{match_id}/result", response_model=MatchResultResponse)
def get_match_result(match_id: UUID, db: Session = Depends(get_db)):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")

    last_state = _latest_state(match_id, db)

    clock_ms = last_state.clock_ms if last_state else 0

    if last_state is None:
        status = "SCHEDULED"
    elif last_state.running:
        status = "LIVE"
    elif clock_ms > 0:
        status = "FINISHED"
    else:
        status = "SCHEDULED"

    poss_rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_id)
        .all()
    )
    home_ms, away_ms = _accumulate_possession_ms(poss_rows, clock_ms)

    poss_total = home_ms + away_ms
    home_pct = round(home_ms / poss_total * 100.0, 1) if poss_total else 0.0
    away_pct = round(away_ms / poss_total * 100.0, 1) if poss_total else 0.0

    xg_events = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG")
        .all()
    )
    home_xg = round(sum(e.xg for e in xg_events if e.team == "HOME" and e.xg), 2)
    away_xg = round(sum(e.xg for e in xg_events if e.team == "AWAY" and e.xg), 2)

    return MatchResultResponse(
        matchId=str(match_obj.id),
        name=match_obj.name,
        status=status,
        clockMs=clock_ms,
        possession={"homePct": home_pct, "awayPct": away_pct},
        xg={"home": home_xg, "away": away_xg},
        playedAt=match_obj.created_at.isoformat(),
    )


@app.delete("/api/matches/{match_id}")
def delete_match(
    match_id: UUID,
    stop_stream: bool = True,
    confirm_live_action: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User | None = Depends(_get_session_user),
):
    row = db.get(Match, match_id)
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    _guard_live_dangerous_action(row, db, confirm_live_action=confirm_live_action, action_label="Delete")

    if stop_stream:
        _gateway_stop_stream(match_id)

    db.query(FcmSubmission).filter(FcmSubmission.match_id == match_id).delete(synchronize_session=False)
    db.query(FpaSavedLog).filter(FpaSavedLog.match_id == match_id).delete(synchronize_session=False)
    db.query(MatchMarker).filter(MatchMarker.match_id == match_id).delete(synchronize_session=False)
    db.query(LaneSegment).filter(LaneSegment.match_id == match_id).delete(synchronize_session=False)
    db.query(PossessionSegment).filter(PossessionSegment.match_id == match_id).delete(synchronize_session=False)
    db.query(State).filter(State.match_id == match_id).delete(synchronize_session=False)
    db.query(Event).filter(Event.match_id == match_id).delete(synchronize_session=False)
    db.query(DominanceBin).filter(DominanceBin.match_id == match_id).delete(synchronize_session=False)

    # Keep outbox cleanup portable and resilient across SQLAlchemy/JSONB operator changes.
    outbox_rows = db.query(Outbox).all()
    for row_outbox in outbox_rows:
        payload = row_outbox.payload if isinstance(row_outbox.payload, dict) else {}
        if payload.get("match_id") == str(match_id):
            db.delete(row_outbox)

    db.delete(row)
    db.commit()
    _audit(
        db,
        "MATCH_DELETE",
        "match",
        actor=user,
        target_id=str(match_id),
        match_id=match_id,
        severity="WARN",
        details={"confirmed_live_action": confirm_live_action, "stop_stream": stop_stream},
    )
    db.commit()

    return {"ok": True, "deleted_match_id": str(match_id), "stream_stop_requested": stop_stream}


@app.post("/api/matches/{match_id}/lock/acquire")
def acquire_lock(
    match_id: UUID,
    body: AcquireLockRequest | None = None,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    row = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)
    user_id = _resolve_user_id(body.user_id if body else None, session_user)
    admin_takeover = body.admin_takeover if body else False
    if admin_takeover and not _is_superuser(session_user):
        raise HTTPException(status_code=403, detail="Administrator takeover required")
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    if row.operator_id and row.operator_id != user_id and not _is_superuser(session_user):
        raise HTTPException(status_code=409, detail="Lock already acquired")
    row.operator_id = user_id
    db.commit()
    _audit(
        db,
        "LOCK_ACQUIRE",
        "match",
        actor=session_user,
        target_id=str(row.id),
        match_id=row.id,
        severity="INFO",
        details={"operator_id": row.operator_id, "admin_takeover": admin_takeover},
    )
    db.commit()
    return {"ok": True, "operator_id": row.operator_id}


@app.post("/api/matches/{match_id}/lock/release")
def release_lock(
    match_id: UUID,
    body: ReleaseLockRequest | None = None,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    row = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not row:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(row)

    user_id = _resolve_user_id(body.user_id if body else None, session_user)
    admin_takeover = body.admin_takeover if body else False
    if admin_takeover and not _is_superuser(session_user):
        raise HTTPException(status_code=403, detail="Administrator takeover required")
    if row.operator_id and row.operator_id != user_id and not _is_superuser(session_user):
        raise HTTPException(status_code=403, detail="Not lock owner")
    row.operator_id = None
    db.commit()
    _audit(
        db,
        "LOCK_RELEASE",
        "match",
        actor=session_user,
        target_id=str(row.id),
        match_id=row.id,
        severity="INFO",
        details={"admin_takeover": admin_takeover},
    )
    db.commit()
    return {"ok": True}


@app.post("/api/matches/{match_id}/state")
def post_state(
    match_id: UUID,
    body: StateRequest,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    match_obj = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _resolve_user_id(body.user_id, session_user)
    _require_write_lock(match_obj, session_user)

    metadata = dict(match_obj.metadata_json or {})
    command_revision = int(metadata.get('fla_clock_revision') or 0)
    clock_speed = int(metadata.get('fla_clock_speed') or 1)
    if body.clock_speed == 2 and not (session_user.role == 'SUPERADMIN' and metadata.get('stream_mode') == 'MANUAL'):
        raise HTTPException(403, 'Double speed requires an administrator and a manual match')
    receipts = dict(metadata.get('fla_clock_receipts') or {})
    request_hash = hashlib.sha256(json.dumps(body.model_dump(mode='json', exclude={'user_id'} | ({'clock_speed'} if body.clock_speed is None else set())), sort_keys=True).encode()).hexdigest()
    existing = db.get(State, body.state_id)
    prev = _latest_state(match_id, db)
    if existing:
        receipt = receipts.get(str(body.state_id))
        if receipt:
            if existing.match_id != match_id or receipt != request_hash:
                raise HTTPException(409, 'State request ID belongs to different content')
        else:
            require_same_request(existing, match_id, {'clock_ms':body.clock_ms, 'running':body.running, 'possession_team':body.possession_team, 'selected_team':body.selected_team, 'attack_lr':body.attack_lr})
        return {'ok':True,'idempotent':True,'state_id':existing.id,**state_response(prev,command_revision,clock_speed)}
    if body.command_revision is None and command_revision:
        raise HTTPException(428, 'Reload the updated console before changing this match clock')
    if body.command_revision is not None and body.command_revision != command_revision:
        reply={'reason':'stale_command_revision',**state_response(prev,command_revision,clock_speed)}
        if body.update_kind=='sample':return {'ok':True,'ignored':True,**reply}
        raise HTTPException(409, reply)
    effective_clock = body.clock_ms
    if body.update_kind=='command' and body.command_revision is not None:
        if prev and not body.allow_clock_rewind:
            effective_clock=max(effective_clock,prev.clock_ms)
        command_revision+=1
    elif prev and body.clock_ms < prev.clock_ms and not body.allow_clock_rewind:
        return {'ok':True,'ignored':True,'reason':'stale_clock','state_id':body.state_id,
                'latest_clock_ms':prev.clock_ms,**state_response(prev,command_revision,clock_speed)}
    elif body.command_revision is not None and prev and any(getattr(body,k)!=getattr(prev,k) for k in ('running','possession_team','selected_team','attack_lr')):
        return {'ok':True,'ignored':True,'reason':'sample_cannot_change_controls',**state_response(prev,command_revision,clock_speed)}

    # Samples cannot change playback speed; a speed change is an explicit command.
    if body.clock_speed is not None and (body.update_kind == 'command' or prev is None):
        clock_speed = body.clock_speed

    prev_team = prev.possession_team if prev else "NONE"
    if prev and effective_clock < prev.clock_ms and body.allow_clock_rewind:
        # Controlled rewind (e.g., 2H starts at 45:00 after 1H stoppage). Close open segments
        # at previous clock to keep durations non-negative, then restart segmentation from clean state.
        open_segments = (
            db.query(PossessionSegment)
            .filter(PossessionSegment.match_id == match_id)
            .filter(PossessionSegment.end_ms.is_(None))
            .all()
        )
        for seg in open_segments:
            if prev.clock_ms >= seg.start_ms:
                seg.end_ms = prev.clock_ms
                apply_possession_segment(db, match_id, seg.team, seg.start_ms, seg.end_ms)
        prev_team = "NONE"

    _normalize_stale_open_possession_segments(match_id, db)

    new_team = body.possession_team

    if prev_team != new_team:
        open_segments = (
            db.query(PossessionSegment)
            .filter(PossessionSegment.match_id == match_id)
            .filter(PossessionSegment.end_ms.is_(None))
            .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc(), PossessionSegment.id.asc())
            .all()
        )
        for seg in open_segments:
            if effective_clock >= seg.start_ms:
                seg.end_ms = effective_clock
                apply_possession_segment(db, match_id, seg.team, seg.start_ms, seg.end_ms)

        if new_team in ("HOME", "AWAY"):
            db.add(PossessionSegment(match_id=match_id, team=new_team, start_ms=effective_clock, end_ms=None))

    elif prev is None and new_team in ("HOME", "AWAY"):
        db.add(PossessionSegment(match_id=match_id, team=new_team, start_ms=effective_clock, end_ms=None))

    state = State(
        id=body.state_id,
        match_id=match_id,
        clock_ms=effective_clock,
        running=body.running,
        possession_team=body.possession_team,
        selected_team=body.selected_team,
        attack_lr=body.attack_lr,
    )
    db.add(state)

    payload = {
        "kind": "STATE",
        "state_id": str(body.state_id),
        "idempotency_key": str(body.state_id),
        "match_id": str(match_id),
        "clock_ms": effective_clock,
        "running": body.running,
        "possession_team": body.possession_team,
        "selected_team": body.selected_team,
        "attack_lr": body.attack_lr,
        "created_at": datetime.utcnow().isoformat(),
    }
    _enqueue_webhook_fanout(db, "STATE", body.state_id, payload)

    if body.command_revision is not None:
        receipts[str(body.state_id)]=request_hash
        match_obj.metadata_json={**metadata,'fla_clock_revision':command_revision,'fla_clock_speed':clock_speed,'fla_clock_receipts':dict(list(receipts.items())[-128:])}
    db.commit()
    return {'ok':True,'state_id':body.state_id,**state_response(state,command_revision,clock_speed)}


@app.post("/api/matches/{match_id}/markers")
def post_match_marker(
    match_id: UUID,
    body: MatchMarkerRequest,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    match_obj = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _resolve_user_id(body.user_id, session_user)
    _require_write_lock(match_obj, session_user)

    clock_ms = body.clock_ms
    if clock_ms is None:
        last_state = _latest_state(match_id, db)
        if not last_state:
            raise HTTPException(status_code=400, detail="clock_ms missing and no state exists")
        clock_ms = last_state.clock_ms

    marker = (
        db.query(MatchMarker)
        .filter(MatchMarker.match_id == match_id, MatchMarker.marker_type == body.marker_type)
        .order_by(MatchMarker.created_at.asc(), MatchMarker.id.asc())
        .first()
    )
    if marker:
        marker.clock_ms = clock_ms
        marker.updated_at = datetime.utcnow()
    else:
        marker = MatchMarker(match_id=match_id, marker_type=body.marker_type, clock_ms=clock_ms)
        db.add(marker)

    db.commit()
    db.refresh(marker)
    _audit(
        db,
        "MATCH_MARKER_SET",
        "match",
        actor=session_user,
        target_id=str(match_id),
        match_id=match_id,
        severity="INFO",
        details={"marker_type": body.marker_type, "clock_ms": clock_ms},
    )
    db.commit()
    return {
        "ok": True,
        "marker": {
            "id": str(marker.id),
            "match_id": str(match_id),
            "marker_type": marker.marker_type,
            "clock_ms": marker.clock_ms,
            "created_at": marker.created_at.isoformat(),
            "updated_at": marker.updated_at.isoformat(),
        },
    }



def _serialize_highlight(row: MatchHighlight) -> dict:
    return {
        "id": str(row.id),
        "match_id": str(row.match_id),
        "clock_ms": row.clock_ms,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
    }


def _highlight_retry_result(row: MatchHighlight, match_id: UUID, clock_ms: int, user: User) -> dict:
    if row.match_id != match_id or row.clock_ms != clock_ms or row.created_by != user.id:
        raise HTTPException(status_code=409, detail="Highlight request ID already has different content")
    return {"ok": True, "idempotent": True, "highlight": _serialize_highlight(row)}


@app.post("/api/matches/{match_id}/highlights")
def post_match_highlight(
    match_id: UUID,
    body: MatchHighlightRequest,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    """'지금이 하이라이트' 를 경기 시계와 함께 남긴다.

    마커(post_match_marker)와 달리 **누를 때마다 새 행**이다 — 전반 종료처럼 한 번뿐인
    경계가 아니라 경기 중 여러 번 쌓이는 기록이라서다.

    clock_ms 를 안 주면 마지막 저장 상태의 시계를 쓴다(마커와 같은 규칙). 화면이 시계를
    들고 있으므로 보통은 실어 보내지만, 그게 없을 때 400 으로 떨구는 것보다 낫다.
    """
    match_obj = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _resolve_user_id(body.user_id, session_user)
    _require_write_lock(match_obj, session_user)

    if body.request_id:
        if body.clock_ms is None:
            raise HTTPException(status_code=400, detail="clock_ms is required with request_id")
        existing = db.get(MatchHighlight, body.request_id)
        if existing:
            return _highlight_retry_result(existing, match_id, body.clock_ms, session_user)

    clock_ms = body.clock_ms
    if clock_ms is None:
        last_state = _latest_state(match_id, db)
        if not last_state:
            raise HTTPException(status_code=400, detail="clock_ms missing and no state exists")
        clock_ms = last_state.clock_ms

    row = MatchHighlight(
        id=body.request_id or uuid.uuid4(),
        match_id=match_id,
        clock_ms=clock_ms,
        created_by=_resolve_user_id(body.user_id, session_user),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.get(MatchHighlight, body.request_id) if body.request_id else None
        if existing:
            return _highlight_retry_result(existing, match_id, clock_ms, session_user)
        raise
    db.refresh(row)
    _audit(
        db,
        "MATCH_HIGHLIGHT_ADD",
        "match",
        actor=session_user,
        target_id=str(match_id),
        match_id=match_id,
        severity="INFO",
        details={"clock_ms": clock_ms},
    )
    db.commit()
    return {"ok": True, "highlight": _serialize_highlight(row)}


def _build_highlight_log(match_id: UUID, db: Session) -> dict:
    """수동 하이라이트 태깅이 '경기 불러오기' 로 가져갈 로그 한 묶음.

    태깅 화면은 영상 시간으로 일하고 FLA 로그는 **경기 시계**로 남는다. 둘을 잇는 건
    화면이 찍는 앵커 두 개(전반·후반 킥오프가 영상 몇 초인지)이고, 그 계산에 필요한
    하프타임 경계를 여기서 같이 내려준다:

        전반: 영상시간 = V1 + clock_ms
        후반: 영상시간 = V2 + (clock_ms − halftime_clock_ms)

    kind 는 태깅 화면의 태그 종류로 이어진다 — goal 만 팀을 나눠 점수판을 올리고
    (home_goal/away_goal), 나머지는 종류 없이 장면으로 들어간다.
    """
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")

    halftime = (
        db.query(MatchMarker)
        .filter(MatchMarker.match_id == match_id, MatchMarker.marker_type == "HALFTIME_START")
        .order_by(MatchMarker.created_at.asc())
        .first()
    )

    entries: list[dict] = []
    for e in (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG")
        .order_by(Event.clock_ms.asc())
        .all()
    ):
        # 골이면 골로만 잡는다 — 골은 정의상 유효슛이기도 해서, 이 순서라야 중복이 없다.
        kind = "goal" if e.is_goal else ("on_target" if e.is_on_target else "shot")
        entries.append({
            "kind": kind,
            "clock_ms": int(e.clock_ms or 0),
            # 팀은 **점수를 얻는 팀**이다(자책골 포함). FLA 점수 계산과 같은 규칙이라
            # 그대로 쓰면 점수판이 콘솔 점수와 어긋나지 않는다.
            "team": e.team,
            "is_own_goal": bool(e.is_own_goal),
            "player_number": e.player_number,
            "player_name": e.player_name,
        })

    for h in (
        db.query(MatchHighlight)
        .filter(MatchHighlight.match_id == match_id)
        .order_by(MatchHighlight.clock_ms.asc())
        .all()
    ):
        entries.append({
            "kind": "highlight",
            "clock_ms": int(h.clock_ms or 0),
            "team": None,
            "is_own_goal": False,
            "player_number": None,
            "player_name": None,
        })

    entries.sort(key=lambda item: item["clock_ms"])
    meta = match_obj.metadata_json if isinstance(match_obj.metadata_json, dict) else {}
    return {
        "match": {
            "id": str(match_obj.id),
            "name": match_obj.name,
            "home_team": meta.get("home_team") or "",
            "away_team": meta.get("away_team") or "",
            "stream_mode": meta.get("stream_mode") or "",
        },
        "halftime_clock_ms": int(halftime.clock_ms) if halftime else None,
        "entries": entries,
    }


@app.get("/api/matches/{match_id}/highlight-log")
def match_highlight_log(match_id: UUID, db: Session = Depends(get_db)):
    return _build_highlight_log(match_id, db)


@app.get("/api/matches/{match_id}/highlight-log.json")
def download_match_highlight_log(match_id: UUID, db: Session = Depends(get_db)):
    """같은 로그를 파일 한 장으로. 하이라이트 제작을 로컬 앱에서 하기 위한 통로다.

    화면이 API 로 받아 가는 것과 **같은 함수**를 쓰므로 둘이 어긋날 수 없다. 파일에는
    무엇인지 알아볼 수 있게 format 세 줄을 얹는데, 읽는 쪽은 match/halftime_clock_ms/
    entries 만 보므로 API 응답을 그대로 저장한 파일도 그대로 읽힌다.

    CSV 가 아니라 JSON 인 이유 — 이 로그는 표가 아니라 중첩 구조(경기 머리말 + 하프타임
    경계 + 줄들)라, 표로 펴면 읽는 쪽에서 다시 조립해야 하고 그 과정에서 빠뜨릴 자리가
    생긴다. 사람이 눈으로 볼 표가 필요하면 export.csv 가 따로 있다.
    """
    payload = {
        "format": "fla-highlight-log",
        "format_version": 1,
        "exported_at": datetime.utcnow().isoformat(),
        **_build_highlight_log(match_id, db),
    }
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    # 경기 이름엔 한글·괄호가 섞여 파일 이름에 그대로 쓰기 어렵다. ASCII 이름을 기본으로
    # 두고, 알아보기 좋은 이름은 RFC 5987 의 filename* 로 같이 보낸다.
    ascii_name = f"fla_highlight_log_{match_id}_{stamp}.json"
    pretty = f"{payload['match']['name'] or 'match'}_하이라이트로그_{stamp}.json".replace('"', '')
    disposition = (
        f'attachment; filename="{ascii_name}"; '
        f"filename*=UTF-8''{quote(pretty)}"
    )
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": disposition},
    )


@app.get("/api/matches/{match_id}/highlights")
def list_match_highlights(match_id: UUID, db: Session = Depends(get_db)):
    rows = (
        db.query(MatchHighlight)
        .filter(MatchHighlight.match_id == match_id)
        .order_by(MatchHighlight.clock_ms.asc(), MatchHighlight.created_at.asc())
        .all()
    )
    return {"highlights": [_serialize_highlight(r) for r in rows]}


@app.delete("/api/matches/{match_id}/highlights/{highlight_id}")
def delete_match_highlight(
    match_id: UUID,
    highlight_id: UUID,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    """잘못 찍은 하이라이트를 지운다 — 단축키가 있어 오타가 나기 쉽다."""
    match_obj = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _require_write_lock(match_obj, session_user)

    row = (
        db.query(MatchHighlight)
        .filter(MatchHighlight.id == highlight_id, MatchHighlight.match_id == match_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Highlight not found")
    clock_ms = row.clock_ms
    db.delete(row)
    db.commit()
    _audit(
        db,
        "MATCH_HIGHLIGHT_DELETE",
        "match",
        actor=session_user,
        target_id=str(match_id),
        match_id=match_id,
        severity="INFO",
        details={"clock_ms": clock_ms},
    )
    db.commit()
    return {"ok": True}

@app.post("/api/matches/{match_id}/events/attack_lane")
def post_attack_lane(
    match_id: UUID,
    body: AttackLaneEventRequest,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    match_obj = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _resolve_user_id(body.user_id, session_user)
    _require_write_lock(match_obj, session_user)

    existing = db.get(Event, body.event_id)
    if existing:
        require_same_request(existing, match_id, {'type': 'ATTACK_LANE', 'clock_ms': body.clock_ms if body.clock_ms is not None else existing.clock_ms, 'team': body.team, 'lane': body.lane})
        return {"ok": True, "idempotent": True, "event_id": existing.id}
    # 에이전트가 지운 기록을 운영자 보관함이 같은 id 로 다시 보냈다(앞선 응답 유실) → 되살리지 않고 저장 확인만.
    # 같은 id 가 다른 경기·종류로 오면 기존 기록이 있을 때처럼 409.
    tombstone = _agent_fla_tombstone_reply(db, body.event_id, match_id, "ATTACK_LANE")
    if tombstone:
        return tombstone

    clock_ms = body.clock_ms
    if clock_ms is None:
        last_state = _latest_state(match_id, db)
        if not last_state:
            raise HTTPException(status_code=400, detail="clock_ms missing and no state exists")
        clock_ms = last_state.clock_ms

    event = Event(
        id=body.event_id,
        match_id=match_id,
        type="ATTACK_LANE",
        clock_ms=clock_ms,
        team=body.team,
        lane=body.lane,
    )
    db.add(event)
    apply_attack_event(db, match_id, body.team, clock_ms)
    clock_context = _clock_normalization_context(match_id, db)
    match_clock_ms = _normalize_match_clock_ms(clock_ms, clock_context)

    payload = {
        "kind": "EVENT",
        "event_id": str(body.event_id),
        "idempotency_key": str(body.event_id),
        "match_id": str(match_id),
        "type": "ATTACK_LANE",
        "clock_ms": match_clock_ms,
        "clock": _fmt_clock_ms(match_clock_ms),
        "raw_clock_ms": clock_ms,
        "raw_clock": _fmt_clock_ms(clock_ms),
        "team": body.team,
        "team_side": "H" if body.team == "HOME" else "A",
        "lane": body.lane,
        "created_at": datetime.utcnow().isoformat(),
    }
    _enqueue_webhook_fanout(db, "EVENT", body.event_id, payload)

    db.commit()
    return {"ok": True, "event_id": body.event_id}


@app.post("/api/matches/{match_id}/events/xg")
def post_xg(
    match_id: UUID,
    body: XGEventRequest,
    db: Session = Depends(get_db),
    session_user: User = Depends(_require_session_user),
):
    match_obj = db.query(Match).filter(Match.id == match_id).with_for_update().first()
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_match_not_archived(match_obj)
    _resolve_user_id(body.user_id, session_user)
    _require_write_lock(match_obj, session_user)

    existing = db.get(Event, body.event_id)
    if existing:
        require_same_request(existing, match_id, {'type': 'XG', 'clock_ms': body.clock_ms if body.clock_ms is not None else existing.clock_ms, 'team': body.team, 'xg': body.xg, 'player_name': (body.player_name or "").strip() or None, 'player_number': (body.player_number or "").strip() or None, 'is_goal': body.is_goal, 'is_own_goal': body.is_own_goal, 'is_on_target': body.is_on_target, 'shot_x': body.shot_x, 'shot_y': body.shot_y, 'goalmouth_x': body.goalmouth_x, 'goalmouth_y': body.goalmouth_y, 'is_header': body.is_header, 'is_weak_foot': body.is_weak_foot, 'under_pressure': body.under_pressure, 'one_on_one': body.one_on_one, 'shot_pace_band': body.shot_pace_band})
        return {"ok": True, "idempotent": True, "event_id": existing.id}
    # 에이전트가 지운 기록을 운영자 보관함이 같은 id 로 다시 보냈다(앞선 응답 유실) → 되살리지 않고 저장 확인만.
    # 같은 id 가 다른 경기·종류로 오면 기존 기록이 있을 때처럼 409.
    tombstone = _agent_fla_tombstone_reply(db, body.event_id, match_id, "XG")
    if tombstone:
        return tombstone

    clock_ms = body.clock_ms
    if clock_ms is None:
        last_state = _latest_state(match_id, db)
        if not last_state:
            raise HTTPException(status_code=400, detail="clock_ms missing and no state exists")
        clock_ms = last_state.clock_ms

    xgot_meta = _estimate_xgot(
        body.xg,
        is_on_target=body.is_on_target,
        goalmouth_x=body.goalmouth_x,
        goalmouth_y=body.goalmouth_y,
        is_goal=body.is_goal,
        is_header=body.is_header,
        is_weak_foot=body.is_weak_foot,
        under_pressure=body.under_pressure,
        one_on_one=body.one_on_one,
        shot_pace_band=body.shot_pace_band,
    )

    event = Event(
        id=body.event_id,
        match_id=match_id,
        type="XG",
        clock_ms=clock_ms,
        team=body.team,
        xg=body.xg,
        xgot=xgot_meta["xgot"],
        player_name=(body.player_name or "").strip() or None,
        player_number=(body.player_number or "").strip() or None,
        is_goal=body.is_goal,
        is_own_goal=body.is_own_goal,
        is_on_target=body.is_on_target,
        shot_x=body.shot_x,
        shot_y=body.shot_y,
        goalmouth_x=body.goalmouth_x,
        goalmouth_y=body.goalmouth_y,
        is_header=body.is_header,
        is_weak_foot=body.is_weak_foot,
        under_pressure=body.under_pressure,
        one_on_one=body.one_on_one,
        shot_pace_band=body.shot_pace_band,
    )
    db.add(event)
    goal_boost = float(os.getenv("DOM_GOAL_XG_MULTIPLIER", "2.5"))
    # An own goal counts on the scoreboard for body.team but is not that team's
    # shot, so it must not contribute xG/dominance to them.
    if body.is_own_goal:
        dominance_xg = 0.0
    else:
        dominance_xg = body.xg * goal_boost if body.is_goal else body.xg
    apply_xg_event(db, match_id, body.team, clock_ms, dominance_xg)
    clock_context = _clock_normalization_context(match_id, db)
    match_clock_ms = _normalize_match_clock_ms(clock_ms, clock_context)

    payload = {
        "kind": "EVENT",
        "event_id": str(body.event_id),
        "idempotency_key": str(body.event_id),
        "match_id": str(match_id),
        "type": "XG",
        "clock_ms": match_clock_ms,
        "clock": _fmt_clock_ms(match_clock_ms),
        "raw_clock_ms": clock_ms,
        "raw_clock": _fmt_clock_ms(clock_ms),
        "team": body.team,
        "team_side": "H" if body.team == "HOME" else "A",
        "xg": body.xg,
        "xgot": xgot_meta["xgot"],
        "player_name": (body.player_name or "").strip() or None,
        "player_number": (body.player_number or "").strip() or None,
        "is_goal": body.is_goal,
        "is_own_goal": body.is_own_goal,
        "is_on_target": body.is_on_target,
        "shot_x": body.shot_x,
        "shot_y": body.shot_y,
        "goalmouth_x": body.goalmouth_x,
        "goalmouth_y": body.goalmouth_y,
        "is_header": body.is_header,
        "is_weak_foot": body.is_weak_foot,
        "under_pressure": body.under_pressure,
        "one_on_one": body.one_on_one,
        "shot_pace_band": body.shot_pace_band,
        "created_at": datetime.utcnow().isoformat(),
    }
    _enqueue_webhook_fanout(db, "EVENT", body.event_id, payload)

    db.commit()
    return {"ok": True, "event_id": body.event_id, "xgot": xgot_meta["xgot"], "xgot_meta": xgot_meta}


def _parse_archived_match_name(db: Session, name: str) -> tuple[str, str, int, str, str]:
    """기록 수정 화면의 경기 이름 규칙. 에이전트 수정(agent_fla)도 같은 규칙을 쓴다."""
    next_name = name.strip()
    name_match = MATCH_NAME_PATTERN.match(next_name)
    if not name_match:
        raise HTTPException(status_code=400, detail="Match name must follow '[CLASS | 1R] HOME vs AWAY' format")

    next_class = _normalize_competition_class(name_match.group("class"))
    if not db.get(CompetitionClass, next_class):
        raise HTTPException(status_code=400, detail="Unknown competition class")
    next_round = int(name_match.group("round"))
    return next_name, next_class, next_round, name_match.group("home").strip(), name_match.group("away").strip()


@app.patch("/api/admin/matches/{match_id}", response_model=MatchResponse)
def update_archived_match(
    match_id: UUID,
    body: UpdateArchivedMatchRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_archived_editor_access(match_obj, user)

    next_name, next_class, next_round, home_team, away_team = _parse_archived_match_name(db, body.name)

    previous_name = match_obj.name
    metadata = dict(match_obj.metadata_json or {})
    metadata["home_team"] = home_team
    metadata["away_team"] = away_team
    match_obj.name = next_name
    match_obj.competition_class = next_class
    match_obj.round_number = next_round
    match_obj.metadata_json = metadata

    _audit(
        db,
        "MATCH_RENAME",
        "match",
        actor=user,
        target_id=str(match_obj.id),
        match_id=match_obj.id,
        severity="INFO",
        details={"previous_name": previous_name, "next_name": next_name},
    )
    db.commit()
    db.refresh(match_obj)
    return _serialize_match(match_obj)


@app.get("/api/admin/matches/{match_id}/timeline-items", response_model=TimelineEditorListResponse)
def list_timeline_items(
    match_id: UUID,
    type: str | None = Query(default=None),
    team: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_archived_editor_access(match_obj, user)

    normalized_type = (type or "").strip().upper() or None
    normalized_team = (team or "").strip().upper() or None

    event_query = db.query(Event).filter(Event.match_id == match_id)
    if normalized_type in {"ATTACK_LANE", "XG"}:
        event_query = event_query.filter(Event.type == normalized_type)
    if normalized_team in {"HOME", "AWAY"}:
        event_query = event_query.filter(Event.team == normalized_team)
    event_rows = event_query.all()

    marker_rows: list[MatchMarker] = []
    if normalized_team is None and normalized_type in {None, "HALFTIME_START"}:
        marker_rows = db.query(MatchMarker).filter(MatchMarker.match_id == match_id).all()

    items = [_serialize_timeline_item(row) for row in event_rows]
    items.extend(_serialize_timeline_item(row) for row in marker_rows)
    items.sort(key=lambda item: (item.clock_ms, item.created_at, item.item_id), reverse=True)

    total = len(items)
    return TimelineEditorListResponse(items=items[offset:offset + limit], total=total, limit=limit, offset=offset)


@app.post("/api/admin/matches/{match_id}/timeline-items")
def create_timeline_item(
    match_id: UUID,
    body: TimelineEditorUpsertRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_archived_editor_access(match_obj, user)

    if body.kind == "EVENT":
        event = Event(id=uuid.uuid4(), match_id=match_id, type="ATTACK_LANE", clock_ms=body.clock_ms, team=body.team or "HOME")
        db.add(event)
        xgot_meta = _apply_editor_item_updates(event=event, marker=None, body=body)
        target_id = str(event.id)
        result = {"ok": True, "item_id": target_id, "kind": "EVENT", "xgot_meta": xgot_meta}
    else:
        marker = MatchMarker(match_id=match_id, marker_type="HALFTIME_START", clock_ms=body.clock_ms)
        db.add(marker)
        _apply_editor_item_updates(event=None, marker=marker, body=body)
        target_id = str(marker.id)
        result = {"ok": True, "item_id": target_id, "kind": "MARKER"}

    _rebuild_match_projections(match_id, db)
    _audit(
        db,
        "TIMELINE_ITEM_CREATE",
        "match",
        actor=user,
        target_id=target_id,
        match_id=match_id,
        severity="WARN",
        details={"kind": body.kind, "type": body.type, "clock_ms": body.clock_ms},
    )
    db.commit()
    return result


@app.patch("/api/admin/matches/{match_id}/timeline-items/{item_kind}/{item_id}")
def update_timeline_item(
    match_id: UUID,
    item_kind: str,
    item_id: UUID,
    body: TimelineEditorUpsertRequest,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_archived_editor_access(match_obj, user)

    normalized_kind = item_kind.strip().upper()
    if normalized_kind == "EVENT":
        event = db.get(Event, item_id)
        if not event or event.match_id != match_id:
            raise HTTPException(status_code=404, detail="Event not found")
        xgot_meta = _apply_editor_item_updates(event=event, marker=None, body=body)
    elif normalized_kind == "MARKER":
        marker = db.get(MatchMarker, item_id)
        if not marker or marker.match_id != match_id:
            raise HTTPException(status_code=404, detail="Marker not found")
        xgot_meta = _apply_editor_item_updates(event=None, marker=marker, body=body)
    else:
        raise HTTPException(status_code=400, detail="Unsupported item kind")

    _rebuild_match_projections(match_id, db)
    _audit(
        db,
        "TIMELINE_ITEM_UPDATE",
        "match",
        actor=user,
        target_id=str(item_id),
        match_id=match_id,
        severity="WARN",
        details={"kind": body.kind, "type": body.type, "clock_ms": body.clock_ms},
    )
    db.commit()
    return {"ok": True, "item_id": str(item_id), "kind": normalized_kind, "xgot_meta": xgot_meta}


@app.delete("/api/admin/matches/{match_id}/timeline-items/{item_kind}/{item_id}")
def delete_timeline_item(
    match_id: UUID,
    item_kind: str,
    item_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="Match not found")
    _require_archived_editor_access(match_obj, user)

    normalized_kind = item_kind.strip().upper()
    item_type = ""
    if normalized_kind == "EVENT":
        event = db.get(Event, item_id)
        if not event or event.match_id != match_id:
            raise HTTPException(status_code=404, detail="Event not found")
        item_type = event.type
        db.delete(event)
    elif normalized_kind == "MARKER":
        marker = db.get(MatchMarker, item_id)
        if not marker or marker.match_id != match_id:
            raise HTTPException(status_code=404, detail="Marker not found")
        item_type = marker.marker_type
        db.delete(marker)
    else:
        raise HTTPException(status_code=400, detail="Unsupported item kind")

    _rebuild_match_projections(match_id, db)
    _audit(
        db,
        "TIMELINE_ITEM_DELETE",
        "match",
        actor=user,
        target_id=str(item_id),
        match_id=match_id,
        severity="WARN",
        details={"kind": normalized_kind, "type": item_type},
    )
    db.commit()
    return {"ok": True, "item_id": str(item_id), "kind": normalized_kind}


@app.get("/api/matches/{match_id}/summary")
def summary(match_id: UUID, fresh: bool = False, db: Session = Depends(get_db)):
    if fresh:
        return _build_match_summary(match_id, db)
    cache_key = ("summary", str(match_id))
    cached = _cache_get(_match_response_cache, cache_key)
    if cached is not None:
        return cached
    return _cache_set(_match_response_cache, cache_key, _build_match_summary(match_id, db))


@app.get("/api/matches/{match_id}/events")
def list_match_events_for_card_news(
    match_id: UUID,
    db: Session = Depends(get_db),
    _user: User = Depends(_require_session_user),
):
    """Internal FLA event feed for FCM.

    The public partner feed deliberately remains football-only.  Card news is
    an authenticated console workflow, so it also exposes Queen Cup FUTSAL
    scoring events and their player attribution.
    """
    if not db.get(Match, match_id):
        raise HTTPException(status_code=404, detail="Match not found")
    rows = (
        db.query(Event)
        .filter(Event.match_id == match_id)
        .order_by(Event.clock_ms.asc(), Event.created_at.asc())
        .all()
    )
    return {
        "match_id": str(match_id),
        "events": [
            {
                "id": str(row.id),
                "type": row.type,
                "team": row.team,
                "player_number": row.player_number,
                "player_name": row.player_name,
                "is_goal": bool(row.is_goal),
                "xg": row.xg,
                "shot_x": row.shot_x,
                "shot_y": row.shot_y,
            }
            for row in rows
        ],
    }


@app.get("/api/matches/{match_id}/dominance")
def dominance(
    match_id: UUID,
    bin_seconds: int = Query(default=180),
    split_halves: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    cache_key = (str(match_id), bin_seconds, split_halves)
    now = time.monotonic()
    if DOMINANCE_CACHE_TTL_SECONDS > 0:
        cached = _dominance_response_cache.get(cache_key)
        if cached and now - cached[0] <= DOMINANCE_CACHE_TTL_SECONDS:
            return cached[1]
    result = _build_dominance(match_id, bin_seconds, db, split_halves=split_halves)
    if DOMINANCE_CACHE_TTL_SECONDS > 0:
        _dominance_response_cache[cache_key] = (now, result)
    return result


@app.get("/api/matches/{match_id}/export.csv")
def export_match_csv(match_id: UUID, db: Session = Depends(get_db)):
    csv_content, filename = _build_match_export_csv(match_id, db)
    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@app.get("/api/v1/matches/{match_id}")
def get_match_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    row = _require_football_match_for_partner(match_id, db)
    return _serialize_match(row, include_sport=False)


@app.get("/api/v1/matches")
def list_matches_v1(_auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    rows = db.query(Match).filter(Match.sport == "FOOTBALL").order_by(desc(Match.created_at)).all()
    return [_serialize_match(r, include_sport=False) for r in rows]


@app.get("/api/v1/matches/{match_id}/summary")
def summary_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    _require_football_match_for_partner(match_id, db)
    return _build_match_summary(match_id, db)


@app.get("/api/v1/matches/{match_id}/dominance")
def dominance_v1(
    match_id: UUID,
    _auth: None = Depends(_require_partner_auth),
    bin_seconds: int = Query(default=180),
    split_halves: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    _require_football_match_for_partner(match_id, db)
    return _build_dominance(match_id, bin_seconds, db, split_halves=split_halves)


@app.get("/api/v1/matches/{match_id}/events")
def events_v1(
    match_id: UUID,
    _auth: None = Depends(_require_partner_auth),
    since: str | None = Query(default=None, description="ISO datetime, exclusive"),
    limit: int = Query(default=200, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    _require_football_match_for_partner(match_id, db)

    since_dt = _as_naive_utc(_parse_iso_dt(since))
    q = db.query(Event).filter(Event.match_id == match_id)
    base_seq = 0
    if since_dt:
        base_seq = db.query(Event).filter(Event.match_id == match_id, Event.created_at <= since_dt).count()
        q = q.filter(Event.created_at > since_dt)

    rows = q.order_by(Event.created_at.asc(), Event.id.asc()).limit(limit).all()
    clock_context = _clock_normalization_context(match_id, db)
    items = []
    for idx, e in enumerate(rows, start=1):
        match_clock_ms = _normalize_match_clock_ms(e.clock_ms, clock_context)
        items.append(
            {
                "sequence": base_seq + idx,
                "event_id": str(e.id),
                "match_id": str(match_id),
                "type": e.type,
                "clock_ms": match_clock_ms,
                "clock": _fmt_clock_ms(match_clock_ms),
                "raw_clock_ms": e.clock_ms,
                "raw_clock": _fmt_clock_ms(e.clock_ms),
                "team": e.team,
                **_event_player_payload(e),
                "lane": e.lane,
                "xg": e.xg,
                "xgot": e.xgot,
                "is_goal": e.is_goal,
                "is_on_target": e.is_on_target,
                "shot_x": e.shot_x,
                "shot_y": e.shot_y,
                "goalmouth_x": e.goalmouth_x,
                "goalmouth_y": e.goalmouth_y,
                "is_header": e.is_header,
                "is_weak_foot": e.is_weak_foot,
                "under_pressure": e.under_pressure,
                "one_on_one": e.one_on_one,
                "shot_pace_band": e.shot_pace_band,
                "created_at": e.created_at.isoformat(),
            }
        )

    return {
        "match_id": str(match_id),
        "count": len(items),
        "events": items,
    }


@app.get("/api/v1/matches/{match_id}/timeline/possession")
def possession_timeline_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    _require_football_match_for_partner(match_id, db)

    last_state = _latest_state(match_id, db)
    current_clock = last_state.clock_ms if last_state else 0
    rows = (
        db.query(PossessionSegment)
        .filter(PossessionSegment.match_id == match_id)
        .order_by(PossessionSegment.start_ms.asc(), PossessionSegment.created_at.asc())
        .all()
    )

    home_ms = 0
    away_ms = 0
    timeline = []
    clock_context = _clock_normalization_context(match_id, db)
    for seg in rows:
        end_ms = seg.end_ms if seg.end_ms is not None else current_clock
        start_match_ms = _normalize_match_clock_ms(seg.start_ms, clock_context)
        end_match_ms = _normalize_match_clock_ms(end_ms, clock_context)
        duration_ms = max(0, end_ms - seg.start_ms)
        if seg.team == "HOME":
            home_ms += duration_ms
        elif seg.team == "AWAY":
            away_ms += duration_ms
        total = home_ms + away_ms
        timeline.append(
            {
                "timeline": _fmt_clock_ms(end_match_ms),
                "team": seg.team,
                "start_ms": start_match_ms,
                "end_ms": end_match_ms,
                "raw_start_ms": seg.start_ms,
                "raw_end_ms": end_ms,
                "duration_ms": duration_ms,
                "home_pct": (home_ms / total * 100.0) if total else 0.0,
                "away_pct": (away_ms / total * 100.0) if total else 0.0,
            }
        )

    return {"match_id": str(match_id), "timeline": timeline}


@app.get("/api/v1/matches/{match_id}/result")
def partner_match_result_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    _require_football_match_for_partner(match_id, db)
    return _build_partner_match_result(match_id, db)


@app.get("/api/v1/basketball/matches")
def list_basketball_matches_v1(_auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    rows = db.query(Match).filter(Match.sport == "BASKETBALL").order_by(desc(Match.created_at)).all()
    return [_serialize_match(row) for row in rows]


@app.get("/api/v1/basketball/matches/{match_id}")
def get_basketball_match_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    row = _require_basketball_match_for_partner(match_id, db)
    return _serialize_match(row)


@app.get("/api/v1/basketball/matches/{match_id}/state")
def basketball_state_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    row = _require_basketball_match_for_partner(match_id, db)
    return _build_basketball_state(row)


@app.get("/api/v1/basketball/matches/{match_id}/snapshot")
def basketball_snapshot_v2(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    row = _require_basketball_match_for_partner(match_id, db)
    return {**_build_basketball_state(row), "schema":"fpc-basketball-state/v2", "events":_basketball_events(row)}


@app.get("/api/v1/basketball/matches/{match_id}/events")
def basketball_events_v1(
    match_id: UUID,
    _auth: None = Depends(_require_partner_auth),
    since: str | None = Query(default=None, description="ISO datetime, exclusive"),
    limit: int = Query(default=200, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    row = _require_basketball_match_for_partner(match_id, db)
    since_dt = _parse_iso_dt(since)
    raw_events = _basketball_events(row)
    items = []
    base_seq = 0
    for sequence, event in enumerate(raw_events, start=1):
        created_at_raw = _basketball_event_created_at(event) if isinstance(event, dict) else None
        created_at = _as_naive_utc(_parse_iso_dt(created_at_raw)) if created_at_raw else None
        if since_dt and created_at and created_at <= since_dt:
            base_seq = sequence
            continue
        if since_dt and not created_at:
            continue
        items.append(_serialize_basketball_event(match_id, event, sequence))
        if len(items) >= limit:
            break
    return {"match_id": str(match_id), "count": len(items), "base_sequence": base_seq, "events": items}


@app.get("/api/v1/basketball/matches/{match_id}/summary")
def basketball_summary_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    row = _require_basketball_match_for_partner(match_id, db)
    state = _build_basketball_state(row)
    return {
        "match_id": str(row.id),
        "sport": "BASKETBALL",
        "home": state["home"],
        "away": state["away"],
        "timer": state["timer"],
        "stats": state["stats"],
        "event_count": state["event_count"],
        "updated_at": state["updated_at"],
    }


@app.get("/api/v1/basketball/matches/{match_id}/margin-flow")
def basketball_margin_flow_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    row = _require_basketball_match_for_partner(match_id, db)
    return _build_basketball_margin_flow(row)


@app.get("/api/v1/basketball/matches/{match_id}/result")
def basketball_result_v1(match_id: UUID, _auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    row = _require_basketball_match_for_partner(match_id, db)
    return {
        "match": _serialize_match(row),
        "state": _build_basketball_state(row),
        "events": basketball_events_v1(match_id, _auth, None, 1000, db),
        "margin_flow": _build_basketball_margin_flow(row),
    }


@app.post("/api/v1/basketball/webhooks/subscriptions")
def create_basketball_webhook_subscription(
    body: dict[str, Any] = Body(default_factory=dict),
    _auth: None = Depends(_require_partner_auth),
    db: Session = Depends(get_db),
):
    callback_url = str(body.get("callback_url") or "").strip()
    if not callback_url:
        raise HTTPException(status_code=400, detail="callback_url is required")
    events = body.get("events") or ["BASKETBALL_EVENT"]
    if not isinstance(events, list):
        raise HTTPException(status_code=400, detail="events must be a list")
    normalized_events = sorted({str(event).strip().upper() for event in events if str(event).strip()})
    allowed_events = {"BASKETBALL_STATE", "BASKETBALL_EVENT"}
    if not normalized_events or any(event not in allowed_events for event in normalized_events):
        raise HTTPException(status_code=400, detail="events must contain BASKETBALL_STATE and/or BASKETBALL_EVENT")

    existing = db.query(WebhookSubscription).filter(WebhookSubscription.callback_url == callback_url).first()
    if existing:
        existing.events = normalized_events
        existing.secret = body.get("secret")
        existing.active = bool(body.get("active", True))
        db.commit()
        db.refresh(existing)
        return _serialize_webhook_subscription(existing)

    sub = WebhookSubscription(
        callback_url=callback_url,
        events=normalized_events,
        secret=body.get("secret"),
        active=bool(body.get("active", True)),
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    return _serialize_webhook_subscription(sub)


@app.get("/api/v1/basketball/webhooks/subscriptions")
def list_basketball_webhook_subscriptions(_auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    basketball_events = {"BASKETBALL_STATE", "BASKETBALL_EVENT"}
    rows = db.query(WebhookSubscription).order_by(desc(WebhookSubscription.created_at)).all()
    return [
        _serialize_webhook_subscription(row)
        for row in rows
        if basketball_events.intersection(set(row.events or []))
    ]


@app.delete("/api/v1/basketball/webhooks/subscriptions/{subscription_id}")
def delete_basketball_webhook_subscription(
    subscription_id: UUID,
    _auth: None = Depends(_require_partner_auth),
    db: Session = Depends(get_db),
):
    row = db.get(WebhookSubscription, subscription_id)
    if not row or not {"BASKETBALL_STATE", "BASKETBALL_EVENT"}.intersection(set(row.events or [])):
        raise HTTPException(status_code=404, detail="Subscription not found")
    db.delete(row)
    db.commit()
    return {"ok": True, "subscription_id": str(subscription_id)}


@app.post("/api/v1/webhooks/subscriptions")
def create_webhook_subscription(
    body: WebhookSubscriptionCreateRequest,
    _auth: None = Depends(_require_partner_auth),
    db: Session = Depends(get_db),
):
    events = sorted(set(body.events or ["STATE", "EVENT"]))
    if not events:
        raise HTTPException(status_code=400, detail="At least one event type is required")

    existing = (
        db.query(WebhookSubscription)
        .filter(WebhookSubscription.callback_url == body.callback_url.strip())
        .first()
    )
    if existing:
        existing.events = events
        existing.secret = body.secret
        existing.active = body.active
        db.commit()
        db.refresh(existing)
        sub = existing
    else:
        sub = WebhookSubscription(
            callback_url=body.callback_url.strip(),
            events=events,
            secret=body.secret,
            active=body.active,
        )
        db.add(sub)
        db.commit()
        db.refresh(sub)

    return {
        "id": str(sub.id),
        "callback_url": sub.callback_url,
        "events": sub.events,
        "active": sub.active,
        "created_at": sub.created_at.isoformat(),
        "updated_at": sub.updated_at.isoformat(),
    }


@app.get("/api/v1/webhooks/subscriptions")
def list_webhook_subscriptions(_auth: None = Depends(_require_partner_auth), db: Session = Depends(get_db)):
    rows = db.query(WebhookSubscription).order_by(desc(WebhookSubscription.created_at)).all()
    return [
        {
            "id": str(r.id),
            "callback_url": r.callback_url,
            "events": r.events or [],
            "active": r.active,
            "created_at": r.created_at.isoformat(),
            "updated_at": r.updated_at.isoformat(),
        }
        for r in rows
    ]


@app.delete("/api/v1/webhooks/subscriptions/{subscription_id}")
def delete_webhook_subscription(
    subscription_id: UUID,
    _auth: None = Depends(_require_partner_auth),
    db: Session = Depends(get_db),
):
    row = db.get(WebhookSubscription, subscription_id)
    if not row:
        raise HTTPException(status_code=404, detail="Subscription not found")
    db.delete(row)
    db.commit()
    return {"ok": True, "subscription_id": str(subscription_id)}


@app.get("/api/outbox")
def outbox_debug(db: Session = Depends(get_db)):
    rows = latest_outbox(db, 100)
    return [
        {
            "id": str(r.id),
            "kind": r.kind,
            "ref_id": str(r.ref_id),
            "target_url": r.target_url,
            "attempts": r.attempts,
            # 매치 컨트롤이 이 경기 것만 보여줄 수 있게 한다(종전엔 모든 경기 대기열이 섞여 나왔다).
            "match_id": (r.payload or {}).get("match_id") if isinstance(r.payload, dict) else None,
            "next_attempt_at": r.next_attempt_at.isoformat(),
            "last_error": r.last_error,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@app.post("/api/highlight/jobs")
async def create_highlight_job(
    video: UploadFile = File(...),
    mode: str = Form("ai"),
    highlight_count: int = Form(40),
    second_half_start_sec: float = Form(0.0),
    log_data_json: str = Form("[]"),
    db: Session = Depends(get_db),
    user_id: str | None = Depends(_get_authenticated_user_id),
):
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = db.get(User, user_id)
    if not user or not _is_superuser(user):
        raise HTTPException(status_code=403, detail="Superadmin only")
    if mode not in {"ai", "log_ai"}:
        raise HTTPException(status_code=400, detail="mode must be 'ai' or 'log_ai'")

    try:
        log_data = json.loads(log_data_json) if mode == "log_ai" else []
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid log_data_json: {exc}") from exc
    if not isinstance(log_data, list):
        raise HTTPException(status_code=400, detail="log_data_json must be an array")

    job_id = str(uuid.uuid4())
    suffix = Path(video.filename or "video.mp4").suffix or ".mp4"
    upload_path = upload_dir() / f"{job_id}{suffix}"
    try:
        with upload_path.open("wb") as out_file:
            shutil.copyfileobj(video.file, out_file)
    finally:
        await video.close()

    metadata = {
        "highlight_count": max(1, min(int(highlight_count), 100)),
        "second_half_start_sec": second_half_start_sec,
        "log_data": log_data,
        "worker": {"mode": "external", "queued_at": datetime.utcnow().isoformat()},
        "progress": {
            "phase": "queued",
            "percent": 0,
            "detail": "작업 대기 중",
            "updated_at": datetime.utcnow().isoformat(),
        },
    }
    job = HighlightJob(
        id=job_id,
        status="queued",
        mode=mode,
        original_filename=video.filename or "video.mp4",
        upload_path=str(upload_path),
        job_metadata=metadata,
    )
    db.add(job)
    db.commit()
    return {"job_id": job_id, "status": "queued"}


def _require_player_job(db: Session, job_id: str) -> HighlightJob:
    job = db.get(HighlightJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.mode != "player":
        raise HTTPException(status_code=400, detail="개인 클립 작업이 아닙니다.")
    return job


def _load_player_detection(job: HighlightJob):
    import pandas as pd

    metadata = job.job_metadata or {}
    detection_file = str(metadata.get("detection_file") or "player_detections.csv")
    detection_path = job_dir(job.id) / detection_file
    if not detection_path.exists():
        raise HTTPException(status_code=400, detail="탐지 결과가 없습니다. 먼저 탐지를 완료하세요.")
    return pd.read_csv(detection_path), float(metadata.get("fps") or 30.0)


def _player_track_windows(body: dict, fps: float) -> list[tuple[int, float, float]] | None:
    windows = body.get("track_windows") or []
    parsed = [(int(track_id), float(start_sec) * fps, float(end_sec) * fps) for track_id, start_sec, end_sec in windows]
    return parsed or None


@app.post("/api/highlight/player-jobs")
async def create_player_job(
    video: UploadFile = File(...),
    display_name: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job_id = str(uuid.uuid4())
    suffix = Path(video.filename or "video.mp4").suffix or ".mp4"
    upload_path = upload_dir() / f"{job_id}{suffix}"
    try:
        with upload_path.open("wb") as out_file:
            shutil.copyfileobj(video.file, out_file)
    finally:
        await video.close()

    metadata = {
        "display_name": display_name.strip() or None,
        "worker": {
            "mode": "external",
            "queued_at": datetime.utcnow().isoformat(),
            "queued_by": user.name,
        },
        "progress": {
            "phase": "queued",
            "percent": 0,
            "detail": "개인클립 탐지 대기 중",
            "updated_at": datetime.utcnow().isoformat(),
        },
    }
    job = HighlightJob(
        id=job_id,
        status="queued",
        mode="player",
        original_filename=video.filename or "video.mp4",
        upload_path=str(upload_path),
        job_metadata=metadata,
    )
    db.add(job)
    db.commit()
    return {"job_id": job_id, "status": "queued"}


def _require_manual_job(db: Session, job_id: str, user: User) -> HighlightJob:
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "manual":
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    if not _is_superuser(user) and job.owner_id != user.id:
        raise HTTPException(status_code=403, detail="본인 작업만 접근할 수 있습니다.")
    return job


@app.post("/api/highlight/manual-jobs")
def create_manual_job(
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """수동 태깅 작업을 연다. 원본은 올라오지 않고 잘린 클립만 뒤이어 올라온다."""
    job_id = str(uuid.uuid4())
    source_filename = str(body.get("source_filename") or "").strip()
    display_name = str(body.get("display_name") or "").strip()

    clips_dir(job_id).mkdir(parents=True, exist_ok=True)
    metadata = {
        "display_name": display_name or None,
        # 어느 종목에서 만든 결과물인가. 목록을 종목별로 가르는 유일한 근거다.
        "sport": normalize_sport(body.get("sport")),
        "clips": [],
        "clip_info": [],
        "progress": {
            "phase": "collecting",
            "percent": 0,
            "detail": "클립 수신 대기 중",
            "updated_at": datetime.utcnow().isoformat(),
        },
    }
    job = HighlightJob(
        id=job_id,
        owner_id=user.id,
        status="collecting",
        mode="manual",
        original_filename=source_filename or "manual.mp4",
        clips_dir=str(clips_dir(job_id)),
        job_metadata=metadata,
    )
    db.add(job)
    db.commit()
    return {"job_id": job_id, "status": "collecting"}


@app.post("/api/highlight/manual-jobs/{job_id}/clips")
def upload_manual_clip(
    job_id: str,
    clip: UploadFile = File(...),
    requested_start: float = Form(...),
    requested_end: float = Form(...),
    index: int = Form(...),
    kind: str = Form(""),
    tag_offset: float = Form(-1.0),
    # 이 클립이 시작할 때 / 끝날 때 보여야 할 점수. 화면이 계산해서 보낸다.
    # 클립을 만들지 않는 골(상대 골 등)도 여기 이미 반영돼 있다.
    score_before: str = Form(""),
    score_after: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """브라우저가 잘라 보낸 클립 하나를 받는다.

    여러 클립이 동시에 올라오므로(병렬 업로드) 여기서는 job_metadata 를 건드리지 않는다.
    - 파일명은 클라이언트가 준 고유 index 로 정해 동시 요청끼리 이름이 겹치지 않게 하고,
    - 구간 정보는 클립마다 독립 사이드카(clip_XXX.json)로 남겨 서로 덮어쓰지 않게 한다.
    합칠 때 이 사이드카들을 order(=index) 순으로 모아 순서를 잡는다(list_manual_clip_info).
    DB 잠금과 파일 복사 전체를 FastAPI의 동기 요청 스레드에서 처리한다.
    잠금을 가진 요청이 파일 I/O를 마치기 전에 다른 업로드가 이벤트 루프를 막으면
    교착하므로, 이 핸들러를 async로 바꾸거나 잠금 상태에서 await하지 않는다.
    """
    from .highlight_render_queue import ensure_editable
    job = ensure_editable(db, _require_manual_job(db, job_id, user))
    if job.status not in {"collecting", "error"} or (job.job_metadata or {}).get("clip_results"):
        raise HTTPException(status_code=409, detail="완료되었거나 분석에 연결한 클립은 덮어쓸 수 없습니다. 새 수동 작업을 만드세요.")
    if requested_end <= requested_start:
        raise HTTPException(status_code=400, detail="클립 구간이 올바르지 않습니다.")
    if index < 1:
        raise HTTPException(status_code=400, detail="클립 index 가 올바르지 않습니다.")

    # 모르는 값이 사이드카에 흘러들어 점수 계산을 흔들지 않게 여기서 막는다.
    clip_kind = kind if kind in {"home_goal", "home", "away", "away_goal", "substitution"} else ""

    def _score(raw: str) -> list[int] | None:
        """"2:1" 을 [2, 1] 로. 모양이 아니면 None — 그때는 kind 로 쌓아 계산한다."""
        parts = str(raw or "").split(":")
        if len(parts) != 2:
            return None
        try:
            return [max(0, int(parts[0])), max(0, int(parts[1]))]
        except ValueError:
            return None

    before = _score(score_before)
    after = _score(score_after)

    name = f"clip_{index:03d}.mp4"
    target = clips_dir(job_id) / name

    def _write_clip() -> None:
        with target.open("wb") as out_file:
            shutil.copyfileobj(clip.file, out_file)
        # 구간 정보는 파일마다 독립 사이드카로. 동시 업로드끼리 서로 간섭하지 않는다.
        sidecar = target.with_suffix(".json")
        sidecar.write_text(
            json.dumps({
                "name": name,
                "requested_start": round(float(requested_start), 3),
                "requested_end": round(float(requested_end), 3),
                # 원본이 여러 개면 requested_start 는 '그 원본 안에서의' 초라 파일이
                # 달라지면 다시 작아진다. 합칠 순서는 이 order 로만 정한다.
                "order": index,
                # 점수판용. kind 는 홈/원정·골 여부, tag_offset 은 클립 시작에서
                # 태깅 시점까지의 초 — 골이면 그 지점에서 점수가 올라간다.
                "kind": clip_kind,
                "tag_offset": (
                    None if tag_offset < 0 else round(float(tag_offset), 3)
                ),
                # 화면이 계산한 점수. 클립이 없는 골까지 반영돼 있어서, 이 값이 있으면
                # kind 로 다시 쌓지 않고 그대로 쓴다.
                "score_before": before,
                "score_after": after,
            }),
            encoding="utf-8",
        )

    try:
        _write_clip()
    finally:
        clip.file.close()

    return {"name": name}


@app.post("/api/highlight/manual-jobs/{job_id}/clip-results", status_code=202)
def register_manual_clip_results(
    job_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    from .manual_clip_results import queue_publication, publish_manual_clip_results
    job = _require_manual_job(db, job_id, user)
    try:
        state = queue_publication(db, job)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if state.get("status") != "ready":
        background_tasks.add_task(publish_manual_clip_results, job_id)
    return {"job_id": job_id, "clip_results": state}


@app.post("/api/highlight/manual-jobs/{job_id}/intro")
def upload_manual_intro(
    job_id: str,
    image: UploadFile = File(...),
    duration: float = Form(1.8),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """하이라이트 맨 앞에 잠깐 보여줄 인트로 사진을 받는다. 합칠 때 정지영상으로 붙는다."""
    from .highlight_render_queue import ensure_editable
    job = ensure_editable(db, _require_manual_job(db, job_id, user))

    ext = Path(image.filename or "").suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise HTTPException(status_code=400, detail="jpg/png/webp 이미지만 넣을 수 있습니다.")

    # 너무 짧거나 길면 리듬이 깨지므로 0.5~5초로 제한한다.
    dur = max(0.5, min(5.0, float(duration)))
    name = f"intro{ext}"
    target = clips_dir(job_id) / name
    try:
        with target.open("wb") as out_file:
            shutil.copyfileobj(image.file, out_file)
    finally:
        image.file.close()

    metadata = dict(job.job_metadata or {})
    metadata["intro_image"] = name
    metadata["intro_duration"] = round(dur, 3)
    update_job(db, job_id, job_metadata=metadata)
    return {"intro_image": name, "duration": round(dur, 3)}


# 배경음악 — 수동 하이라이트 전용(축구·농구 공통). 신청 태깅에는 걸지 않는다.
MUSIC_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".ogg"}
MUSIC_MAX_BYTES = 40 * 1024 * 1024


@app.post("/api/highlight/manual-jobs/{job_id}/music")
def upload_manual_music(
    job_id: str,
    audio: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """합본에 깔 배경음악을 받는다.

    음악은 몇 MB 라 화면이 들고 있을 수 없다(작업 저장이 브라우저 5MB 에서 터진다).
    파일로 받아 잡 폴더에 두고, 합칠 때 그 파일을 쓴다.
    """
    from .highlight_render_queue import ensure_editable
    job = ensure_editable(db, _require_manual_job(db, job_id, user))

    ext = Path(audio.filename or "").suffix.lower()
    if ext not in MUSIC_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"음악 파일만 넣을 수 있습니다 ({', '.join(sorted(MUSIC_EXTS))}).",
        )

    name = f"music{ext}"
    target = clips_dir(job_id) / name
    size = 0
    try:
        with target.open("wb") as out_file:
            while chunk := audio.file.read(1024 * 1024):
                size += len(chunk)
                if size > MUSIC_MAX_BYTES:
                    out_file.close()
                    target.unlink(missing_ok=True)
                    raise HTTPException(status_code=400, detail="음악 파일은 40MB 까지입니다.")
                out_file.write(chunk)
    finally:
        audio.file.close()

    metadata = dict(job.job_metadata or {})
    metadata["music"] = {
        "file": name,
        "filename": audio.filename or name,
        "size": size,
    }
    update_job(db, job_id, job_metadata=metadata)
    return {"file": name, "filename": audio.filename or name, "size": size}


@app.post("/api/highlight/manual-jobs/{job_id}/music/remove")
def remove_manual_music(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """배경음악을 뺀다."""
    job = _require_manual_job(db, job_id, user)
    metadata = dict(job.job_metadata or {})
    existing = metadata.pop("music", None)
    if isinstance(existing, dict) and existing.get("file"):
        (clips_dir(job_id) / str(existing["file"])).unlink(missing_ok=True)
    update_job(db, job_id, job_metadata=metadata)
    return {"removed": bool(existing)}


@app.get("/api/highlight/card-templates")
def list_highlight_card_templates(
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """고를 수 있는 카드 템플릿과, 각 템플릿에서 **고칠 수 있는 항목** 목록.

    설정 화면은 이 응답으로 칸을 만든다. 새 템플릿을 들여도 화면을 다시 짤 일이 없다.
    내장 템플릿과 운영자가 만든 템플릿을 같은 모양으로 함께 준다 — 화면은 둘을
    구별하지 않고, `custom` 표시만 보고 '삭제' 버튼을 붙일지 정한다.
    """
    out = []
    for template in card_store.all_templates(db):
        spec = describe_card_template(template)
        spec["custom"] = str(template.id).startswith(card_store.USER_PREFIX)
        out.append(spec)
    return {"templates": out, "default": DEFAULT_TEMPLATE_ID}


@app.post("/api/highlight/card-templates")
async def create_highlight_card_template(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """지금 손본 설정을 새 템플릿으로 저장한다(배포 없이 늘리기).

    밑그림이 될 내장 템플릿의 **항목 구성**을 물려받고, 거기에 배경 그림·색·자리를
    덮어쓴다. 항목 구성을 물려받는 이유는 그게 렌더러가 아는 유일한 구조이기 때문이다 —
    칸을 새로 만드는 일까지 콘솔에서 하게 하면 렌더러도 같이 고쳐야 한다.

    multipart 로 받는다: name, base_id, base_color, boxes(JSON), note,
    start_bg(파일, 선택), section_bg(파일, 선택).
    """
    form = await request.form()
    name = str(form.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="템플릿 이름은 필수입니다.")
    if len(name) > 80:
        raise HTTPException(status_code=400, detail="템플릿 이름은 80자까지입니다.")
    base_id = str(form.get("base_id") or DEFAULT_TEMPLATE_ID).strip()
    if base_id not in {t.id for t in TEMPLATES}:
        raise HTTPException(status_code=400, detail=f"모르는 밑그림 템플릿입니다: {base_id}")

    base_color = str(form.get("base_color") or "").strip() or None
    if base_color and not re.fullmatch(r"#[0-9a-fA-F]{6}", base_color):
        raise HTTPException(status_code=400, detail="색은 #RRGGBB 꼴이어야 합니다.")

    raw_boxes = form.get("boxes")
    boxes: dict = {}
    if raw_boxes:
        try:
            boxes = json.loads(str(raw_boxes))
        except Exception:
            raise HTTPException(status_code=400, detail="boxes 를 읽을 수 없습니다(JSON).")
        if not isinstance(boxes, dict):
            raise HTTPException(status_code=400, detail="boxes 는 객체여야 합니다.")

    row = HighlightCardTemplate(
        name=name,
        base_id=base_id,
        base_color=base_color or card_store.get_template(base_id).base_color,
        boxes=boxes,
        note=str(form.get("note") or "").strip() or None,
        created_by=getattr(user, "username", None) or getattr(user, "email", None),
    )
    db.add(row)
    db.flush()   # id 를 받아 파일 이름에 쓴다

    # 배경 그림. 없으면 밑그림의 배경을 그대로 쓴다(색만 바꾼 템플릿이 그런 경우다).
    saved = []
    for key in ("start_bg", "section_bg"):
        upload = form.get(key)
        if upload is None or not getattr(upload, "filename", ""):
            continue
        data = await upload.read()
        if not data:
            continue
        if len(data) > 20 * 1024 * 1024:
            raise HTTPException(status_code=400, detail=f"{key} 가 너무 큽니다(20MB 제한).")
        suffix = Path(str(upload.filename)).suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise HTTPException(status_code=400, detail="배경은 png·jpg·webp 만 됩니다.")
        # 실제로 그림인지 확인한다 — 아니면 렌더 때 터진다.
        try:
            with Image.open(io.BytesIO(data)) as probe:
                probe.verify()
        except Exception:
            raise HTTPException(status_code=400, detail=f"{key} 를 그림으로 읽을 수 없습니다.")
        filename = f"{row.id}-{key}{suffix}"
        (card_store.template_dir() / filename).write_bytes(data)
        setattr(row, key, filename)
        saved.append(filename)

    _audit(db, "HIGHLIGHT_CARD_TEMPLATE_CREATE", "highlight", actor=user,
           target_id=str(row.id), severity="INFO",
           details={"name": name, "base_id": base_id, "backgrounds": saved})
    db.commit()
    return {"ok": True, "id": f"{card_store.USER_PREFIX}{row.id}", "name": name,
            "backgrounds": saved}


@app.delete("/api/highlight/card-templates/{template_id}")
def delete_highlight_card_template(
    template_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """운영자가 만든 템플릿을 지운다. 내장은 못 지운다.

    지워도 그걸로 이미 만든 결과물은 그대로다 — 카드는 렌더 때 이미 구워졌다.
    지운 템플릿을 고른 설정이 남아 있으면 렌더가 내장 기본으로 떨어진다(결과물은 나온다).
    """
    key = str(template_id or "").strip()
    if not key.startswith(card_store.USER_PREFIX):
        raise HTTPException(status_code=400, detail="내장 템플릿은 지울 수 없습니다.")
    try:
        row = db.get(HighlightCardTemplate, uuid.UUID(key[len(card_store.USER_PREFIX):]))
    except Exception:
        raise HTTPException(status_code=400, detail="템플릿 id 가 올바르지 않습니다.")
    if row is None:
        raise HTTPException(status_code=404, detail="없는 템플릿입니다.")
    name = row.name
    for key_ in ("start_bg", "section_bg"):
        filename = getattr(row, key_, None)
        if filename:
            (card_store.template_dir() / str(filename)).unlink(missing_ok=True)
    db.delete(row)
    _audit(db, "HIGHLIGHT_CARD_TEMPLATE_DELETE", "highlight", actor=user,
           target_id=key, severity="INFO", details={"name": name})
    db.commit()
    return {"ok": True, "name": name}


@app.post("/api/highlight/card-templates/analyze")
async def analyze_card_template_file(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """올린 PSD/이미지를 분석해 '고칠 수 있는 항목' 후보를 돌려준다(템플릿 에디터 1단계).

    PSD 는 글자 레이어에서 내용·자리·크기·자간·색을, 도형·오브젝트 레이어에서 로고
    자리·팀 색 후보를 읽는다. 어느 후보가 팀명인지는 화면에서 사람이 정한다.
    일반 이미지는 배경으로만 받는다 — 항목은 손으로 놓는다.
    """
    form = await request.form()
    upload = form.get("file")
    if upload is None or not getattr(upload, "filename", ""):
        raise HTTPException(status_code=400, detail="파일이 없습니다.")
    data = await upload.read()
    if not data:
        raise HTTPException(status_code=400, detail="빈 파일입니다.")
    if len(data) > 80 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="80MB 를 넘습니다.")
    try:
        result = template_editor.analyze(data, str(upload.filename))
    except Exception as exc:  # noqa: BLE001 - 깨진 PSD 는 사용자 입력 문제다
        raise HTTPException(status_code=400, detail=f"파일을 읽을 수 없습니다: {exc}")
    return result


@app.get("/api/highlight/card-templates/pending/{token}")
def get_pending_template_preview(
    token: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """분석해 둔 시안의 미리보기 그림. 화면이 이 위에 후보 상자를 겹쳐 그린다."""
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise HTTPException(status_code=404, detail="잘못된 토큰입니다.")
    path = template_editor.pending_dir() / f"{token}.full.png"
    if not path.exists():
        raise HTTPException(status_code=404, detail="분석 기록이 없습니다. 다시 올려 주세요.")
    return Response(content=path.read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/highlight/card-templates/preview-draft")
def preview_draft_card_template(
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """저장하기 전에, 역할을 정한 그대로 한 장 그려 보여 준다.

    저장 후에만 보이면 역할을 바꿀 때마다 만들고-지우고를 반복하게 된다. 합치기가
    쓰는 렌더러(render_card/render_board)를 그대로 부르므로 결과와 어긋나지 않는다.
    """
    token = str(body.get("token") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise HTTPException(status_code=400, detail="token 이 없습니다.")
    kind = "board" if str(body.get("kind")) == "board" else "start"
    hide = [int(i) for i in (body.get("hide_layers") or [])]
    fields_raw = body.get("fields") or []
    if not isinstance(fields_raw, list):
        raise HTTPException(status_code=400, detail="fields 는 목록이어야 합니다.")
    try:
        bg = template_editor.cached_background(token, hide)
    except Exception as exc:  # noqa: BLE001 - 깨진 토큰/PSD 는 입력 문제다
        raise HTTPException(status_code=400, detail=f"배경을 굽지 못했습니다: {exc}")

    from PIL import Image as PILImage2
    with PILImage2.open(bg) as im:
        design = im.size

    fields = tuple(card_store._field_from_spec(f) for f in fields_raw)
    zones = tuple(card_store._zone_from_spec(z) for z in (body.get("zones") or []))
    # 초안 전용 임시 템플릿 — 저장되지 않고 이 요청 안에서만 산다.
    draft = CardTemplate(
        id="draft", name="draft", design=design,
        start_bg=str(bg), section_bg=str(bg),
        start_fields=fields, section_fields=fields,
        board_bg=str(bg) if kind == "board" else "",
        board_design=design if kind == "board" else None,
        board_fields=fields if kind == "board" else (),
        board_zones=zones if kind == "board" else (),
        backdrop="",
    )
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    values = {str(k): str(v) for k, v in values.items()}
    try:
        width = max(320, min(1600, int(body.get("width") or 900)))
    except (TypeError, ValueError):
        width = 900
    if kind == "board":
        colors = body.get("colors") if isinstance(body.get("colors"), dict) else {}
        image = render_board(draft, width, values=values,
                             colors={str(k): str(v) for k, v in colors.items()})
    else:
        height = max(1, round(width * design[1] / design[0]))
        image = render_card(draft, "start", width, height, values=values)
    buffer = io.BytesIO()
    image.convert("RGBA").save(buffer, format="PNG")
    return Response(content=buffer.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/highlight/card-templates/custom")
async def create_custom_card_template(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """역할을 정해 보낸 명세로 템플릿을 만든다(템플릿 에디터 2단계).

    multipart: name, spec(JSON), 그리고 선택 영상 first_half/second_half/outro(mp4).
    spec 의 start/board 는 분석 때 받은 token 과 항목 목록·숨길 레이어를 담는다.
    배경 PNG 는 여기서 굽는다 — 글자 레이어와 로고로 지정된 레이어를 숨긴 합성본이다.
    """
    form = await request.form()
    name = str(form.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="템플릿 이름은 필수입니다.")
    if len(name) > 80:
        raise HTTPException(status_code=400, detail="템플릿 이름은 80자까지입니다.")
    try:
        spec_in = template_editor.spec_from_request(form.get("spec"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    row = HighlightCardTemplate(
        name=name, base_id=DEFAULT_TEMPLATE_ID,
        base_color=str(spec_in.get("base_color") or "#FF7400"),
        boxes={}, note=str(spec_in.get("note") or "").strip() or None,
        created_by=getattr(user, "username", None) or getattr(user, "email", None),
    )
    db.add(row)
    db.flush()

    spec: dict = {"outro_default": bool(spec_in.get("outro_default", False))}
    used_tokens: list[str] = []

    def build_side(key: str, bg_name: str) -> None:
        """start/board 한 면 — 배경을 굽고 항목·영역을 명세로 옮긴다."""
        side = spec_in.get(key)
        if not isinstance(side, dict) or not side.get("token"):
            return
        token = str(side["token"])
        hide = [int(i) for i in (side.get("hide_layers") or [])]
        dest = card_store.template_dir() / f"{row.id}-{bg_name}.png"
        try:
            size = template_editor.compose_background(token, hide, dest)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"{key} 배경을 굽지 못했습니다: {exc}")
        used_tokens.append(token)
        spec[f"{key}_bg"] = dest.name
        spec[f"{key}_design" if key == "board" else "design"] = list(size)
        fields = side.get("fields") or []
        if not isinstance(fields, list):
            raise HTTPException(status_code=400, detail=f"{key}.fields 는 목록이어야 합니다.")
        spec[f"{key}_fields"] = fields
        if key == "board":
            spec["board_zones"] = side.get("zones") or []
            if isinstance(side.get("defaults"), dict):
                spec["board_defaults"] = side["defaults"]

    build_side("start", "start")
    build_side("board", "board")
    if "design" not in spec:
        raise HTTPException(status_code=400, detail="시작 카드는 필수입니다.")

    # 뒤에 깔 사진(선택) — 시안 여백이 투명일 때 흰 화면 대신 이 사진이 비친다.
    backdrop = form.get("backdrop")
    if backdrop is not None and getattr(backdrop, "filename", ""):
        data = await backdrop.read()
        if data:
            if len(data) > 30 * 1024 * 1024:
                raise HTTPException(status_code=400, detail="배경 사진이 30MB 를 넘습니다.")
            try:
                with Image.open(io.BytesIO(data)) as probe:
                    probe.verify()
            except Exception:
                raise HTTPException(status_code=400, detail="배경 사진을 그림으로 읽을 수 없습니다.")
            filename = f"{row.id}-backdrop.png"
            with Image.open(io.BytesIO(data)) as im:
                im = im.convert("RGB")
                im.thumbnail((1920, 1920), Image.LANCZOS)
                im.save(card_store.template_dir() / filename, format="PNG")
            spec["backdrop"] = filename

    # 전·후반은 영상(mp4)도 그림도 된다 — 그림이면 그 자리에 정지 카드로 들어간다.
    # 마무리는 영상만(길이를 파일이 정하는 구조라 그림은 뜻이 없다).
    VIDEO_SUFFIXES = {".mp4", ".mov", ".webm"}
    IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
    for key, video_key, image_key in (("first_half", "first_half_video", "first_half_image"),
                                      ("second_half", "second_half_video", "second_half_image"),
                                      ("outro", "outro_video", None)):
        upload = form.get(key)
        if upload is None or not getattr(upload, "filename", ""):
            continue
        data = await upload.read()
        if not data:
            continue
        if len(data) > 100 * 1024 * 1024:
            raise HTTPException(status_code=400, detail=f"{key} 가 100MB 를 넘습니다.")
        suffix = Path(str(upload.filename)).suffix.lower()
        if suffix in VIDEO_SUFFIXES:
            filename = f"{row.id}-{key}{suffix}"
            (card_store.template_dir() / filename).write_bytes(data)
            spec[video_key] = filename
        elif image_key and suffix in IMAGE_SUFFIXES:
            try:
                with Image.open(io.BytesIO(data)) as probe:
                    probe.verify()
            except Exception:
                raise HTTPException(status_code=400, detail=f"{key} 그림을 읽을 수 없습니다.")
            filename = f"{row.id}-{key}.png"
            with Image.open(io.BytesIO(data)) as im:
                im.convert("RGBA").save(card_store.template_dir() / filename, format="PNG")
            spec[image_key] = filename
        else:
            raise HTTPException(status_code=400,
                                detail=f"{key} 는 영상(mp4)이나 그림(png/jpg) 파일이어야 합니다.")

    row.spec = spec
    for token in used_tokens:
        template_editor.discard_pending(token)
    _audit(db, "HIGHLIGHT_CARD_TEMPLATE_CREATE", "highlight", actor=user,
           target_id=str(row.id), severity="INFO",
           details={"name": name, "editor": True,
                    "has_board": bool(spec.get("board_bg")),
                    "videos": [k for k in ("first_half_video", "second_half_video",
                                            "outro_video") if spec.get(k)]})
    db.commit()
    return {"ok": True, "id": f"{card_store.USER_PREFIX}{row.id}", "name": name,
            "spec": spec}


@app.get("/api/highlight/card-templates/{template_id}/half/{which}")
def get_template_half_video(
    template_id: str,
    which: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """세트에 든 전·후반 효과 영상을 재생용으로 흘려준다.

    합본에 어떤 영상이 끼는지 **콘솔에서 재생해 확인**할 수 있어야 한다 — 이게 없으면
    'mp4 가 물려 있긴 한 건가' 를 결과물을 구워 보기 전까지 알 수 없다(실제로 그랬다).
    """
    if which not in {"first", "second"}:
        raise HTTPException(status_code=404, detail="first 또는 second 만 있습니다.")
    template = card_store.resolve(db, template_id)
    video = template.first_half_video if which == "first" else template.second_half_video
    image = template.first_half_image if which == "first" else template.second_half_image
    name = video or image
    if not name:
        raise HTTPException(status_code=404, detail="이 세트에는 효과가 없습니다.")
    path = template_asset(name)
    if path is None or not path.exists():
        raise HTTPException(status_code=404, detail=f"효과 파일이 없습니다: {name}")
    return _serve_file_with_range(path, request, "video/mp4" if video else "image/png")


@app.post("/api/highlight/card-preview")
def preview_highlight_card(
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """카드 한 장을 PNG 로 그려 돌려준다.

    화면에서 다시 그리지 않고 서버가 그린다 — 브라우저에 같은 그림을 한 벌 더 두면
    시안이 바뀔 때 두 곳이 어긋나고, 미리보기는 맞는데 결과물은 다른 일이 생긴다.
    합치기가 쓰는 함수를 그대로 호출하므로 어긋날 수가 없다.
    """
    template = card_store.resolve(db, body.get("template"))
    raw_kind = str(body.get("kind") or "start")
    kind = raw_kind if raw_kind in {"start", "section", "board"} else "start"
    try:
        width = int(body.get("width") or 960)
    except (TypeError, ValueError):
        width = 960
    # 미리보기는 화면에 작게 들어가므로 크게 그릴 이유가 없다(그릴 때마다 왕복한다).
    width = max(320, min(1920, width))

    # 세트 점수판 — 합치기가 쓰는 render_board 를 그대로 부른다. 화면에 다른 그림을
    # 두면 시안이 바뀔 때 미리보기는 맞는데 결과물은 다른 일이 생긴다.
    if kind == "board":
        if not template.has_board:
            raise HTTPException(status_code=400, detail="이 템플릿에는 점수판 시안이 없습니다.")
        raw_values = body.get("values") if isinstance(body.get("values"), dict) else {}
        values = {
            spec.id: str(raw_values.get(spec.id) or "").strip()[:spec.max_len]
            for spec in template.fields("board") if spec.kind == "text"
        }
        raw_colors = body.get("colors") if isinstance(body.get("colors"), dict) else {}
        colors = {z.id: str(raw_colors.get(z.id) or "").strip() for z in template.board_zones}
        image = render_board(template, width, values=values, colors=colors)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return Response(content=buffer.getvalue(), media_type="image/png",
                        headers={"Cache-Control": "no-store"})
    design_w, design_h = template.design
    height = max(1, round(width * design_h / design_w))

    # 합치기와 같은 손질을 거친 값으로 그린다 — 미리보기만 관대하면 결과물과 달라진다.
    settings = _card_settings(db, {
        "enabled": True, "template": template.id, "color": body.get("color"),
        "intro": {"values": body.get("values") or {}, "boxes": body.get("boxes") or {}},
    })
    intro_clean = settings["intro"]
    cleaned, boxes, color = intro_clean["values"], intro_clean["boxes"], settings["color"]

    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        if kind == "section":
            text_fields = [f for f in template.fields("section") if f.kind == "text"]
            values = {text_fields[0].id: str(body.get("label") or "")} if text_fields else {}
            image = render_card(template, "section", width, height, values=values, color=color)
        else:
            logos = {
                spec.id: _card_logo(workdir, spec.id, cleaned.get(spec.id))
                for spec in template.fields("start") if spec.kind == "logo"
            }
            image = render_card(template, "start", width, height,
                                values=cleaned, logos=logos, boxes=boxes, color=color)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")

    return Response(
        content=buffer.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


def _card_settings(db, cards: dict) -> dict:
    """화면이 보낸 카드 설정을 다듬는다. 잡 메타에 통째로 들어가므로 길이를 못 박는다."""

    def _logo(value: Any) -> str:
        # dataURL 을 그대로 싣는다(점수판 로고와 같은 방식). 2.8MB 를 넘으면 버린다 —
        # 로고 셋이 다 실릴 수 있으므로 한 장씩 제한한다.
        text = str(value or "")
        return text if text.startswith("data:") and len(text) <= 2_800_000 else ""

    # 무엇을 받을지는 템플릿이 정한다 — 항목을 여기 박으면 템플릿을 들일 때마다 고쳐야
    # 한다. 템플릿에 없는 값은 버린다(옛 저장본에 남은 값이 조용히 흘러들지 않게).
    template = card_store.resolve(db, cards.get("template"))
    intro_raw = cards.get("intro") if isinstance(cards.get("intro"), dict) else {}
    raw_values = intro_raw.get("values") if isinstance(intro_raw.get("values"), dict) else intro_raw
    values: dict[str, str] = {}
    for spec in template.fields("start"):
        raw = raw_values.get(spec.id)
        values[spec.id] = (_logo(raw) if spec.kind == "logo"
                           else str(raw or "").strip()[:spec.max_len])

    # 항목을 옮긴 자리(시안 좌표). **옮긴 것만** 남긴다 — 전부 적어 두면 나중에 시안을
    # 고쳐도 옛 좌표가 그대로 덮어써서 템플릿 수정이 먹히지 않는다.
    design_w, design_h = template.design
    raw_boxes = intro_raw.get("boxes") if isinstance(intro_raw.get("boxes"), dict) else {}
    boxes: dict[str, dict] = {}
    for spec in template.fields("start"):
        raw = raw_boxes.get(spec.id)
        if not isinstance(raw, dict):
            continue
        left, top, width, height = spec.box
        moved: dict[str, float] = {}
        for key, default, span, size in (("x", left, design_w, width),
                                         ("y", top, design_h, height)):
            try:
                value = float(raw.get(key))
            except (TypeError, ValueError):
                continue
            # 시안 밖으로 통째로 내보내지는 못하게 묶는다 — 안 보이는 항목은 사고다.
            value = max(-size, min(span, value))
            if abs(value - default) >= 0.5:
                moved[key] = round(value, 2)
        # 크기(%) — 로고는 그린 크기에, 글자는 글꼴 크기에 곱한다.
        try:
            scale = max(20.0, min(300.0, float(raw.get("scale"))))
        except (TypeError, ValueError):
            scale = 100.0
        if abs(scale - 100.0) >= 0.5:
            moved["scale"] = round(scale, 1)
        if moved:
            boxes[spec.id] = moved
    intro = {"enabled": bool(intro_raw.get("enabled")), "values": values, "boxes": boxes}

    outro_raw = cards.get("outro") if isinstance(cards.get("outro"), dict) else {}
    section_text = next((f for f in template.fields("section") if f.kind == "text"), None)
    label_max = section_text.max_len if section_text else 20
    sections: list[dict] = []
    seen: set[int] = set()
    for entry in (cards.get("sections") or [])[:20]:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "").strip()[:label_max]
        if not label:
            continue
        try:
            before = int(entry.get("before_order"))
        except (TypeError, ValueError):
            continue
        if before in seen:
            continue
        seen.add(before)
        sections.append({"before_order": before, "label": label})
    sections.sort(key=lambda item: item["before_order"])

    def _duration(key: str) -> float:
        # 시작 카드와 구간 카드를 따로 잡는다. 한 값만 온 옛 요청은 그 값으로 떨어진다.
        for candidate in (cards.get(key), cards.get("duration_sec")):
            try:
                return max(CARD_MIN_SEC, min(CARD_MAX_SEC, float(candidate)))
            except (TypeError, ValueError):
                continue
        return CARD_SEC

    # 배경을 갈아입힐 색. 시안 색 그대로면 안 남긴다 — 나중에 시안 색을 바꿔도
    # 옛 값이 덮어쓰지 않게(항목 자리와 같은 이유다).
    color = str(cards.get("color") or "").strip()
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color) or color.upper() == template.base_color.upper():
        color = ""

    return {
        "enabled": True,
        # 어느 템플릿으로 만든 결과물인지 잡에 남긴다.
        "template": template.id,
        # 배경 색(#RRGGBB). 빈 문자열이면 시안 색 그대로다.
        "color": color,
        # 합본 맨 끝의 파인플레이 로고 영상. 레포에 든 고정 자산이라 켜고 끄는 것뿐이다.
        # dict 가 아닌 값이 와도 죽지 않는다 — 잡 메타에 들어가는 값이라 관대해야 한다.
        "outro": {"enabled": bool(outro_raw.get("enabled"))},
        "intro_duration_sec": _duration("intro_duration_sec"),
        "section_duration_sec": _duration("section_duration_sec"),
        "intro": intro,
        "sections": sections,
    }


@app.post("/api/highlight/manual-jobs/{job_id}/merge")
def merge_manual_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    from .highlight_render_queue import active_task, describe, enqueue, lock_job
    _require_manual_job(db, job_id, user)
    job = lock_job(db, job_id)
    existing = active_task(db, job_id)
    if existing:
        return {"status": job.status, "render_queue": describe(db, existing)}
    if job.status in ("merging", "processing"):
        raise HTTPException(409, "기존 합치기가 진행 중입니다.")
    clip_info = list_manual_clip_info(job_id)
    if not clip_info:
        raise HTTPException(status_code=409, detail="합칠 클립이 없습니다.")

    metadata = {**(job.job_metadata or {}), "clip_info": clip_info,
                "clips": [clip["name"] for clip in clip_info]}
    for key in ("scoreboard", "cards", "watermark"):
        if isinstance(body.get(key), dict) and not body[key].get("enabled"):
            metadata.pop(key, None)

    # 점수판 설정. 팀명·색은 클립이 아니라 잡 전체에 걸리므로 여기서 한 번만 받는다.
    scoreboard = body.get("scoreboard") if isinstance(body, dict) else None
    if isinstance(scoreboard, dict) and scoreboard.get("enabled"):
        def _score(key: str) -> int:
            try:
                return max(0, min(99, int(scoreboard.get(key) or 0)))
            except (TypeError, ValueError):
                return 0

        def _color(key: str, fallback: str) -> str:
            value = str(scoreboard.get(key) or "").strip()
            return value if re.fullmatch(r"#[0-9A-Fa-f]{6}", value) else fallback

        def _pct(key: str, fallback: float, lo: float, hi: float) -> float:
            try:
                return max(lo, min(hi, float(scoreboard.get(key))))
            except (TypeError, ValueError):
                return fallback

        def _board_px(key: str) -> float | None:
            """사람이 적어 넣은 픽셀 좌표. 안 적었으면 None — 그때는 비율을 쓴다."""
            raw = scoreboard.get(key)
            if raw is None or raw == "":
                return None
            try:
                return max(0.0, min(20000.0, float(raw)))
            except (TypeError, ValueError):
                return None

        size_pct = _pct("size_pct", 24.33, 10.0, 60.0)
        metadata["scoreboard"] = {
            "enabled": True,
            "home_name": str(scoreboard.get("home_name") or "").strip()[:20],
            "away_name": str(scoreboard.get("away_name") or "").strip()[:20],
            # 점수판 전용 템플릿(점수판 섹션에서 고른 디자인 — 퀸컵처럼 카드와 별개). 이게
            # 있으면 서버가 이 템플릿으로 점수판을 그린다(카드 세트와 무관). 비면 종전대로.
            "template": str(scoreboard.get("template") or "").strip()[:64],
            # 대회 세트 점수판 맨 윗줄(round_label 자리가 있는 템플릿만 쓴다).
            "round_label": str(scoreboard.get("round_label") or "").strip()[:48],
            "home_color": _color("home_color", "#FF7400"),
            "away_color": _color("away_color", "#0000FF"),
            "start_home": _score("start_home"),
            "start_away": _score("start_away"),
            "size_pct": size_pct,
            # 여백을 뺀 놓을 수 있는 범위 안에서의 비율. (0,0) 왼쪽 위 · (100,100) 오른쪽 아래.
            "pos_x": _pct("pos_x", 2.18, 0.0, 100.0),
            "pos_y": _pct("pos_y", 4.42, 0.0, 100.0),
            # 판 위 로고의 크기(%). 100 이 시안 원본이고, 판 폭에 비례한다.
            "logo_size_pct": _pct("logo_size_pct", 100.0, 40.0, 220.0),
            # 팀명 글자 크기(%). 점수는 그대로 두고 이름만 **줄인다**(100 이 최대).
            "name_size_pct": _pct("name_size_pct", 100.0, 40.0, 100.0),
            # 영상 픽셀 좌표. 적어 넣었으면 비율 대신 이것을 쓴다.
            "pos_px_x": _board_px("pos_px_x"),
            "pos_px_y": _board_px("pos_px_y"),
            # 대회 로고(dataURL). 합치기 때 PNG 로 풀어 판 위에 얹는다. 없으면 빈 문자열이고
            # 그때는 로고 없이 판만 그린다. 2MB 를 넘으면 버린다 — 잡 메타에 통째로 들어가는
            # 값이라 무한정 키우면 안 된다.
            "logo_url": (
                str(scoreboard.get("logo_url") or "")
                if len(str(scoreboard.get("logo_url") or "")) <= 2_800_000
                else ""
            ),
        }

    # 우리 로고(워터마크) — 점수판과 따로 켜고 끈다. 영상 내내 같은 자리에 얹힌다.
    watermark = body.get("watermark") if isinstance(body, dict) else None
    if isinstance(watermark, dict) and watermark.get("enabled"):
        def _wm(key: str, fallback: float, lo: float, hi: float) -> float:
            try:
                return max(lo, min(hi, float(watermark.get(key))))
            except (TypeError, ValueError):
                return fallback

        def _wm_px(key: str) -> float | None:
            """사람이 적어 넣은 픽셀 좌표. 안 적었으면 None — 그때는 비율을 쓴다."""
            raw = watermark.get(key)
            if raw is None or raw == "":
                return None
            try:
                return max(0.0, min(20000.0, float(raw)))
            except (TypeError, ValueError):
                return None

        metadata["watermark"] = {
            "enabled": True,
            "size_pct": _wm("size_pct", 5.0, 1.0, 25.0),
            "opacity": _wm("opacity", 0.55, 0.05, 1.0),
            # 여백을 뺀 범위 안에서의 비율. 기본은 우상단(100, 0).
            "pos_x": _wm("pos_x", 100.0, 0.0, 100.0),
            "pos_y": _wm("pos_y", 0.0, 0.0, 100.0),
            # 영상 픽셀 좌표. 적어 넣었으면 비율 대신 이것을 쓴다 — 규격이 달라져도
            # 적은 숫자가 그대로 지켜진다.
            "pos_px_x": _wm_px("pos_px_x"),
            "pos_px_y": _wm_px("pos_px_y"),
        }

    # 배경음악 볼륨. 파일은 따로 올라와 있고 여기서는 크기만 정한다.
    music = body.get("music") if isinstance(body, dict) else None
    if isinstance(music, dict):
        def _vol(key: str, fallback: float) -> float:
            try:
                return max(0.0, min(2.0, float(music.get(key))))
            except (TypeError, ValueError):
                return fallback

        current = metadata
        existing = current.get("music") if isinstance(current.get("music"), dict) else None
        if existing:
            current["music"] = {
                **existing,
                "enabled": bool(music.get("enabled")),
                # 음악은 '깔리는' 것이라 원본보다 작게 두는 게 기본이다.
                "volume": _vol("volume", 0.8),
                # 0 으로 내리면 음악만 남는다 — 경기장 소리가 방해될 때 쓴다.
                "original_volume": _vol("original_volume", 0.2),
            }

    # 합본 사이에 끼는 전체화면 카드 — 시작 카드(맨 앞) + 구간 카드(T 로 찍은 자리).
    cards = body.get("cards") if isinstance(body, dict) else None
    if isinstance(cards, dict) and cards.get("enabled"):
        metadata["cards"] = _card_settings(db, cards)

    # 클립↔클립 전환(디졸브) 길이(초). 화면 토글이 켜지면 0.1, 꺼지면 0(하드컷)으로
    # 온다. 카드 경계 디졸브는 이 값과 무관하게 항상 유지된다.
    xfade_raw = body.get("clip_xfade_sec") if isinstance(body, dict) else None
    if xfade_raw is not None:
        try:
            metadata["clip_xfade_sec"] = max(0.0, min(2.0, float(xfade_raw)))
        except (TypeError, ValueError):
            pass

    job.job_metadata = metadata
    queued = enqueue(db, job_id, "manual")
    return {"status": "render_queued", "render_queue": queued}


@app.post("/api/highlight/produce-jobs")
def create_produce_job(
    background_tasks: BackgroundTasks,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """서버사이드 S3 생성 잡(Phase 0): 원본은 S3에 이미 있고, 구간만 받아 서버가 만든다.

    body: {source_key, segments:[{start,end}], intro_key?, intro_duration?, output_key?, display_name?}
    브라우저 컷/클립 업로드 없이 타임코드만 받는 경로.
    """
    source_key = str(body.get("source_key") or "").strip()
    if not source_key:
        raise HTTPException(status_code=400, detail="source_key 가 필요합니다.")

    raw_segments = body.get("segments") or []
    segments: list[dict] = []
    for seg in raw_segments:
        try:
            start = float(seg["start"])
            end = float(seg["end"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(status_code=400, detail="segments 형식이 올바르지 않습니다.")
        if end > start:
            segments.append({"start": round(start, 3), "end": round(end, 3)})
    if not segments:
        raise HTTPException(status_code=400, detail="유효한 구간(end > start)이 없습니다.")

    job_id = str(uuid.uuid4())
    metadata = {
        "display_name": str(body.get("display_name") or "").strip() or None,
        "source_key": source_key,
        "segments": segments,
        "intro_key": str(body.get("intro_key") or "").strip() or None,
        "intro_duration": body.get("intro_duration"),
        "output_key": str(body.get("output_key") or "").strip() or None,
        "progress": {
            "phase": "queued",
            "percent": 0,
            "detail": "생성 대기 중",
            "updated_at": datetime.utcnow().isoformat(),
        },
    }
    job = HighlightJob(
        id=job_id,
        owner_id=user.id,
        status="render_queued",
        mode="produce_s3",
        original_filename=source_key.rsplit("/", 1)[-1] or "highlight.mp4",
        job_metadata=metadata,
    )
    db.add(job)
    db.commit()

    from .highlight_render_queue import enqueue
    queued = enqueue(db, job_id, "produce_s3")
    return {"job_id": job_id, "status": "render_queued", "segments": len(segments), "render_queue": queued}


# ---------------------------------------------------------------------------
# FinePlay 연동 (영상 왕복): poll+claim → S3 영상 태깅 → 클립 렌더+업로드+콜백
# ---------------------------------------------------------------------------

@app.get("/api/highlight/archive-jobs")
def list_archived_jobs(
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """아카이브 — '아카이브' 버튼으로 보관 처리된 FinePlay 잡 목록 (사전·일반 모두).

    보관 현황(클립·FPA 장면·원본·콜백)을 한눈에 보여주고, 클립 결과로 들어가
    수정도 계속 가능하다. 사전 작업은 런칭 후 신청 연결·전송이 이 목록 기반으로 진행된다.
    """
    jobs = (
        db.query(HighlightJob)
        .filter(HighlightJob.mode == "fineplay")
        .order_by(desc(HighlightJob.created_at))
        .all()
    )
    rows = []
    for job in jobs:
        meta = job.job_metadata or {}
        if not meta.get("clip_archived"):
            continue
        match_id = meta.get("match_id")
        match_obj = None
        if match_id:
            try:
                match_obj = db.get(Match, UUID(str(match_id)))
            except (ValueError, TypeError):
                match_obj = None
        clips = db.query(HighlightClip).filter(HighlightClip.job_id == job.id).all()
        clip_ids = [c.id for c in clips]
        actions = (
            db.query(HighlightClipAction)
            .filter(HighlightClipAction.clip_id.in_(clip_ids))
            .all()
            if clip_ids
            else []
        )
        # 장면 수 = 클립별 그룹 수 (groupIndex 없던 옛 데이터는 sceneState 보유 행으로 폴백)
        group_keys: set[tuple] = set()
        fallback_scenes = 0
        for a in actions:
            extra = a.extra or {}
            if extra.get("groupIndex") is not None:
                group_keys.add((a.clip_id, extra["groupIndex"]))
            elif isinstance(extra.get("sceneState"), dict):
                fallback_scenes += 1
        scene_count = len(group_keys) + fallback_scenes
        clips_with_actions = len({a.clip_id for a in actions})
        rows.append({
            "job_id": job.id,
            "match_id": match_id,
            "name": (match_obj.name if match_obj else None) or meta.get("display_name") or job.id,
            "status": job.status,
            "standalone": bool(meta.get("standalone")),
            "analysis_request_id": meta.get("analysis_request_id"),
            # 사전 작업 신청 연결 상태 — 라인업은 무거워서 빼고 요약만
            "links": {
                side: {
                    "analysis_request_id": link.get("analysis_request_id"),
                    "team_id": link.get("team_id"),
                    "team_name": link.get("team_name"),
                    "lineup_count": len(link.get("lineup") or []),
                    "callback_status": link.get("callback_status"),
                }
                for side, link in (meta.get("links") or {}).items()
            } or None,
            "clip_count": len(clips),
            "clips_with_actions": clips_with_actions,
            "action_count": len(actions),
            "scene_count": scene_count,
            "source_deleted": bool(meta.get("source_deleted")),
            "callback_status": meta.get("callback_status"),
            "created_at": job.created_at.isoformat() if job.created_at else None,
        })
    return {"jobs": rows}


def _fineplay_work_done(metadata: dict) -> bool:
    """이 잡이 '작업 완료' 로 표시돼 있나.

    옛 잡은 이 키가 없다 — 이미 아카이브돼 있으면 완료로 친다. 그러지 않으면
    아카이브를 한 번 해제했다가 되돌릴 때 없던 단계가 생긴다.
    """
    if "work_done" in metadata:
        return bool(metadata["work_done"])
    return bool(metadata.get("clip_archived"))


@app.get("/api/highlight/fineplay-jobs/archive-readiness")
def fineplay_archive_readiness(
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """잡별 아카이브 가능 여부 — 작업 목록의 아카이브 버튼 활성화 판단용.

    **ready 의 기준은 '작업 완료' 표시 하나다.** 예전에는 여기서 '모든 클립에 FPA
    액션이 있는가' 를 직접 봤는데, 그 검사가 사람이 할 판단을 대신하고 있었다
    (set_fineplay_work_done 주석 참조). FPA 현황(clips_with_actions)은 그대로 내려
    화면이 진행도를 보여줄 수 있게 둔다 — 다만 그것으로 막지는 않는다.
    """
    by_job: dict[str, list[str]] = {}
    for clip_id, job_id in db.query(HighlightClip.id, HighlightClip.job_id).all():
        by_job.setdefault(job_id, []).append(clip_id)
    acted = {row[0] for row in db.query(HighlightClipAction.clip_id).distinct().all()}
    jobs = {j.id: j for j in db.query(HighlightJob).filter(HighlightJob.id.in_(list(by_job.keys()))).all()}
    out = {}
    for job_id, clip_ids in by_job.items():
        job = jobs.get(job_id)
        metadata = (job.job_metadata if job else None) or {}
        needs_fpa = fineplay_xfp_enabled(metadata)
        with_actions = sum(1 for c in clip_ids if c in acted)
        work_done = _fineplay_work_done(metadata)
        out[job_id] = {
            "clip_count": len(clip_ids),
            "clips_with_actions": with_actions,
            "needs_fpa": needs_fpa,
            "work_done": work_done,
            "ready": bool(clip_ids) and work_done,
        }
    return {"jobs": out}


def _fineplay_fpa_coverage(job_id: str, db: Session) -> tuple[int, int]:
    """(FPA 액션이 있는 클립 수, 전체 클립 수)."""
    clip_ids = [c.id for c in db.query(HighlightClip).filter(HighlightClip.job_id == job_id).all()]
    if not clip_ids:
        return (0, 0)
    acted = {
        row[0]
        for row in db.query(HighlightClipAction.clip_id)
        .filter(HighlightClipAction.clip_id.in_(clip_ids))
        .distinct()
        .all()
    }
    return (len(acted), len(clip_ids))


@app.post("/api/highlight/fineplay-jobs/{job_id}/work-done")
def set_fineplay_work_done(
    job_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """이 작업을 '완료' 로 표시/해제 — body {done: bool, force?: bool}.

    아카이브의 전제다. 예전에는 아카이브가 '모든 클립에 FPA 액션이 있는가' 를 직접
    검사해 **막았는데**, 그 검사가 사람이 할 판단을 대신하고 있었다. 특히 사전 작업은
    plan.tier 가 'xfp' 로 고정이라(신청 연결 전이라 그렇다) 신청이 안 붙은 쪽 클립까지
    FPA 를 찍어야 아카이브가 됐다 — 찍을 이유가 없는 클립인데도.

    그래서 검사를 **경고**로 낮춘다. FPA 가 덜 찍혔으면 409 로 현황을 돌려주고,
    화면이 확인을 받아 force=true 로 다시 부른다. 누락 방지는 남고 판단은 사람이 한다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    done = bool(body.get("done", True))

    if not done and bool(metadata.get("clip_archived")):
        # 아카이브 ⊆ 작업 완료 — 이 관계가 깨지면 목록의 뜻이 흐려진다.
        raise HTTPException(
            status_code=409,
            detail="아카이브된 작업입니다 — 먼저 아카이브를 해제하세요.",
        )

    acted, total = _fineplay_fpa_coverage(job_id, db)
    if done:
        if total == 0:
            raise HTTPException(status_code=409, detail="클립이 없습니다 — 먼저 클립을 생성하세요.")
        # 하이라이트만(basic) 신청은 FPA 태깅을 하지 않으므로 경고 대상이 아니다.
        if fineplay_xfp_enabled(metadata) and acted < total and not bool(body.get("force")):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"FPA 데이터가 {acted}/{total} 클립에만 있습니다. "
                    "그래도 완료 처리하려면 다시 눌러 확인하세요."
                ),
            )

    metadata["work_done"] = done
    metadata["work_done_at"] = datetime.utcnow().isoformat() if done else None
    metadata["work_done_by"] = (user.name or user.id) if done else None
    update_job(db, job_id, job_metadata=metadata)
    return {"job_id": job_id, "work_done": done, "fpa_acted": acted, "fpa_total": total}


@app.post("/api/highlight/fineplay-jobs/{job_id}/archive")
def archive_fineplay_job(
    job_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """FinePlay 잡 아카이브 처리/해제 — body {archived: bool}. 사전·일반 모두 가능.

    아카이브되면 작업 목록에서 빠지고 '아카이브' 룸에 나타난다.
    데이터는 그대로라 언제든 해제·수정 가능하다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    archived = bool(body.get("archived", True))
    if archived and not _fineplay_work_done(metadata):
        # 전제는 '작업 완료' 하나다. FPA 충족 여부는 그 버튼이 경고로 확인한다
        # (set_fineplay_work_done 주석 참조) — 여기서 또 막으면 사람이 이미 내린
        # 판단을 기계가 뒤집는 꼴이 된다.
        raise HTTPException(
            status_code=409,
            detail="먼저 '작업 완료' 를 눌러 주세요 — 완료한 작업만 아카이브합니다.",
        )
    metadata["clip_archived"] = archived
    metadata["clip_archived_at"] = datetime.utcnow().isoformat() if archived else None
    update_job(db, job_id, job_metadata=metadata)
    return {"job_id": job_id, "archived": archived}


@app.post("/api/highlight/fineplay-jobs/standalone/upload-url")
def standalone_upload_url(
    body: dict = Body(default={}),
    user: User = Depends(_require_superuser),
):
    """사전 작업 풀영상 업로드용 presigned PUT — 신청 없이 콘솔이 직접 원본을 확보한다.

    작은 파일 전용 폴백. 큰 파일은 아래 multipart 3종을 쓴다(단일 PUT 은 5GB 한도).
    """
    storage = _prelaunch_storage()
    key, content_type = _prelaunch_source_key(str(body.get("file_name") or ""))
    return {
        "upload_url": storage.presigned_put(key, expires=7200, content_type=content_type),
        "s3_key": key,
        "content_type": content_type,
    }


def _prelaunch_storage():
    storage = highlight_default_storage()
    if not storage.configured:
        raise HTTPException(status_code=503, detail="HIGHLIGHT_S3_BUCKET 이 설정되지 않았습니다.")
    return storage


def _prelaunch_source_key(file_name: str) -> tuple[str, str]:
    """업로드용 원본 키 + Content-Type. prefix 는 삭제 안전장치와 짝이라 여기서만 만든다."""
    safe_name = re.sub(r"[^0-9A-Za-z가-힣._-]+", "_", file_name.strip()) or "match.mp4"
    key = f"prelaunch/sources/{uuid.uuid4().hex[:8]}/{safe_name}"
    content_type = "video/mp4" if safe_name.lower().endswith(".mp4") else "application/octet-stream"
    return key, content_type


def _require_prelaunch_key(key: str) -> str:
    """멀티파트 완료·중단이 임의 키를 건드리지 못하게 — 삭제 API 와 같은 prefix 가드."""
    key = str(key or "").strip()
    if not key.startswith("prelaunch/sources/"):
        raise HTTPException(status_code=400, detail="사전 작업 원본 경로가 아닙니다.")
    return key


@app.post("/api/highlight/fineplay-jobs/standalone/multipart/start")
def standalone_multipart_start(
    body: dict = Body(default={}),
    user: User = Depends(_require_superuser),
):
    """멀티파트 업로드 시작 — 파트 URL 을 한 번에 발급한다.

    브라우저가 파트를 동시에 올리므로 단일 PUT 처럼 연결 하나에 묶이지 않는다.
    업로드가 길어질 수 있어 파트 URL 은 6시간짜리로 준다.
    """
    storage = _prelaunch_storage()
    try:
        part_count = int(body.get("part_count") or 0)
    except (TypeError, ValueError):
        part_count = 0
    if not 1 <= part_count <= 10000:  # S3 파트 수 상한
        raise HTTPException(status_code=400, detail="part_count 는 1~10000 이어야 합니다.")
    key, content_type = _prelaunch_source_key(str(body.get("file_name") or ""))
    try:
        upload_id = storage.create_multipart(key, content_type=content_type)
        urls = [
            {"part_number": n, "url": storage.presigned_upload_part(key, upload_id, n)}
            for n in range(1, part_count + 1)
        ]
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"멀티파트 시작 실패: {exc}")
    return {"s3_key": key, "upload_id": upload_id, "content_type": content_type, "urls": urls}


@app.post("/api/highlight/fineplay-jobs/standalone/multipart/complete")
def standalone_multipart_complete(
    body: dict = Body(default={}),
    user: User = Depends(_require_superuser),
):
    """파트를 합쳐 하나의 객체로 만든다. parts = [{part_number, etag}, ...]"""
    storage = _prelaunch_storage()
    key = _require_prelaunch_key(body.get("s3_key"))
    upload_id = str(body.get("upload_id") or "").strip()
    parts = body.get("parts") or []
    if not upload_id or not parts:
        raise HTTPException(status_code=400, detail="upload_id·parts 가 필요합니다.")
    for p in parts:
        if not str(p.get("etag") or "").strip():
            raise HTTPException(
                status_code=400,
                detail="파트 ETag 가 비었습니다 — 버킷 CORS 의 ExposeHeaders 에 ETag 를 넣어야 합니다.",
            )
    try:
        storage.complete_multipart(key, upload_id, parts)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"멀티파트 완료 실패: {exc}")
    return {"s3_key": key, "parts": len(parts)}


@app.post("/api/highlight/fineplay-jobs/standalone/multipart/abort")
def standalone_multipart_abort(
    body: dict = Body(default={}),
    user: User = Depends(_require_superuser),
):
    """실패·취소 시 정리 — 남은 파트는 지우지 않으면 계속 과금된다."""
    storage = _prelaunch_storage()
    key = _require_prelaunch_key(body.get("s3_key"))
    upload_id = str(body.get("upload_id") or "").strip()
    if not upload_id:
        raise HTTPException(status_code=400, detail="upload_id 가 필요합니다.")
    try:
        storage.abort_multipart(key, upload_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"멀티파트 중단 실패: {exc}")
    return {"aborted": key}


def _prelaunch_source_label(videos: list[dict]) -> str:
    """목록에 보일 원본 이름 — 영상이 여러 개면 '첫파일.mp4 외 2개'."""
    first = str((videos[0] if videos else {}).get("s3Key") or "").rsplit("/", 1)[-1] or "prelaunch.mp4"
    return first if len(videos) <= 1 else f"{first} 외 {len(videos) - 1}개"


@app.post("/api/highlight/fineplay-jobs/standalone")
def create_standalone_fineplay_job(
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """신청(analysis request) 없이 사전 작업 잡을 만든다 — 런칭 전 보관용.

    가상 신청 ID(pre-xxxxxxxx)로 기존 fineplay 파이프라인(태깅→produce→클립 DB)을
    그대로 태우되, 콜백은 신청 연결 전까지 보류(held)된다. 클레임과 같은 컨벤션으로
    콘솔 Match 를 함께 만들어 FPA dual 이 같은 매치를 바라보게 한다 (홈=우리 팀).
    """
    team_name = str(body.get("team_name") or "").strip()
    opp_name = str(body.get("opponent_name") or "").strip()
    if not team_name or not opp_name:
        raise HTTPException(status_code=400, detail="team_name, opponent_name 은 필수입니다.")

    # 영상은 여러 개(전반/후반 분리 촬영 등) 올릴 수 있다 — 보낸 순서가 곧 경기 순서.
    # videos[] 가 정본, 단일 video_s3_key 는 구 클라이언트 호환.
    raw_videos = body.get("videos")
    if not isinstance(raw_videos, list) or not raw_videos:
        raw_videos = [{
            "s3_key": body.get("video_s3_key"),
            "duration_seconds": body.get("duration_seconds"),
        }]
    source_videos: list[dict] = []
    for raw in raw_videos:
        if not isinstance(raw, dict):
            raw = {"s3_key": raw}
        key = str(raw.get("s3_key") or "").strip()
        if not key:
            continue
        entry = {"videoId": f"v{len(source_videos) + 1}", "s3Key": key}
        try:
            duration = float(raw.get("duration_seconds"))
        except (TypeError, ValueError):
            duration = 0.0
        # 길이는 태깅 탭 표시용 — 없으면 브라우저가 로드하며 채운다.
        if duration > 0:
            entry["durationSeconds"] = round(duration, 3)
        source_videos.append(entry)
    if not source_videos:
        raise HTTPException(status_code=400, detail="영상이 없습니다. 영상을 먼저 업로드하세요.")

    rid = f"pre-{uuid.uuid4().hex[:8]}"
    job_id = f"fp-{rid}"
    # 매치명 — 직접 입력, 비우면 컨벤션 자동. 표시용이라 앱 연동(ID 기반)엔 무관.
    match_name = str(body.get("match_name") or "").strip() or f"[FPA | 사전] {team_name} vs {opp_name}"
    match_obj = Match(
        id=uuid.uuid4(),
        name=match_name,
        sport="FOOTBALL",
        competition_class="FPA",
        round_number=1,
        archived=True,
        archived_at=datetime.utcnow(),
        metadata_json={
            "sport": "FOOTBALL",
            "home_team": team_name,
            "away_team": opp_name,
            "first_half_minutes": 45,
            "second_half_minutes": 45,
            "source": "prelaunch_standalone",
            "analysis_request_id": rid,
        },
        operator_id=user.id,
    )
    db.add(match_obj)

    manifest = {
        "analysisRequestId": rid,
        "team": {"teamId": "prelaunch", "teamName": team_name},
        "opponent": {"name": opp_name},
        "videos": source_videos,
        "lineup": [],
    }
    job = HighlightJob(
        id=job_id,
        owner_id=user.id,
        status="tagging",
        mode="fineplay",
        original_filename=_prelaunch_source_label(source_videos),
        job_metadata={
            "display_name": team_name,
            "analysis_request_id": rid,
            # 사전 작업은 xFP 태깅을 하려고 만드는 작업이라 작업 지시는 xfp 고정.
            # 실제 전송 범위는 연결된 신청(links[side])의 옵션으로 사이드별 판정한다.
            "plan": {"tier": "xfp", "options": [], "source": "standalone"},
            # 신청 미연결 표시 — produce 콜백 보류·재전송 차단·연결 단계 식별에 쓴다.
            "standalone": True,
            "manifest": manifest,
            "clips": [],
            "match_id": str(match_obj.id),
            "fpa_link": {"match_id": str(match_obj.id), "our_side": "home"},
            "progress": {
                "phase": "tagging",
                "percent": 0,
                "detail": "태깅 대기 중 (사전 작업)",
                "updated_at": datetime.utcnow().isoformat(),
            },
        },
    )
    db.add(job)
    db.commit()
    _match_response_cache.clear()
    return {"job_id": job_id, "match_id": str(match_obj.id), "analysis_request_id": rid}


_BROADCAST_OVERLAY_ASSET_TYPES = {
    "attack-direction-home": "공격 방향 · 홈팀",
    "attack-direction-away": "공격 방향 · 원정팀",
    "possession": "볼 점유율",
    "shots-comparison": "슈팅 비교",
    "xg-comparison": "xG 비교",
    "match-dominance-halftime": "매치 도미넌스 · 전반",
    "match-dominance-fulltime": "매치 도미넌스 · 경기 전체",
    GOAL_ASSET_TYPE: "득점 xG 샷맵",
}


def _overlay_project_payload(project: BroadcastOverlayProject, *, include_output_url: bool = False) -> dict:
    payload = {
        "id": str(project.id),
        "match_id": str(project.match_id),
        "name": project.name,
        "source_s3_key": project.source_s3_key,
        "source_filename": project.source_filename,
        "source_duration_seconds": project.source_duration_seconds,
        "first_half_video_start_sec": project.first_half_video_start_sec,
        "first_half_video_end_sec": project.first_half_video_end_sec,
        "second_half_video_start_sec": project.second_half_video_start_sec,
        "second_half_video_end_sec": project.second_half_video_end_sec,
        "overlay_items": project.overlay_items or [],
        "status": project.status,
        "output_s3_key": project.output_s3_key,
        "error_message": project.error_message,
        "created_at": project.created_at.isoformat(),
        "updated_at": project.updated_at.isoformat(),
    }
    if include_output_url and project.output_s3_key:
        storage = highlight_default_storage()
        if storage.configured:
            try:
                payload["output_url"] = storage.presigned_get(project.output_s3_key, expires=3600)
            except Exception:
                payload["output_url"] = None
    return payload


def _overlay_match_latest_clock_ms(match_id: UUID, db: Session) -> int:
    latest = _latest_state(match_id, db)
    if latest:
        return max(0, int(latest.clock_ms or 0))
    event_rows = db.query(Event.clock_ms).filter(Event.match_id == match_id).all()
    return max((int(row[0] or 0) for row in event_rows), default=0)


def _overlay_item_key(value: object | None) -> str:
    """Use a UUID-only folder name for the immutable Broadcast PNG pair."""
    try:
        return str(UUID(str(value or "")))
    except (TypeError, ValueError):
        return str(uuid.uuid4())


def _render_broadcast_overlay_asset(
    match_obj: Match,
    asset_type: str,
    fla_clock_ms: int,
    db: Session,
    *,
    item_id: str,
    goal_event_id: str | None = None,
) -> dict:
    """Create the exact two PNG layers used by Broadcast for one edit item.

    FHL must never draw a second, simplified visual language for recorded
    video.  This path deliberately goes through the same Live Coder capture
    renderer and Broadcast asset store as the public Broadcast URLs.
    """
    if not _broadcast_graphics_enabled(match_obj):
        raise HTTPException(status_code=409, detail="Broadcast graphics are disabled for this match")
    max_match_clock = max(
        _overlay_match_latest_clock_ms(match_obj.id, db),
        (
            max(1, int(getattr(match_obj, "first_half_minutes", None) or 45))
            + max(1, int(getattr(match_obj, "second_half_minutes", None) or getattr(match_obj, "first_half_minutes", None) or 45))
        ) * 60_000,
    )
    clock_ms = min(max(0, int(fla_clock_ms or 0)), max_match_clock)
    selected_goal_id: str | None = None
    if asset_type == GOAL_ASSET_TYPE:
        try:
            goal_uuid = UUID(str(goal_event_id or ""))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="득점 xG 샷맵에는 득점 장면을 선택해야 합니다.")
        goal = db.get(Event, goal_uuid)
        if not goal or goal.match_id != match_obj.id or goal.type != "XG" or not goal.is_goal:
            raise HTTPException(status_code=400, detail="선택한 득점 장면을 찾을 수 없습니다.")
        selected_goal_id = str(goal.id)
        clock_ms = max(0, int(goal.clock_ms or 0))

    snapshot = _build_broadcast_snapshot(match_obj, db, as_of_clock_ms=clock_ms)
    if selected_goal_id:
        snapshot["broadcast_state"] = {
            **(snapshot.get("broadcast_state") or {}),
            "selected_xg_event_id": selected_goal_id,
        }

    # The Live Coder screenshot runtime is shared with the Showroom renderer.
    # Serialising this capture prevents a preview request from fighting an
    # active Broadcast asset refresh for Chromium resources.
    with _broadcast_asset_render_lock:
        rendered = render_live_coder_asset_pairs(
            snapshot,
            [asset_type],
            **({"xg_event_id": selected_goal_id} if selected_goal_id else {}),
        )[asset_type]
        stored = store_asset_pair(
            BroadcastAssetStore(),
            f"{match_obj.id}/overlay/{item_id}",
            asset_type,
            snapshot,
            immutable=True,
            rendered=rendered,
        )
    return {
        **stored.as_dict(),
        "rendered_fla_clock_ms": clock_ms,
        "goal_event_id": selected_goal_id,
    }


def _normalize_overlay_item(item: dict, match_id: UUID, db: Session) -> dict:
    if not isinstance(item, dict):
        raise HTTPException(status_code=400, detail="오버레이 항목 형식이 올바르지 않습니다.")
    asset_type = str(item.get("asset_type") or "").strip()
    if asset_type not in _BROADCAST_OVERLAY_ASSET_TYPES:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 시각화입니다: {asset_type}")
    try:
        start_sec = max(0.0, float(item.get("start_sec")))
        end_sec = max(0.0, float(item.get("end_sec")))
        fla_clock_ms = max(0, int(item.get("fla_clock_ms")))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="오버레이의 영상·FLA 시간을 확인하세요.")
    if end_sec <= start_sec:
        raise HTTPException(status_code=400, detail="오버레이 종료 시간은 시작 시간보다 뒤여야 합니다.")

    item_id = _overlay_item_key(item.get("id"))
    normalized = {
        "id": item_id,
        "asset_type": asset_type,
        "label": _BROADCAST_OVERLAY_ASSET_TYPES[asset_type],
        "start_sec": round(start_sec, 3),
        "end_sec": round(end_sec, 3),
        "fla_clock_ms": fla_clock_ms,
    }
    if asset_type == GOAL_ASSET_TYPE:
        goal_event_id = str(item.get("goal_event_id") or "").strip()
        try:
            goal_uuid = UUID(goal_event_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="득점 xG 샷맵에는 득점 장면을 선택해야 합니다.")
        goal = db.get(Event, goal_uuid)
        if not goal or goal.match_id != match_id or goal.type != "XG" or not goal.is_goal:
            raise HTTPException(status_code=400, detail="선택한 득점 장면을 찾을 수 없습니다.")
        normalized["goal_event_id"] = str(goal.id)
        normalized["fla_clock_ms"] = int(goal.clock_ms or 0)
        normalized["goal_label"] = f"{_fmt_clock_ms(goal.clock_ms)} · {'홈팀' if goal.team == 'HOME' else '원정팀'} 득점"
    match_obj = db.get(Match, match_id)
    if not match_obj:
        raise HTTPException(status_code=404, detail="축구 경기를 찾을 수 없습니다.")
    # Persist the actual Broadcast background + transparent graphic pair with
    # each edit item.  The final MP4 worker can therefore compose the exact
    # same pixels that operators preview here, without reimplementing cards.
    normalized.update(_render_broadcast_overlay_asset(
        match_obj,
        asset_type,
        normalized["fla_clock_ms"],
        db,
        item_id=item_id,
        goal_event_id=normalized.get("goal_event_id"),
    ))
    return normalized


_OVERLAY_VIDEO_MARKER_FIELDS = (
    "first_half_video_start_sec",
    "first_half_video_end_sec",
    "second_half_video_start_sec",
    "second_half_video_end_sec",
)


def _validate_overlay_video_markers(markers: dict[str, float | None], duration: float | None) -> None:
    """전·후반의 실제 영상 구간이 순서대로 배치됐는지 확인한다."""
    for field, value in markers.items():
        if value is not None and value < 0:
            raise HTTPException(status_code=400, detail=f"{field} 값은 0 이상이어야 합니다.")
        if duration is not None and value is not None and value > duration:
            raise HTTPException(status_code=400, detail=f"{field} 값은 영상 길이 안에 있어야 합니다.")

    first_start = markers["first_half_video_start_sec"]
    first_end = markers["first_half_video_end_sec"]
    second_start = markers["second_half_video_start_sec"]
    second_end = markers["second_half_video_end_sec"]
    if first_start is not None and first_end is not None and first_end <= first_start:
        raise HTTPException(status_code=400, detail="전반 종료는 전반 시작 뒤에 지정하세요.")
    if second_start is not None and second_end is not None and second_end <= second_start:
        raise HTTPException(status_code=400, detail="후반 종료는 후반 시작 뒤에 지정하세요.")
    if first_end is not None and second_start is not None and second_start < first_end:
        raise HTTPException(status_code=400, detail="후반 시작은 전반 종료 뒤에 지정하세요.")


@app.get("/api/highlight/broadcast-overlay/matches")
def list_broadcast_overlay_matches(
    query: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    """오버레이 편집 대상: FLA 기록이 끝난 축구 경기만 가볍게 제공한다."""
    rows = (
        db.query(Match)
        .filter(Match.sport == "FOOTBALL", Match.archived.is_(True))
        .order_by(desc(Match.created_at))
        .limit(300)
        .all()
    )
    term = str(query or "").strip().lower()
    payload = []
    for row in rows:
        if term and term not in row.name.lower() and term not in str(row.competition_class or "").lower():
            continue
        teams = _team_names_from_match(row)
        payload.append({
            **_serialize_match(row),
            "home_team": teams["HOME"],
            "away_team": teams["AWAY"],
            "latest_fla_clock_ms": _overlay_match_latest_clock_ms(row.id, db),
        })
    return payload


@app.get("/api/highlight/broadcast-overlay/matches/{match_id}/options")
def get_broadcast_overlay_options(
    match_id: UUID,
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    """편집기의 드롭다운에 넣을 일반 그래픽과 득점별 xG 샷맵을 반환한다."""
    match_obj = db.get(Match, match_id)
    if not match_obj or _normalize_sport(match_obj.sport) != "FOOTBALL":
        raise HTTPException(status_code=404, detail="축구 경기를 찾을 수 없습니다.")
    goals = (
        db.query(Event)
        .filter(Event.match_id == match_id, Event.type == "XG", Event.is_goal.is_(True))
        .order_by(Event.clock_ms.asc(), Event.created_at.asc())
        .all()
    )
    teams = _team_names_from_match(match_obj)
    return {
        "match": {
            **_serialize_match(match_obj),
            "home_team": teams["HOME"],
            "away_team": teams["AWAY"],
            "latest_fla_clock_ms": _overlay_match_latest_clock_ms(match_id, db),
        },
        "asset_types": [
            {"value": key, "label": label, "default_duration_seconds": 10 if key.startswith("match-dominance") else 8}
            for key, label in _BROADCAST_OVERLAY_ASSET_TYPES.items()
            if key != GOAL_ASSET_TYPE
        ],
        "goal_shot_maps": [
            {
                "event_id": str(goal.id),
                "clock_ms": int(goal.clock_ms or 0),
                "clock": _fmt_clock_ms(goal.clock_ms),
                "team": goal.team,
                "team_name": teams.get(goal.team, goal.team),
                "player_name": goal.player_name or "득점 장면",
                "player_number": goal.player_number or "",
                "xg": goal.xg,
                "label": f"{_fmt_clock_ms(goal.clock_ms)} · {teams.get(goal.team, goal.team)} · {goal.player_name or '득점'}",
                "default_duration_seconds": 8,
            }
            for goal in goals
        ],
    }


@app.post("/api/highlight/broadcast-overlay/matches/{match_id}/rendered-asset")
def render_broadcast_overlay_asset_preview(
    match_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    """Render one FHL placement through the real Broadcast PNG renderer.

    The editor calls this before adding an item so the on-video preview is a
    true Broadcast graphic, not an editor-only mock card.  The returned URLs
    are also retained with the eventual overlay item for video composition.
    """
    match_obj = db.get(Match, match_id)
    if not match_obj or _normalize_sport(match_obj.sport) != "FOOTBALL":
        raise HTTPException(status_code=404, detail="축구 경기를 찾을 수 없습니다.")
    asset_type = str(body.get("asset_type") or "").strip()
    if asset_type not in _BROADCAST_OVERLAY_ASSET_TYPES:
        raise HTTPException(status_code=400, detail=f"지원하지 않는 시각화입니다: {asset_type}")
    try:
        fla_clock_ms = max(0, int(body.get("fla_clock_ms") or 0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="FLA 시간을 확인하세요.")
    item_id = _overlay_item_key(body.get("item_id"))
    rendered = _render_broadcast_overlay_asset(
        match_obj,
        asset_type,
        fla_clock_ms,
        db,
        item_id=item_id,
        goal_event_id=str(body.get("goal_event_id") or "").strip() or None,
    )
    return {
        "item_id": item_id,
        "asset_type": asset_type,
        "label": _BROADCAST_OVERLAY_ASSET_TYPES[asset_type],
        **rendered,
    }


@app.get("/api/highlight/broadcast-overlay/projects")
def list_broadcast_overlay_projects(
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    rows = db.query(BroadcastOverlayProject).order_by(desc(BroadcastOverlayProject.updated_at)).limit(100).all()
    return [_overlay_project_payload(row) for row in rows]


@app.get("/api/highlight/broadcast-overlay/projects/{project_id}")
def get_broadcast_overlay_project(
    project_id: UUID,
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    project = db.get(BroadcastOverlayProject, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="오버레이 작업을 찾을 수 없습니다.")
    return _overlay_project_payload(project, include_output_url=True)


def _broadcast_overlay_source_key(project_id: UUID, filename: str) -> tuple[str, str]:
    safe_name = re.sub(r"[^0-9A-Za-z가-힣._-]+", "_", filename.strip()) or "match.mp4"
    content_type = "video/mp4" if safe_name.lower().endswith(".mp4") else "application/octet-stream"
    return f"broadcast-overlays/sources/{project_id}/{uuid.uuid4().hex[:8]}/{safe_name}", content_type


@app.post("/api/highlight/broadcast-overlay/projects/{project_id}/source-upload-url")
def create_broadcast_overlay_source_upload_url(
    project_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    """Give the browser a direct S3 URL; large video never transits the API."""
    project = db.get(BroadcastOverlayProject, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="오버레이 작업을 찾을 수 없습니다.")
    storage = highlight_default_storage()
    if not storage.configured:
        raise HTTPException(status_code=503, detail="HIGHLIGHT_S3_BUCKET 이 설정되지 않았습니다.")
    filename = str(body.get("file_name") or project.source_filename or "match.mp4").strip()
    key, content_type = _broadcast_overlay_source_key(project.id, filename)
    project.source_s3_key = key
    project.source_filename = filename[:255]
    project.status = "draft"
    project.output_s3_key = None
    project.source_download_url = None
    project.output_upload_url = None
    project.error_message = None
    db.commit()
    return {
        "s3_key": key,
        "content_type": content_type,
        "upload_url": storage.presigned_put(key, expires=7200, content_type=content_type),
    }


@app.post("/api/highlight/broadcast-overlay/projects/{project_id}/render")
def queue_broadcast_overlay_render(
    project_id: UUID,
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    """Queue the heavy FFmpeg work for the separate FHL worker."""
    project = db.get(BroadcastOverlayProject, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="오버레이 작업을 찾을 수 없습니다.")
    if not project.source_s3_key:
        raise HTTPException(status_code=409, detail="원본 영상을 먼저 업로드하세요.")
    markers = {field: getattr(project, field) for field in _OVERLAY_VIDEO_MARKER_FIELDS}
    _validate_overlay_video_markers(markers, project.source_duration_seconds)
    if any(value is None for value in markers.values()):
        raise HTTPException(status_code=409, detail="전반·후반 시작과 종료 지점을 모두 지정하세요.")
    items = [row for row in (project.overlay_items or []) if isinstance(row, dict)]
    if not items:
        raise HTTPException(status_code=409, detail="삽입된 시각화가 없습니다.")
    if any(not str(row.get("background_url") or "").strip() or not str(row.get("asset_url") or "").strip() for row in items):
        raise HTTPException(status_code=409, detail="모든 시각화를 프레임·에셋 Broadcast PNG로 다시 삽입하세요.")
    if project.status in {"queued", "rendering"}:
        return _overlay_project_payload(project, include_output_url=True)
    storage = highlight_default_storage()
    if not storage.configured:
        raise HTTPException(status_code=503, detail="HIGHLIGHT_S3_BUCKET 이 설정되지 않았습니다.")
    output_key = f"broadcast-overlays/output/{project.id}/broadcast-overlay.mp4"
    try:
        # The worker receives capability URLs instead of AWS credentials.  A
        # 12-hour lifetime comfortably covers an HD match render but confines
        # the capability to this exact source/output object.
        project.source_download_url = storage.presigned_get(project.source_s3_key, expires=43200)
        project.output_upload_url = storage.presigned_put(output_key, expires=43200, content_type="video/mp4")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"렌더 저장소 URL을 만들 수 없습니다: {exc}")
    project.status = "queued"
    project.output_s3_key = output_key
    project.error_message = None
    db.commit()
    db.refresh(project)
    return _overlay_project_payload(project, include_output_url=True)


@app.post("/api/highlight/broadcast-overlay/projects")
def create_broadcast_overlay_project(
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    try:
        match_id = UUID(str(body.get("match_id") or ""))
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="FLA 경기를 선택하세요.")
    match_obj = db.get(Match, match_id)
    if not match_obj or _normalize_sport(match_obj.sport) != "FOOTBALL":
        raise HTTPException(status_code=404, detail="축구 경기를 찾을 수 없습니다.")
    try:
        duration = float(body.get("source_duration_seconds")) if body.get("source_duration_seconds") is not None else None
        markers = {
            field: float(body.get(field)) if body.get(field) is not None else None
            for field in _OVERLAY_VIDEO_MARKER_FIELDS
        }
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="영상 기준 시간을 확인하세요.")
    if duration is not None and duration <= 0:
        raise HTTPException(status_code=400, detail="영상 길이는 0초보다 커야 합니다.")
    _validate_overlay_video_markers(markers, duration)
    items = [_normalize_overlay_item(item, match_id, db) for item in (body.get("overlay_items") or [])]
    project = BroadcastOverlayProject(
        match_id=match_id,
        owner_id=user.id,
        name=str(body.get("name") or match_obj.name).strip()[:200] or match_obj.name,
        source_s3_key=str(body.get("source_s3_key") or "").strip() or None,
        source_filename=str(body.get("source_filename") or "").strip()[:255],
        source_duration_seconds=duration,
        **markers,
        overlay_items=items,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return _overlay_project_payload(project)


@app.put("/api/highlight/broadcast-overlay/projects/{project_id}")
def update_broadcast_overlay_project(
    project_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    _user: User = Depends(_require_superuser),
):
    project = db.get(BroadcastOverlayProject, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="오버레이 작업을 찾을 수 없습니다.")
    if "name" in body:
        project.name = str(body.get("name") or "").strip()[:200] or project.name
    if "source_s3_key" in body:
        project.source_s3_key = str(body.get("source_s3_key") or "").strip() or None
    if "source_filename" in body:
        project.source_filename = str(body.get("source_filename") or "").strip()[:255]
    for field in ("source_duration_seconds", *_OVERLAY_VIDEO_MARKER_FIELDS):
        if field in body:
            value = body.get(field)
            try:
                parsed = None if value is None else float(value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"{field} 값을 확인하세요.")
            if parsed is not None and parsed < 0:
                raise HTTPException(status_code=400, detail=f"{field} 값은 0 이상이어야 합니다.")
            setattr(project, field, parsed)
    _validate_overlay_video_markers(
        {field: getattr(project, field) for field in _OVERLAY_VIDEO_MARKER_FIELDS},
        project.source_duration_seconds,
    )
    if "overlay_items" in body:
        project.overlay_items = [_normalize_overlay_item(item, project.match_id, db) for item in (body.get("overlay_items") or [])]
    db.commit()
    db.refresh(project)
    return _overlay_project_payload(project)


@app.post("/api/highlight/fineplay-jobs/{job_id}/delete-source")
def delete_standalone_source(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """사전 작업 원본 영상을 S3 에서 지운다 — 보관비 정리.

    클립·썸네일·모션은 독립 파일이라 영향 없다. 단 삭제 후엔 원본 재생·재제작이
    불가능하므로 제작 완료(done) 상태에서만 허용한다. 클레임 작업(앱 업로드 원본)은
    FinePlay 쪽 보존 정책 소관이라 여기서 지우지 않는다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    if not metadata.get("standalone"):
        raise HTTPException(status_code=409, detail="사전 작업만 원본을 삭제할 수 있습니다.")
    if metadata.get("source_deleted"):
        return {"deleted": [], "already": True}
    if job.status != "done":
        raise HTTPException(status_code=409, detail="클립 제작 완료(done) 후에만 원본을 삭제할 수 있습니다.")
    storage = highlight_default_storage()
    if not storage.configured:
        raise HTTPException(status_code=503, detail="HIGHLIGHT_S3_BUCKET 이 설정되지 않았습니다.")
    videos = (metadata.get("manifest") or {}).get("videos") or []
    deleted: list[str] = []
    for v in videos:
        key = str(v.get("s3Key") or "").strip()
        # 사전 작업 원본 prefix 밖의 키는 지우지 않는다 (안전장치).
        if key.startswith("prelaunch/sources/"):
            try:
                storage.delete_object(key)
                deleted.append(key)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"S3 삭제 실패: {exc}")
    metadata["source_deleted"] = True
    metadata["source_deleted_at"] = datetime.utcnow().isoformat()
    update_job(db, job_id, job_metadata=metadata)
    return {"deleted": deleted}


# 사전 작업 매치에 딸릴 수 있는 테이블 — matches.id 를 FK 로 잡는 것 전부.
# 하나라도 빠지면 Match 삭제가 FK 로 막힌다. 모델에 새 테이블이 생기면 여기도 늘려야 한다.
_MATCH_CHILD_MODELS = (
    HighlightClip, FpaSavedLog, State, PossessionSegment, LaneSegment,
    Event, DominanceBin, MatchMarker, FcmSubmission, BroadcastOverlayProject,
)


@app.delete("/api/highlight/fineplay-jobs/{job_id}")
def delete_standalone_job(
    job_id: str,
    force: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """사전 작업을 통째로 지운다 — **사전 작업에 한해서만**.

    왜 사전 작업만인가: 클레임(앱 신청) 잡은 FinePlay 가 만든 것이라 우리가 지우면
    저쪽 신청이 짝을 잃는다. 사전 작업은 우리가 만든 것이고 신청이 없으므로 우리 것만
    정리하면 끝난다. `standalone` 플래그가 아니면 409 로 막는다.

    신청이 이미 연결된 사전 작업은 기본적으로 막는다 — 연결됐다는 건 앱으로 나갔거나
    나갈 예정이라는 뜻이라, 지우면 저쪽에 고아 데이터가 남는다. `?force=true` 로만
    넘어간다(운영자가 연결을 먼저 푸는 것이 정석).

    지우는 것: 클립·액션·FPA 저장 로그·매치·잡, 그리고 S3 의 원본과 클립 파일.
    되돌릴 수 없다. 목록에서만 빼고 싶으면 '아카이브' 를 쓴다.
    """
    job, metadata = _require_standalone_job(db, job_id)

    links = metadata.get("links") or {}
    linked = [
        side for side in ("home", "away")
        if isinstance(links.get(side), dict) and links[side].get("analysisRequestId")
    ]
    if linked and not force:
        raise HTTPException(
            status_code=409,
            detail=f"신청이 연결돼 있습니다({', '.join(linked)}). 연결을 먼저 해제하세요.",
        )

    clips = db.query(HighlightClip).filter(HighlightClip.job_id == job_id).all()
    clip_ids = [c.id for c in clips]

    # ── S3 먼저 훑어 키를 모은다. 삭제는 DB 커밋 뒤에 한다 — DB 가 실패하면 파일만
    #    사라지는 상태가 제일 나쁘다.
    keys: list[str] = []
    for c in clips:
        for key in (c.horizontal_s3_key, c.vertical_s3_key, c.thumbnail_s3_key):
            if key:
                keys.append(str(key))
    if not metadata.get("source_deleted"):
        for v in (metadata.get("manifest") or {}).get("videos") or []:
            key = str(v.get("s3Key") or "").strip()
            # 사전 작업 원본 prefix 밖의 키는 건드리지 않는다(delete-source 와 같은 안전장치).
            if key.startswith("prelaunch/sources/"):
                keys.append(key)

    # ── DB ───────────────────────────────────────────────────────────────────
    if clip_ids:
        db.query(HighlightClipAction).filter(
            HighlightClipAction.clip_id.in_(clip_ids)).delete(synchronize_session=False)

    match_id = metadata.get("match_id")
    match_obj = None
    if match_id:
        try:
            match_obj = db.get(Match, uuid.UUID(str(match_id)))
        except (ValueError, AttributeError):
            match_obj = None
    # 사전 작업이 만든 매치만 지운다. 수동으로 다른 매치를 물려 놨다면 그 매치는
    # 우리 것이 아니므로 잡만 정리하고 매치는 남긴다.
    own_match = bool(
        match_obj is not None
        and (match_obj.metadata_json or {}).get("source") == "prelaunch_standalone"
    )

    if own_match:
        for model in _MATCH_CHILD_MODELS:
            db.query(model).filter(model.match_id == match_obj.id).delete(
                synchronize_session=False)
    elif clip_ids:
        # 매치를 안 지우면 클립은 여기서 따로 지운다(위 루프가 안 돌았으므로).
        db.query(HighlightClip).filter(
            HighlightClip.id.in_(clip_ids)).delete(synchronize_session=False)

    db.delete(job)
    if own_match:
        db.delete(match_obj)
    db.commit()
    _match_response_cache.clear()

    # ── S3 (best-effort) ─────────────────────────────────────────────────────
    # 여기서 실패해도 DB 는 이미 정리됐다. 남은 파일은 보관비만 먹으므로 실패를
    # 500 으로 올리지 않고 세어서 알려 준다.
    storage = highlight_default_storage()
    removed, failed = 0, 0
    if storage.configured:
        for key in keys:
            try:
                storage.delete_object(key)
                removed += 1
            except Exception:
                failed += 1

    return {
        "deleted": True,
        "job_id": job_id,
        "match_deleted": own_match,
        "clips": len(clip_ids),
        "s3_removed": removed,
        "s3_failed": failed,
        "forced": bool(linked and force),
    }


def _require_standalone_job(db: Session, job_id: str) -> tuple[HighlightJob, dict]:
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    if not metadata.get("standalone"):
        raise HTTPException(status_code=409, detail="사전 작업에만 할 수 있는 동작입니다.")
    return job, metadata


@app.put("/api/highlight/fineplay-jobs/{job_id}/links/{side}")
def link_standalone_request(
    job_id: str,
    side: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """사전 작업 잡에 FinePlay 신청을 팀 사이드별로 연결한다 (홈/어웨이 각 1건).

    한 영상·한 태깅본을 두 팀 신청으로 내보내는 사전 작업 전용 흐름 — 클레임 잡의
    단일 fpa_link(our_side) 컨벤션은 그대로 두고, 사전 작업만 links.{home,away} 를 쓴다.

    body: {analysisRequestId, teamId?, teamName?, lineup?, options?, manual?}
    FinePlay claim 이 되면 매니페스트의 팀·라인업·옵션을 쓰고, 클라이언트 미설정이거나
    manual=true 면 body 값으로 수동 연결한다(재매칭 = 같은 side 에 다시 PUT —
    이미 다른 잡이 claim 한 신청은 재-claim 이 거부되므로 manual 로 붙인다).

    옵션은 이 사이드의 산출 범위를 정한다 — 수동 연결에서 options 를 안 주면
    basic(하이라이트만)으로 떨어지므로, 대행 신청은 options 를 함께 넘겨야 한다.
    """
    side = side.strip().lower()
    if side not in ("home", "away"):
        raise HTTPException(status_code=400, detail="side 는 home 또는 away 여야 합니다.")
    rid = str(body.get("analysisRequestId") or "").strip()
    if not rid:
        raise HTTPException(status_code=400, detail="analysisRequestId 는 필수입니다.")
    job, metadata = _require_standalone_job(db, job_id)

    links = dict(metadata.get("links") or {})
    other = links.get("away" if side == "home" else "home") or {}
    if str(other.get("analysis_request_id") or "") == rid:
        raise HTTPException(status_code=409, detail="같은 신청이 반대편 팀에 이미 연결돼 있습니다.")

    team_id = str(body.get("teamId") or "").strip() or None
    team_name = str(body.get("teamName") or "").strip() or None
    lineup = list(body.get("lineup") or [])
    formation = str(body.get("formation") or "").strip()
    options = body.get("options") if isinstance(body.get("options"), list) else None
    client = fineplay_default_client()
    if client.configured and not body.get("manual"):
        try:
            cr = client.claim(rid, pipeline_version=FINEPLAY_PIPELINE_VERSION)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"FinePlay claim 실패: {exc}")
        if not cr.granted:
            raise HTTPException(status_code=409, detail="FinePlay 신청 claim 이 거부됐습니다.")
        manifest = cr.manifest or {}
        team = manifest.get("team") or {}
        team_id = str(team.get("teamId") or "").strip() or team_id
        team_name = str(team.get("teamName") or "").strip() or team_name
        lineup = list(manifest.get("lineup") or []) or lineup
        formation = str(manifest.get("formation") or "").strip() or formation
        if isinstance(manifest.get("options"), list):
            options = manifest["options"]

    links[side] = {
        "analysis_request_id": rid,
        "team_id": team_id,
        "team_name": team_name,
        "lineup": lineup,
        # 라인업 사전 배치용 — 슬롯 id(player_{라인}_{순번})만으로는 변형(윙백형·다이아몬드 등)을
        # 못 살리므로 포메이션 키를 함께 남긴다. 매니페스트에 없으면 빈 문자열.
        "formation": formation,
        # 이 사이드의 산출 지시 — 없으면 basic 폴백(resolve_plan).
        "options": options if options is not None else [],
        "plan": fineplay_plan_from_manifest({"options": options or []}, source="link"),
        "linked_at": datetime.utcnow().isoformat(),
        "callback_status": None,
    }
    metadata["links"] = links
    update_job(db, job_id, job_metadata=metadata)
    return {"job_id": job_id, "side": side, "links": {s: {k: v for k, v in l.items() if k != "lineup"} for s, l in links.items()}}


@app.put("/api/highlight/fineplay-jobs/{job_id}/lineup/{side}")
def set_standalone_lineup(
    job_id: str,
    side: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """사전 작업 잡에 신청 없이 라인업만 넣는다 (경기기록지에서 뽑은 명단 등).

    links/{side} 연결 API 는 analysisRequestId 가 필수라, 신청이 아직 없는
    사전 작업에는 쓸 수 없다. 여기서는 팀명·라인업만 채워 dual 태깅의
    등번호 검증이 바로 돌게 한다. 나중에 실제 신청이 연결되면 그쪽 값이 덮는다.

    body: {teamName?, lineup: [{number|jerseyNumber, name, position?, isSubstitute?}]}
    """
    side = side.strip().lower()
    if side not in ("home", "away"):
        raise HTTPException(status_code=400, detail="side 는 home 또는 away 여야 합니다.")

    raw = body.get("lineup")
    if not isinstance(raw, list) or not raw:
        raise HTTPException(status_code=400, detail="lineup 은 비어 있을 수 없습니다.")

    # 소비처(_fineplay_lineup_sides)가 jerseyNumber 로 읽으므로 그 스키마로 맞춘다.
    lineup: list[dict] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        jersey = str(entry.get("jerseyNumber") or entry.get("number") or "").strip()
        name = str(entry.get("name") or "").strip()
        if not jersey or not name:
            continue
        if jersey in seen:
            raise HTTPException(status_code=400, detail=f"등번호 {jersey} 가 중복입니다.")
        seen.add(jersey)
        item = {"jerseyNumber": jersey, "name": name}
        position = str(entry.get("position") or "").strip()
        if position:
            item["position"] = position
        if entry.get("isSubstitute"):
            item["isSubstitute"] = True
        lineup.append(item)

    if not lineup:
        raise HTTPException(status_code=400, detail="유효한 선수가 없습니다 (등번호·이름 필요).")

    job, metadata = _require_standalone_job(db, job_id)
    links = dict(metadata.get("links") or {})
    link = dict(links.get(side) or {})   # 이미 연결된 신청 정보는 보존한다
    link["lineup"] = lineup
    team_name = str(body.get("teamName") or "").strip()
    if team_name:
        link["team_name"] = team_name
    link["lineup_source"] = "manual"
    link["lineup_updated_at"] = datetime.utcnow().isoformat()
    links[side] = link
    metadata["links"] = links
    update_job(db, job_id, job_metadata=metadata)

    _audit(
        db, "STANDALONE_LINEUP_SET", "highlight_job",
        actor=user, target_id=job_id,
        details={"side": side, "team_name": link.get("team_name"), "count": len(lineup)},
    )
    db.commit()
    return {
        "job_id": job_id,
        "side": side,
        "team_name": link.get("team_name"),
        "count": len(lineup),
        "lineup": lineup,
    }


def _record_sheet_header(filename: str, sheet: dict, swap: bool) -> dict:
    """작업에 남길 기록지 머리글 — 전송 화면이 이걸로 대회·라운드·날짜·장소를 채운다.

    **단건·일괄·머리글만** 세 경로가 모두 이걸 쓴다. 예전엔 경로마다 dict 를 따로
    적었는데, 한쪽에만 필드를 더하는 바람에 일괄로 올린 경기는 양식이 통째로 비었다.
    같은 것을 남겨야 하는 값은 같은 곳에서 만든다.
    """
    meta = record_sheet.sheet_meta(sheet, str(sheet.get("sheet") or ""))
    return {
        "filename": filename,
        "sheet": sheet.get("sheet", ""),
        "match_no": sheet.get("matchNo", ""),
        "swap": bool(swap),
        "uploaded_at": datetime.utcnow().isoformat(),
        # SUFA 등급 한 글자(S/A/B/L) — 대회 ID·이름을 이걸로 고른다.
        "grade": meta["grade"],
        "round": meta["round"],
        "played_date": meta["played_date"],
        "venue": meta["venue"],
    }


@app.post("/api/highlight/fineplay-jobs/{job_id}/lineup/from-record-sheet")
async def lineup_from_record_sheet(
    job_id: str,
    file: UploadFile = File(...),
    sheet: str = Form(default=""),
    swap: bool = Form(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """경기기록지(xlsx)에서 라인업을 읽어 사전 작업 잡에 넣는다.

    sheet 를 비우면 저장하지 않고 시트 목록만 돌려준다(어느 경기인지 고르게).
    sheet 를 주면 그 시트의 홈/어웨이 라인업을 links 에 저장한다.
    swap=true 면 기록지의 홈/어웨이를 뒤집어 넣는다 — 영상 기준과 다를 때.
    """
    name = (file.filename or "").lower()
    if not name.endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="기록지는 xlsx 파일이어야 합니다.")

    _require_standalone_job(db, job_id)   # 사전 작업이 아니면 여기서 막힌다
    try:
        sheets = await run_in_threadpool(record_sheet.parse_workbook, await file.read())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _summary(s: dict) -> dict:
        if "error" in s:
            return {"sheet": s["sheet"], "error": s["error"]}
        return {
            "sheet": s["sheet"],
            "matchNo": s.get("matchNo", ""),
            "usable": s.get("usable", False),
            "home": {"team": s["home"]["team"], "count": len(s["home"]["players"])},
            "away": {"team": s["away"]["team"], "count": len(s["away"]["players"])},
        }

    # 시트 미지정 = 미리보기. 아무것도 저장하지 않는다.
    if not sheet.strip():
        return {"applied": False, "sheets": [_summary(s) for s in sheets]}

    target = next((s for s in sheets if s.get("sheet") == sheet.strip()), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"시트를 찾을 수 없습니다: {sheet}")
    if "error" in target:
        raise HTTPException(status_code=400, detail=f"시트를 읽지 못했습니다: {target['error']}")
    if not target.get("usable"):
        raise HTTPException(status_code=400, detail="이 시트는 선수명단이 비어 있습니다.")

    # 잡의 links 를 한 번에 갱신한다 (사이드별로 두 번 쓰면 나중 쓰기가 앞을 덮는다).
    job, metadata = _require_standalone_job(db, job_id)
    links = dict(metadata.get("links") or {})
    applied: dict[str, dict] = {}
    for side in ("home", "away"):
        src_side = ("away" if side == "home" else "home") if swap else side
        parsed = target[src_side]
        lineup = [
            {
                "jerseyNumber": p["jerseyNumber"],
                "name": p["name"],
                "position": p["position"],
                **({"isSubstitute": True} if p.get("isSubstitute") else {}),
            }
            for p in parsed["players"]
        ]
        if not lineup:
            continue
        link = dict(links.get(side) or {})
        link["lineup"] = lineup
        if parsed["team"]:
            link["team_name"] = parsed["team"]
        if parsed.get("coach"):
            link["coach_name"] = parsed["coach"]
        link["lineup_source"] = f"record_sheet:{target['sheet']}"
        link["lineup_updated_at"] = datetime.utcnow().isoformat()
        links[side] = link
        applied[side] = {"team": parsed["team"], "count": len(lineup)}

    if not applied:
        raise HTTPException(status_code=400, detail="넣을 라인업이 없습니다.")

    metadata["links"] = links
    # 머리글(등급·라운드·날짜·장소)도 같이 남긴다 — 대회 인입 전송 화면이 이걸로
    # 칸을 미리 채운다. 같은 값을 사람이 다시 타이핑하면 오타가 난다.
    # 시간은 기록지에 없다(실물 24개 시트 확인) — 전송 화면에서 직접 넣는다.
    metadata["record_sheet"] = _record_sheet_header(file.filename or "", target, swap)
    update_job(db, job_id, job_metadata=metadata)
    _audit(
        db, "STANDALONE_LINEUP_FROM_SHEET", "highlight_job",
        actor=user, target_id=job_id,
        details={"sheet": target["sheet"], "swap": bool(swap), "applied": applied},
    )
    db.commit()
    return {"applied": True, "sheet": target["sheet"], "sides": applied,
            "sheets": [_summary(s) for s in sheets]}


# 기록지 라인업의 포지션 라벨은 좌우가 이름에 들어 있다(LCB/RCB/LDM/RAM …).
# 앱이 주는 positionSlot(player_{라인}_{순번})은 포메이션을 알아야 자리가 나오는데
# 기록지 라벨은 그것만으로 자리가 확정되므로, 라벨을 그대로 positionSlot 에 넣는다.
# 화면은 'player_'/'c'로 시작하지 않는 값을 라벨로 보고 자기 표에서 격자를 찾는다.
RECORD_SHEET_POSITIONS = frozenset({
    "GK",
    # SW(스위퍼) — 백5 가운데. 2026 SUFA 5-3-2 기록지에 실제로 나온다.
    "SW",
    "LB", "LCB", "CB", "RCB", "RB", "LWB", "RWB",
    # CDM — 4-1-4-1 의 홀딩. 기록지가 DM 대신 이렇게 적는다.
    "LDM", "DM", "CDM", "RDM",
    "LM", "LCM", "CM", "RCM", "RM",
    "LAM", "CAM", "RAM",
    "LW", "LS", "ST", "RS", "RW",
})


def _record_sheet_lineup(parsed: dict) -> list[dict]:
    """기록지 한 팀 -> 라인업. 선발은 포지션 라벨을 자리로 싣고, 교체는 교체명단으로 붙인다.

    기록지의 교체 표기("37'(4민병채)")는 선발 행에 달려 있다. 그걸 풀어 교체 선수를
    명단에 넣고, 누구 대신 몇 분에 들어왔는지도 남긴다 — 화면에서 교체를 반영할 때
    태거가 일일이 찾지 않아도 되게 하려는 것이다.
    """
    lineup: list[dict] = []
    seen: set[str] = set()
    for player in parsed.get("players") or []:
        jersey = str(player.get("jerseyNumber") or "").strip()
        name = str(player.get("name") or "").strip()
        if not jersey or not name or jersey in seen:
            continue
        seen.add(jersey)
        position = str(player.get("position") or "").strip().upper()
        entry = {"jerseyNumber": jersey, "name": name, "position": position}
        # 815 템플릿의 교체 명단은 선발 전 배치에서 빼고, 실제 교체 시점에는
        # 태거가 끌어다 쓸 수 있게 SUB 슬롯으로 보존한다.
        if player.get("isSubstitute"):
            entry["isSubstitute"] = True
            entry["positionSlot"] = "SUB"
        # 표에 없는 표기는 자리를 못 잡으므로 슬롯을 비운다(등록은 되고 배치만 빠진다).
        elif position in RECORD_SHEET_POSITIONS:
            entry["positionSlot"] = position
        # 조끼(bib) — 배번은 조끼 번호이고 원 등번호는 대조용이다. 태거가 명단에서
        # "7 (원 99)" 처럼 확인할 수 있게 같이 싣는다.
        # 조끼 번호가 원 등번호와 같은 시트도 있어("1/GK 1"), rosterNumber 유무가 아니라
        # 파서가 알려준 bib 플래그로 판단한다.
        if player.get("bib"):
            entry["bib"] = True
            if player.get("rosterNumber"):
                entry["rosterNumber"] = str(player["rosterNumber"])
        if player.get("bibAmbiguous"):
            entry["bibAmbiguous"] = True
        # 기록지에 포지션이 없어 포메이션·행 순서로 채운 자리 — 눈으로 확인하라는 표시.
        if player.get("positionInferred"):
            entry["positionInferred"] = True
        lineup.append(entry)

    for player in parsed.get("players") or []:
        out_jersey = str(player.get("jerseyNumber") or "").strip()
        for sub in player.get("subs") or []:
            jersey = str(sub.get("inNumber") or "").strip()
            name = str(sub.get("inName") or "").strip()
            if not jersey or jersey in seen:
                continue
            seen.add(jersey)
            entry = {
                "jerseyNumber": jersey,
                "name": name,
                "isSubstitute": True,
                "positionSlot": "SUB",
                "replacesJersey": out_jersey,
            }
            minute = sub.get("minute")
            if isinstance(minute, int):
                entry["minute"] = minute + int(sub.get("added") or 0)
            lineup.append(entry)
    return lineup


# 제목에서 팀명을 뽑을 때 쓰는 꼬리표 — 유니폼 색 등 팀명이 아닌 괄호 주석.
_TEAM_ANNOTATION = re.compile(r"\((?:[^()]{1,6})\)")


def _norm_team(name: Any) -> str:
    """팀명 비교용 정규화.

    같은 팀이 기록지와 작업 제목에서 다르게 적힌다:
        기록지  "서울시립대학교 아마축구부"
        제목    "아마축구부(검)"        ← 학교명 없음 + 유니폼 색
    그래서 짧은 괄호 주석(색 표기)을 떼고, 구분 기호를 모두 지운 뒤 비교한다.
    """
    text = _TEAM_ANNOTATION.sub("", str(name or ""))
    return re.sub(r"[\s()\u00b7\-_/,.]+", "", text).lower()


def _team_matches(a: Any, b: Any) -> bool:
    """두 팀명이 같은 팀인가. 한쪽이 다른 쪽에 들어 있으면 같다고 본다.

    "아마축구부" ⊂ "서울시립대학교아마축구부" 같은 경우를 잡으려는 것이다.

    짧은 쪽이 너무 짧으면 우연히 겹치므로 길이로 막는데, 기준을 글자 종류로 나눈다 —
    한글 두 글자는 팀명으로 충분히 특정적이지만("태풍"), 로마자 두 글자는 아니다("FC"
    는 FC연세·FC콕·FC Dream 에 전부 걸린다). 홈·어웨이 두 쪽이 동시에 맞아야 매칭으로
    치므로 남는 위험은 더 낮아진다.
    """
    na, nb = _norm_team(a), _norm_team(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short = na if len(na) <= len(nb) else nb
    if len(short) < 2 or (short.isascii() and len(short) < 3):
        return False
    return na in nb or nb in na


# 리그 구분 + 라운드. 시트명 "S-1R-1" 과 제목 "…SUFA_S_1R_…" 을 같은 키로 만든다.
# 제목은 사람이 손으로 적어 두 순서가 다 나온다 — "S_1R" 도 "1R_S" 도 같은 키가 되게 한다.
_ROUND_KEY_DIVISION_FIRST = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z])[\s_-]*(\d{1,2})\s*R(?![A-Za-z])", re.IGNORECASE)
_ROUND_KEY_ROUND_FIRST = re.compile(
    r"(?<![A-Za-z0-9])(\d{1,2})\s*R[\s_-]*([A-Za-z])(?![A-Za-z0-9])", re.IGNORECASE)


def _round_key(text: Any) -> str:
    """리그 구분과 라운드를 뽑아 "S1R" 처럼 만든다. 못 찾으면 "".

    리그전이라 같은 팀 조합이 라운드마다 되풀이된다 — 팀 두 개만으로는 어느 경기인지
    정할 수 없어서 라운드까지 맞아야 매칭으로 친다.
        시트명  "S-1R-1"                          → "S1R"
        제목    "(03.22)SUFA_S_1R_A(검)vsB(흰)_.." → "S1R"
        제목    "(03.22)SUFA_1R_S_A(검)vsB(흰)_.." → "S1R"   ← 순서가 반대여도
    """
    body = str(text or "")
    match = _ROUND_KEY_DIVISION_FIRST.search(body)
    if match:
        return f"{match.group(1).upper()}{int(match.group(2))}R"
    match = _ROUND_KEY_ROUND_FIRST.search(body)
    if match:
        return f"{match.group(2).upper()}{int(match.group(1))}R"
    return ""


def _teams_from_title(title: Any) -> tuple[str, str]:
    """작업 제목에서 홈/어웨이를 뽑는다. 못 뽑으면 ("", "").

    실제 제목: "(03.22)SUFA_S_1R_아마축구부(검)vs청우회(흰)_오준식"
    'vs' 를 기준으로 좌우를 자르고, 바깥쪽 '_' 로 둘러싸인 토막만 남긴다.
    """
    text = str(title or "")
    match = re.search(r"(?i)\bvs\b|vs", text)
    if not match:
        return "", ""
    left, right = text[: match.start()], text[match.end():]
    # 왼쪽은 마지막 구분자 뒤, 오른쪽은 첫 구분자 앞이 팀명이다.
    home = re.split(r"[_|]", left)[-1].strip()
    away = re.split(r"[_|]", right)[0].strip()
    return home, away


def _standalone_jobs_for_match(db: Session) -> list[dict]:
    """사전 작업 잡 목록 + 매칭에 쓸 홈/어웨이 팀명."""
    out: list[dict] = []
    for job in db.query(HighlightJob).filter(HighlightJob.mode == "fineplay").all():
        metadata = job.job_metadata or {}
        if not metadata.get("standalone"):
            continue
        manifest = metadata.get("manifest") or {}
        home = str((manifest.get("team") or {}).get("teamName") or "")
        away = str((manifest.get("opponent") or {}).get("name") or "")
        match_name = ""
        match_id = metadata.get("match_id")
        if match_id:
            try:
                match_obj = db.get(Match, uuid.UUID(str(match_id)))
            except (ValueError, TypeError):
                match_obj = None
            if match_obj is not None:
                match_name = match_obj.name or ""
                meta_json = match_obj.metadata_json or {}
                home = str(meta_json.get("home_team") or home)
                away = str(meta_json.get("away_team") or away)
        display = match_name or str(metadata.get("display_name") or "") or job.id
        # 팀명 칸이 비었거나 "홈/어웨이" 같은 자리표시자면 제목에서 뽑아 쓴다.
        # 실제 운영 제목이 "..._아마축구부(검)vs청우회(흰)_오준식" 형태라 여기서 나온다.
        title_home, title_away = _teams_from_title(display)
        original = job.original_filename or ""
        if not title_home or not title_away:
            title_home, title_away = _teams_from_title(original)
        # 라운드는 제목에서만 온다 — 사전 작업의 Match.round_number 는 1 로 고정 생성된다.
        round_key = _round_key(display) or _round_key(original)
        # 홈/어웨이는 반드시 **짝으로** 싣는다. 등록된 팀명이 먼저, 제목이 그다음.
        # 두 출처를 한 바구니에 섞으면(예전 방식) 제목의 홈이 등록된 어웨이와 짝지어져
        # 한 잡이 정방향·역방향에 동시에 걸린다. 그러면 정방향이 먼저 뽑혀 swap 이 꺼지고
        # 홈/어웨이가 조용히 뒤집힌 채 라인업이 들어간다.
        orientations = [(h, a) for h, a in ((home, away), (title_home, title_away)) if h and a]
        # 제목의 순서가 등록된 홈/어웨이와 반대인가 — 매칭은 등록 기준을 따르되 사유로 알린다.
        title_flipped = bool(
            home and away and title_home and title_away
            and _team_matches(title_home, away) and _team_matches(title_away, home)
            and not (_team_matches(title_home, home) and _team_matches(title_away, away))
        )
        out.append({
            "job_id": job.id,
            "name": display,
            "round_key": round_key,
            "home_team": home,
            "away_team": away,
            "orientations": orientations,
            "title_flipped": title_flipped,
            "linked": {side: bool((metadata.get("links") or {}).get(side)) for side in ("home", "away")},
        })
    return out


def _match_sheet_to_job(sheet: dict, jobs: list[dict]) -> tuple[str | None, bool, str]:
    """시트 -> 잡. (job_id, swap, 사유). 팀명 두 개가 같은 짝을 찾는다.

    제목 문자열은 운영자가 자유롭게 바꿀 수 있어 못 믿는다. 홈/어웨이가 뒤집혀 있으면
    swap=True 로 알려준다(영상 기준과 기록지 기준이 다른 경우가 실제로 있다).
    """
    sheet_home = str(sheet.get("home", {}).get("team") or "")
    sheet_away = str(sheet.get("away", {}).get("team") or "")
    if not sheet_home.strip() or not sheet_away.strip():
        return None, False, "기록지에 팀명이 없습니다"

    def orient(job: dict) -> tuple[bool, bool]:
        """이 잡이 이 시트와 같은 경기인가 -> (맞음, 홈/어웨이가 뒤집혔음).

        한 출처(등록된 팀명 / 제목) 안에서 정방향·역방향을 함께 본다. 출처를 섞지
        않아야 한쪽 출처의 홈과 다른 출처의 어웨이가 짝지어지는 일이 없다.
        """
        for job_home, job_away in job.get("orientations") or []:
            if _team_matches(job_home, sheet_home) and _team_matches(job_away, sheet_away):
                return True, False
            if _team_matches(job_home, sheet_away) and _team_matches(job_away, sheet_home):
                return True, True
        return False, False

    # 리그전은 같은 팀 조합이 라운드마다 되풀이되므로 라운드가 맞아야 같은 경기다.
    # 양쪽 다 라운드를 알 때만 거른다 — 제목 형식이 다르면 라운드를 못 읽는데,
    # 그때까지 막아버리면 멀쩡한 작업이 통째로 미매칭이 된다(사유로 알린다).
    sheet_round = _round_key(sheet.get("sheet")) or _round_key(sheet.get("matchNo"))
    pool = jobs
    round_note = ""
    if sheet_round:
        same_round = [j for j in jobs if j.get("round_key") == sheet_round]
        unknown_round = [j for j in jobs if not j.get("round_key")]
        pool = same_round + unknown_round
        if not same_round and unknown_round:
            round_note = " (제목에서 라운드를 못 읽어 팀명만 대조)"

    hits: list[tuple[dict, bool]] = []
    for job in pool:
        matched, swap = orient(job)
        if matched:
            hits.append((job, swap))

    # 라운드를 아는 후보가 있으면 그쪽을 쓴다 — 라운드까지 맞은 것이 더 확실하다.
    if sheet_round and len(hits) > 1:
        narrowed = [(j, s) for j, s in hits if j.get("round_key") == sheet_round]
        if len(narrowed) == 1:
            hits, round_note = narrowed, ""

    if len(hits) > 1:
        return None, False, f"이 팀 조합의 작업이 {len(hits)}건이라 고를 수 없습니다 (라운드로도 못 갈랐습니다)"
    if not hits:
        if sheet_round and any(j.get("round_key") for j in jobs):
            return None, False, f"{sheet_round} 의 이 팀 조합을 찾지 못했습니다"
        return None, False, "이 팀 조합의 사전 작업을 찾지 못했습니다"

    job, swap = hits[0]
    matched_round = bool(sheet_round) and job.get("round_key") == sheet_round
    reason = f"{sheet_round} · 팀명 일치" if matched_round else f"팀명 일치{round_note}"
    if swap:
        reason += " (홈/어웨이 뒤바뀜 -> swap)"
    if job.get("title_flipped"):
        reason += " ※ 제목의 홈/어웨이 순서가 등록된 것과 반대입니다"
    return job["job_id"], swap, reason


@app.post("/api/highlight/record-sheet/lineup/bulk")
async def lineup_from_record_sheet_bulk(
    file: UploadFile = File(...),
    apply: bool = Form(default=False),
    assignments: str = Form(default=""),
    meta_only: bool = Form(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """경기기록지(xlsx) 한 파일의 **모든 시트**를 사전 작업 잡들에 한 번에 넣는다.

    한 라운드가 한 파일이라(시트 = 경기) 6경기를 한 번에 등록하려는 것이다. 시트마다
    홈/어웨이 팀명으로 사전 작업을 찾아 짝짓고, 못 찾은 시트는 화면에서 직접 고른다.

    apply=false 면 아무것도 저장하지 않고 매칭 결과만 돌려준다 — 어디에 들어갈지 보고
    확인한 뒤에 넣게 하려는 것이다.
    assignments 는 {"시트명": "job_id"} JSON — 자동 매칭을 덮어쓴다(수동 지정/오매칭 교정).

    meta_only=true 면 **라인업은 건드리지 않고 머리글만** 새로 쓴다. 머리글을 남기기
    전에 올린 경기의 날짜·장소를 채우려는 것이다 — 그것 때문에 기록지를 통째로 다시
    적용하면, 그 사이에 손본 라인업까지 같이 덮어쓴다.
    """
    name = (file.filename or "").lower()
    if not name.endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="기록지는 xlsx 파일이어야 합니다.")
    try:
        overrides = json.loads(assignments) if assignments.strip() else {}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="assignments 가 올바른 JSON 이 아닙니다.")
    if not isinstance(overrides, dict):
        raise HTTPException(status_code=400, detail="assignments 는 {시트명: job_id} 형식이어야 합니다.")

    try:
        sheets = await run_in_threadpool(record_sheet.parse_workbook, await file.read())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    jobs = _standalone_jobs_for_match(db)
    jobs_by_id = {j["job_id"]: j for j in jobs}
    results: list[dict] = []
    # 한 작업 = 경기 하나. 시트 두 장이 같은 작업에 걸리면 뒤엣것이 앞엣것을 덮어써
    # "다른 경기 라인업이 들어와 있다"가 된다 — 조용히 덮지 말고 막고 알린다.
    used_jobs: dict[str, str] = {}

    for sheet in sheets:
        entry: dict[str, Any] = {"sheet": sheet.get("sheet", ""), "matchNo": sheet.get("matchNo", "")}
        if "error" in sheet:
            results.append({**entry, "status": "error", "reason": sheet["error"][:200]})
            continue
        entry["home"] = {"team": sheet["home"]["team"], "formation": sheet["home"]["formation"],
                         "count": len(sheet["home"]["players"])}
        entry["away"] = {"team": sheet["away"]["team"], "formation": sheet["away"]["formation"],
                         "count": len(sheet["away"]["players"])}
        if not sheet.get("usable"):
            results.append({**entry, "status": "skipped", "reason": "선수명단이 비어 있습니다"})
            continue

        override_id = str(overrides.get(sheet["sheet"]) or "").strip()
        if override_id:
            if override_id not in jobs_by_id:
                results.append({**entry, "status": "unmatched", "reason": f"지정한 작업을 찾을 수 없습니다: {override_id}"})
                continue
            job_id, swap, reason = override_id, False, "수동 지정"
        else:
            job_id, swap, reason = _match_sheet_to_job(sheet, jobs)
        if not job_id:
            results.append({**entry, "status": "unmatched", "reason": reason})
            continue
        if job_id in used_jobs:
            results.append({**entry, "status": "unmatched",
                            "reason": f"{used_jobs[job_id]} 시트가 이미 이 작업에 들어갑니다 — 한 작업에 경기 두 개는 넣을 수 없습니다"})
            continue
        used_jobs[job_id] = sheet["sheet"]

        entry.update({"job_id": job_id, "job_name": jobs_by_id[job_id]["name"], "swap": swap, "reason": reason})
        if not apply:
            results.append({**entry, "status": "matched"})
            continue

        job, metadata = _require_standalone_job(db, job_id)
        links = dict(metadata.get("links") or {})
        applied: dict[str, dict] = {}

        if meta_only:
            # 라인업(links)에는 손대지 않는다 — 머리글만 새로 쓴다.
            metadata["record_sheet"] = _record_sheet_header(file.filename or "", sheet, swap)
            update_job(db, job_id, job_metadata=metadata)
            _audit(
                db, "STANDALONE_RECORD_SHEET_META", "highlight_job",
                actor=user, target_id=job_id, details={"sheet": sheet["sheet"]},
            )
            results.append({**entry, "status": "applied", "meta_only": True, "sides": {}})
            continue

        for side in ("home", "away"):
            src_side = ("away" if side == "home" else "home") if swap else side
            parsed = sheet[src_side]
            lineup = _record_sheet_lineup(parsed)
            if not lineup:
                continue
            link = dict(links.get(side) or {})   # 이미 연결된 신청 정보는 보존한다
            link["lineup"] = lineup
            if parsed["team"]:
                link["team_name"] = parsed["team"]
            if parsed.get("formation"):
                link["formation"] = parsed["formation"]
            if parsed.get("coach"):
                link["coach_name"] = parsed["coach"]
            link["lineup_source"] = f"record_sheet:{sheet['sheet']}"
            link["lineup_updated_at"] = datetime.utcnow().isoformat()
            links[side] = link
            applied[side] = {
                "team": parsed["team"],
                "formation": parsed.get("formation", ""),
                "starters": sum(1 for p in lineup if not p.get("isSubstitute")),
                "subs": sum(1 for p in lineup if p.get("isSubstitute")),
            }
            # 눈으로 확인해야 하는 것들 — 조끼 번호를 쓴 선수와 자리를 유추한 선수.
            # 화면에 안 띄우면 "왜 등번호가 다르지?" 를 아무도 모른 채 지나간다.
            bib_count = sum(1 for p in lineup if p.get("bib"))
            inferred_count = sum(1 for p in lineup if p.get("positionInferred"))
            ambiguous_count = sum(1 for p in lineup if p.get("bibAmbiguous"))
            if bib_count:
                applied[side]["bib"] = bib_count
            if inferred_count:
                applied[side]["position_inferred"] = inferred_count
                applied[side]["position_inferred_by"] = parsed.get("positionsInferred", "")
            if ambiguous_count:
                applied[side]["bib_ambiguous"] = ambiguous_count
            # 같은 번호가 두 번 나오면 뒤에 온 선수는 명단에서 빠진다(태거가 번호를
            # 치면 누구인지 정해져야 하므로 중복은 둘 수 없다). 조끼 번호는 원 등번호와
            # 겹칠 수 있어 이 일이 더 잦다 — 조용히 사라지면 아무도 모른다.
            dropped = len(parsed.get("players") or []) - sum(
                1 for p in lineup if not p.get("isSubstitute")
            )
            if dropped > 0:
                applied[side]["duplicate_dropped"] = dropped
        if not applied:
            results.append({**entry, "status": "skipped", "reason": "넣을 라인업이 없습니다"})
            continue

        metadata["links"] = links
        metadata["record_sheet"] = _record_sheet_header(file.filename or "", sheet, swap)
        update_job(db, job_id, job_metadata=metadata)
        _audit(
            db, "STANDALONE_LINEUP_FROM_SHEET_BULK", "highlight_job",
            actor=user, target_id=job_id,
            details={"sheet": sheet["sheet"], "swap": bool(swap), "applied": applied},
        )
        results.append({**entry, "status": "applied", "sides": applied})

    if apply:
        db.commit()
    matched = sum(1 for r in results if r["status"] in ("matched", "applied"))
    return {
        "applied": bool(apply),
        "filename": file.filename or "",
        "total": len(results),
        "matched": matched,
        "unmatched": sum(1 for r in results if r["status"] == "unmatched"),
        "results": results,
        # 수동 지정용 — 화면이 드롭다운으로 고를 수 있게 사전 작업 목록을 함께 준다.
        "jobs": jobs,
    }


@app.delete("/api/highlight/fineplay-jobs/{job_id}/links/{side}")
def unlink_standalone_request(
    job_id: str,
    side: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """사전 작업 잡에서 해당 사이드의 신청 연결을 해제한다."""
    side = side.strip().lower()
    if side not in ("home", "away"):
        raise HTTPException(status_code=400, detail="side 는 home 또는 away 여야 합니다.")
    job, metadata = _require_standalone_job(db, job_id)
    links = dict(metadata.get("links") or {})
    if side not in links:
        return {"job_id": job_id, "side": side, "removed": False}
    links.pop(side)
    metadata["links"] = links
    update_job(db, job_id, job_metadata=metadata)
    return {"job_id": job_id, "side": side, "removed": True}


def _needs_youtube_fetch(job: HighlightJob) -> bool:
    """이 잡에 아직 받지 못한 유튜브 원본이 있나.

    받는 중이거나 이미 받아 둔 것은 건드리지 않는다. 실패로 남은 것은 다시 받는다 —
    유튜브 쪽 일시적인 거부(서버 IP 차단 등)는 다음에 될 수도 있다.
    """
    if job.mode != "fineplay":
        return False
    metadata = job.job_metadata or {}
    try:
        manifest = fineplay_parse_manifest(metadata.get("manifest") or {})
    except Exception:  # noqa: BLE001 - 매니페스트가 깨졌으면 그냥 넘어간다
        return False
    targets = [v for v in manifest.videos if v.is_youtube]
    if not targets:
        return False
    state = metadata.get("youtube_fetch") or {}
    for video in targets:
        entry = state.get(video.video_id) or {}
        if str(entry.get("status")) == "downloading":
            return False   # 이미 돌고 있다
        path = fineplay_youtube_path(job.id, video.video_id)
        if not path.exists() or path.stat().st_size == 0:
            return True
    return False


def _claim_fineplay_into_job(db: Session, client, user: User, rid, m: dict,
                             background_tasks: BackgroundTasks) -> tuple[str, str]:
    """신청 1건을 claim 해 로컬 잡(mode=fineplay)으로 만든다 → (claimed|taken|rejected|failed, 사유).

    [새 작업 가져오기](전부)와 골라 가져오기(T4, 2026-11-25)가 같이 쓴다. 커밋은 부르는 쪽이 한다.
    매니페스트에 FHL 기록(videos[].fhlJob)이 있으면 그 구간으로 클립을 바로 만든다 — 커밋 뒤에
    _queue_fhl_produce 를 불러야 하므로 잡 메타에 'fhl_auto_pending' 표시만 남긴다.
    """
    job_id = f"fp-{rid}"
    try:
        cr = client.claim(rid, pipeline_version=FINEPLAY_PIPELINE_VERSION)
    except Exception as exc:
        # 타임아웃·네트워크·응답 파싱 실패. 삼키면 '새 작업 없음' 과 구분이 안 된다.
        return "failed", f"{rid}: claim 호출 실패 ({type(exc).__name__})"
    if not cr.granted:
        if cr.taken:
            return "taken", f"{rid}: 다른 워커가 잡고 있음 (HTTP 409)"
        return "rejected", f"{rid}: claim 거절 (HTTP {cr.status_code})"
    manifest = cr.manifest or m
    team = manifest.get("team") or {}
    opponent = manifest.get("opponent") or {}
    videos = manifest.get("videos") or []
    first = videos[0] if videos else {}

    # match–clip–action 동기화: 클레임 즉시 콘솔 Match 를 만들어 하이라이트와
    # FPA dual 이 같은 매치를 바라보게 한다. 컨벤션: 홈 슬롯 = FinePlay 신청팀.
    # 잡을 지우고 재폴링해도 같은 신청 건이면 기존 매치를 재사용한다(중복 방지).
    team_name = str(team.get("teamName") or "").strip() or "Home"
    opp_name = str(opponent.get("name") or "").strip() or "Away"
    match_obj = (
        db.query(Match)
        .filter(
            Match.metadata_json["source"].astext == "fineplay_claim",
            Match.metadata_json["analysis_request_id"].astext == str(rid),
        )
        .first()
    )
    if match_obj is None:
        match_obj = Match(
            id=uuid.uuid4(),
            name=f"[FPA | 1R] {team_name} vs {opp_name}",
            sport="FOOTBALL",
            competition_class="FPA",
            round_number=1,
            archived=True,
            archived_at=datetime.utcnow(),
            metadata_json={
                "sport": "FOOTBALL",
                "home_team": team_name,
                "away_team": opp_name,
                "first_half_minutes": 45,
                "second_half_minutes": 45,
                "source": "fineplay_claim",
                "analysis_request_id": rid,
            },
            operator_id=user.id,
        )
        db.add(match_obj)

    job = HighlightJob(
        id=job_id,
        owner_id=user.id,
        status="tagging",
        mode="fineplay",
        # 유튜브 신청은 s3Key 가 없다. 이름이라도 남게 링크에서 끌어온다.
        original_filename=(
            str(first.get("s3Key") or "").rsplit("/", 1)[-1]
            or (str(first.get("youtubeUrl") or "").rstrip("/").rsplit("/", 1)[-1].split("?")[0])
            or "fineplay.mp4"
        ),
        job_metadata={
            "display_name": team.get("teamName"),
            "analysis_request_id": rid,
            "manifest": manifest,
            # 산출 지시 — 이 신청이 하이라이트만인지 xFP 분석까지인지.
            # claim 스냅샷으로 굳힌다(노션 §5): 이후 신청 옵션이 바뀌어도
            # 이미 받은 작업의 범위는 흔들리지 않는다.
            "plan": fineplay_plan_from_manifest(manifest),
            "clips": [],
            "match_id": str(match_obj.id),
            # 홈=신청팀 컨벤션이라 our_side 기본 home. FPA dual 도 이 매치에 찍으면 된다.
            "fpa_link": {"match_id": str(match_obj.id), "our_side": "home"},
            "progress": {
                "phase": "tagging",
                "percent": 0,
                "detail": "태깅 대기 중",
                "updated_at": datetime.utcnow().isoformat(),
            },
        },
    )
    db.add(job)
    # 유튜브 원본은 우리가 직접 받아야 한다(2026-07-27 계약 변경). 클레임하자마자
    # 받기 시작해 두면, 담당자가 작업을 열 때쯤엔 이미 재생할 수 있다.
    if any(
        str((v or {}).get("source") or "").upper() == "YOUTUBE" or (v or {}).get("youtubeUrl")
        for v in (manifest.get("videos") or [])
        if isinstance(v, dict)
    ):
        background_tasks.add_task(fetch_youtube_sources_for_job, job_id)
    if fineplay_import.fhl_video(manifest) and FINEPLAY_FHL_AUTO_PRODUCE:
        meta = dict(job.job_metadata or {})
        meta["fhl_auto_pending"] = True
        job.job_metadata = meta
    return "claimed", ""



# ── 골라 가져오기 · FHL 구간 자동 클립 (T4, 2026-11-25) ──────────────────────────
# 예전 [새 작업 가져오기]는 대기열을 받자마자 전부 claim 했다(= FinePlay 에서 '분석 중' + 팀 알림).
# 이제는 claim 없는 대기열(GET /jobs)로 미리보기를 먼저 보여 주고, 고른 것만 claim 한다.
FINEPLAY_FHL_AUTO_PRODUCE = os.getenv("FINEPLAY_FHL_AUTO_PRODUCE", "1").strip() != "0"


def _fineplay_existing_state(db: Session, rid) -> dict | None:
    job = db.get(HighlightJob, f"fp-{rid}")
    if not job:
        return None
    md = job.job_metadata or {}
    return {"job_id": job.id, "status": job.status, "archived": bool(md.get("clip_archived")),
            "name": md.get("display_name")}


def _fineplay_queue(client) -> tuple[list[dict], bool]:
    return fineplay_import.walk_queue(lambda limit, cursor: client.poll_jobs(limit=limit, cursor=cursor))


@app.get("/api/highlight/fineplay-jobs/queue-preview")
def fineplay_queue_preview(
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """FinePlay 대기열 미리보기 — **claim 하지 않는다**(FinePlay 상태·알림 그대로).

    20건씩 cursor 로 끝까지 읽어 한 줄씩: 신청·팀·분석 종류·날짜·장소·상대·스코어·유니폼·포메이션·라인업·대회,
    영상은 개수·길이 한 줄, FHL 기록이 붙었으면 클립 수. 이미 가져온 건·다른 워커가 잡았던 건은 표시만 한다.
    """
    client = fineplay_default_client()
    if not client.configured:
        raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")
    try:
        manifests, truncated = _fineplay_queue(client)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"FinePlay 대기열 조회 실패: {exc}")
    rows = []
    for m in manifests:
        rid = m.get("analysisRequestId")
        if rid is None:
            continue
        rows.append(fineplay_import.preview_row(m, _fineplay_existing_state(db, rid), client.worker_id))
    return {
        "items": rows,
        "count": len(rows),
        "selectable": sum(1 for r in rows if r["state"] == "new"),
        "truncated": truncated,
        "workerId": client.worker_id,
    }


@app.post("/api/highlight/fineplay-jobs/import")
def fineplay_import_selected(
    background_tasks: BackgroundTasks,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """고른 신청만 claim 해 가져온다. body: {ids: [신청 번호…]} 또는 {all: true}(미리보기의 '새' 건 전부).

    안 고른 신청은 FinePlay 에서 SUBMITTED 그대로다. 이미 가져온 건·다른 워커가 잡았던 건은 고르더라도
    건너뛴다(미리보기와 같은 규칙) — 대기열을 다시 읽어 지금 상태로 판정한다.
    """
    client = fineplay_default_client()
    if not client.configured:
        raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")
    want_all = bool(body.get("all"))
    raw_ids = body.get("ids") or []
    if not want_all and (not isinstance(raw_ids, list) or not raw_ids):
        raise HTTPException(status_code=400, detail="가져올 신청을 하나 이상 고르세요.")
    wanted = {str(i).strip() for i in raw_ids if str(i).strip()}
    try:
        manifests, _ = _fineplay_queue(client)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"FinePlay 대기열 조회 실패: {exc}")
    by_id = {str(m.get("analysisRequestId")): m for m in manifests if m.get("analysisRequestId") is not None}

    claimed: list[str] = []
    skipped: list[dict] = []
    targets = [rid for rid in by_id if want_all or rid in wanted]
    for rid in sorted(wanted - set(by_id)):
        skipped.append({"analysisRequestId": rid, "reason": "대기열에 없음(이미 누가 가져갔거나 취소됨)"})
    for rid in targets:
        m = by_id[rid]
        row = fineplay_import.preview_row(m, _fineplay_existing_state(db, rid), client.worker_id)
        if row["state"] == "imported":
            skipped.append({"analysisRequestId": rid, "reason": "이미 가져온 작업"})
            continue
        if row["state"] == "taken":
            skipped.append({"analysisRequestId": rid, "reason": f"다른 워커({row['claimedBy']})가 잡았던 건"})
            continue
        outcome, reason = _claim_fineplay_into_job(db, client, user, m["analysisRequestId"], m, background_tasks)
        if outcome == "claimed":
            claimed.append(f"fp-{m['analysisRequestId']}")
        else:
            skipped.append({"analysisRequestId": rid, "reason": reason})
    _audit(db, "FINEPLAY_IMPORT_SELECTED", "highlight", actor=user, target_id=None, severity="INFO",
           details={"all": want_all, "requested": sorted(wanted), "claimed": claimed,
                    "skipped": skipped[:20]})
    db.commit()
    if claimed:
        _match_response_cache.clear()
    fhl_queued = _kick_fhl_auto(db, claimed)
    return {"claimed": claimed, "skipped": skipped, "fhl_queued": fhl_queued}


def _queue_fhl_produce(db: Session, job_id: str, *, force: bool = False) -> dict:
    """매니페스트 FHL 기록(videos[].fhlJob) 구간으로 클립 생성을 대기열에 넣는다 — 신청 태깅을 건너뛴다.

    - 이미 만든 클립(DB 행)이 있으면 force 없이는 하지 않는다(사람이 손본 것을 덮지 않게).
    - FHL 합본에는 점수판·워터마크가 이미 구워져 있다 → 이 생성은 오버레이를 끈다(두 번 그려지지 않게).
    - 전송은 하지 않는다(send_on_produce=False) — 클립 결과에서 사람이 검수하고 보낸다.
    """
    from .highlight_render_queue import active_task, describe, enqueue, lock_job
    job = lock_job(db, job_id)
    metadata = dict(job.job_metadata or {})
    metadata.pop("fhl_auto_pending", None)
    existing = active_task(db, job_id)
    if existing:
        job.job_metadata = metadata
        db.commit()
        return {"queued": False, "reason": "이미 생성 중", "render_queue": describe(db, existing)}
    kept = db.query(HighlightClip).filter(HighlightClip.job_id == job_id).count()
    if kept and not force:
        job.job_metadata = metadata
        db.commit()
        return {"queued": False, "reason": f"이미 만든 클립 {kept}개가 있어 건너뜀"}
    our_side = str((metadata.get("fpa_link") or {}).get("our_side") or "home")
    built = fineplay_import.fhl_clip_entries(metadata.get("manifest") or {}, our_side)
    if not built["clips"]:
        metadata["fhl_import"] = {"status": "no-clips", "skipped": built["skipped"],
                                  "at": datetime.utcnow().isoformat()}
        job.job_metadata = metadata
        db.commit()
        return {"queued": False, "reason": "FHL 기록에 만들 클립이 없음", "skipped": built["skipped"]}
    metadata["clips"] = built["clips"]
    metadata.pop("produce_mode", None)
    metadata.pop(fineplay_append.APPEND_PENDING_META, None)
    metadata.pop(fineplay_append.APPENDED_KEYS_META, None)
    metadata.pop("scoreboard", None)
    metadata.pop("watermark", None)
    metadata["send_on_produce"] = False
    metadata["fhl_import"] = {
        "status": "queued", "videoId": built["videoId"], "clips": len(built["clips"]),
        "skipped": built["skipped"], "trimmed": built["trimmed"], "ourSide": built["ourSide"],
        "at": datetime.utcnow().isoformat(),
    }
    job.job_metadata = metadata
    queued = enqueue(db, job_id, "fineplay")
    return {"queued": True, "clips": len(built["clips"]), "skipped": built["skipped"],
            "trimmed": built["trimmed"], "render_queue": queued}


def _kick_fhl_auto(db: Session, job_ids: list[str]) -> list[str]:
    """방금 가져온 잡 중 FHL 기록이 있는 것을 바로 생성 대기열에 넣는다. 실패해도 가져오기는 그대로 둔다."""
    out = []
    for job_id in job_ids:
        job = db.get(HighlightJob, job_id)
        if not job or not (job.job_metadata or {}).get("fhl_auto_pending"):
            continue
        try:
            if _queue_fhl_produce(db, job_id).get("queued"):
                out.append(job_id)
        except Exception:  # noqa: BLE001 - 가져오기를 되돌리지 않는다. 화면의 [FHL 구간으로 클립 만들기]로 다시 한다
            db.rollback()
            logging.getLogger(__name__).exception("FHL 자동 생성 대기열 실패 %s", job_id)
    return out


@app.get("/api/highlight/fineplay-jobs/{job_id}/fhl-clips")
def fineplay_fhl_clips_preview(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """이 잡 매니페스트의 FHL 기록을 어떤 클립으로 바꾸는지 미리 본다(만들지 않는다)."""
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    md = job.job_metadata or {}
    built = fineplay_import.fhl_clip_entries(md.get("manifest") or {},
                                             str((md.get("fpa_link") or {}).get("our_side") or "home"))
    return {**built, "existingClips": db.query(HighlightClip).filter(HighlightClip.job_id == job_id).count(),
            "fhlImport": md.get("fhl_import")}


@app.post("/api/highlight/fineplay-jobs/{job_id}/fhl-clips")
def fineplay_fhl_clips_produce(
    job_id: str,
    force: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """FHL 구간으로 클립 만들기(대기열). 이미 만든 클립이 있으면 force=true 일 때만 다시 만든다."""
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    if (job.job_metadata or {}).get("source_deleted"):
        raise HTTPException(status_code=409, detail="원본이 삭제된 작업이라 클립을 만들 수 없습니다.")
    if not fineplay_import.fhl_video((job.job_metadata or {}).get("manifest") or {}):
        raise HTTPException(status_code=409, detail="이 작업에는 FHL 기록이 없습니다. 어드민에서 job.json 을 붙인 뒤 매니페스트를 다시 받으세요.")
    result = _queue_fhl_produce(db, job_id, force=force)
    _audit(db, "FINEPLAY_FHL_PRODUCE", "highlight", actor=user, target_id=job_id, severity="INFO",
           details={k: v for k, v in result.items() if k != "render_queue"} | {"force": bool(force)})
    db.commit()
    if not result.get("queued"):
        raise HTTPException(status_code=409, detail=result.get("reason") or "만들지 못했습니다.")
    return result


@app.post("/api/highlight/fineplay-jobs/poll")
def poll_fineplay_jobs(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """FinePlay 대기열을 폴링해 새 작업을 claim 하고 로컬 잡(mode=fineplay)으로 저장한다.

    잡 id 를 `fp-{analysisRequestId}` 로 고정해 재폴링해도 중복 생성되지 않는다.
    """
    client = fineplay_default_client()
    if not client.configured:
        raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")

    try:
        data = client.poll_jobs()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"FinePlay 작업 조회 실패: {exc}")

    claimed: list[str] = []
    skipped = 0
    # 왜 못 가져왔는지를 **숫자로** 남긴다.
    #
    # 그전에는 claim 이 터지면 조용히 `continue` 했고, 화면은 claimed 만 보고 '새 작업
    # 없음' 을 띄웠다. 그래서 (1) 대기열이 진짜 빈 것 (2) 이미 가져온 것뿐 (3) 남이 선점
    # (4) claim 호출이 터진 것이 **화면에 전부 똑같이** 보였다. 원인을 가리려면 매번
    # 서버에 들어가 대기열을 직접 찍어봐야 했다.
    taken = 0          # 409 — 다른 워커가 선점
    rejected = 0       # 그 밖의 비-200 (400·410 등)
    failed = 0         # claim 호출 자체가 터짐
    invalid = 0        # analysisRequestId 가 없는 항목
    reasons: list[str] = []
    # '이미 있음' 이 **작업 목록에 보이는지**까지 가른다.
    #
    # 폴링이 '대기열 6건 · 이미 있음 6' 을 돌려줬는데 화면에는 아무것도 없는 일이 있었다.
    # claim 은 멀쩡했고, 가져온 잡이 아카이브로 빠져 목록에서 숨겨진 것이었다. 그런데
    # 그걸 알아내려면 서버에 들어가 잡을 하나씩 들여다봐야 했다.
    existing_visible = 0
    existing_hidden = 0
    existing_detail: list[str] = []
    # 새로 claim 한 것뿐 아니라, 이미 있는 잡 중 아직 못 받은 유튜브도 여기서 받기
    # 시작한다 — 이 기능이 생기기 전에 claim 된 신청은 그러지 않으면 영영 안 받는다.
    refetched: list[str] = []
    jobs = data if isinstance(data, list) else (data.get("jobs") or [])
    for m in jobs:
        rid = m.get("analysisRequestId")
        if rid is None:
            # 필드 이름이 바뀌었거나 빈 항목이다. 조용히 넘기면 '대기열은 찼는데 0건' 이 된다.
            invalid += 1
            if len(reasons) < 5:
                reasons.append(f"analysisRequestId 없음 (keys={sorted(m.keys())[:6]})")
            continue
        job_id = f"fp-{rid}"
        existing = db.get(HighlightJob, job_id)
        if existing:
            skipped += 1
            # 화면의 작업 목록은 아카이브된 잡을 숨긴다(fineplay/page.tsx 의 loadJobs).
            # 같은 규칙으로 판정해 '목록에 보이는지' 를 그대로 알려 준다.
            md = existing.job_metadata or {}
            archived = bool(md.get("clip_archived"))
            if archived:
                existing_hidden += 1
            else:
                existing_visible += 1
            if len(existing_detail) < 10:
                plan = md.get("plan") or {}
                # 산출 지시 필터(하이라이트만·xFP·사전작업)도 목록에서 감출 수 있어 같이 준다.
                kind = (
                    "사전작업" if plan.get("source") == "standalone"
                    else "하이라이트만" if plan.get("tier") == "basic"
                    else "xFP"
                )
                existing_detail.append(
                    f"{job_id} · {md.get('display_name') or '이름없음'}"
                    f" · {existing.status} · {kind}"
                    f" · {'아카이브(목록에 안 보임)' if archived else '목록에 보임'}"
                )
            if _needs_youtube_fetch(existing):
                background_tasks.add_task(fetch_youtube_sources_for_job, job_id)
                refetched.append(job_id)
            continue
        outcome, reason = _claim_fineplay_into_job(db, client, user, rid, m, background_tasks)
        if outcome == "failed":
            failed += 1
            if len(reasons) < 5:
                reasons.append(reason)
            continue
        if outcome in ("taken", "rejected"):
            if outcome == "taken":
                taken += 1
            else:
                rejected += 1
                if len(reasons) < 5:
                    reasons.append(reason)
            skipped += 1
            continue
        claimed.append(job_id)
    db.commit()
    if claimed:
        _match_response_cache.clear()
    fhl_queued = _kick_fhl_auto(db, claimed)
    return {
        "claimed": claimed,
        "fhl_queued": fhl_queued,
        "skipped": skipped,
        "refetched": refetched,
        # 화면이 '왜 0건인지' 를 그대로 보여줄 수 있게 내역을 함께 준다.
        "queued": len(jobs),        # FinePlay 대기열이 돌려준 전체 건수
        "existing": len(jobs) - len(claimed) - taken - rejected - failed - invalid,
        # 그중 목록에 보이는 것 / 아카이브로 숨은 것
        "existing_visible": existing_visible,
        "existing_hidden": existing_hidden,
        "existing_detail": existing_detail,
        "taken": taken,
        "rejected": rejected,
        "failed": failed,
        "invalid": invalid,
        "reasons": reasons,
    }


@app.get("/api/highlight/fineplay-jobs/{job_id}/source-url")
def fineplay_source_url(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """태깅 화면에서 재생할 원본 영상들의 presigned URL 을 준다 (6시간 유효).

    한 신청에 영상이 여러 개(전반/후반 분리 촬영 등)면 videos[] 로 전부 준다 —
    앱이 보낸 순서가 곧 경기 순서. 구 클라이언트 호환으로 첫 영상은 톱레벨에도 남긴다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    if (job.job_metadata or {}).get("source_deleted"):
        raise HTTPException(status_code=409, detail="원본이 삭제된 작업입니다 (보관비 정리). 클립은 클립 결과 탭에서 재생됩니다.")
    manifest = fineplay_parse_manifest((job.job_metadata or {}).get("manifest") or {})
    if not manifest.videos:
        raise HTTPException(status_code=409, detail="매니페스트에 영상이 없습니다.")
    fetch_state = dict((job.job_metadata or {}).get("youtube_fetch") or {})
    needs_s3 = any(not v.is_youtube for v in manifest.videos)
    storage = highlight_default_storage()
    if needs_s3 and not storage.configured:
        raise HTTPException(status_code=503, detail="HIGHLIGHT_S3_BUCKET 이 설정되지 않았습니다.")

    videos = []
    # 이번에 새로 잰 것들. 다 돌고 나서 한 번에 저장한다(영상마다 쓰면 DB 를 두드린다).
    newly_probed: dict = {}
    for v in manifest.videos:
        if v.is_youtube:
            # 유튜브는 presign 할 S3 키가 없다. 받아 둔 파일을 우리 서버가 흘려준다.
            local = fineplay_youtube_path(job_id, v.video_id)
            ready = local.exists() and local.stat().st_size > 0
            entry = fetch_state.get(v.video_id) or {}
            videos.append({
                "videoId": v.video_id,
                "url": (
                    f"/api/highlight/fineplay-jobs/{job_id}/local-source/{v.video_id}"
                    if ready else None
                ),
                "source": "YOUTUBE",
                "youtubeUrl": v.youtube_url,
                "fetch": {
                    # 기록이 아예 없으면 idle — 받기 시작조차 안 한 상태다. 배포 전에
                    # claim 된 신청이 여기 해당한다(폴링은 이미 있는 잡을 건너뛴다).
                    "status": (
                        "done" if ready
                        else str(entry.get("status") or ("idle" if not entry else "pending"))
                    ),
                    "percent": int(entry.get("percent") or (100 if ready else 0)),
                    "code": entry.get("code"),
                    "detail": entry.get("detail"),
                },
                # 실제로 무엇을 받았는지. 없으면(예전에 받은 것) None 이다.
                "downloaded": entry.get("video") or None,
                # 요청보다 한참 낮게 받아졌나 — 화면이 빨갛게 띄운다.
                "lowQuality": bool(entry.get("low_quality")),
                "lowQualityDetail": entry.get("low_quality_detail") or None,
                "requestedHeight": entry.get("requested_height"),
                "sizeBytes": entry.get("size"),
                "durationSeconds": v.duration_seconds,
                "resolution": v.resolution,
            })
            continue
        signed = storage.presigned_get(v.s3_key, expires=21600)
        # 업로드 원본의 실물. 매번 재면 느리므로 한 번 재고 잡에 남긴다.
        # 이게 없으면 '원본이 흐리다' 를 파일을 직접 열어 보기 전까지 확인할 수 없다.
        probed = dict((job.job_metadata or {}).get("source_probe") or {})
        info = probed.get(v.video_id)
        if info is None:
            info = probe_video_info_url(signed)
            probed[v.video_id] = info
            newly_probed[v.video_id] = info
        videos.append({
            "videoId": v.video_id,
            "url": signed,
            "source": "UPLOAD",
            "downloaded": info or None,
            "s3Key": v.s3_key,
            "durationSeconds": v.duration_seconds,
            "resolution": v.resolution,
        })
    if newly_probed:
        meta = dict(job.job_metadata or {})
        meta["source_probe"] = {**(meta.get("source_probe") or {}), **newly_probed}
        update_job(db, job_id, job_metadata=meta)
        db.commit()
    return {
        "url": videos[0]["url"],
        "videoId": videos[0]["videoId"],
        "durationSeconds": videos[0]["durationSeconds"],
        "resolution": videos[0]["resolution"],
        "videos": videos,
        # 이 신청을 어떤 화질로 받기로 했는지, 그리고 고를 수 있는 값들.
        "maxHeight": int((job.job_metadata or {}).get("youtube_max_height") or YT_MAX_HEIGHT),
        "heightChoices": list(YT_HEIGHT_CHOICES),
        # 유튜브 쿠키가 '로그인된 것' 인지. 저화질로 한 번 당하기 전에 보이게 한다.
        "cookieHealth": youtube_cookie_health() if any(
            v.is_youtube for v in manifest.videos) else None,
        # 토큰 발급기 상태. 이게 죽어 있으면 고화질 목록이 통째로 안 보인다.
        "potHealth": youtube_pot_health() if any(
            v.is_youtube for v in manifest.videos) else None,
    }


@app.get("/api/highlight/fineplay-jobs/{job_id}/local-source/{video_id}")
def fineplay_local_source(
    job_id: str,
    video_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """받아 둔 유튜브 원본을 태깅 화면으로 흘려준다.

    S3 원본은 presigned URL 로 바로 받아 가지만 유튜브는 우리 디스크에 있다. 브라우저가
    구간을 건너뛰며 볼 수 있어야 하므로 Range 를 그대로 받아 준다(태깅은 배속·점프가
    전부다 — 통짜로만 주면 쓸 수 없다).
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    path = fineplay_youtube_path(job_id, video_id)
    if not path.exists() or path.stat().st_size == 0:
        entry = ((job.job_metadata or {}).get("youtube_fetch") or {}).get(video_id) or {}
        status = str(entry.get("status") or "pending")
        if status == "downloading":
            raise HTTPException(status_code=409, detail=f"영상을 받는 중입니다 ({entry.get('percent', 0)}%).")
        if status == "error":
            raise HTTPException(
                status_code=409,
                detail=f"영상을 받지 못했습니다 ({entry.get('code') or 'YT_FETCH_ERROR'}).",
            )
        raise HTTPException(status_code=404, detail="아직 받지 않은 영상입니다.")
    return _serve_file_with_range(path, request, "video/mp4")


@app.post("/api/highlight/fineplay-jobs/{job_id}/fetch-youtube")
def fineplay_fetch_youtube(
    job_id: str,
    background_tasks: BackgroundTasks,
    force: bool = False,
    max_height: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """유튜브 원본 취득을 (다시) 시작한다. 클레임 때 자동으로 돌지만 실패했을 때 쓴다.

    force=true 면 **이미 받아 둔 것도 지우고 다시 받는다.** 받는 화질 규칙을 고친 뒤,
    예전에 낮은 화질로 받아 둔 영상을 새로 받으려면 이게 필요하다 — 파일이 있으면
    건너뛰는 구조라 지우지 않으면 영영 그대로다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    manifest = fineplay_parse_manifest((job.job_metadata or {}).get("manifest") or {})
    targets = [v for v in manifest.videos if v.is_youtube]
    if not targets:
        raise HTTPException(status_code=400, detail="이 신청에는 유튜브 영상이 없습니다.")
    if max_height is not None and int(max_height) not in YT_HEIGHT_CHOICES:
        raise HTTPException(status_code=400,
                            detail=f"고를 수 있는 화질: {', '.join(f'{h}p' for h in YT_HEIGHT_CHOICES)}")
    metadata = dict(job.job_metadata or {})
    # 고른 화질은 잡에 남긴다 — 백그라운드로 넘어가도, 나중에 다시 받아도 따라간다.
    if max_height is not None:
        metadata["youtube_max_height"] = int(max_height)
    height = int(metadata.get("youtube_max_height") or YT_MAX_HEIGHT)
    state = dict(metadata.get("youtube_fetch") or {})
    removed = 0
    for v in targets:
        if force:
            # 파일까지 지운다. 기록만 지우면 파일이 남아 있어 그대로 건너뛴다.
            path = fineplay_youtube_path(job_id, v.video_id)
            if path.exists():
                path.unlink(missing_ok=True)
                removed += 1
            state.pop(v.video_id, None)
        elif str((state.get(v.video_id) or {}).get("status")) == "error":
            # 실패로 남은 것만 지워 다시 받게 한다 — 이미 받아 둔 건 그대로 둔다.
            state.pop(v.video_id, None)
    metadata["youtube_fetch"] = state
    update_job(db, job_id, job_metadata=metadata)
    background_tasks.add_task(fetch_youtube_sources_for_job, job_id, height)
    _audit(db, "FINEPLAY_YOUTUBE_FETCH", "highlight", actor=user, target_id=job_id,
           severity="INFO",
           details={"force": bool(force), "removed": removed, "max_height": height})
    db.commit()
    return {"ok": True, "videos": [v.video_id for v in targets],
            "force": bool(force), "removed": removed, "maxHeight": height}


def _fineplay_job_rid(job_id: str, metadata: dict) -> str:
    rid = str(metadata.get("analysis_request_id") or "").strip()
    if not rid and job_id.startswith("fp-"):
        rid = job_id[3:]
    if not rid:
        raise HTTPException(status_code=400, detail="이 잡에 FinePlay 신청 번호가 없습니다.")
    return rid


@app.get("/api/highlight/fineplay-jobs/{job_id}/refresh-manifest/preview")
def preview_fineplay_manifest_refresh(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """[매니페스트 다시 받기] 전에 무엇이 바뀌는지 본다 — **아무것도 바꾸지 않는다.**

    새 매니페스트는 claim 재호출로 받는다(같은 워커면 lease 만 갱신, 상태·알림 없음 — refresh 와 같은 경로).
    지금 잡의 매니페스트(FPC 에서 직접 넣은 선수 포함)와 라인업·포메이션·상대·스코어·날짜·영상·FHL 을 비교한다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    rid = _fineplay_job_rid(job_id, metadata)
    client = fineplay_default_client()
    if not client.configured:
        raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")
    try:
        cr = client.claim(rid, pipeline_version=FINEPLAY_PIPELINE_VERSION)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"FinePlay claim 실패: {exc}")
    if not cr.granted:
        raise HTTPException(
            status_code=409,
            detail=f"claim 이 거부됐습니다 (HTTP {cr.status_code}). 다른 워커가 잡고 있을 수 있습니다.")
    old = metadata.get("manifest") or {}
    new = cr.manifest or {}
    diff = fineplay_import.manifest_diff(old, new)
    _, kept = fineplay_import.keep_manual_players(old.get("lineup"), new.get("lineup"))
    new_ids = {str((v or {}).get("videoId") or "") for v in (new.get("videos") or []) if isinstance(v, dict)}
    used_ids = {str((c or {}).get("sourceVideoId") or "").strip()
                for c in (metadata.get("clips") or []) if isinstance(c, dict)} - {""}
    return {
        **diff,
        "keepManual": kept,
        "missingVideos": sorted(used_ids - new_ids),
        "clipsKept": db.query(HighlightClip).filter(HighlightClip.job_id == job_id).count(),
        "fhlAfter": bool(fineplay_import.fhl_video(new)),
    }


@app.post("/api/highlight/fineplay-jobs/{job_id}/refresh-manifest")
def refresh_fineplay_manifest(
    job_id: str,
    background_tasks: BackgroundTasks,
    force: bool = False,
    keep_manual: bool = True,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """FinePlay 가 원본을 바꿨을 때, 잡에 박힌 매니페스트만 새 claim 으로 갈아끼운다.

    **태깅(clips)은 건드리지 않는다.** 렌더러가 무슨 원본을 읽을지는 오직 잡의
    매니페스트가 정하기 때문에(fineplay_worker 는 source 필드로만 분기한다),
    저쪽이 유튜브 링크를 S3 업로드본으로 바꿔도 이걸 갈아끼우지 않으면 영영
    옛 원본으로 렌더된다. 잡을 지우면 반영되지만 태깅이 통째로 날아간다.

    claim 재호출은 멱등이다 — 이미 우리가 잡고 있는 건이면 lease 만 갱신되고
    상태 전이 이벤트도 발행되지 않는다(FinePlay 확인, 2026-09-29). 그래서 신청자에게
    알림이 가지 않는다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    rid = str(metadata.get("analysis_request_id") or "").strip()
    if not rid and job_id.startswith("fp-"):
        rid = job_id[3:]
    if not rid:
        raise HTTPException(status_code=400, detail="이 잡에 FinePlay 신청 번호가 없습니다.")

    client = fineplay_default_client()
    if not client.configured:
        raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")
    try:
        cr = client.claim(rid, pipeline_version=FINEPLAY_PIPELINE_VERSION)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"FinePlay claim 실패: {exc}")
    if not cr.granted:
        raise HTTPException(
            status_code=409,
            detail=f"claim 이 거부됐습니다 (HTTP {cr.status_code}). 다른 워커가 잡고 있을 수 있습니다.")

    new_raw = cr.manifest or {}
    # 깨진 매니페스트로 덮으면 잡이 통째로 못 쓰게 된다 — 먼저 읽히는지 본다.
    try:
        new_manifest = fineplay_parse_manifest(new_raw)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"새 매니페스트를 읽을 수 없습니다: {exc}")
    if not new_manifest.videos:
        raise HTTPException(status_code=422, detail="새 매니페스트에 영상이 없습니다.")

    try:
        old_manifest = fineplay_parse_manifest(metadata.get("manifest") or {})
        old_videos = {v.video_id: v for v in old_manifest.videos}
    except Exception:  # noqa: BLE001 - 옛 것이 깨졌으면 그냥 갈아끼운다
        old_videos = {}

    # 태깅이 끊기지 않는지 확인한다. 클립은 sourceVideoId 로 원본을 찾으므로,
    # 새 매니페스트에 그 id 가 없으면 렌더가 통째로 실패한다.
    new_ids = {v.video_id for v in new_manifest.videos}
    used_ids = {
        str((c or {}).get("sourceVideoId") or "").strip()
        for c in (metadata.get("clips") or [])
        if isinstance(c, dict)
    } - {""}
    missing = sorted(used_ids - new_ids)
    if missing and not force:
        raise HTTPException(
            status_code=409,
            detail=("태깅이 가리키는 원본이 새 매니페스트에 없습니다: "
                    f"{', '.join(missing)}. 그대로 바꾸면 렌더가 실패합니다."))

    # 무엇이 바뀌는지 남긴다 — 나중에 '무엇을 갈아끼웠나' 를 감사기록으로 되짚을 수 있게.
    changes = []
    for v in new_manifest.videos:
        before = old_videos.get(v.video_id)
        changes.append({
            "videoId": v.video_id,
            "sourceBefore": ("YOUTUBE" if before.is_youtube else "UPLOAD") if before else None,
            "sourceAfter": "YOUTUBE" if v.is_youtube else "UPLOAD",
            "s3KeyAfter": v.s3_key or None,
            "durationBefore": before.duration_seconds if before else None,
            "durationAfter": v.duration_seconds,
        })

    # 라인업 비교 기록 — 무엇이 바뀌었는지 감사기록에 같이 남긴다(T4, 2026-11-25).
    old_raw = metadata.get("manifest") or {}
    lineup_change = fineplay_import.lineup_diff(old_raw.get("lineup"), new_raw.get("lineup"))
    kept_manual: list = []
    if keep_manual:
        # FPC 에서 직접 넣은 선수(manualAdded) 중 새 라인업에 없는 등번호는 남긴다 — 통째로 갈면 사라졌다.
        merged, kept_manual = fineplay_import.keep_manual_players(old_raw.get("lineup"), new_raw.get("lineup"))
        if kept_manual:
            new_raw = {**new_raw, "lineup": merged}
    metadata["manifest"] = new_raw
    # plan(산출 지시)은 claim 스냅샷으로 굳히는 값이라 건드리지 않는다 — 원본만 바꾸는 작업이다.

    # 유튜브가 아니게 된 영상은 받아 둔 파일이 쓸모없다. 지워서 디스크를 돌려주고,
    # 화면에 '받아 둔 유튜브 원본' 으로 남지 않게 한다.
    fetch_state = dict(metadata.get("youtube_fetch") or {})
    freed = 0
    for v in new_manifest.videos:
        if v.is_youtube:
            continue
        path = fineplay_youtube_path(job_id, v.video_id)
        if path.exists():
            freed += path.stat().st_size
            path.unlink(missing_ok=True)
        fetch_state.pop(v.video_id, None)
    metadata["youtube_fetch"] = fetch_state

    # 매니페스트는 FinePlay 가 준 JSON 그대로라 별도 변환이 필요 없다.
    update_job(db, job_id, job_metadata=metadata)
    _audit(db, "FINEPLAY_MANIFEST_REFRESH", "highlight", actor=user, target_id=job_id,
           severity="INFO",
           details={"analysis_request_id": rid, "changes": changes,
                    "freed_bytes": freed, "forced": bool(force),
                    "lineup": {k: (v if k == "same" else len(v)) for k, v in lineup_change.items()},
                    "kept_manual": [p.get("jerseyNumber") for p in kept_manual]})
    db.commit()

    # 새 매니페스트가 여전히 유튜브라면 받아 둔 게 없을 수 있다 — 그때만 받기를 건다.
    if _needs_youtube_fetch(db.get(HighlightJob, job_id)):
        background_tasks.add_task(fetch_youtube_sources_for_job, job_id)

    # 보존된 태깅 수 — FinePlay 작업의 진짜 태깅은 HighlightClip 테이블에 있다.
    # job_metadata["clips"](수동 태깅용 이름 리스트)만 세면 FinePlay 에선 늘 0 이 나와
    # '태깅 0건 보존' 으로 보이고, 운영자가 '다 날아갔다' 로 오해한다(실제로 그랬다).
    # DB 클립을 먼저 세고, 없으면 메타의 리스트로 떨어진다(수동 잡).
    kept = db.query(HighlightClip).filter(HighlightClip.job_id == job_id).count()
    if not kept:
        kept = len(metadata.get("clips") or [])
    # FHL 기록이 새로 붙었고 아직 태깅·클립이 하나도 없으면 그 구간으로 바로 만든다(가져올 때와 같은 규칙).
    fhl_queued = False
    if FINEPLAY_FHL_AUTO_PRODUCE and not kept and fineplay_import.fhl_video(new_raw):
        try:
            fhl_queued = bool(_queue_fhl_produce(db, job_id).get("queued"))
        except Exception:  # noqa: BLE001 - 매니페스트 갱신은 끝났다. 화면 버튼으로 다시 한다
            db.rollback()
            logging.getLogger(__name__).exception("FHL 자동 생성 대기열 실패 %s", job_id)
    return {"ok": True, "analysisRequestId": rid, "changes": changes,
            "freedBytes": freed, "clipsKept": kept,
            "keptManual": kept_manual, "lineup": lineup_change, "fhlQueued": fhl_queued}


@app.post("/api/highlight/fineplay-jobs/{job_id}/resend-callback")
def resend_fineplay_callback(
    job_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """기록해 둔 결과 payload 를 FinePlay 에 다시 보낸다(멱등이라 안전).

    엔드포인트 오픈 전 만든 결과나 콜백 실패 건을 나중에 밀어 넣는 용도.

    자체전은 A·B 묶음을 따로 보낸다(body.side "A"|"B", 없으면 둘 다). 기록해 둔 묶음 payload 가
    있으면 그걸, 없으면 DB 클립으로 그 묶음을 만들어 보낸다 — 합본(result_payload)은 보내지 않는다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    if metadata.get("standalone"):
        raise HTTPException(status_code=409, detail="사전 작업 매치입니다 — 신청 연결 후 전송할 수 있습니다.")
    letters = _scrimmage_letters(metadata, body.get("side"))
    if letters:
        clips = (
            db.query(HighlightClip)
            .filter(HighlightClip.job_id == job.id)
            .order_by(HighlightClip.order_index)
            .all()
        )
        stored = fineplay_scrimmage.bundles(metadata)
        if not clips and not all((stored.get(letter) or {}).get("result_payload") for letter in letters):
            raise HTTPException(status_code=409, detail="보낼 결과가 없습니다. 먼저 클립을 생성하세요.")
        client = fineplay_default_client()
        if not client.configured:
            raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")
        labels = _clip_job_context(db, clips[0])[2] if clips else {}
        statuses = _send_scrimmage_bundles(
            db, job, metadata, letters=letters, client=client, clips=clips, labels=labels, use_stored=True)
        update_job(db, job_id, job_metadata=metadata)
        if any(str(st).startswith("failed") for st in statuses.values()):
            raise HTTPException(status_code=502, detail=f"일부 전송 실패 — {metadata['callback_status']}")
        return {"callback_status": statuses, "sides": list(letters), "scrimmage": True}
    payload = metadata.get("result_payload")
    if not payload:
        raise HTTPException(status_code=409, detail="보낼 결과가 없습니다. 먼저 클립을 생성하세요.")
    # 옛 잡은 basic 판정 이전에 만든 payload 라 분석이 실려 있을 수 있다 — 관문 통과.
    payload = fineplay_prepare_payload(payload, metadata)
    client = fineplay_default_client()
    if not client.configured:
        raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")
    try:
        client.post_results(payload)
        metadata["callback_status"] = "sent"
    except Exception as exc:
        metadata["callback_status"] = f"failed: {exc}"
        update_job(db, job_id, job_metadata=metadata)
        raise HTTPException(status_code=502, detail=f"콜백 전송 실패: {exc}")
    update_job(db, job_id, job_metadata=metadata)
    return {"callback_status": "sent"}


@app.get("/api/highlight/fineplay-jobs/{job_id}/outputs")
def fineplay_outputs(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """편집 룸 검수용: 만들어 올린 결과 클립들의 presigned URL 목록.

    highlights/* 에 읽기 권한이 있다는 전제(FinePlay 에 GetObject 추가 요청됨).
    권한이 없으면 URL 은 발급되지만 재생 시 403 이 난다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = job.job_metadata or {}
    payload = metadata.get("result_payload") or {}
    clips = payload.get("clips") or []
    if not clips:
        return {"clips": [], "callbackStatus": metadata.get("callback_status")}
    storage = highlight_default_storage()
    if not storage.configured:
        raise HTTPException(status_code=503, detail="HIGHLIGHT_S3_BUCKET 이 설정되지 않았습니다.")

    out = []
    for c in clips:
        hv = c.get("highlightVideo") or {}
        item: dict = {
            "clipId": c.get("fpcClipId"),
            "start": c.get("startTime"),
            "end": c.get("endTime"),
            "mainAction": c.get("mainAction"),
            "durationSeconds": hv.get("durationSeconds"),
            # 다중 영상 잡의 재편집 왕복용 — 편집룸이 그대로 되돌려 보내야 원본이 유지된다.
            "sourceVideoId": c.get("sourceVideoId"),
        }
        for field, key in (
            ("url", "horizontalS3Key"),
            ("verticalUrl", "verticalS3Key"),
            ("thumbnailUrl", "thumbnailS3Key"),
        ):
            s3key = hv.get(key)
            if s3key:
                item[field] = storage.presigned_get(s3key, expires=3600)
        out.append(item)
    return {"clips": out, "callbackStatus": metadata.get("callback_status")}


def _fineplay_clip_score(raw) -> list[int] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        return [max(0, int(raw[0])), max(0, int(raw[1]))]
    except (TypeError, ValueError):
        return None


def _fineplay_clip_goal_at(raw) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return round(value, 3) if value >= 0 else None


def _fineplay_clip_entry(c: dict, prev_teams: dict[str, str]) -> dict | None:
    """생성 요청의 클립 한 개를 잡 메타 clips 항목으로. end <= start 면 None(건너뜀).

    일반 생성과 클립 추가 모드가 같은 모양을 쓴다 — 워커가 같은 코드로 렌더한다.
    """
    try:
        start = float(c["start"])
        end = float(c["end"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=400, detail="clips 형식이 올바르지 않습니다.")
    if not end > start:
        return None
    team = str(c.get("team") or "").strip().lower()
    if team not in ("home", "away"):
        team = prev_teams.get(str(c.get("clipId") or ""), "")
    return {
        "start": round(start, 3),
        "end": round(end, 3),
        # 태깅 시점(A/D)에 확정된 클립 귀속 팀. 구 클라이언트는 미전송 → None.
        "team": team if team in ("home", "away") else None,
        "mainAction": c.get("mainAction"),
        "makeVertical": bool(c.get("makeVertical")),
        # 다중 영상 신청: 태그가 찍힌 원본 영상. 미전송이면 첫 영상으로 간주.
        "sourceVideoId": (str(c.get("sourceVideoId")).strip() or None) if c.get("sourceVideoId") else None,
        # 편집룸 재편집 시 기존 clipId 를 유지하면 같은 키로 덮어써(멱등) 중복이 없다.
        "clipId": (str(c.get("clipId")).strip() or None) if c.get("clipId") else None,
        # 점수판용. 화면이 계산해서 보낸다 — 클립을 만들지 않은 골(신청팀
        # 하이라이트의 상대 골)까지 이미 반영돼 있어서 서버가 다시 세지 않는다.
        "scoreBefore": _fineplay_clip_score(c.get("scoreBefore")),
        "scoreAfter": _fineplay_clip_score(c.get("scoreAfter")),
        # 클립 시작에서 골까지의 초. 그 지점에서 점수가 바뀐다.
        "goalAt": _fineplay_clip_goal_at(c.get("goalAt")),
        # 골 클립('골' Q/R) vs 주요장면('장면' W/E) — 앱 전송에 isGoal 로 실린다.
        "isGoal": bool(c.get("isGoal")),
        # 구간 카드(H-2) — 이 클립 앞 카드. 키는 렌더 때 정해지므로 워커가 잡 메타 periods 로 옮긴다.
        "period": fineplay_periods.normalize(c.get("period")),
    }


def _fineplay_video_order(metadata: dict) -> tuple[dict[str, int], str]:
    """(영상 id → 경기 순서, 기본 영상 id). 렌더 워커와 같은 기준(매니페스트 videos[] 순서)."""
    try:
        manifest = fineplay_parse_manifest(metadata.get("manifest") or {})
    except Exception:  # noqa: BLE001 - 깨진 매니페스트면 한 영상으로 본다
        return {}, ""
    default_video = manifest.primary_video.video_id if manifest.primary_video else ""
    return {v.video_id: i for i, v in enumerate(manifest.videos)}, default_video


def _fineplay_entry_spans(metadata: dict, rows: list[HighlightClip]) -> tuple[dict[str, dict], list[dict]]:
    """잡 메타 clips 항목을 DB 행에 맞춘다 → ({행 키: 항목}, [행이 없는 항목 = 지운 클립]).

    옛 생성은 clipId 를 적지 않았다(자리 번호를 키로 썼다) — 그래서 구간(영상·시작·끝)으로 맞춘다.
    """
    _order, default_video = _fineplay_video_order(metadata)
    row_by_span = {}
    for r in rows:
        span = fineplay_append.span_key(r.source_video_id or default_video, r.start_sec, r.end_sec)
        if span is not None:
            row_by_span.setdefault(span, r.id)
    row_ids = {r.id for r in rows}
    pending = set(metadata.get(fineplay_append.APPEND_PENDING_META) or [])
    matched: dict[str, dict] = {}
    orphans: list[dict] = []
    for e in metadata.get("clips") or []:
        if not isinstance(e, dict):
            continue
        cid = str(e.get("clipId") or "")
        if cid and cid in row_ids:
            matched.setdefault(cid, e)
            continue
        if cid and cid in pending:
            continue  # 지금 만드는 중인 추가 클립
        span = fineplay_append.span_key(e.get("sourceVideoId") or default_video, e.get("start"), e.get("end"))
        key = row_by_span.get(span) if span else None
        if key and key not in matched:
            matched[key] = e
        else:
            orphans.append(e)
    return matched, orphans


@app.get("/api/highlight/fineplay-jobs/{job_id}/periods")
def fineplay_job_periods(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """구간 카드(H-2) — 이미 만든 클립 앞에 둔 카드 목록과 마지막 전송 때 뺀 카드 경고."""
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = job.job_metadata or {}
    return {
        "periods": fineplay_periods.stored(metadata),
        "warnings": list(metadata.get(fineplay_periods.WARNINGS_META) or []),
    }


@app.put("/api/highlight/fineplay-jobs/{job_id}/periods")
def put_fineplay_job_periods(
    job_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """구간 카드(H-2) 통째 저장 — body.periods = [{beforeClipKey, kind, label}].

    이미 만든 클립 앞 카드만 받는다(키가 정해진 것). 아직 안 만든 태그의 카드는 생성 요청에 실려 온다.
    카드는 영상에 굽지 않으므로 저장 즉시 끝이다 — 다음 전송부터 결과 JSON periods 로 나간다.
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    raw = body.get("periods")
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail="periods 는 목록이어야 합니다.")
    cards = fineplay_periods.clean_list(raw)
    keys = {k for (k,) in db.query(HighlightClip.id).filter(HighlightClip.job_id == job_id).all()}
    missing = [c["beforeClipKey"] for c in cards if c["beforeClipKey"] not in keys]
    if missing:
        raise HTTPException(status_code=400, detail=f"이 작업에 없는 클립입니다: {', '.join(missing)}")
    metadata = dict(job.job_metadata or {})
    metadata[fineplay_periods.META_KEY] = cards
    update_job(db, job_id, job_metadata=metadata)
    return {"periods": cards}


# ── 태깅 임시저장(2026-12-15) ──────────────────────────────────────────────
# 01:47 사고: 로그인 확인 한 번 실패로 화면이 내려가며 '클립 생성' 전 태그 22개가 사라졌다.
# 웹이 태그가 바뀔 때마다(몇 초 모아서) 여기에 저장하고, 작업을 다시 열면 불러온다.
TAG_DRAFT_MAX_BYTES = 512 * 1024


def _tag_draft_view(draft: "HighlightTagDraft | None") -> dict:
    if draft is None:
        return {"draft": None, "revision": 0}
    return {
        "draft": draft.payload,
        "revision": draft.revision,
        "updatedAt": draft.updated_at.isoformat() + "Z" if draft.updated_at else None,
        "updatedBy": {"id": draft.updated_by_id, "name": draft.updated_by_name},
    }


def _fineplay_job_or_404(db: Session, job_id: str) -> HighlightJob:
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    return job


@app.get("/api/highlight/fineplay-jobs/{job_id}/tag-draft")
def get_fineplay_tag_draft(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """이 작업의 태깅 임시저장. 없으면 draft=null, revision=0."""
    _fineplay_job_or_404(db, job_id)
    return _tag_draft_view(db.get(HighlightTagDraft, job_id))


@app.put("/api/highlight/fineplay-jobs/{job_id}/tag-draft")
def put_fineplay_tag_draft(
    job_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """태깅 임시저장 통째 저장 — body = {draft: {...}, baseRevision: n}.

    baseRevision 이 지금 저장본과 다르면(다른 창·사람이 먼저 저장) 409 와 함께 지금 저장본을 돌려준다.
    force=true 면 그대로 덮어쓴다(화면에서 '내 것으로 덮어쓰기'를 고른 경우).
    """
    _fineplay_job_or_404(db, job_id)
    payload = body.get("draft")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="draft 는 객체여야 합니다.")
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > TAG_DRAFT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="임시저장 내용이 너무 큽니다.")
    try:
        base = int(body.get("baseRevision") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="baseRevision 은 숫자여야 합니다.")
    draft = db.query(HighlightTagDraft).filter(HighlightTagDraft.job_id == job_id).with_for_update().first()
    current = draft.revision if draft else 0
    if base != current and not body.get("force"):
        raise HTTPException(status_code=409, detail={"message": "다른 창에서 먼저 저장했습니다.", **_tag_draft_view(draft)})
    if draft is None:
        draft = HighlightTagDraft(job_id=job_id, payload=payload, revision=1)
        db.add(draft)
    else:
        draft.payload = payload
        draft.revision = current + 1
        draft.updated_at = datetime.utcnow()
    draft.updated_by_id = getattr(user, "id", None)
    draft.updated_by_name = getattr(user, "name", None)
    db.commit()
    db.refresh(draft)
    return _tag_draft_view(draft)


@app.delete("/api/highlight/fineplay-jobs/{job_id}/tag-draft")
def delete_fineplay_tag_draft(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """클립 생성이 끝나 태그가 클립이 됐을 때 웹이 지운다."""
    _fineplay_job_or_404(db, job_id)
    draft = db.get(HighlightTagDraft, job_id)
    if draft is not None:
        db.delete(draft)
        db.commit()
    return {"ok": True}


@app.get("/api/highlight/fineplay-jobs/{job_id}/existing-clips")
def fineplay_existing_clips(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """신청 태깅 '클립 추가' 모드용 — 이 신청에 이미 만든 클립(잠금 표시)과 지운 클립 구간.

    clips: DB 행 기준(키·영상·구간·팀·골·액션 수). 화면은 이걸 잠긴 태그로 깔고 새 태그만 보낸다.
    deletedSegments: 메타에는 있는데 행이 없는 구간(클립 검수에서 지운 것). 다시 넣으면 **새 키**다.
    nextKey: 다음 추가 클립이 받을 첫 키(S3 확인 전 추정 — 실제 배정은 생성 요청 때).
    """
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    metadata = dict(job.job_metadata or {})
    rows = (db.query(HighlightClip).filter(HighlightClip.job_id == job_id)
            .order_by(HighlightClip.order_index).all())
    matched, orphans = _fineplay_entry_spans(metadata, rows)
    counts = {
        cid: n for cid, n in db.query(HighlightClipAction.clip_id, func.count(HighlightClipAction.id))
        .filter(HighlightClipAction.clip_id.in_([r.id for r in rows] or [""]))
        .group_by(HighlightClipAction.clip_id).all()
    }
    _order, default_video = _fineplay_video_order(metadata)
    appended = set(metadata.get(fineplay_append.APPENDED_KEYS_META) or [])
    clips = []
    for r in rows:
        e = matched.get(r.id) or {}
        clips.append({
            "key": r.id,
            "orderIndex": r.order_index,
            "sourceVideoId": r.source_video_id or default_video,
            "start": r.start_sec,
            "end": r.end_sec,
            "team": r.team_side,
            "isGoal": bool(r.is_goal),
            "mainAction": r.main_action,
            "title": r.title,
            "actionCount": int(counts.get(r.id, 0)),
            "appended": r.id in appended,
            # 점수판 이어 세기용 — 화면이 새 태그의 점수를 앞 클립 점수에서 잇는다.
            "scoreBefore": e.get("scoreBefore"),
            "scoreAfter": e.get("scoreAfter"),
        })
    # 옛 생성은 clipId 없이 (영상 순서, 시작) 정렬 자리 번호를 키로 썼다 — 지운 클립의 옛 키를 되짚는다
    # (표시용. 다시 넣으면 어차피 새 키다).
    video_order, _dv = _fineplay_video_order(metadata)
    rid_text = str(((metadata.get("manifest") or {}).get("analysisRequestId")) or "")

    def _pos_key(e: dict) -> tuple[int, float]:
        try:
            return (video_order.get(str(e.get("sourceVideoId") or default_video), 0), float(e.get("start") or 0))
        except (TypeError, ValueError):
            return (0, 0.0)

    positional = sorted(
        [e for e in (metadata.get("clips") or []) if isinstance(e, dict) and not e.get("clipId")],
        key=_pos_key)
    former = {id(e): f"fpc-{rid_text}-{i + 1:03d}" for i, e in enumerate(positional)} if rid_text else {}
    deleted = []
    for e in orphans:
        try:
            start, end = float(e.get("start")), float(e.get("end"))
        except (TypeError, ValueError):
            continue
        if not end > start:
            continue
        deleted.append({
            "sourceVideoId": e.get("sourceVideoId") or default_video,
            "start": start,
            "end": end,
            "team": e.get("team"),
            "isGoal": bool(e.get("isGoal")),
            "formerKey": e.get("clipId") or former.get(id(e)),
        })
    rid = None
    try:
        rid = fineplay_parse_manifest(metadata.get("manifest") or {}).analysis_request_id
    except Exception:  # noqa: BLE001
        rid = None
    next_key = None
    if rid is not None:
        db_keys = [k for (k,) in db.query(HighlightClip.id).filter(HighlightClip.id.like(f"fpc-{rid}-%")).all()]
        used = fineplay_append.used_clip_numbers(rid, metadata, db_keys)
        next_key = fineplay_append.assign_new_keys(rid, 1, used)[0]
    return {
        "clips": clips,
        "deletedSegments": deleted,
        "nextKey": next_key,
        # 추가 클립은 기존 클립과 같은 점수판·로고 설정으로 그린다(화면 설정은 쓰지 않는다).
        "overlay": {
            "scoreboard": bool((metadata.get("scoreboard") or {}).get("enabled")),
            "watermark": bool((metadata.get("watermark") or {}).get("enabled")),
        },
    }


def _queue_fineplay_append(db: Session, job: HighlightJob, body: dict) -> dict:
    """클립 추가 모드 생성 요청 — 새 구간에 새 키를 매기고 렌더 대기열에 넣는다.

    - body.clips 는 **새 구간만**. 기존 클립 구간과 똑같은 구간은 거절한다(화면 실수로 잠긴 태그가
      딸려 오면 같은 장면이 두 번 나간다).
    - 키: 이 신청에서 쓴 번호 최댓값 + 1 부터(fineplay_append.used_clip_numbers). S3 에 이미
      같은 키 영상이 있으면 그 번호는 건너뛴다 — 기존 S3 객체를 덮어쓰지 않는다.
    - 점수판·로고·FPA 연결은 건드리지 않는다 — 기존 클립과 같은 설정으로 그리고, our_side·라벨이
      바뀌어 기존 클립 전송 내용이 달라지는 일을 막는다.
    """
    from .highlight_render_queue import enqueue
    from .fineplay_models import output_key as fineplay_output_key

    metadata = dict(job.job_metadata or {})
    rows = db.query(HighlightClip).filter(HighlightClip.job_id == job.id).all()
    if not rows:
        raise HTTPException(status_code=409, detail="이미 만든 클립이 없습니다 — 클립 추가가 아니라 일반 생성으로 만드세요.")
    try:
        manifest = fineplay_parse_manifest(metadata.get("manifest") or {})
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=409, detail=f"매니페스트를 읽을 수 없습니다: {exc}")
    rid = manifest.analysis_request_id
    if rid in (None, ""):
        raise HTTPException(status_code=409, detail="신청 번호가 없어 클립 키를 만들 수 없습니다.")
    default_video = manifest.primary_video.video_id if manifest.primary_video else ""

    new_entries: list[dict] = []
    for c in body.get("clips") or []:
        entry = _fineplay_clip_entry({**c, "clipId": None}, {})
        if entry is not None:
            new_entries.append(entry)
    if not new_entries:
        raise HTTPException(status_code=400, detail="추가할 구간(end > start)이 없습니다.")

    existing_spans = {
        fineplay_append.span_key(r.source_video_id or default_video, r.start_sec, r.end_sec) for r in rows
    }
    for e in new_entries:
        if fineplay_append.span_key(e.get("sourceVideoId") or default_video, e["start"], e["end"]) in existing_spans:
            raise HTTPException(status_code=409, detail=(
                f"이미 있는 클립과 같은 구간입니다({e['start']}~{e['end']}초) — 기존 클립은 다시 만들지 않습니다."))

    db_keys = [k for (k,) in db.query(HighlightClip.id).filter(HighlightClip.id.like(f"fpc-{rid}-%")).all()]
    used = fineplay_append.used_clip_numbers(rid, metadata, db_keys)
    storage = highlight_default_storage()
    exists = None
    if storage.configured:
        def exists(key: str) -> bool:
            # 가로 영상 키만 본다 — 썸네일·세로는 같은 번호로 함께 올라간다.
            return storage.exists(fineplay_output_key(manifest.team_id, rid, key, "horizontal"))
    # 새 키도 시간 순으로 매긴다(019 가 가장 앞 장면) — 사람이 키만 보고도 순서를 짐작하게.
    video_order = {v.video_id: i for i, v in enumerate(manifest.videos)}
    new_entries.sort(key=lambda e: (video_order.get(str(e.get("sourceVideoId") or default_video), 0), e["start"]))
    try:
        keys = fineplay_append.assign_new_keys(rid, len(new_entries), used, exists)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    for e, key in zip(new_entries, keys):
        e["clipId"] = key
        e["appended"] = True

    metadata["clips"] = [e for e in (metadata.get("clips") or []) if isinstance(e, dict)] + new_entries
    metadata["produce_mode"] = "append"
    metadata[fineplay_append.APPEND_PENDING_META] = keys
    metadata[fineplay_append.KEY_HIGH_WATER_META] = max(
        [fineplay_append.clip_key_number(k, rid) or 0 for k in keys] + [max(used, default=0)])
    # 추가 생성은 자동 전송하지 않는다 — 새 클립만 담긴 payload 를 보내면 FinePlay 가 기존 클립을 지운다.
    metadata["send_on_produce"] = False
    job.job_metadata = metadata
    queued = enqueue(db, job.id, "fineplay")
    return {"job_id": job.id, "status": "render_queued", "mode": "append",
            "clips": len(new_entries), "clip_keys": keys, "render_queue": queued}


@app.post("/api/highlight/fineplay-jobs/{job_id}/produce")
def produce_fineplay_job(
    job_id: str,
    background_tasks: BackgroundTasks,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """태깅된 구간으로 클립 렌더+S3 업로드+결과 콜백을 시작한다.

    body: {clips: [{start, end, mainAction?, makeVertical?}],
           fpaMatchId?, fpaOurSide?}
    fpaMatchId 를 주면 그 FPA 매치의 dual 씬을 클립에 순서 매칭해 분석 필드를
    채운다. 빈 문자열이면 연결 해제, 키 자체가 없으면 기존 연결 유지(편집룸).
    """
    from .highlight_render_queue import active_task, describe, enqueue, lock_job
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "fineplay":
        raise HTTPException(status_code=404, detail="FinePlay 작업이 아닙니다.")
    if (job.job_metadata or {}).get("source_deleted"):
        raise HTTPException(status_code=409, detail="원본이 삭제된 작업이라 클립을 다시 만들 수 없습니다.")

    # 편집룸 재편집은 team 을 안 보낼 수 있다 — 같은 clipId 의 기존 태깅 팀을 승계.
    job = lock_job(db, job_id)
    existing = active_task(db, job_id)
    if existing:
        return {"job_id": job_id, "status": job.status, "render_queue": describe(db, existing)}

    if body.get("append"):
        # 클립 추가 모드 — 기존 클립·액션·S3 는 그대로, 새 구간만 새 키로 만든다(fineplay_append).
        return _queue_fineplay_append(db, job, body)

    prev_teams: dict[str, str] = {}
    for pc in (job.job_metadata or {}).get("clips") or []:
        if pc.get("clipId") and pc.get("team"):
            prev_teams[str(pc["clipId"])] = str(pc["team"])

    clips: list[dict] = []
    for c in body.get("clips") or []:
        entry = _fineplay_clip_entry(c, prev_teams)
        if entry is not None:
            clips.append(entry)
    if not clips:
        raise HTTPException(status_code=400, detail="유효한 구간(end > start)이 없습니다.")

    metadata = dict(job.job_metadata or {})
    metadata["clips"] = clips
    # 구간 카드(H-2) — 키를 다시 매기므로 카드도 이번 요청에 실린 것으로 통째로 바꾼다(워커가 키를 붙인다).
    metadata[fineplay_periods.FROM_ENTRIES_META] = True
    # 처음부터 다시 만드는 일반 생성 — 앞선 '클립 추가' 흔적은 걷는다(키를 다시 순번으로 매긴다).
    # 쓴 번호 최댓값(KEY_HIGH_WATER_META)은 남긴다 — 다음 추가에서 옛 번호를 되쓰지 않게.
    metadata.pop("produce_mode", None)
    metadata.pop(fineplay_append.APPEND_PENDING_META, None)
    metadata.pop(fineplay_append.APPENDED_KEYS_META, None)
    # 자동 전송 없음 — sendCallback=true 일 때만 produce 후 콜백. 기본은 생성만(클립 결과 탭에서 명시 전송).
    metadata["send_on_produce"] = bool(body.get("sendCallback"))

    # ── 클립에 새길 오버레이 ─────────────────────────────────────────────
    # 수동 하이라이트와 같은 설정 모양이라, 두 흐름이 같은 그림을 같은 자리에 그린다.
    def _pct(source: dict, key: str, fallback: float, lo: float, hi: float) -> float:
        try:
            return max(lo, min(hi, float(source.get(key))))
        except (TypeError, ValueError):
            return fallback

    def _hex_color(value, fallback: str) -> str:
        text = str(value or "").strip()
        return text if re.fullmatch(r"#[0-9A-Fa-f]{6}", text) else fallback

    def _board_px(source: dict, key: str) -> float | None:
        """사람이 끌어 적어 넣은 픽셀 좌표. 안 적었으면 None — 그때는 비율을 쓴다."""
        raw = source.get(key)
        if raw is None or raw == "":
            return None
        try:
            return max(0.0, min(20000.0, float(raw)))
        except (TypeError, ValueError):
            return None

    board = body.get("scoreboard") if isinstance(body.get("scoreboard"), dict) else None
    if board and board.get("enabled"):
        metadata["scoreboard"] = {
            "enabled": True,
            "home_name": str(board.get("home_name") or "").strip()[:20],
            "away_name": str(board.get("away_name") or "").strip()[:20],
            "home_color": _hex_color(board.get("home_color"), "#FF7400"),
            "away_color": _hex_color(board.get("away_color"), "#0000FF"),
            # 수동 태깅과 같은 기본형 점수판 기본값(29% · 픽셀 95,60).
            "size_pct": _pct(board, "size_pct", 29.0, 10.0, 60.0),
            "pos_x": _pct(board, "pos_x", 2.18, 0.0, 100.0),
            "pos_y": _pct(board, "pos_y", 4.42, 0.0, 100.0),
            # 픽셀 좌표가 비율보다 우선. 안 적혔으면 None 이라 비율로 떨어진다.
            "pos_px_x": _board_px(board, "pos_px_x"),
            "pos_px_y": _board_px(board, "pos_px_y"),
        }
    else:
        metadata.pop("scoreboard", None)

    mark = body.get("watermark") if isinstance(body.get("watermark"), dict) else None
    if mark and mark.get("enabled"):
        metadata["watermark"] = {
            "enabled": True,
            "size_pct": _pct(mark, "size_pct", 5.0, 1.0, 25.0),
            "opacity": _pct(mark, "opacity", 0.55, 0.05, 1.0),
            "pos_x": _pct(mark, "pos_x", 100.0, 0.0, 100.0),
            "pos_y": _pct(mark, "pos_y", 0.0, 0.0, 100.0),
        }
    else:
        metadata.pop("watermark", None)

    if "fpaMatchId" in body:
        raw_fpa_id = str(body.get("fpaMatchId") or "").strip()
        if not raw_fpa_id:
            metadata.pop("fpa_link", None)
        else:
            try:
                fpa_uuid = UUID(raw_fpa_id)
            except ValueError:
                raise HTTPException(status_code=400, detail="fpaMatchId 는 UUID 형식이어야 합니다.")
            # 저장 로그가 아직 없어도 링크는 허용 — FPA 를 나중에 찍고 재전송하는
            # 흐름을 막지 않는다. 렌더 시점에 없으면 fpa_enrich_status 에만 기록된다.
            our_side = str(body.get("fpaOurSide") or "home").strip().lower()
            if our_side not in ("home", "away"):
                raise HTTPException(status_code=400, detail="fpaOurSide 는 home 또는 away 여야 합니다.")
            metadata["fpa_link"] = {"match_id": str(fpa_uuid), "our_side": our_side}

    job.job_metadata = metadata
    queued = enqueue(db, job_id, "fineplay")
    return {"job_id": job_id, "status": "render_queued", "clips": len(clips), "render_queue": queued}


# ---------------------------------------------------------------------------
# 클립 결과 (match–clip–action 열람/편집): 매치 리스트 → 클립 리스트 → 클립 상세
# dual 팝업이 씬을 클립에 직접 귀속시키고, 콜백은 수동 재전송 버튼으로 보낸다.
# ---------------------------------------------------------------------------

def _serialize_clip_action(row: HighlightClipAction) -> dict:
    # user_id 컬럼이 생기기 전에 저장된 액션은 NULL 이다 — playerId 가 숫자면
    # 실계정 id 이므로 그대로 되살린다(재전송 페이로드 에코 복구).
    user_id = row.user_id
    if user_id is None and str(row.player_id or "").isdigit():
        user_id = int(row.player_id)
    # 결과 태그를 액션 이름에 반영한다 — 승격 규칙이 생기기 전에 저장된 행은
    # 골도 "Shot" 으로 남아 있어서, 재전송하면 다시 "슈팅" 으로 뭉개져 나간다.
    # tags 는 extra 에 그대로 있으므로 마이그레이션 없이 읽는 쪽에서 되살린다.
    action_name = fineplay_canonical_action_name(
        row.action_name, (row.extra or {}).get("tags")
    )
    return {
        "id": row.id,
        "seq": row.seq,
        "action": action_name,
        # 집계용 상위 층 — 골도 슈팅으로, 어시스트도 패스로 세지게 한다.
        # 승격된 이름이 아니라 **저장된 원본** 에서 구한다 — "Assist" 하나로는 패스였는지
        # 크로스였는지 되짚을 수 없다(fineplay_fpa._ACTION_BASE 주석).
        "baseAction": fineplay_base_action_name(row.action_name),
        "actionLabel": fineplay_action_label(action_name),
        "teamSide": row.team_side,
        "jersey": row.jersey,
        "playerId": row.player_id,
        "playerName": row.player_name,
        # 계약 §5-2 에코 — 이게 빠지면 앱 "내 액션" 필터가 클립을 못 찾는다.
        "userId": user_id,
        "xg": row.xg,
        "xgot": row.xgot,
        # 슛 기회 창출량 — 어시스트 채점 근거. 재전송 경로에서도 살아야 한다.
        "receptionXg": row.reception_xg,
        "packing": row.packing,
        # 등번호 식별 불확실 표시 — extra 에 저장돼 있으므로 재전송 때도 최상위로 되살린다.
        **({"needsCheck": True} if (row.extra or {}).get("needsCheck") else {}),
        "epv": row.epv,
        "pc": row.pc,
        "startOffset": row.start_offset,
        "endOffset": row.end_offset,
        "extra": row.extra,
    }


def _fineplay_lineup_sides(job: HighlightJob | None) -> dict[str, dict]:
    """잡의 신청 라인업을 팀 사이드별로 정리한다 — 태깅 화면 등번호 검증용.

    클레임 잡은 매니페스트 라인업(fpa_link.our_side 쪽), 사전 작업 잡은
    연결된 신청의 links.{side}.lineup. 라인업 없는 사이드는 빠진다(경고 비활성).
    """
    sides: dict[str, dict] = {}
    metadata = (job.job_metadata if job else None) or {}

    def _players(lineup: Any) -> list[dict]:
        players = []
        for entry in lineup or []:
            if not isinstance(entry, dict):
                continue
            jersey = str(entry.get("jerseyNumber") or "").strip()
            if not jersey:
                continue
            player = {
                "jersey": jersey,
                "name": str(entry.get("name") or "").strip(),
                "isSubstitute": bool(entry.get("isSubstitute")),
                # 앱 FormationSlot.id — 'gk' | 'player_{라인}_{순번}' | 'c{행}_{열}'(커스텀) | 'SUB'.
                # 화면이 이걸로 before 프레임에 라인업을 포메이션대로 미리 배치한다
                # (영상만 보고 등번호를 찾는 게 dual 태깅에서 제일 오래 걸리는 일이라서).
                "positionSlot": str(entry.get("positionSlot") or "").strip(),
            }
            # 기록지에서 온 확인거리 — 조끼 번호를 쓴 선수(원 등번호 동봉)와
            # 포지션 칸이 비어 자리를 유추한 선수. 명단 탭이 표시해 태거가 대조한다.
            if entry.get("bib"):
                player["bib"] = True
                if entry.get("rosterNumber"):
                    player["rosterNumber"] = str(entry["rosterNumber"]).strip()
            if entry.get("bibAmbiguous"):
                player["bibAmbiguous"] = True
            if entry.get("positionInferred"):
                player["positionInferred"] = True
            # '팀원 N'(101~) — 번호를 몰라 FPC 가 붙인 임시 번호. 화면이 점·명단에 '임시'로 표시한다(연결성/32 D5).
            if entry.get("memberFill"):
                player["memberFill"] = True
            # 번호 없는 회원(201~) — 누군지 아는 사람. 화면이 '번호 없음'으로 표시하고 번호 지정은 열지 않는다.
            if entry.get("numberFill"):
                player["numberFill"] = True
            players.append(player)
        return players

    manifest = metadata.get("manifest") or {}
    our_side = str((metadata.get("fpa_link") or {}).get("our_side") or "home").strip().lower()
    manifest_players = _players(manifest.get("lineup"))
    if manifest_players:
        sides[our_side] = {
            "team_name": str((manifest.get("team") or {}).get("teamName") or ""),
            # 포메이션 키('4-3-3', '5-3-2 윙백형' …). 매니페스트에 없으면 빈 문자열이고,
            # 화면이 슬롯 id 집합에서 라인 구성을 역산한다(변형 접미사만 못 살린다).
            "formation": str(manifest.get("formation") or "").strip(),
            "players": manifest_players,
        }
    # 라커룸 자체전 — 반대편 명단은 매니페스트 B팀 라인업(신청 연결이 따로 있으면 그쪽이 덮는다)
    scrimmage_b = _players(fineplay_scrimmage_opponent_lineup(manifest))
    if scrimmage_b:
        opposite = "away" if our_side == "home" else "home"
        sides[opposite] = {
            "team_name": str((manifest.get("opponent") or {}).get("name") or ""),
            "formation": str(manifest.get("opponentFormation") or "").strip(),
            "players": scrimmage_b,
        }
    for side, link in (metadata.get("links") or {}).items():
        if side not in ("home", "away") or not isinstance(link, dict):
            continue
        players = _players(link.get("lineup"))
        if players:
            sides[side] = {
                "team_name": str(link.get("team_name") or ""),
                "formation": str(link.get("formation") or "").strip(),
                "players": players,
            }
    return sides


def _clip_job_context(db: Session, clip: HighlightClip) -> tuple[HighlightJob | None, str, dict[str, str], list[dict]]:
    """클립이 속한 잡에서 (job, our_side, 팀 라벨, 라인업)을 뽑는다."""
    job = db.get(HighlightJob, clip.job_id)
    metadata = (job.job_metadata if job else None) or {}
    fpa_link = metadata.get("fpa_link") or {}
    our_side = str(fpa_link.get("our_side") or "home").strip().lower()
    manifest = metadata.get("manifest") or {}
    lineup = list(manifest.get("lineup") or [])

    labels: dict[str, str] = {}
    saved = None
    if fpa_link.get("match_id"):
        try:
            saved = db.get(FpaSavedLog, UUID(str(fpa_link["match_id"])))
        except (ValueError, TypeError):
            saved = None
    if saved is not None and (saved.teamid_h or saved.teamid_a):
        labels = {"home": saved.teamid_h or "", "away": saved.teamid_a or ""}
    elif job is not None and job.mode == "manual":
        scoreboard = metadata.get("scoreboard") or {}
        labels = {"home": str(scoreboard.get("home_name") or "홈"),
                  "away": str(scoreboard.get("away_name") or "원정")}
    else:
        team_name = str((manifest.get("team") or {}).get("teamName") or "")
        opp_name = str((manifest.get("opponent") or {}).get("name") or "")
        opposite = "away" if our_side == "home" else "home"
        labels = {our_side: team_name, opposite: opp_name}
    return job, our_side, labels, lineup


def _clip_team_routes(job: HighlightJob | None) -> bool:
    """클립 팀(홈/어웨이)이 클립을 받는 팀을 가르는 잡인가.

    사전 작업(사이드별로 나눠 보냄)·자체전(A·B 묶음)·대회는 그렇다 — 틀리면 반대 팀에게 간다.
    일반 신청은 클립이 전부 신청한 팀에게 가고, 클립 팀은 앱에서 우리 팀 장면/상대 팀 장면만
    가른다(최상위 highlightTeam). 어느 쪽인지 모르는 잡(수동 작업 등)은 True — 예전 경고를 유지한다.
    """
    if job is None:
        return True
    metadata = dict(job.job_metadata or {})
    if metadata.get("standalone"):
        return True
    if fineplay_scrimmage.bundle_sides(metadata) is not None:
        return True
    if (metadata.get("manifest") or {}).get("competition"):
        return True
    return not (job.mode == "fineplay" and metadata.get("analysis_request_id"))


@app.get("/api/highlight/clip-results/matches")
def clip_result_matches(
    include_archived: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """클립이 추출된 매치 목록 (최신순).

    아카이브된 잡은 기본으로 빠진다 — '아카이브' 룸에서 관리하고, 해제하면 다시 돌아온다.
    아카이브 룸의 '열어서 수정' 딥링크는 include_archived=1 로 불러 계속 열 수 있다.
    """
    clips = db.query(HighlightClip).all()
    groups: dict[str, dict] = {}
    for c in clips:
        key = str(c.match_id) if c.match_id else f"job:{c.job_id}"
        g = groups.setdefault(key, {
            "match_id": str(c.match_id) if c.match_id else None,
            "job_id": c.job_id,
            "clip_count": 0,
            "updated_at": c.updated_at,
            "clip_kinds": [],
        })
        g["clip_count"] += 1
        g["clip_kinds"].append((c.team_side, c.is_goal))
        if c.updated_at and (g["updated_at"] is None or c.updated_at > g["updated_at"]):
            g["updated_at"] = c.updated_at

    out = []
    for g in groups.values():
        name = None
        home = away = ""
        if g["match_id"]:
            match_obj = db.get(Match, UUID(g["match_id"]))
            if match_obj:
                name = match_obj.name
                meta = match_obj.metadata_json or {}
                home = str(meta.get("home_team") or "")
                away = str(meta.get("away_team") or "")
        job = db.get(HighlightJob, g["job_id"])
        metadata = (job.job_metadata if job else None) or {}
        archived = bool(metadata.get("clip_archived"))
        if archived and not include_archived:
            continue
        scrimmage = fineplay_scrimmage.view(metadata)
        if scrimmage is not None:
            # 묶음별 클립 수 — 전송과 같은 규칙(bundle_roles)으로 센다. 보내기 전에도 목록에 보인다.
            for letter, bundle in scrimmage.items():
                roles = [(fineplay_scrimmage.bundle_roles(metadata, side, goal) or {}).get(letter)
                         for side, goal in g["clip_kinds"]]
                bundle["clip_count"] = roles.count("own")
                bundle["display_count"] = roles.count("display")
        out.append({
            "match_id": g["match_id"],
            "job_id": g["job_id"],
            # 산출 지시 — basic 매치는 채점 열·xFP 배지를 숨기고 전송도 영상만 나간다.
            "plan": fineplay_resolve_plan(metadata),
            "name": name or metadata.get("display_name") or (job.original_filename if job else None) or g["job_id"],
            "source_mode": job.mode if job else None,
            "home_team": home or str((metadata.get("scoreboard") or {}).get("home_name") or ""),
            "away_team": away or str((metadata.get("scoreboard") or {}).get("away_name") or ""),
            "clip_count": g["clip_count"],
            "callback_status": metadata.get("callback_status"),
            # 자체전이면 A팀·B팀 묶음별 전송 상태·클립 수(ADR-X-0010). 아니면 None.
            "scrimmage": scrimmage,
            # 클립 팀 변경 확인 문구용 — 클립 팀이 받는 팀을 가르는 잡인가(_clip_team_routes).
            "clip_team_routes": _clip_team_routes(job),
            # 대회 인입은 뒤에서 도는 작업이라, 화면이 이 값을 보고 끝난 것을 안다.
            "competition_callback_status": metadata.get("competition_callback_status"),
            # 어디까지 갔는지. 서버에 남는 값이라 탭을 옮겼다 와도 그대로 보인다.
            "competition_progress": metadata.get("competition_progress"),
            # 기록지에서 읽은 머리글 — 전송 화면이 대회·라운드·날짜·장소를 미리 채운다.
            # 머리글을 남기기 전에 올라간 작업은 경기 번호밖에 없다 — 거기서 등급·라운드는
            # 되살린다. 다시 올리라고 하면 그때 손본 라인업까지 덮어쓰게 된다.
            "record_sheet": (record_sheet.fill_missing(metadata["record_sheet"])
                             if metadata.get("record_sheet") else None),
            "analysis_request_id": metadata.get("analysis_request_id"),
            "archived": archived,
            "archived_at": metadata.get("clip_archived_at"),
            "work_done": _fineplay_work_done(metadata),
            "work_done_at": metadata.get("work_done_at"),
            "updated_at": g["updated_at"].isoformat() if g["updated_at"] else None,
        })
    out.sort(key=lambda r: r["updated_at"] or "", reverse=True)
    return out


@app.patch("/api/highlight/clip-results/{job_id}/name")
def rename_clip_result(
    job_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """클립 결과 목록에 뜨는 제목을 바꾼다.

    목록의 제목은 Match.name → job display_name → job_id 순으로 정해진다.
    Match.name 이 우선이라 display_name 만 고치면 화면이 그대로여서, 둘 다 갱신한다.
    잡 기준으로 받는 이유: 매치가 아직 없는 결과(match_id=None)도 있기 때문.
    """
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="이름을 입력하세요.")
    if len(name) > 200:
        raise HTTPException(status_code=400, detail="이름이 너무 깁니다 (200자 이내).")

    job = db.query(HighlightJob).filter_by(id=job_id).with_for_update().one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")

    metadata = dict(job.job_metadata or {})
    before = metadata.get("display_name")
    metadata["display_name"] = name
    job.job_metadata = metadata

    # 이 잡에서 나온 클립이 매치에 묶여 있으면 그 이름도 함께 바꾼다.
    match_ids = {
        c.match_id
        for c in db.query(HighlightClip).filter(HighlightClip.job_id == job_id).all()
        if c.match_id
    }
    renamed_matches: list[str] = []
    for mid in match_ids:
        match_obj = db.get(Match, mid)
        if match_obj:
            match_obj.name = name
            renamed_matches.append(str(mid))

    _audit(
        db, "CLIP_RESULT_RENAME", "highlight_job",
        actor=user, target_id=job_id,
        match_id=next(iter(match_ids), None),
        details={"before": before, "after": name, "matches": renamed_matches},
    )
    db.commit()
    return {"job_id": job_id, "name": name, "matches": renamed_matches}


@app.patch("/api/highlight/clip-results/clips/{clip_id}/title")
def clip_result_set_title(
    clip_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """클립 제목 오버라이드 — 앱 카드에 뜰 제목을 운영자가 직접 정한다.

    비우면(빈 문자열/null) 해제되고 FPA 대표 액션에서 만든 자동 제목으로 돌아간다.
    값이 있을 때만 전송 페이로드의 제목 자리를 덮으므로, 손대지 않은 클립은
    지금과 완전히 같게 나간다.

    저장만 하고 전송하지 않는다 — 반영하려면 클립 결과에서 전송하면 된다
    (clipKey 가 멱등키라 재전송하면 제목만 바뀐 채로 덮어써진다).
    """
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")

    raw = body.get("title")
    title = str(raw or "").strip() or None
    if title and len(title) > 60:
        raise HTTPException(status_code=400, detail="제목이 너무 깁니다 (60자 이내).")

    before = clip.title
    clip.title = title
    _audit(
        db, "CLIP_TITLE_SET", "highlight_clip",
        actor=user, target_id=clip_id,
        match_id=clip.match_id,
        details={"before": before, "after": title},
    )
    db.commit()
    return {"clip_id": clip_id, "title": title, "auto_title": clip.main_action}


def _clips_for_bundle(
    db: Session, clips: list[HighlightClip], side: str | None,
) -> list[tuple[HighlightClip, str | None]]:
    """side("A"|"B")를 주면 자체전 그 묶음에 실제로 나가는 클립만, 역할("own"|"display")과 함께.

    역할은 전송과 같은 fineplay_scrimmage.bundle_roles(clip_role) 에서 나온다 — 화면에서 따로 거르지
    않는다. side 를 안 주면 전부(역할 None) — 일반 경기·사전 작업 응답은 그대로다.
    자체전이 아닌데 side 를 주거나 모르는 값이면 400.
    """
    if side in (None, ""):
        return [(c, None) for c in clips]
    job = db.get(HighlightJob, clips[0].job_id) if clips else None
    metadata = dict((job.job_metadata if job else None) or {})
    letters = _scrimmage_letters(metadata, side)
    if not clips:
        return []
    letter = (letters or ("",))[0]
    out = []
    for c in clips:
        role = (fineplay_scrimmage.bundle_roles(metadata, c.team_side, c.is_goal) or {}).get(letter)
        if role is not None:
            out.append((c, role))
    return out


def _appended_clip_keys(db: Session, clips: list[HighlightClip]) -> set[str]:
    """클립들이 속한 잡 메타에서 '클립 추가' 로 넣은 키를 모은다(스키마 변경 없이 메타에 둔다)."""
    job_ids = {c.job_id for c in clips}
    if not job_ids:
        return set()
    keys: set[str] = set()
    for job in db.query(HighlightJob).filter(HighlightJob.id.in_(list(job_ids))).all():
        keys.update(str(k) for k in ((job.job_metadata or {}).get(fineplay_append.APPENDED_KEYS_META) or []))
    return keys


@app.get("/api/highlight/clip-results/matches/{match_id}/clips")
def clip_result_clips(
    match_id: UUID,
    side: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """매치의 클립 리스트 (순서대로, 홈/어웨이 귀속 포함).

    side=A|B(자체전만): 그 묶음에 나가는 클립만 — 각 클립에 scrimmage_role("own" 이 팀 클립 |
    "display" 상대 골, 보기용)·is_goal 을 싣는다(ADR-X-0010).
    """
    clips = (
        db.query(HighlightClip)
        .filter(HighlightClip.match_id == match_id)
        .order_by(HighlightClip.order_index)
        .all()
    )
    storage = highlight_default_storage()
    appended = _appended_clip_keys(db, clips)
    settings_labels: dict[str, list[str]] = {}
    for job_id in {c.job_id for c in clips}:
        owner = db.get(HighlightJob, job_id)
        settings_labels.update(scene_settings.labels_by_clip(scene_settings.points_of(owner.job_metadata if owner else None)))
    out = []
    for c, role in _clips_for_bundle(db, clips, side):
        action_count = db.query(HighlightClipAction).filter(HighlightClipAction.clip_id == c.id).count()
        item = {
            "id": c.id,
            "order_index": c.order_index,
            "team_side": c.team_side,
            "start_sec": c.start_sec,
            "end_sec": c.end_sec,
            "duration_seconds": c.duration_seconds,
            "main_action": c.main_action,
            # 운영자 지정 제목(오버라이드). null 이면 자동 제목이 나간다.
            "title": c.title,
            "action_count": action_count,
            # 신청 태깅 '클립 추가' 로 나중에 넣은 클립 — 화면이 '액션 입력 필요' 를 띄운다.
            "appended": c.id in appended,
            # 씬모션 편집 설정이 '이 클립부터' 바뀌는 곳 — 목록에 작게 표시한다(scene_settings).
            "settings_changes": settings_labels.get(c.id, []),
        }
        if role is not None:
            item["scrimmage_role"] = role
            item["is_goal"] = bool(c.is_goal)
        if storage.configured and c.thumbnail_s3_key:
            item["thumbnail_url"] = storage.presigned_get(c.thumbnail_s3_key, expires=3600)
        out.append(item)
    return {"clips": out}


@app.get("/api/highlight/clip-results/jobs/{job_id}/clips")
def clip_result_job_clips(
    job_id: str,
    side: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """Job-scoped results, including manual work without a live Match. side=A|B 는 위와 같다."""
    job = db.get(HighlightJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    clips = db.query(HighlightClip).filter_by(job_id=job_id).order_by(HighlightClip.order_index).all()
    if side not in (None, "") and not clips:
        _scrimmage_letters(dict(job.job_metadata or {}), side)  # 자체전이 아니면 400
    appended = set((job.job_metadata or {}).get(fineplay_append.APPENDED_KEYS_META) or [])
    settings_labels = scene_settings.labels_by_clip(scene_settings.points_of(job.job_metadata))
    return {"clips": [{
        "id": clip.id, "order_index": clip.order_index, "team_side": clip.team_side,
        "start_sec": clip.start_sec, "end_sec": clip.end_sec,
        "duration_seconds": clip.duration_seconds, "main_action": clip.main_action,
        "title": clip.title,
        "action_count": db.query(HighlightClipAction).filter_by(clip_id=clip.id).count(),
        "appended": clip.id in appended,
        "settings_changes": settings_labels.get(clip.id, []),
        **({"scrimmage_role": role, "is_goal": bool(clip.is_goal)} if role is not None else {}),
    } for clip, role in _clips_for_bundle(db, clips, side)]}


@app.get("/api/highlight/clip-results/clips/{clip_id}")
def clip_result_detail(
    clip_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """클립 상세: 영상 presign + 액션 목록 + 팀 컨텍스트."""
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    job, our_side, labels, _lineup = _clip_job_context(db, clip)
    actions = (
        db.query(HighlightClipAction)
        .filter(HighlightClipAction.clip_id == clip_id)
        .order_by(HighlightClipAction.seq)
        .all()
    )
    storage = highlight_default_storage()
    duration = clip.duration_seconds or max(0.0, clip.end_sec - clip.start_sec)
    out = {
        "id": clip.id,
        "job_id": clip.job_id,
        "match_id": str(clip.match_id) if clip.match_id else None,
        "team_side": clip.team_side,
        "our_side": our_side,
        "team_labels": labels,
        # 클립 팀 변경 확인 문구용 — 클립 팀이 받는 팀을 가르는 잡인가(_clip_team_routes).
        "clip_team_routes": _clip_team_routes(job),
        # 태깅(클립 귀속 dual)의 등번호 검증용 — 사이드별 신청 라인업.
        "lineup_sides": _fineplay_lineup_sides(job),
        # dual 태깅 원본 — 팝업이 이걸 받아 찍었던 장면을 그대로 되살린다.
        # 이 컬럼이 생기기 전에 저장된 클립은 null 이라 복원할 수 없다(재태깅하면 생긴다).
        "fpa_scenes": clip.fpa_scenes,
        "start_sec": clip.start_sec,
        "end_sec": clip.end_sec,
        "duration_seconds": duration,
        "main_action": clip.main_action,
        # 운영자 지정 제목(오버라이드). null 이면 자동 제목이 나간다.
        "title": clip.title,
        "actions": fineplay_annotate_action_codes(
            [_serialize_clip_action(a) for a in actions]),
    }
    if storage.configured and clip.horizontal_s3_key:
        out["video_url"] = storage.presigned_get(clip.horizontal_s3_key, expires=21600)
    else:
        # 화면이 '왜 재생이 안 되는지' 를 말할 수 있게 — xFP 검증 링크(T6)로 들어온 검수자용.
        out["video_unavailable_reason"] = "NO_RENDERED_CLIP" if not clip.horizontal_s3_key else "STORAGE_NOT_CONFIGURED"
    if storage.configured and clip.thumbnail_s3_key:
        out["thumbnail_url"] = storage.presigned_get(clip.thumbnail_s3_key, expires=3600)
    return out


def _scene_settings_view(db: Session, clip: HighlightClip) -> dict:
    """클립 하나의 '이어 적용' 설정 — 유효값·출처·잡의 지점 목록·이 클립에 씬이 있는지·씬 기록값."""
    job = db.get(HighlightJob, clip.job_id)
    clips = (db.query(HighlightClip).filter(HighlightClip.job_id == clip.job_id)
             .order_by(HighlightClip.order_index, HighlightClip.created_at, HighlightClip.id).all())
    order = [c.id for c in clips]
    number = {c.id: c.order_index + 1 for c in clips}
    meta = (job.job_metadata if job else None) or {}
    points = scene_settings.ordered_points(scene_settings.points_of(meta), order)
    eff = scene_settings.effective(points, order, clip.id)
    recorded = clip.fpa_scenes if isinstance(clip.fpa_scenes, dict) else {}
    has_scenes = bool(recorded.get("scenes")) or db.query(HighlightClipAction).filter(
        HighlightClipAction.clip_id == clip.id).count() > 0
    return {
        "clip": {"id": clip.id, "number": number.get(clip.id)},
        "effective": eff["values"],
        "sources": eff["sources"],
        "points": [{**p, "clipNumber": number.get(p["clipId"]), "labels": scene_settings.change_labels(p)} for p in points],
        # 이미 씬을 만든 클립 — 화면은 유효값 대신 이 기록(fpa_scenes)을 쓴다(지점이 이 클립을 바꾸지 않는다).
        "has_scenes": has_scenes,
        "recorded": {k: recorded.get(k) for k in ("half", "team", "direction", "roster") if recorded.get(k) is not None},
        "roster_imported_from": list(((meta.get(scene_settings.META_KEY) or {}).get("rosterImportedFrom")) or []),
    }


def _save_scene_settings(db: Session, clip: HighlightClip, mutate, user: User | None, action: str, details: dict) -> dict:
    job = (db.query(HighlightJob).filter(HighlightJob.id == clip.job_id).with_for_update().one_or_none())
    if job is None:
        raise HTTPException(status_code=404, detail="클립의 작업을 찾을 수 없습니다.")
    metadata = dict(job.job_metadata or {})
    current = dict(metadata.get(scene_settings.META_KEY) or {})
    current = mutate(current)
    metadata[scene_settings.META_KEY] = current
    job.job_metadata = metadata
    _audit(db, action, "highlight_job", actor=user, target_id=job.id, details={"clip_id": clip.id, **details})
    db.commit()
    db.refresh(clip)
    return _scene_settings_view(db, clip)


def _actor_name(user: User | None) -> str:
    return str(getattr(user, "name", "") or getattr(user, "id", "") or "")


@app.get("/api/highlight/clip-results/clips/{clip_id}/scene-settings")
def get_clip_scene_settings(
    clip_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """씬모션 편집 설정(전후반·홈 공격 방향·명단)의 이 클립 유효값. 잡 단위로 저장돼 누가 열어도 같다."""
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    return _scene_settings_view(db, clip)


@app.put("/api/highlight/clip-results/clips/{clip_id}/scene-settings")
def put_clip_scene_settings(
    clip_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """이 클립에서 바꾼 설정을 '이 클립부터' 지점으로 남긴다. 같은 클립에서 다시 바꾸면 덮는다.

    body: {half?: 1H|2H, homeDirection?: left|right, roster?: {home?: [선수…]|"original", away?: …}}
    앞 클립·이미 씬을 만든 뒤 클립은 바뀌지 않는다(scene_settings 모듈 설명)."""
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    try:
        patch = scene_settings.clean_patch(body)
    except scene_settings.SceneSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def mutate(current: dict) -> dict:
        current["points"] = scene_settings.upsert(scene_settings.points_of({scene_settings.META_KEY: current}),
                                                  clip.id, patch, actor=_actor_name(user))
        return current
    return _save_scene_settings(db, clip, mutate, user, "SCENE_SETTINGS_SET",
                                {"fields": sorted(patch.keys()), "labels": scene_settings.change_labels(patch)})


@app.delete("/api/highlight/clip-results/clips/{clip_id}/scene-settings")
def delete_clip_scene_settings(
    clip_id: str,
    field: str | None = None,
    side: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """되돌리기 — 이 클립의 지점(field 없으면 통째로, field=half|homeDirection|roster, roster 면 side 로 한 팀만)."""
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    if field not in (None, "half", "homeDirection", "roster") or (side and side not in scene_settings.SIDES):
        raise HTTPException(status_code=400, detail="field/side 가 올바르지 않습니다.")

    def mutate(current: dict) -> dict:
        current["points"] = scene_settings.remove(scene_settings.points_of({scene_settings.META_KEY: current}),
                                                  clip.id, field, side)
        return current
    return _save_scene_settings(db, clip, mutate, user, "SCENE_SETTINGS_REMOVED", {"field": field, "side": side})


# ── 선수 메모(12-08 승준) ─────────────────────────────────────────────────────────
# 듀얼 모드 '메모' 탭 — 분석관이 "103 = 빨간 양말·왼발" 처럼 선수 특징을 적어 두고 뒤 클립에서 누군지
# 가리는 데 쓰는 메모장. 잡(경기) 단위 한 장이라 어느 클립·어느 분석관이 열어도 같다. FPC 안에서만 쓴다
# (FinePlay 로 보내지 않는다).
ROSTER_MEMO_KEY = "roster_memo"
ROSTER_MEMO_MAX = 5000


def _roster_memo_view(meta: dict | None) -> dict:
    memo = (meta or {}).get(ROSTER_MEMO_KEY) or {}
    return {"text": str(memo.get("text") or ""), "updatedAt": memo.get("updatedAt"), "updatedBy": memo.get("updatedBy")}


@app.get("/api/highlight/clip-results/clips/{clip_id}/roster-memo")
def get_clip_roster_memo(
    clip_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """이 클립이 속한 경기(잡)의 선수 메모."""
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    job = db.get(HighlightJob, clip.job_id)
    return _roster_memo_view(job.job_metadata if job else None)


@app.put("/api/highlight/clip-results/clips/{clip_id}/roster-memo")
def put_clip_roster_memo(
    clip_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """선수 메모 저장 — body: {text}. 마지막 저장이 이긴다(경기당 한 장)."""
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str):
        raise HTTPException(status_code=400, detail="메모는 글자여야 합니다.")
    if len(text) > ROSTER_MEMO_MAX:
        raise HTTPException(status_code=400, detail=f"메모는 {ROSTER_MEMO_MAX}자까지 쓸 수 있습니다.")
    job = (db.query(HighlightJob).filter(HighlightJob.id == clip.job_id).with_for_update().one_or_none())
    if job is None:
        raise HTTPException(status_code=404, detail="클립의 작업을 찾을 수 없습니다.")
    metadata = dict(job.job_metadata or {})
    metadata[ROSTER_MEMO_KEY] = {
        "text": text,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "updatedBy": _actor_name(user),
    }
    job.job_metadata = metadata
    _audit(db, "ROSTER_MEMO_SET", "highlight_job", actor=user, target_id=job.id,
           details={"clip_id": clip.id, "length": len(text)})
    db.commit()
    return _roster_memo_view(metadata)


@app.post("/api/highlight/clip-results/clips/{clip_id}/scene-settings/import-roster")
def import_clip_scene_roster(
    clip_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """예전 브라우저 저장(localStorage `fpa-roster-override:{matchId}`)의 교체 반영을 한 번만 서버로 옮긴다.

    잡의 **첫 클립 지점**에 넣는다(예전처럼 경기 전체에 적용). 이미 명단 지점이 있거나 같은 matchId 를
    한 번 옮겼으면 아무것도 안 한다 — 사람이 지운 지점이 다시 살아나지 않게."""
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    source = str(body.get("matchId") or "").strip()
    if not source:
        raise HTTPException(status_code=400, detail="matchId 가 필요합니다.")
    try:
        patch = scene_settings.clean_patch({"roster": body.get("roster")})
    except scene_settings.SceneSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    first = (db.query(HighlightClip).filter(HighlightClip.job_id == clip.job_id)
             .order_by(HighlightClip.order_index, HighlightClip.created_at, HighlightClip.id).first())
    imported = {"done": False}

    def mutate(current: dict) -> dict:
        points = scene_settings.points_of({scene_settings.META_KEY: current})
        done = list(current.get("rosterImportedFrom") or [])
        if source in done or any(p.get("roster") for p in points):
            return current
        current["points"] = scene_settings.upsert(points, first.id, patch, actor=_actor_name(user))
        current["rosterImportedFrom"] = done + [source]
        imported["done"] = True
        return current
    view = _save_scene_settings(db, clip, mutate, user, "SCENE_SETTINGS_ROSTER_IMPORTED", {"match_id": source})
    return {**view, "imported": imported["done"]}


def _clip_scene_motion_prefix(clip: HighlightClip) -> str:
    """씬모션 mp4 를 둘 S3 경로 앞부분. 조회·다운로드·전송이 같은 값을 써야 같은 키가 나온다."""
    return (clip.horizontal_s3_key.rsplit("/", 1)[0]
            if clip.horizontal_s3_key and "/" in clip.horizontal_s3_key
            else highlight_output_prefix())


def _clip_scene_actions(db: Session, clip: HighlightClip) -> tuple[list[dict], list[str]]:
    """클립 액션에 sceneData 를 붙여 돌려준다(장면 대표 행에만 붙는다). 렌더는 하지 않는다.

    콘솔 씬모션 미리보기·'MP4 다운로드'는 앱이 받는 모습과 같게 — 번호 모르는 선수(임시 번호 101~·
    확인필요) 점은 번호 대신 '?'(sceneData unknown). 작업 화면(dual 피치·명단)은 번호 그대로(12-08 승준)."""
    actions = [_serialize_clip_action(a) for a in db.query(HighlightClipAction)
               .filter(HighlightClipAction.clip_id == clip.id)
               .order_by(HighlightClipAction.seq).all()]
    job = db.get(HighlightJob, clip.job_id) if clip.job_id else None
    metadata = (job.job_metadata if job else None) or {}
    temp = fineplay_temp_jerseys_of(
        (metadata.get("manifest") or {}).get("lineup"),
        *[(link or {}).get("lineup") for link in (metadata.get("links") or {}).values() if isinstance(link, dict)],
    )
    warnings = attach_scene_motions(actions, None, clip_key=clip.id,
                                    storage=None, prefix=_clip_scene_motion_prefix(clip),
                                    is_unknown_number=lambda n: fineplay_is_temp_jersey(n, temp),
                                    is_known_number=lambda n: fineplay_is_known_member_number(n, temp),
                                    unknown_ref_for=fineplay_unknown_ref_lookup(actions, clip_key=clip.id, temp_jerseys=temp))
    return actions, warnings


@app.get("/api/highlight/clip-results/clips/{clip_id}/scene-motions")
def clip_result_scene_motions(
    clip_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """장면 좌표(sceneData)와 '이미 만든' mp4 상태만 돌려준다. **mp4 를 새로 만들지 않는다.**

    예전에는 상세를 열 때마다 장면마다 mp4 렌더를 큐에 넣었다. 그런데 앱·콘솔 화면은
    sceneData 로 그리고 mp4 는 다운로드할 때만 쓰여서, 열어 보기만 한 클립까지 렌더
    대기열(scene-render)이 차고 정작 받으려는 장면이 뒤로 밀렸다. 이제 mp4 는 다운로드
    요청(아래 download_clip_scene_motion)에서만 만든다.

    S3 HEAD 도 하지 않는다 — 큐 기록(scene_motion_queue)만 본다. 큐 없이 올라간 mp4
    (전송 시 'mp4 포함' 경로)는 여기서 url 이 비어 보여도 다운로드를 누르면 바로 받는다.
    """
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    storage = highlight_default_storage()
    # S3 는 mp4 주소를 만들 때만 필요하다. 장면 자체는 sceneData 로 브라우저가 그리므로, S3 가 없는
    # 환경(로컬 등)에서도 목록은 돌려주고 mp4 다운로드만 막는다 — 종전엔 409 로 장면까지 통째로 안 보였다.
    configured = bool(storage.configured)
    actions, warnings = _clip_scene_actions(db, clip)
    motion_prefix = _clip_scene_motion_prefix(clip)
    motions = []
    for action in actions:
        if not action.get("sceneData"):
            continue
        status = "none"
        url = None
        if configured:
            key = scene_motion_key(motion_prefix, clip.id, action.get("seq"), action["sceneData"])
            task = find_scene_motion_task(db, storage.bucket, key)
            # none = 아직 아무도 다운로드를 누르지 않았다(화면은 sceneData 로 그린다).
            status = task.status if task else "none"
            url = storage.presigned_get(key, expires=3600) if status == "completed" else None
        motions.append({
            "seq": action.get("seq"),
            "url": url,
            "sceneData": action["sceneData"],
            "render_status": status,
        })
    return {"clip_id": clip_id, "motions": motions, "warnings": warnings, "storage_configured": configured}


@app.get("/api/highlight/clip-results/clips/{clip_id}/scene-motions/{seq}/download")
def download_clip_scene_motion(
    clip_id: str,
    seq: int,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """현재 좌표의 장면 mp4 를 받는다. 없으면 이때 처음 렌더를 큐에 넣는다.

    - 이미 있으면 200 + 첨부 서명 url(옛 좌표의 mp4 는 키가 달라 절대 안 나간다).
    - 아직 없으면 202 + status(queued/running/deferred/failed). 화면은 같은 주소를
      몇 초마다 다시 불러 진행을 보여 주고, 200 이 오면 그때 내려받는다.
    같은 장면은 키(좌표 지문 포함)가 같아 여러 번·여러 명이 눌러도 큐 작업은 하나다
    (scene_motion_queue 의 fingerprint unique). 렌더는 이 요청 안에서 돌지 않는다.
    """
    clip = db.get(HighlightClip, clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    storage = highlight_default_storage()
    if not storage.configured:
        raise HTTPException(status_code=409, detail="영상 저장소가 설정되지 않았습니다.")
    actions, _warnings = _clip_scene_actions(db, clip)
    action = next((a for a in actions if a.get("seq") == seq and a.get("sceneData")), None)
    if action is None:
        raise HTTPException(status_code=404, detail="이 액션의 씬모션이 없습니다.")
    key = scene_motion_key(_clip_scene_motion_prefix(clip), clip.id, seq, action["sceneData"])
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", clip.id)[:100]
    filename = f"scene-motion-{safe_id}-action-{seq}.mp4"

    def pending(status: str, detail: str):
        return JSONResponse(status_code=202, content={
            "status": status, "url": None, "filename": filename, "detail": detail})

    # 만드는 중이면 S3 를 두드리지 않고 바로 답한다 — 화면이 몇 초마다 이 주소를 부른다.
    task = find_scene_motion_task(db, storage.bucket, key)
    if task is not None and task.status in ("queued", "running"):
        return pending(task.status, "MP4를 만들고 있습니다.")
    if not storage.exists(key):
        task = enqueue_scene_motion(db, storage.bucket, key, action["sceneData"], retry=True, missing=True)
        db.commit()
        if task is None:
            return pending("deferred", "MP4 대기열이 가득 찼습니다. 자리가 나면 이어서 만듭니다.")
        if task.status == "failed":
            # 실패 직후 1분은 다시 넣지 않는다(enqueue 의 retry 규칙) — 같은 실패를 되풀이하지 않게.
            return pending("failed", "MP4를 만들지 못했습니다. 1분 뒤 다시 눌러 주세요."
                           + (f" ({task.error})" if task.error else ""))
        return pending(task.status, "MP4를 만들고 있습니다.")
    return {
        "status": "ready",
        "url": storage.presigned_download(key, filename, expires=600),
        # 화면의 'MP4로 보기' 미리보기용(첨부 헤더 없는 서명).
        "preview_url": storage.presigned_get(key, expires=3600),
        "filename": filename,
    }


def _clip_team_metadata(job: HighlightJob, clip: HighlightClip, team: str | None) -> dict | None:
    """잡 메타데이터에 클립 팀을 반영한 새 dict. 대상 항목을 못 찾으면 None.

    클립 행의 team_side 만 고치면 클립을 다시 만들 때 메타데이터 값으로 되돌아간다
    (_persist_clip_records 가 job_metadata.clips[*].team 을 그대로 옮겨 적는다).
    항목은 clipId 로 찾고, 없으면 구간(start/end)으로 찾는다 — 옛 잡은 clipId 가 비어 있다.
    """
    source = (job.job_metadata or {}).get("clips")
    if not isinstance(source, list):
        return None
    entries = [dict(entry) if isinstance(entry, dict) else entry for entry in source]

    def same_span(entry: object) -> bool:
        if not isinstance(entry, dict):
            return False
        try:
            return (abs(float(entry.get("start")) - float(clip.start_sec)) < 0.05
                    and abs(float(entry.get("end")) - float(clip.end_sec)) < 0.05)
        except (TypeError, ValueError):
            return False

    target = next(
        (e for e in entries if isinstance(e, dict) and str(e.get("clipId") or "") == clip.id),
        None,
    )
    if target is None:
        spans = [e for e in entries if same_span(e)]
        # 구간이 겹치는 항목이 둘 이상이면 어느 것인지 확정할 수 없다 — 건드리지 않는다.
        if len(spans) != 1:
            return None
        target = spans[0]

    target["team"] = team
    metadata = dict(job.job_metadata or {})
    metadata["clips"] = entries
    return metadata


@app.patch("/api/highlight/clip-results/clips/{clip_id}/team")
def clip_result_set_team(
    clip_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """클립의 홈/어웨이 귀속을 고친다 (관리자 전용).

    태깅 시점에 잘못 고른 팀을 나중에 바로잡기 위한 것이다. 이 값이 하는 일은 잡에 따라 다르다
    (_clip_team_routes):
    - 일반 신청: 클립은 전부 신청한 팀에게 간다. 이 값은 앱에서 그 클립을 우리 팀 장면으로 볼지
      상대 팀 장면으로 볼지만 정한다(최상위 highlightTeam·teamView.highlightTeam).
    - 사전 작업·자체전·대회: 전송 대상 팀을 가른다(사전 작업은 사이드별, 자체전은 A·B 묶음으로
      나눠 보낸다) — 틀리면 클립이 반대 팀에게 간다.

    클립 행과 잡 메타데이터 양쪽을 함께 고친다 — 메타데이터를 두면 클립을 다시 만들 때
    옛 값으로 되돌아간다.

    이미 찍어둔 FPA 액션의 팀(highlight_clip_actions.team_side)은 건드리지 않는다.
    수비 액션처럼 클립 팀과 다른 것이 정상인 행이 있어, 일괄로 뒤집으면 오히려 깨진다.
    """
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")

    raw = str(body.get("team_side") or "").strip().lower()
    if raw in ("", "none", "null"):
        team: str | None = None
    elif raw in ("home", "away"):
        team = raw
    else:
        raise HTTPException(status_code=400, detail="team_side 는 home / away / 빈 값 중 하나여야 합니다.")

    before = clip.team_side
    if before == team:
        return {"clip_id": clip_id, "team_side": team, "changed": False, "metadata_synced": False}

    clip.team_side = team
    job = db.get(HighlightJob, clip.job_id)
    metadata = _clip_team_metadata(job, clip, team) if job else None
    _audit(
        db, "CLIP_TEAM_SET", "highlight_clip",
        actor=user, target_id=clip_id,
        match_id=clip.match_id,
        details={"before": before, "after": team, "metadata_synced": metadata is not None},
    )
    if metadata is not None:
        update_job(db, clip.job_id, job_metadata=metadata)   # 클립 행·감사 로그까지 함께 커밋된다
    else:
        db.commit()
    return {
        "clip_id": clip_id,
        "team_side": team,
        "changed": True,
        "metadata_synced": metadata is not None,
    }


def _carry_over_offsets(db: Session, clip_id: str, actions: list[dict]) -> int:
    """이미 저장된 구간(start/end offset)을 새 액션 목록으로 옮긴다. 옮긴 개수를 돌려준다.

    dual 에서 '클립에 저장' 하면 액션을 전부 지우고 다시 넣는다. 그때 구간은
    equal_split_offsets 가 새로 계산하는데, **콘솔 클립 결과에서 손으로 맞춘 값이
    그대로 날아갔다.** 재채점하려고 다시 찍어 저장할 때마다 구간을 다시 잡아야 했다.

    같은 액션에만 옮긴다 — 키는 (seq, 액션명, 팀, 등번호)다. seq 만 보면 액션을
    추가·삭제했을 때 남의 구간이 엉뚱한 액션에 붙는다. 넷이 다 같으면 '그 액션 그대로'
    라고 보고 옮기고, 하나라도 다르면 새로 계산하게 둔다(빈 값으로 남긴다).

    **화면이 보낸 값이 있으면 건드리지 않는다** — 구간 수정 요청이 그 경로다.
    """
    def key(seq, action, side, jersey):
        return (
            int(seq or 0),
            str(action or "").strip(),
            (str(side or "").strip().lower() or None),
            (str(jersey or "").strip() or None),
        )

    old = {
        key(r.seq, r.action_name, r.team_side, r.jersey): (r.start_offset, r.end_offset)
        for r in db.query(HighlightClipAction)
        .filter(HighlightClipAction.clip_id == clip_id).all()
    }
    if not old:
        return 0
    carried = 0
    for i, a in enumerate(actions):
        if a.get("startOffset") is not None:
            continue
        prev = old.get(key(a.get("seq") or i + 1, a.get("action"),
                           a.get("teamSide"), a.get("jersey")))
        if not prev or prev[0] is None:
            continue
        a["startOffset"], a["endOffset"] = prev
        carried += 1
    return carried


@app.put("/api/highlight/clip-results/clips/{clip_id}/actions")
def clip_result_put_actions(
    clip_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """클립 액션 전체 교체.

    body: {rows: [FPA LogPreview 행]}  — dual 팝업 저장 (등번호→playerId 조인 서버가 수행)
      또는 {actions: [{seq, action, teamSide, jersey, startOffset?, endOffset?, ...}]} — 구간 수정 등
    오프셋이 비면 클립 길이 균등 분할로 채운다.
    """
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    job, our_side, labels, lineup = _clip_job_context(db, clip)

    if body.get("rows"):
        rows = list(body["rows"])
        scene = FineplayFpaScene(index=0, rows=rows, primary_row=fineplay_pick_primary(rows))
        actions = fineplay_scene_action_rows(
            scene, our_side=our_side, lineup=lineup,
            # 라커룸 자체전 — 반대편(B팀)도 매칭한다. 일반 경기는 None 이라 그대로
            opponent_lineup=fineplay_scrimmage_opponent_lineup(((job.job_metadata if job else None) or {}).get("manifest")),
        )
        # 콘솔에서 맞춘 구간은 다시 찍어 저장해도 유지한다(_carry_over_offsets).
        carried = _carry_over_offsets(db, clip_id, actions)
    else:
        # 구간 수정 경로. 화면이 보낸 것만으로 행을 다시 만든다.
        #
        # **채점 근거는 화면이 고치는 값이 아니다.** 빠져 있으면 기존 행에서 가져온다 —
        # 예전에는 그대로 버려서, 구간만 고쳤는데 키패스 보정이 사라졌다(80 → 74).
        # 어시스트·키패스는 '받은 지점 기대득점(receptionXg)' 으로 채점하므로 그게
        # 없으면 연결 축(G2)이 성립하지 않고, 패킹 가산도 같이 날아간다.
        previous = {
            int(row.seq): row
            for row in db.query(HighlightClipAction)
            .filter(HighlightClipAction.clip_id == clip_id)
            .all()
        }
        actions = []
        for i, a in enumerate(body.get("actions") or []):
            action_name = str(a.get("action") or "").strip()
            if not action_name:
                continue
            seq = int(a.get("seq") or i + 1)
            kept = previous.get(seq)

            def carried(key: str, column: str, sent=a, row=kept):
                """화면이 보낸 값 우선, 없으면 기존 행 값."""
                value = sent.get(key)
                return value if value is not None else (getattr(row, column, None) if row else None)

            actions.append({
                "seq": seq,
                "action": action_name,
                "actionLabel": fineplay_action_label(action_name),
                "teamSide": (str(a.get("teamSide") or "").strip().lower() or None),
                "jersey": (str(a.get("jersey") or "").strip() or None),
                "playerId": a.get("playerId"),
                "playerName": a.get("playerName"),
                "userId": a.get("userId"),
                "xg": carried("xg", "xg"),
                "xgot": carried("xgot", "xgot"),
                # ↓ 예전에 빠져 있던 셋. 구간만 고쳐도 점수가 바뀌던 원인이다.
                "receptionXg": carried("receptionXg", "reception_xg"),
                "packing": carried("packing", "packing"),
                "sceneActionIndex": carried("sceneActionIndex", "fpa_scene_action_index"),
                "epv": carried("epv", "epv"),
                "pc": carried("pc", "pc"),
                "startOffset": a.get("startOffset"),
                "endOffset": a.get("endOffset"),
                "extra": a.get("extra") if a.get("extra") is not None else (kept.extra if kept else None),
            })

    # dual 태깅 원본 보관 — 클립을 다시 열었을 때 찍은 그대로 되살리기 위한 것이다.
    # rows 에서 파생되는 액션과 달리 손실 없이 그대로 둔다(models.HighlightClip.fpa_scenes).
    # scenes 가 실려 온 저장(=dual 팝업)에서만 갱신한다 — 구간 수정처럼 actions 만 보내는
    # 요청은 태깅을 건드리지 않으므로 기존 원본을 지우면 안 된다.
    if body.get("scenes") is not None:
        clip.fpa_scenes = body["scenes"]

    else:
        carried = 0

    duration = clip.duration_seconds or max(0.0, clip.end_sec - clip.start_sec)
    # 남은(옮겨오지 못한) 액션만 채운다 — 이미 값이 있으면 건드리지 않는다.
    fineplay_equal_split_offsets(actions, duration)

    db.query(HighlightClipAction).filter(HighlightClipAction.clip_id == clip_id).delete()
    for a in actions:
        db.add(HighlightClipAction(
            clip_id=clip_id,
            seq=int(a.get("seq") or 1),
            action_name=str(a.get("action") or ""),
            team_side=a.get("teamSide"),
            jersey=a.get("jersey"),
            player_id=a.get("playerId"),
            player_name=a.get("playerName"),
            user_id=a.get("userId"),
            xg=a.get("xg"),
            xgot=a.get("xgot"),
            reception_xg=a.get("receptionXg"),
            packing=a.get("packing"),
            epv=a.get("epv"),
            pc=a.get("pc"),
            start_offset=a.get("startOffset"),
            end_offset=a.get("endOffset"),
            fpa_scene_action_index=a.get("sceneActionIndex"),
            extra=a.get("extra"),
        ))
    db.commit()
    saved = (
        db.query(HighlightClipAction)
        .filter(HighlightClipAction.clip_id == clip_id)
        .order_by(HighlightClipAction.seq)
        .all()
    )
    return {
        "clip_id": clip_id,
        # 몇 개의 구간을 그대로 가져왔는지 — 화면이 안내에 쓴다.
        "carriedOffsets": carried,
        "actions": fineplay_annotate_action_codes(
            [_serialize_clip_action(a) for a in saved]),
    }


@app.delete("/api/highlight/clip-results/clips/{clip_id}")
def clip_result_delete_clip(
    clip_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """클립 하나를 지운다 — 잘못 만든 장면을 걷어내고 다시 만들 때.

    액션(FPA 태깅)도 함께 지운다. **S3 영상은 남긴다** — 같은 키로 다시 만들면
    덮어쓰이고, 안 만들면 보관비 정리('원본 삭제')가 따로 있다. 여기서 S3 까지
    건드리다 실패하면 DB 만 비어 더 나쁜 상태가 된다.

    잡 메타데이터의 clips 항목도 같이 걷어낸다 — 안 그러면 다시 만들 때
    _persist_clip_records 가 그 구간을 되살린다.
    """
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    job = db.query(HighlightJob).filter_by(id=clip.job_id).with_for_update().one_or_none()
    if job is not None and job.mode == "manual":
        from .manual_clip_results import registration_state
        state = registration_state(job)
        removed = set(state.get("removed_clips") or [])
        removed.add(clip.source_video_id)
        job.job_metadata = {**(job.job_metadata or {}), "clip_results": {
            **state, "removed_clips": sorted(removed),
            "completed": max(0, db.query(HighlightClip).filter_by(job_id=job.id).count() - 1),
        }}
    db.query(HighlightClipAction).filter(HighlightClipAction.clip_id == clip_id).delete(
        synchronize_session=False
    )
    db.delete(clip)
    db.commit()
    if job is not None:
        metadata = dict(job.job_metadata or {})
        entries = metadata.get("clips")
        if isinstance(entries, list):
            kept = [
                e for e in entries
                if not (isinstance(e, dict) and str(e.get("clipId") or "") == clip_id)
            ]
            if len(kept) != len(entries):
                metadata["clips"] = kept
                update_job(db, job.id, job_metadata=metadata)
    return {"clip_id": clip_id, "deleted": True}


@app.delete("/api/highlight/clip-results/matches/{match_id}/clips")
def clip_result_delete_all_clips(
    match_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """이 매치의 클립을 전부 지운다 — 처음부터 다시 만들 때.

    잡은 남는다(작업 목록·원본·태깅 설정 그대로). 클립과 액션만 비운다.
    """
    job = db.get(HighlightJob, match_id)
    if job is None:
        rows = db.query(HighlightClip).filter(HighlightClip.match_id == match_id).all()
        job_ids = {r.job_id for r in rows}
        job = db.get(HighlightJob, next(iter(job_ids))) if len(job_ids) == 1 else None
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    clip_ids = [c.id for c in db.query(HighlightClip).filter(HighlightClip.job_id == job.id).all()]
    if clip_ids:
        db.query(HighlightClipAction).filter(HighlightClipAction.clip_id.in_(clip_ids)).delete(
            synchronize_session=False
        )
        db.query(HighlightClip).filter(HighlightClip.id.in_(clip_ids)).delete(
            synchronize_session=False
        )
        db.commit()
    metadata = dict(job.job_metadata or {})
    metadata["clips"] = []
    # 비운 작업을 완료로 둘 수는 없다 — 아카이브 전제가 흐려진다.
    metadata["work_done"] = False
    metadata["work_done_at"] = None
    update_job(db, job.id, job_metadata=metadata)
    return {"job_id": job.id, "deleted": len(clip_ids)}


@app.post("/api/highlight/clip-results/clips/{clip_id}/primary")
def clip_result_set_primary(
    clip_id: str,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """클립 대표 액션 지정 — body {seq}. 같은 seq 를 다시 지정하면 해제(자동 규칙 복귀).

    지정값은 액션 extra.isPrimary 로 저장되고, 전송/재전송 때 제목·mainAction 이 이 액션 기준이 된다.
    """
    clip = db.get(HighlightClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="클립을 찾을 수 없습니다.")
    try:
        seq = int(body.get("seq"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="seq 는 필수입니다.")
    rows = (
        db.query(HighlightClipAction)
        .filter(HighlightClipAction.clip_id == clip_id)
        .order_by(HighlightClipAction.seq)
        .all()
    )
    if not any(r.seq == seq for r in rows):
        raise HTTPException(status_code=404, detail=f"seq {seq} 액션이 없습니다.")
    primary_seq: int | None = None
    for r in rows:
        extra = dict(r.extra or {})
        was_primary = bool(extra.get("isPrimary"))
        if r.seq == seq and not was_primary:
            extra["isPrimary"] = True
            primary_seq = seq
        else:
            extra.pop("isPrimary", None)
        r.extra = extra or None
    db.commit()
    return {"clip_id": clip_id, "primary_seq": primary_seq}


def _build_clip_result_payload(
    db: Session,
    clips: list[HighlightClip],
    job: HighlightJob,
    *,
    our_side: str,
    labels: dict[str, str],
    rid: str | None,
    team_id: str | None,
    lineup: list[dict] | None = None,
    side_filter: str | None = None,
    include_analysis: bool = True,
    render_scene_motion_mp4: bool = False,
    on_clip: Callable[[str], None] | None = None,
    opponent_lineup: list[dict] | None = None,
    scrimmage_side: str | None = None,
    hide_unknown_actors: bool = True,
) -> dict:
    """DB의 clip·action 으로 FinePlay 결과 페이로드를 조립한다.

    lineup 을 주면 전송 관점(our_side)으로 선수 매칭을 다시 한다 — 사전 작업의
    팀별 전송용. side_filter 를 주면 그 팀 클립만 담는다(team_side 없는 옛 클립은
    양쪽 다 포함).

    include_analysis=False (하이라이트만 신청) 면 액션·채점·씬모션을 조립하지
    않는다 — DB 에 태깅 데이터가 남아 있어도 전송에는 싣지 않는다(나중에 유료로
    전환되면 True 로 재전송하면 그대로 나간다).

    opponent_lineup(라커룸 자체전 B팀)을 주면 반대편 행도 그 라인업으로 매칭한다.

    scrimmage_side("A"|"B")를 주면 자체전 묶음 하나를 만든다(ADR-X-0010) — our_side 는 그 묶음
    사이드, lineup 은 그 편 라인업. 그 편 클립(team_side 없는 옛 클립은 A 에만)은 원래 클립으로,
    반대편 골 클립은 표시용(displayOnly, 선수 연결 없음)으로 담고, 반대편 행은 매칭하지 않는다
    (opponent_lineup 무시). 원래 클립 안 반대편 액션도 식별 필드(등번호 포함)를 뗀다 — 남기면
    서버가 '확인 필요' 매칭을 만들어 이중 집계로 이어진다. 최상위에 scrimmageSide 를 싣는다.
    주지 않으면(일반·사전 작업·대회) 출력은 이전과 같다.

    모든 클립에 최상위 highlightTeam(OURS/OPPONENT, 팀 모르면 생략)을 싣는다 — 하이라이트만 건도.
    hide_unknown_actors(기본 켬): 번호 모르는 행위자(FPC 임시 100번대 '팀원 N'·확인필요)는
    번호·선수 없이 unknownRef 로 내보낸다(볼트 연결성/33 §1). 대회 인입은 다른 계약이라 끈다.
    """
    metadata = dict(job.job_metadata or {})
    fpa_match_id = (metadata.get("fpa_link") or {}).get("match_id")
    # 임시 번호('팀원 N', memberFill) — 일반 잡은 lineup 을 안 넘기므로 잡 매니페스트 라인업에서도 모은다.
    temp_jerseys = fineplay_temp_jerseys_of((metadata.get("manifest") or {}).get("lineup"), lineup)
    if scrimmage_side:
        # 반대편은 이 묶음에서 아무도 매칭하지 않는다 — 그 편 기록은 그 편 묶음에서만 센다.
        opponent_lineup = None

    payload_clips = []
    for c in clips:
        display_only = False
        if scrimmage_side:
            role = fineplay_scrimmage.clip_role(c.team_side, c.is_goal, side=our_side, letter=scrimmage_side)
            if role is None:
                continue
            display_only = role == "display"
        elif side_filter and c.team_side and c.team_side != side_filter:
            continue
        if not include_analysis:
            # 하이라이트만 — 영상·구간·대표 액션명까지. 액션 조회도 하지 않는다.
            video: dict = {}
            if c.horizontal_s3_key:
                video["horizontalS3Key"] = c.horizontal_s3_key
            if c.vertical_s3_key:
                video["verticalS3Key"] = c.vertical_s3_key
            if c.thumbnail_s3_key:
                video["thumbnailS3Key"] = c.thumbnail_s3_key
            if c.duration_seconds is not None:
                video["durationSeconds"] = round(float(c.duration_seconds), 3)
            entry = {
                "clipKey": c.id,
                "fpcClipId": c.id,
                "sourceVideoId": c.source_video_id,
                "startTime": round(float(c.start_sec), 3),
                "endTime": round(float(c.end_sec), 3),
                "highlightVideo": video,
            }
            # 하이라이트만 건은 teamView 가 통째로 빠져 제목 자리가 mainAction 뿐이다.
            if c.title or c.main_action:
                entry["mainAction"] = c.title or c.main_action
            if c.title:
                entry["title"] = c.title
            # 골/장면 구분 — 하이라이트만 건도 앱이 골 클립을 가릴 수 있게 항상 실어 보낸다.
            entry["isGoal"] = bool(c.is_goal)
            # 우리 팀 장면/상대 팀 장면 — 앱이 '상대 골' 제목을 가린다. 팀 모르면 생략.
            highlight_team = fineplay_clip_highlight_team(c.team_side, our_side)
            if highlight_team:
                entry["highlightTeam"] = highlight_team
            if display_only:
                entry["displayOnly"] = True
            payload_clips.append(entry)
            continue
        actions = [
            _serialize_clip_action(a)
            for a in db.query(HighlightClipAction)
            .filter(HighlightClipAction.clip_id == c.id)
            .order_by(HighlightClipAction.seq)
            .all()
        ]
        for a in actions:
            a.pop("id", None)
        if lineup is not None:
            actions = fineplay_rematch_action_players(
                actions, our_side=our_side, lineup=[] if display_only else lineup,
                opponent_lineup=opponent_lineup)
        # FPA 장면 좌표(sceneData)를 항상 붙인다 — 앱이 네이티브로 재렌더한다.
        # sceneMotionKey(mp4)는 render_scene_motion_mp4=True 일 때만 렌더·업로드해 단다.
        motion_prefix = (
            c.horizontal_s3_key.rsplit("/", 1)[0]
            if c.horizontal_s3_key and "/" in c.horizontal_s3_key
            else highlight_output_prefix()
        )
        attach_scene_motions(
            actions, None,
            clip_key=c.id,
            storage=highlight_default_storage(),
            prefix=motion_prefix,
            render_mp4=render_scene_motion_mp4,
            # 앱으로 가는 경로면 mp4·sceneData 에도 번호 모르는 선수 번호를 그리지 않는다(앱과 같게).
            is_unknown_number=(lambda n, _t=temp_jerseys: fineplay_is_temp_jersey(n, _t)) if hide_unknown_actors else None,
            is_known_number=(lambda n, _t=temp_jerseys: fineplay_is_known_member_number(n, _t)) if hide_unknown_actors else None,
            unknown_ref_for=(fineplay_unknown_ref_lookup(actions, clip_key=c.id, temp_jerseys=temp_jerseys)
                             if hide_unknown_actors else None),
        )
        # 무거운 일은 여기까지다(클립마다 씬모션 렌더·업로드). 한 장 끝낼 때마다
        # 알려야 화면이 '몇 개 중 몇 개' 를 보여 줄 수 있다.
        if on_clip is not None:
            on_clip(c.id)
        if scrimmage_side:
            # 장면 좌표(sceneData)는 위에서 이미 붙었다 — 그림은 그대로 두고 선수 연결만 뗀다.
            # 표시용은 전부, 원래 클립은 반대편 액션만. 이후 제목·관여 등번호도 이 기준을 따른다.
            fineplay_scrimmage.strip_identity(actions, keep_side=None if display_only else our_side)
        main_action, team_view, involved = fineplay_analysis_from_actions(
            actions,
            clip_team=c.team_side,
            our_side=our_side,
            team_labels=labels,
            fpa_match_id=fpa_match_id,
            # 표시용은 압박 분배로도 선수가 생기면 안 된다.
            lineup=None if display_only else lineup,
            opponent_lineup=opponent_lineup,
            clip_key=c.id,
            hide_unknown=hide_unknown_actors,
            temp_jerseys=temp_jerseys,
        )
        video: dict = {}
        if c.horizontal_s3_key:
            video["horizontalS3Key"] = c.horizontal_s3_key
        if c.vertical_s3_key:
            video["verticalS3Key"] = c.vertical_s3_key
        if c.thumbnail_s3_key:
            video["thumbnailS3Key"] = c.thumbnail_s3_key
        if c.duration_seconds is not None:
            video["durationSeconds"] = round(float(c.duration_seconds), 3)
        entry = {
            "clipKey": c.id,
            "fpcClipId": c.id,
            "sourceVideoId": c.source_video_id,
            "startTime": round(float(c.start_sec), 3),
            "endTime": round(float(c.end_sec), 3),
            "highlightVideo": video,
        }
        if main_action or c.main_action:
            entry["mainAction"] = main_action or c.main_action
        if c.title:
            # 앱 카드 제목 1순위는 teamView.displayActionLabel("패스 후 7번의 슈팅")
            # 이라 그 자리를 덮어야 실제로 바뀐다. mainAction·mainActionCode·
            # sequenceSummary 는 그대로 둔다 — 대표 액션 정보는 잃지 않는다.
            entry["title"] = c.title
            if team_view:
                team_view["displayActionLabel"] = c.title
        if team_view:
            entry["teamView"] = team_view
        if involved:
            entry["involvedPlayers"] = involved
        # 골/장면 구분 — xFP 건에도 동일 필드로 실어, 앱이 경로에 상관없이 같은 키를 읽게 한다.
        entry["isGoal"] = bool(c.is_goal)
        highlight_team = fineplay_clip_highlight_team(c.team_side, our_side)
        if highlight_team:
            entry["highlightTeam"] = highlight_team
        if display_only:
            fineplay_scrimmage.mark_display_only(entry)
        payload_clips.append(entry)

    payload = {
        "analysisRequestId": rid,
        "teamId": team_id,
        "pipelineVersion": FINEPLAY_PIPELINE_VERSION,
        "status": "DONE",
        "clips": payload_clips,
    }
    if scrimmage_side:
        payload["scrimmageSide"] = scrimmage_side
    return payload


@app.post("/api/highlight/clip-results/matches/{match_id}/resend")
def clip_result_resend(
    match_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """DB의 clip·action 을 기준으로 결과 페이로드를 재구성해 FinePlay 로 재전송한다.

    사전 작업 잡은 연결된 신청(links.home/away)별로 그 팀 관점 페이로드를 각각
    보낸다 — 자기 팀 클립만, 자기 라인업으로 재매칭, 상대편 액션은 익명.

    라커룸 자체전은 A 묶음·B 묶음으로 나눠 각각 보낸다(ADR-X-0010) — body.side "A"|"B" 면 그 묶음만,
    없으면 둘 다. 클립이 0개인 묶음도 보낸다(서버는 두 묶음이 다 들어와야 완료로 친다).

    body.includeSceneMotionMp4(기본 false): 앱은 sceneData 로 씬모션을 네이티브
    재렌더하므로 mp4(sceneMotionKey)는 보통 불필요하다. 켰을 때만 전송 시점에 mp4 를
    렌더·업로드해 싣는다. sceneData 는 플래그와 무관하게 항상 실린다.
    """
    clips = (
        db.query(HighlightClip)
        .filter(HighlightClip.match_id == match_id)
        .order_by(HighlightClip.order_index)
        .all()
    )
    if not clips:
        raise HTTPException(status_code=404, detail="이 매치에 클립이 없습니다.")
    job, our_side, labels, _lineup = _clip_job_context(db, clips[0])
    if not job:
        raise HTTPException(status_code=409, detail="클립의 원본 잡이 없습니다.")
    metadata = dict(job.job_metadata or {})
    # 이번 전송의 씬모션 mp4 포함 여부. 아래 _build_clip_result_payload 가 이 값을 읽고,
    # update_job 으로 저장돼 다음 전송 화면의 기본값('마지막 값')으로도 쓰인다.
    metadata["include_scene_motion_mp4"] = bool(body.get("includeSceneMotionMp4"))
    letters = _scrimmage_letters(metadata, body.get("side"))
    client = fineplay_default_client()
    if not client.configured:
        raise HTTPException(status_code=503, detail="FINEPLAY_API_TOKEN 이 설정되지 않았습니다.")

    if letters:
        statuses = _send_scrimmage_bundles(
            db, job, metadata, letters=letters, client=client, clips=clips, labels=labels)
        update_job(db, job.id, job_metadata=metadata)
        if any(str(st).startswith("failed") for st in statuses.values()):
            raise HTTPException(status_code=502, detail=f"일부 전송 실패 — {metadata['callback_status']}")
        bundles = fineplay_scrimmage.bundles(metadata)
        return {"callback_status": statuses, "sides": list(letters), "scrimmage": True,
                "clips": {letter: (bundles.get(letter) or {}).get("clips") for letter in letters}}

    if metadata.get("standalone"):
        links = dict(metadata.get("links") or {})
        if not links:
            raise HTTPException(status_code=409, detail="사전 작업 매치입니다 — 신청 연결(홈/어웨이) 후 전송할 수 있습니다.")
        statuses: dict[str, str] = {}
        for side in ("home", "away"):
            link = links.get(side)
            if not link:
                continue
            # 사이드별 산출 지시 — 연결된 신청의 옵션이 기준이다(한 태깅본이라도
            # 한 팀은 유료, 다른 팀은 무료로 신청했을 수 있다).
            side_xfp = fineplay_xfp_enabled(metadata, side=side)
            payload = _build_clip_result_payload(
                db, clips, job,
                our_side=side,
                labels=labels,
                rid=link.get("analysis_request_id"),
                team_id=link.get("team_id"),
                lineup=list(link.get("lineup") or []),
                side_filter=side,
                include_analysis=side_xfp,
                render_scene_motion_mp4=bool(metadata.get("include_scene_motion_mp4")),
            )
            payload = fineplay_prepare_payload(payload, metadata, side=side)
            link["plan_tier"] = "xfp" if side_xfp else "basic"
            # 라인업 재매칭 결과를 표면화한다 — 등번호가 안 맞으면 rematch 가
            # 우리 팀 행의 playerId 까지 조용히 지워서 선수 귀속이 통째로 비게 된다.
            if side_xfp:
                ours = [
                    a
                    for clip in payload["clips"]
                    for a in ((clip.get("teamView") or {}).get("actions") or [])
                    if str(a.get("teamSide") or "").lower() == side
                ]
                matched = sum(1 for a in ours if a.get("playerId"))
                link["player_match"] = f"{matched}/{len(ours)}"
            if not payload["clips"]:
                statuses[side] = "skipped: 해당 팀 클립 없음"
                link["callback_status"] = statuses[side]
                links[side] = link
                continue
            link["result_payload"] = payload
            try:
                client.post_results(payload)
                link["callback_status"] = "sent"
            except Exception as exc:
                link["callback_status"] = f"failed: {exc}"
            statuses[side] = link["callback_status"]
            links[side] = link
        metadata["links"] = links
        metadata["callback_status"] = ", ".join(f"{s}: {st}" for s, st in statuses.items())
        update_job(db, job.id, job_metadata=metadata)
        if any(str(st).startswith("failed") for st in statuses.values()):
            raise HTTPException(status_code=502, detail=f"일부 전송 실패 — {metadata['callback_status']}")
        return {"callback_status": statuses, "sides": sorted(statuses.keys())}

    rid = metadata.get("analysis_request_id")
    manifest = metadata.get("manifest") or {}
    team_id = (manifest.get("team") or {}).get("teamId")
    payload = _build_clip_result_payload(
        db, clips, job,
        our_side=our_side,
        labels=labels,
        rid=rid,
        team_id=team_id,
        include_analysis=fineplay_xfp_enabled(metadata),
        render_scene_motion_mp4=bool(metadata.get("include_scene_motion_mp4")),
        opponent_lineup=fineplay_scrimmage_opponent_lineup(manifest),
    )
    payload = fineplay_prepare_payload(payload, metadata)
    metadata["result_payload"] = payload
    try:
        client.post_results(payload)
        metadata["callback_status"] = "sent"
    except Exception as exc:
        metadata["callback_status"] = f"failed: {exc}"
        update_job(db, job.id, job_metadata=metadata)
        raise HTTPException(status_code=502, detail=f"콜백 전송 실패: {exc}")
    update_job(db, job.id, job_metadata=metadata)
    return {"callback_status": "sent", "clips": len(payload["clips"])}


# ── 예약 전송 ─────────────────────────────────────────────────────────────
# 시각이 되면 위 clip_result_resend 를 그대로 부른다 — 사전 작업(홈/어웨이 나눠 보내기)·
# 자체전(A·B 묶음 둘 다)·실패 기록(callback_status)까지 버튼과 똑같이 간다.
# 저장·집기는 scheduled_send 모듈이 맡는다.

_SCHEDULED_SIDE_LABELS = {"home": "홈", "away": "어웨이", "A": "A팀", "B": "B팀"}


def _scheduled_send_summary(res: dict) -> str:
    status = res.get("callback_status")
    if isinstance(status, dict):
        parts = []
        for side, st in status.items():
            text = "보냄" if st == "sent" else str(st)
            parts.append(f"{_SCHEDULED_SIDE_LABELS.get(side, side)} {text}")
        return " · ".join(parts) or "보낼 팀이 없습니다"
    return f"클립 {res.get('clips', 0)}개 보냄"


def _run_scheduled_send(match_id: str, include_mp4: bool) -> tuple[bool, str]:
    """예약 시각이 된 전송 하나. 데이터는 지금 DB 기준으로 만든다 — 예약 뒤에 고친 것도 실린다."""
    db = SessionLocal()
    try:
        try:
            res = clip_result_resend(UUID(str(match_id)), body={"includeSceneMotionMp4": bool(include_mp4)},
                                     db=db, user=None)
        except HTTPException as exc:
            db.rollback()
            return False, str(exc.detail)
        return True, _scheduled_send_summary(res)
    finally:
        db.close()


def _scheduled_send_label(row: "scheduled_send.ScheduledSend") -> str:
    """알림에 쓸 경기 이름. 못 찾으면 매치 ID."""
    db = SessionLocal()
    try:
        match_obj = db.get(Match, UUID(str(row.match_id)))
        job = db.get(HighlightJob, row.job_id)
        name = (match_obj.name if match_obj else None) or ((job.job_metadata or {}).get("display_name") if job else None)
        return str(name or f"매치 {row.match_id}")
    except Exception:  # noqa: BLE001 - 이름은 알림 문구일 뿐이다
        return f"매치 {row.match_id}"
    finally:
        db.close()


def _scheduled_send_job(db: Session, match_id: UUID) -> HighlightJob:
    """전송 버튼과 같은 대상 — 이 매치 첫 클립의 원본 잡."""
    clip = (
        db.query(HighlightClip)
        .filter(HighlightClip.match_id == match_id)
        .order_by(HighlightClip.order_index)
        .first()
    )
    if not clip:
        raise HTTPException(status_code=404, detail="이 매치에 클립이 없습니다.")
    job = db.get(HighlightJob, clip.job_id)
    if not job:
        raise HTTPException(status_code=409, detail="클립의 원본 잡이 없습니다.")
    return job


def _scheduled_send_http(exc: scheduled_send.ScheduleError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


@app.get("/api/highlight/clip-results/scheduled-sends")
def list_scheduled_sends(
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """목록 화면용 — 매치별 예약(걸린 것, 없으면 마지막 결과)을 한 번에. 보기만 하므로 로그인이면 된다.

    매치 목록 응답에 섞지 않고 따로 준다 — 목록 조립 코드는 그대로 둔다.
    """
    return {"scheduled_sends": scheduled_send.latest_by_match(db)}


@app.get("/api/highlight/clip-results/matches/{match_id}/scheduled-send")
def get_scheduled_send(
    match_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    """이 매치의 예약 — 걸린 것이 있으면 그것, 없으면 마지막 결과. 없으면 null."""
    return {"scheduled_send": scheduled_send.serialize(scheduled_send.latest(db, str(match_id)))}


@app.post("/api/highlight/clip-results/matches/{match_id}/scheduled-send")
def create_scheduled_send(
    match_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """FinePlay 전송 예약. body.sendAt 은 KST(시간대 없는 'YYYY-MM-DDTHH:MM' 도 KST 로 읽는다).

    body.includeSceneMotionMp4 는 전송 버튼의 같은 체크와 같다 — 예약할 때 값으로 보낸다.
    """
    job = _scheduled_send_job(db, match_id)
    now = datetime.utcnow()
    try:
        send_at = scheduled_send.parse_send_at(body.get("sendAt"))
        row = scheduled_send.create(
            db, match_id=str(match_id), job_id=job.id, send_at=send_at,
            include_mp4=bool(body.get("includeSceneMotionMp4")), actor_id=user.id, now=now,
        )
    except scheduled_send.ScheduleError as exc:
        raise _scheduled_send_http(exc) from None
    _audit(db, "SCHEDULED_SEND_CREATE", "highlight_job", actor=user, target_id=job.id, match_id=match_id,
           details={"send_at_kst": scheduled_send.to_kst_iso(send_at), "schedule_id": row.id})
    db.commit()
    db.refresh(row)
    return {"scheduled_send": scheduled_send.serialize(row)}


@app.patch("/api/highlight/clip-results/matches/{match_id}/scheduled-send")
def change_scheduled_send(
    match_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """걸린 예약의 시각만 바꾼다. 이미 보내기 시작했으면 409."""
    now = datetime.utcnow()
    try:
        send_at = scheduled_send.parse_send_at(body.get("sendAt"))
        before = scheduled_send.active(db, str(match_id))
        before_at = scheduled_send.to_kst_iso(before.send_at) if before else None
        row = scheduled_send.reschedule(db, match_id=str(match_id), send_at=send_at, now=now)
    except scheduled_send.ScheduleError as exc:
        raise _scheduled_send_http(exc) from None
    _audit(db, "SCHEDULED_SEND_CHANGE", "highlight_job", actor=user, target_id=row.job_id, match_id=match_id,
           details={"before_kst": before_at, "after_kst": scheduled_send.to_kst_iso(send_at), "schedule_id": row.id})
    db.commit()
    db.refresh(row)
    return {"scheduled_send": scheduled_send.serialize(row)}


@app.delete("/api/highlight/clip-results/matches/{match_id}/scheduled-send")
def cancel_scheduled_send(
    match_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """걸린 예약을 취소한다. 이미 보내기 시작했으면 409."""
    try:
        row = scheduled_send.cancel(db, match_id=str(match_id), now=datetime.utcnow())
    except scheduled_send.ScheduleError as exc:
        raise _scheduled_send_http(exc) from None
    _audit(db, "SCHEDULED_SEND_CANCEL", "highlight_job", actor=user, target_id=row.job_id, match_id=match_id,
           details={"send_at_kst": scheduled_send.to_kst_iso(row.send_at), "schedule_id": row.id})
    db.commit()
    return {"scheduled_send": None}


def _scrimmage_letters(metadata: dict, side: Any) -> tuple[str, ...] | None:
    """자체전이면 보낼 묶음("A"·"B"), 아니면 None. side 를 줬는데 자체전이 아니거나 모르는 값이면 400.

    side 를 안 준 일반 잡은 None 이 나가고 호출부는 지금 그대로 흐른다.
    """
    sides = fineplay_scrimmage.bundle_sides(metadata)
    if sides is None:
        if side not in (None, ""):
            raise HTTPException(status_code=400, detail="자체전 경기만 A팀·B팀을 나눠 보낼 수 있습니다.")
        return None
    letters = fineplay_scrimmage.parse_letters(side)
    if letters is None:
        raise HTTPException(status_code=400, detail="side 는 A 또는 B 입니다.")
    return letters


def _send_scrimmage_bundles(
    db: Session,
    job: HighlightJob,
    metadata: dict,
    *,
    letters: tuple[str, ...],
    client: Any,
    clips: list[HighlightClip],
    labels: dict[str, str],
    use_stored: bool = False,
) -> dict[str, str]:
    """자체전 묶음 전송(ADR-X-0010) — 묶음마다 따로 analysis-results 로 보낸다. metadata 를 제자리 갱신.

    두 묶음 모두 원 신청 id·teamId 로 나가고 scrimmageSide 로 구분된다(B 경기 행은 서버가 찾거나
    만든다 — 같은 묶음을 다시 보내면 같은 행에 덮어쓴다). 클립이 0개여도 보낸다. 최종 점수는
    싣지 않는다 — B 경기 점수(신청 점수 뒤집기)는 FinePlay 서버가 만든다. use_stored 면 기록해 둔
    묶음 payload 를 먼저 쓴다(관문만 다시 적용).
    """
    sides = fineplay_scrimmage.bundle_sides(metadata) or {}
    manifest = metadata.get("manifest") or {}
    rid = metadata.get("analysis_request_id")
    team_id = (manifest.get("team") or {}).get("teamId")
    include_analysis = fineplay_xfp_enabled(metadata)
    stored = fineplay_scrimmage.bundles(metadata) if use_stored else {}
    statuses: dict[str, str] = {}
    for letter in letters:
        side = sides[letter]
        payload = (stored.get(letter) or {}).get("result_payload")
        if isinstance(payload, dict):
            payload = dict(payload)
        else:
            payload = _build_clip_result_payload(
                db, clips, job,
                our_side=side,
                labels=labels,
                rid=rid,
                team_id=team_id,
                lineup=fineplay_scrimmage.bundle_lineup(metadata, letter),
                include_analysis=include_analysis,
                render_scene_motion_mp4=bool(metadata.get("include_scene_motion_mp4")),
                scrimmage_side=letter,
            )
        payload = fineplay_prepare_payload(payload, metadata)
        try:
            client.post_results(payload)
            status = "sent"
        except Exception as exc:  # noqa: BLE001 - 한 묶음 실패가 다른 묶음 전송을 막지 않는다
            status = f"failed: {exc}"
        fineplay_scrimmage.record(metadata, letter, side=side, status=status, payload=payload,
                                  include_analysis=include_analysis)
        statuses[letter] = status
    return statuses


def _competition_team_id(fpc_match_id: str, side: str) -> str:
    """대회 팀 ID 합성 — 경기+사이드. 신청이 없어 FinePlay teamId 가 없으므로 우리가 만든다.
    재전송해도 같은 값이라 FinePlay 매칭이 보존된다(핸드오프 스펙 §2-4·§3)."""
    return f"{fpc_match_id}:{side}"


def _competition_player_id(team_id: str, jersey: str) -> str:
    """대회 선수 ID 합성 — {fpcTeamId}:{등번호}. 경기 안에서 유일하기만 하면 된다(§3)."""
    return f"{team_id}:{jersey}"


_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _iso_datetime(value: Any) -> str:
    """'2026-05-31 15:00:00' → '2026-05-31T15:00:00'.

    수신부는 **요청 본문 파싱 단계**에서 형식을 본다 — 날짜와 시각 사이가 공백이면
    거기서 400(code=VF)으로 떨어진다. 화면이 무엇을 보내든 **나가는 모양은 우리가
    정한다** — 계약을 지키는 건 보내는 쪽 일이고, 한 곳에서 막아야 또 안 샌다.

    시각이 없는 날짜만(`2026-05-31`)은 그대로 둔다. 없는 시각을 자정으로 지어내면
    "15시 경기" 가 조용히 "0시 경기" 가 된다.
    """
    text = str(value or "").strip()
    if not text or _DATE_ONLY_RE.fullmatch(text):
        return text
    # 날짜 뒤의 공백만 T 로 바꾼다. 뒤쪽(타임존 등)은 건드리지 않는다.
    candidate = re.sub(r"^(\d{4}-\d{2}-\d{2})[ \t]+", r"\1T", text)
    try:
        return datetime.fromisoformat(candidate).isoformat()
    except ValueError:
        # 시각이 아니다(예: "2026-05-31 경기 하이라이트"). **원본 그대로** 돌려준다 —
        # 반쯤 바꿔 놓으면 제목 한가운데 T 가 박힌다.
        return text


def _iso_times(value: Any) -> Any:
    """payload 안의 **모든 시각**을 ISO-8601 로 맞춘다.

    수신부 규칙은 playedAt 하나가 아니라 시각 필드 전부에 걸린다. 필드 이름을 하나씩
    적어 두면 나중에 필드가 늘 때 또 샌다 — **나가기 직전에 통째로 훑는다.**

    datetime/date 객체도 여기서 잡는다. json 직렬화가 str() 로 떨어지면 날짜와 시각
    사이에 공백이 들어가고, 그게 정확히 수신부가 400 을 내는 모양이다.

    시각이 아닌 글자는 건드리지 않는다 — 날짜로 시작하는 제목이 있을 수 있다.
    """
    if isinstance(value, dict):
        return {key: _iso_times(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_iso_times(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return _iso_datetime(value)
    return value


def _build_competition_payload(
    db: Session,
    clips: list[HighlightClip],
    job: HighlightJob,
    *,
    competition: dict,
    match: dict,
    labels: dict[str, str],
    on_clip: Callable[[str], None] | None = None,
) -> tuple[dict, dict]:
    """사전 작업 매치 → 대회 인입(competition-results) payload (핸드오프 스펙 §2-2).

    analysis-results 는 신청 단위라 한 팀 관점 payload 를 홈/어웨이 따로 보냈다. 대회는
    신청이 없어 teamId/playerId 가 없다 — 두 팀을 한 payload 에 담고, 팀은 fpcTeamId(경기+
    사이드), 선수는 fpcPlayerId(fpcTeamId+등번호)로 우리가 합성해 가리킨다. 클립 분석 조립은
    기존 사이드별 로직(_build_clip_result_payload)을 그대로 재사용하되, 라인업에 fpcPlayerId 를
    playerId 로 심어 involvedPlayers 가 그 키로 묶이게 한다(합성 ID 는 콜론이 있어 userId 로
    오인되지 않는다). 라인업 없는 팀 클립은 익명으로 그 팀에 귀속된다(§4-2, 미가입 선수 허용).
    """
    metadata = dict(job.job_metadata or {})
    fpc_match_id = str(match.get("fpcMatchId") or "").strip()
    links = dict(metadata.get("links") or {})

    match_meta: dict = {}
    if metadata.get("match_id"):
        try:
            m = db.get(Match, UUID(str(metadata["match_id"])))
            match_meta = (m.metadata_json if m else None) or {}
        except (ValueError, TypeError):
            match_meta = {}
    team_names = {
        "home": str(match_meta.get("home_team") or labels.get("home") or ""),
        "away": str(match_meta.get("away_team") or labels.get("away") or ""),
    }

    teams: list[dict] = []
    warnings: list[str] = []
    seen_clip_keys: set[str] = set()
    merged_clips: list[dict] = []
    profiles_by_id: dict[str, dict] = {}

    for side in ("home", "away"):
        team_id = _competition_team_id(fpc_match_id, side)
        link = links.get(side) or {}
        raw_lineup = list(link.get("lineup") or [])

        players_block: list[dict] = []
        injected_lineup: list[dict] = []
        for entry in raw_lineup:
            if not isinstance(entry, dict):
                continue
            jersey = str(entry.get("jerseyNumber") or entry.get("number") or "").strip()
            if not jersey:
                continue
            pid = _competition_player_id(team_id, jersey)
            player: dict = {
                "fpcPlayerId": pid,
                "name": str(entry.get("name") or "").strip(),
            }
            # 수신부 DTO 는 jerseyNumber 가 Integer — 숫자일 때만 싣는다(조끼 배번은 숫자).
            if jersey.isdigit():
                player["jerseyNumber"] = int(jersey)
            position = str(entry.get("position") or "").strip()
            if position:
                player["position"] = position
            players_block.append(player)
            # 매칭 재사용을 위해 fpcPlayerId 를 playerId 로 심는다.
            inj = dict(entry)
            inj["jerseyNumber"] = jersey
            inj["playerId"] = pid
            injected_lineup.append(inj)

        teams.append({
            "fpcTeamId": team_id,
            "name": team_names.get(side) or side,
            "side": side.upper(),
            "players": players_block,
        })
        if not raw_lineup:
            warnings.append(f"{side} 라인업 없음 — 해당 팀 클립은 익명 귀속")

        # 이 팀 관점 클립 조립 재사용 — 자기 팀 클립만, 자기(합성) 라인업으로 재매칭.
        side_payload = _build_clip_result_payload(
            db, clips, job,
            our_side=side,
            labels=labels,
            rid=fpc_match_id,
            team_id=team_id,
            lineup=injected_lineup,
            side_filter=side,
            include_analysis=True,
            render_scene_motion_mp4=bool(metadata.get("include_scene_motion_mp4")),
            on_clip=on_clip,
            # 대회 결과는 unknownRef 계약이 없다 — 지금처럼 보낸다.
            hide_unknown_actors=False,
        )
        for clip in side_payload.get("clips") or []:
            key = str(clip.get("clipKey") or clip.get("fpcClipId") or "")
            if not key or key in seen_clip_keys:
                # team_side 없는 옛 클립은 양쪽 조립에 다 걸린다 — 먼저 처리한 홈에만 귀속.
                continue
            seen_clip_keys.add(key)
            clip["fpcTeamId"] = team_id
            # 수신부 DTO 는 durationSeconds 가 Integer — float 이면 Jackson 역직렬화가 막힌다.
            hv = clip.get("highlightVideo")
            if isinstance(hv, dict) and hv.get("durationSeconds") is not None:
                try:
                    hv["durationSeconds"] = int(round(float(hv["durationSeconds"])))
                except (TypeError, ValueError):
                    hv.pop("durationSeconds", None)
            for p in clip.get("involvedPlayers") or []:
                pid = p.pop("playerId", None)
                if pid is None:
                    continue
                p["fpcPlayerId"] = str(pid)
                prof = profiles_by_id.setdefault(str(pid), {
                    "fpcPlayerId": str(pid),
                    "profile": {
                        "name": p.get("playerName"),
                        "jerseyNumber": (p.get("playerView") or {}).get("jerseyNumber"),
                        "clipCount": 0,
                        "bestClipScore": None,
                    },
                })
                prof["profile"]["clipCount"] += 1
                cs = p.get("clipScore")
                if cs is not None:
                    prev = prof["profile"]["bestClipScore"]
                    prof["profile"]["bestClipScore"] = cs if prev is None else max(prev, cs)
            merged_clips.append(clip)

    payload: dict = {
        "competition": {
            "fpcCompetitionId": str(competition.get("fpcCompetitionId") or "").strip(),
            "name": str(competition.get("name") or "").strip(),
        },
        "match": {"fpcMatchId": fpc_match_id},
        "teams": teams,
        "clips": merged_clips,
        "playerProfiles": list(profiles_by_id.values()),
        "pipelineVersion": FINEPLAY_PIPELINE_VERSION,
        "status": "DONE",
    }
    if competition.get("round"):
        payload["competition"]["round"] = str(competition["round"]).strip()
    if match.get("playedAt"):
        payload["match"]["playedAt"] = match["playedAt"]
    if match.get("venue"):
        payload["match"]["venue"] = str(match["venue"]).strip()

    summary = {
        "teams_with_lineup": len([t for t in teams if t["players"]]),
        "players": sum(len(t["players"]) for t in teams),
        "clips": len(merged_clips),
        "profiles": len(profiles_by_id),
        "warnings": warnings,
    }
    # 나가기 직전에 시각을 전부 ISO-8601 로 맞춘다. 화면이 무엇을 보내든,
    # 조립 과정에서 datetime 이 섞여 들어오든, 나가는 모양은 여기서 정해진다.
    return _iso_times(payload), summary


# 백그라운드 작업의 실패는 화면에 사유만 남는다 — 스택은 서버 로그에 남겨야
# 나중에 원인을 짚을 수 있다.
logger = logging.getLogger(__name__)


def _run_competition_send(
    match_id: UUID, job_id: str, competition: dict, match_body: dict, actor_id: str | None,
) -> None:
    """실제 전송 — 페이로드를 만들고 FinePlay 로 보낸다. 백그라운드에서 돈다.

    페이로드를 만드는 동안 클립마다 씬모션 mp4 를 렌더·업로드한다. 클립이 스무 개면
    몇 분이 걸려 요청 안에서는 게이트웨이가 끊는다 — 그래서 여기로 뺐다.
    결과는 잡 메타(competition_callback_status)에 남기고, 화면이 그걸 읽는다.
    """
    match_id = UUID(str(match_id))
    db = SessionLocal()
    try:
        clips = (
            db.query(HighlightClip)
            .filter(HighlightClip.match_id == match_id)
            .order_by(HighlightClip.order_index)
            .all()
        )
        job = db.get(HighlightJob, job_id)

        def finish(status: str, **extra) -> None:
            current_job = db.query(HighlightJob).filter_by(id=job_id).populate_existing().with_for_update().one()
            meta = dict(current_job.job_metadata or {})
            meta["competition_callback_status"] = status
            # 끝났으면 진행률은 치운다 — 남아 있으면 끝난 뒤에도 '처리 중' 으로 보인다.
            meta.pop("competition_progress", None)
            meta.update(extra)
            update_job(db, job_id, job_metadata=meta)

        # 여기서 그냥 return 하면 상태가 'sending' 에 박히고, 화면의 전송 버튼이
        # 영영 잠긴다 — 끝나지 않는 '대기 중' 이 된다. **모든 출구는 상태를 남긴다.**
        if job is None:
            logger.warning("대회 인입 — 잡이 없어 중단합니다 (job %s)", job_id)
            return
        if not clips:
            finish("failed: 보낼 클립이 없습니다 — 클립이 지워졌는지 확인하세요")
            return
        _job, _our_side, labels, _lineup = _clip_job_context(db, clips[0])

        # 진행률은 **잡 메타에 남긴다.** 화면 상태로만 들고 있으면 탭을 옮기거나
        # 새로고침하는 순간 사라지고, 다른 사람이 보면 아무것도 안 보인다.
        total = len(clips)
        seen: set[str] = set()

        def progress(phase: str, label: str, done: int) -> None:
            current = db.query(HighlightJob).filter_by(id=job_id).populate_existing().one()
            meta = dict(current.job_metadata or {})
            meta["competition_progress"] = {
                "phase": phase,
                "done": done,
                "total": total,
                # 무거운 일은 클립마다 씬모션을 굽는 것이라 그게 곧 진행률이다.
                "percent": 0 if total <= 0 else min(100, round(done * 100 / total)),
                "label": label,
                "at": datetime.utcnow().isoformat(),
            }
            update_job(db, job_id, job_metadata=meta)

        def on_clip(clip_id: str) -> None:
            # 팀 사이드가 없는 옛 클립은 홈·어웨이 양쪽 조립에 다 걸린다 — 두 번 세지 않는다.
            if clip_id in seen:
                return
            seen.add(clip_id)
            progress("payload", f"클립 {len(seen)}/{total} 처리 중", len(seen))

        progress("payload", f"클립 {total}개 준비 중", 0)
        try:
            payload, summary = _build_competition_payload(
                db, clips, job, competition=competition, match=match_body, labels=labels,
                on_clip=on_clip,
            )
        except Exception as exc:  # noqa: BLE001 - 어떤 실패든 화면에 사유가 남아야 한다
            logger.exception("대회 인입 페이로드 생성 실패 %s", job_id)
            finish(f"failed: 페이로드 생성 실패 — {exc}")
            return

        if not payload["clips"]:
            finish("failed: 보낼 클립이 없습니다 (클립 팀 사이드 태깅 확인)")
            return

        client = fineplay_default_client()
        if not client.configured:
            finish("skipped (FINEPLAY_API_TOKEN 미설정)",
                   competition_payload=payload, competition_summary=summary)
            return

        progress("sending", "FinePlay 로 보내는 중", total)
        try:
            result = client.post_competition_results(payload)
        except Exception as exc:  # noqa: BLE001
            logger.exception("대회 인입 전송 실패 %s", job_id)
            finish(f"failed: {exc}", competition_payload=payload, competition_summary=summary)
            return

        code = int(result.get("status_code") or 0)
        rbody = result.get("body") if isinstance(result.get("body"), dict) else {}
        # 거절은 두 가지이고 **원인이 다르다.** 형식 오류는 본문 파싱에서 떨어진 것이라
        # 보낸 모양이 잘못된 것이고(예: 시각에 T 가 없음), 계약 위반은 파싱은 됐는데
        # 값이 규칙에 안 맞는 것이다(errors 에 위치가 찍힌다). 둘을 한 줄로 뭉뚱그리면
        # 화면만 보고는 어디를 고쳐야 할지 알 수 없다.
        def _rejection() -> str:
            if str(rbody.get("code") or "").upper() == "VF":
                return (f"형식 오류(본문 파싱) — {rbody.get('message') or 'Validation failed.'}"
                        " · 날짜·시각은 ISO-8601(2026-05-31T15:00:00)")
            if rbody.get("errors"):
                return f"계약 위반 — {rbody.get('errors')}"
            return str(rbody or "사유 없음")

        # 수신부가 알려 준 응답 세 가지를 **몸통으로** 가른다. 상태코드만 보면
        # 200 에 담겨 온 거절을 성공으로 적는다.
        #   {"code":"VF"}                    형식 오류 — 본문 파싱에서 떨어졌다
        #   {"accepted":false,"errors":[…]}  계약 위반 — 값이 규칙에 안 맞는다
        #   {"accepted":true,"stored":{…}}   정상 저장
        rejected = (str(rbody.get("code") or "").upper() == "VF"
                    or rbody.get("accepted") is False)
        if rejected:
            status_label = f"rejected({code}): {_rejection()}"
        elif rbody.get("accepted") is True:
            # 무엇이 저장됐는지 같이 남긴다 — 형식 오류는 수신부에 기록도 로그도
            # 안 남으므로, '보냈는데 없다' 를 가릴 근거가 우리 쪽에만 있다.
            stored = rbody.get("stored")
            detail = ""
            if isinstance(stored, dict) and stored:
                detail = " · 저장 " + ", ".join(
                    f"{key}={value}" for key, value in list(stored.items())[:4]
                )
            status_label = f"sent{detail}"
        elif code == 200:
            status_label = "sent"
        elif code == 501:
            # 수신부가 계약 검증은 통과했으나 아직 저장 미구현 — 실패 아님(핸드오프 상태).
            status_label = "contract-ok (수신부 저장 준비 중 · 501)"
        elif code == 400:
            status_label = f"rejected(400): {_rejection()}"
        else:
            status_label = f"failed: HTTP {code} {rbody}"
        finish(status_label, competition_payload=payload, competition_summary=summary)

        if code in (200, 501):
            actor = db.get(User, actor_id) if actor_id else None
            _audit(
                db, "COMPETITION_RESULT_SENT", "highlight_job",
                actor=actor, target_id=job_id,
                details={"fpcMatchId": match_body.get("fpcMatchId"), "http_status": code, **summary},
            )
    finally:
        db.close()


@app.post("/api/highlight/clip-results/matches/{match_id}/cancel-competition")
def clip_result_cancel_competition(
    match_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """대기·진행 중인 대회 인입 전송을 취소한다.

    전송이 거절되거나 서버가 도중에 죽으면 상태가 'sending' 에 박히고, 그러면 화면의
    전송 버튼이 **영영 잠긴다.** 다시 보낼 방법이 없어지므로 손으로 풀 수 있어야 한다.

    이미 끝난 전송은 건드리지 않는다 — 취소는 '아직 안 끝난 것' 에만 걸린다.
    """
    clips = (
        db.query(HighlightClip)
        .filter(HighlightClip.match_id == match_id)
        .order_by(HighlightClip.order_index)
        .all()
    )
    if not clips:
        raise HTTPException(status_code=404, detail="이 매치에 클립이 없습니다.")
    job, _our_side, _labels, _lineup = _clip_job_context(db, clips[0])
    if not job:
        raise HTTPException(status_code=409, detail="클립의 원본 잡이 없습니다.")

    canceled = cancel_competition_send(db, job.id)
    _audit(
        db, "COMPETITION_SEND_CANCELED", "highlight_job",
        actor=user, target_id=job.id, details={"queued_rows": canceled},
    )
    return {"canceled": canceled}


@app.post("/api/highlight/clip-results/matches/{match_id}/send-competition")
def clip_result_send_competition(
    match_id: UUID,
    body: dict = Body(default={}),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    """사전 작업 매치의 클립을 대회 인입(competition-results)으로 앱에 보낸다.

    분석 신청 없이 보내는 경로 — 팀은 이름, 선수는 등번호+이름으로 싣고 매칭은 FinePlay
    스테이징에서 한다(신청 연결·콜백 held 를 우회). 재전송은 fpcMatchId 로 멱등.

    body: {competition:{fpcCompetitionId,name,round?}, match:{fpcMatchId?,playedAt?,venue?}}
    fpcMatchId 생략 시 잡의 사전작업 ID(pre-xxxx)를 멱등키로 쓴다.
    """
    clips = (
        db.query(HighlightClip)
        .filter(HighlightClip.match_id == match_id)
        .order_by(HighlightClip.order_index)
        .all()
    )
    if not clips:
        raise HTTPException(status_code=404, detail="이 매치에 클립이 없습니다.")
    job, _our_side, labels, _lineup = _clip_job_context(db, clips[0])
    if not job:
        raise HTTPException(status_code=409, detail="클립의 원본 잡이 없습니다.")
    metadata = dict(job.job_metadata or {})
    if not metadata.get("standalone"):
        raise HTTPException(status_code=409, detail="대회 인입은 사전 작업 매치에만 쓸 수 있습니다.")

    competition = dict(body.get("competition") if isinstance(body.get("competition"), dict) else {})
    if not str(competition.get("fpcCompetitionId") or "").strip():
        # 수신부 검증이 필수로 막는다 — 왕복 전에 여기서 명확히 알린다.
        raise HTTPException(status_code=400, detail="competition.fpcCompetitionId 는 필수입니다.")
    match_body = dict(body.get("match") if isinstance(body.get("match"), dict) else {})
    if not str(match_body.get("fpcMatchId") or "").strip():
        match_body["fpcMatchId"] = str(metadata.get("analysis_request_id") or f"match:{match_id}")

    # 씬모션 mp4 포함 여부(기본 false). 전송은 백그라운드에서 돌고 _build_competition_payload
    # 가 job.job_metadata 를 새로 읽으므로, 큐에 넣기 전에 잡 메타에 저장해 둔다.
    metadata["include_scene_motion_mp4"] = bool(body.get("includeSceneMotionMp4"))
    update_job(db, job.id, job_metadata=metadata)

    status = enqueue_competition_send(db, job.id, {
        "match_id": str(match_id), "job_id": job.id,
        "competition": competition, "match_body": match_body,
        "actor_id": getattr(user, "id", None),
    })
    return {
        "callback_status": status,
        "sent": False,
        "queued": True,
        "clips": len(clips),
    }


def _require_operator_job(db: Session, job_id: str, user: User) -> HighlightJob:
    job = db.get(HighlightJob, job_id)
    if not job or job.mode != "operator":
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    if not _is_superuser(user) and job.owner_id != user.id:
        raise HTTPException(status_code=403, detail="본인 업로드만 접근할 수 있습니다.")
    return job


def _require_highlight_job_export_access(db: Session, job_id: str, user: User) -> HighlightJob:
    job = db.get(HighlightJob, job_id)
    if not job or not job.export_path:
        raise HTTPException(status_code=404, detail="Export not found")
    if job.mode == "operator" and job.owner_id == user.id:
        return job
    if not _is_superuser(user):
        raise HTTPException(status_code=403, detail="Superadmin only")
    return job


@app.post("/api/highlight/operator-jobs")
async def create_operator_job(
    video: UploadFile | None = File(default=None),
    reference_image: UploadFile | None = File(default=None),
    source_url: str = Form(""),
    jersey_number: str = Form(""),
    player_name: str = Form(""),
    uniform_color: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    source_url = source_url.strip()
    jersey_number = jersey_number.strip()
    player_name = player_name.strip()
    uniform_color = uniform_color.strip()
    has_file = video is not None and bool(video.filename)
    has_reference = reference_image is not None and bool(reference_image.filename)
    if not has_file and not source_url:
        raise HTTPException(status_code=400, detail="영상 파일 또는 링크가 필요합니다.")
    if has_file and source_url:
        raise HTTPException(status_code=400, detail="파일과 링크 중 하나만 업로드하세요.")
    if not jersey_number:
        raise HTTPException(status_code=400, detail="선수 등번호를 입력하세요.")
    if not player_name:
        raise HTTPException(status_code=400, detail="선수 이름을 입력하세요.")
    if not uniform_color:
        raise HTTPException(status_code=400, detail="유니폼 색을 선택하세요.")
    if not has_reference:
        raise HTTPException(status_code=400, detail="분석할 선수 이미지를 등록하세요.")

    display_name = f"{player_name} ({jersey_number})"
    player_fields = {
        "jersey_number": jersey_number,
        "player_name": player_name,
        "uniform_color": uniform_color,
    }

    job_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()

    assert reference_image is not None
    ref_suffix = Path(reference_image.filename or "ref.png").suffix or ".png"
    reference_path = upload_dir() / f"{job_id}_ref{ref_suffix}"
    try:
        with reference_path.open("wb") as ref_file:
            shutil.copyfileobj(reference_image.file, ref_file)
    finally:
        await reference_image.close()
    player_fields["reference_image_path"] = str(reference_path)

    if has_file:
        assert video is not None
        suffix = Path(video.filename or "video.mp4").suffix or ".mp4"
        upload_path = upload_dir() / f"{job_id}{suffix}"
        try:
            with upload_path.open("wb") as out_file:
                shutil.copyfileobj(video.file, out_file)
        finally:
            await video.close()
        metadata = {
            "source_type": "file",
            "display_name": display_name,
            **player_fields,
            "uploaded_by": user.name,
            "progress": {"phase": "ready", "percent": 100, "detail": "업로드 완료", "updated_at": now},
        }
        job = HighlightJob(
            id=job_id,
            owner_id=user.id,
            status="ready",
            mode="operator",
            original_filename=video.filename or "video.mp4",
            upload_path=str(upload_path),
            job_metadata=metadata,
        )
        db.add(job)
        db.commit()
        return {"job_id": job_id, "status": "ready"}

    metadata = {
        "source_type": "link",
        "source_url": source_url,
        "display_name": display_name,
        **player_fields,
        "uploaded_by": user.name,
        "progress": {"phase": "queued", "percent": 0, "detail": "링크 업로드됨", "updated_at": now},
    }
    job = HighlightJob(
        id=job_id,
        owner_id=user.id,
        status="queued",
        mode="operator",
        original_filename=display_name,
        job_metadata=metadata,
    )
    db.add(job)
    db.commit()
    return {"job_id": job_id, "status": "queued"}


@app.get("/api/highlight/operator-jobs")
def list_operator_jobs(
    scope: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    query = db.query(HighlightJob).filter(HighlightJob.mode == "operator")
    # Non-superusers always see only their own jobs. Superusers see everything by
    # default (the admin process list), but can request scope=mine to limit the
    # result to the clips they uploaded themselves (the "my clips" view).
    if not _is_superuser(user) or scope == "mine":
        query = query.filter(HighlightJob.owner_id == user.id)
    rows = query.order_by(desc(HighlightJob.created_at)).all()

    owner_ids = {row.owner_id for row in rows if row.owner_id}
    name_map: dict[str, str] = {}
    if owner_ids:
        for owner in db.query(User).filter(User.id.in_(owner_ids)).all():
            name_map[owner.id] = owner.name

    result = []
    for row in rows:
        data = serialize_job(row)
        data["owner_name"] = name_map.get(row.owner_id) if row.owner_id else None
        result.append(data)
    return result


@app.get("/api/highlight/operator-jobs/{job_id}")
def get_operator_job(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    job = _require_operator_job(db, job_id, user)
    data = serialize_job(job)
    if job.owner_id:
        owner = db.get(User, job.owner_id)
        data["owner_name"] = owner.name if owner else None
    return data


@app.delete("/api/highlight/operator-jobs/{job_id}")
def delete_operator_job(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    job = _require_operator_job(db, job_id, user)
    delete_job_files(job)
    db.delete(job)
    db.commit()
    return {"ok": True}


@app.post("/api/highlight/operator-jobs/{job_id}/fetch")
def fetch_operator_job_link(
    job_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job = _require_operator_job(db, job_id, user)
    metadata = job.job_metadata or {}
    if metadata.get("source_type") != "link":
        raise HTTPException(status_code=400, detail="링크 업로드가 아닙니다.")
    if job.upload_path and Path(job.upload_path).exists():
        return {"status": "ready"}
    background_tasks.add_task(download_link_for_job, job_id)
    return {"status": "downloading"}


@app.get("/api/highlight/operator-jobs/{job_id}/video")
def serve_operator_video(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    job = _require_operator_job(db, job_id, user)
    video_path = Path(job.upload_path) if job.upload_path else None
    if not video_path or not video_path.exists():
        raise HTTPException(status_code=404, detail="영상 파일을 찾을 수 없습니다.")
    suffix = video_path.suffix.lower()
    media_type = "video/mp4" if suffix in {".mp4", ".m4v", ".mov"} else f"video/{suffix.lstrip('.')}"
    return _serve_file_with_range(video_path, request, media_type)


@app.get("/api/highlight/operator-jobs/{job_id}/reference")
def serve_operator_reference(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    job = _require_operator_job(db, job_id, user)
    ref = (job.job_metadata or {}).get("reference_image_path")
    ref_path = Path(ref) if ref else None
    if not ref_path or not ref_path.exists():
        raise HTTPException(status_code=404, detail="선수 이미지를 찾을 수 없습니다.")
    suffix = ref_path.suffix.lower().lstrip(".") or "png"
    media_type = "image/jpeg" if suffix in {"jpg", "jpeg"} else f"image/{suffix}"
    return _serve_file_with_range(ref_path, request, media_type)


@app.post("/api/highlight/operator-jobs/{job_id}/clips")
def cut_operator_clips(
    job_id: str,
    background_tasks: BackgroundTasks,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job = _require_operator_job(db, job_id, user)
    if not job.upload_path or not Path(job.upload_path).exists():
        raise HTTPException(status_code=409, detail="원본 영상이 아직 준비되지 않았습니다.")
    job=db.query(HighlightJob).filter(HighlightJob.id==job_id).with_for_update().populate_existing().one()
    if job.status in ('processing','merging'):
        raise HTTPException(409,'이 작업은 이미 처리 중입니다.')
    labels = body.get("labels")
    if not isinstance(labels, list) or not labels:
        raise HTTPException(status_code=400, detail="라벨이 없습니다.")
    try:
        label_secs = [float(x) for x in labels]
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="라벨 형식이 올바르지 않습니다.") from exc
    before = float(body.get("before", 7.0))
    after = float(body.get("after", 4.0))
    update_job(db,job_id,status='processing',error_message=None)
    background_tasks.add_task(cut_clips_for_job, job_id, label_secs, before, after)
    return {"status": "processing", "count": len(label_secs)}


@app.post("/api/highlight/operator-jobs/{job_id}/clips/{clip_name}/trim")
def trim_operator_clip(
    job_id: str,
    clip_name: str,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job = _require_operator_job(db, job_id, user)
    if not job.upload_path or not Path(job.upload_path).exists():
        raise HTTPException(status_code=409, detail="원본 영상을 찾을 수 없습니다.")
    try:
        start = float(body.get("start"))
        end = float(body.get("end"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="start/end가 올바르지 않습니다.") from exc
    if end <= start:
        raise HTTPException(status_code=400, detail="end는 start보다 커야 합니다.")
    try:
        clip_path = safe_clip_path(job_id, clip_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    from .highlight_jobs import _ffmpeg_cut

    if not _ffmpeg_cut(Path(job.upload_path), clip_path, start, end - start):
        raise HTTPException(status_code=500, detail="클립 트림에 실패했습니다.")

    metadata = dict(job.job_metadata or {})
    clip_info = metadata.get("clip_info") or []
    for clip in clip_info:
        if clip.get("name") == clip_name:
            clip["start"] = round(start, 2)
            clip["end"] = round(end, 2)
            break
    metadata["clip_info"] = clip_info
    update_job(db, job_id, job_metadata=metadata)
    return {"ok": True}


@app.post("/api/highlight/operator-jobs/{job_id}/merge")
def merge_operator_clips(
    job_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job = _require_operator_job(db, job_id, user)
    clips = (job.job_metadata or {}).get("clips") or []
    if not clips:
        raise HTTPException(status_code=400, detail="합칠 클립이 없습니다.")
    from .highlight_render_queue import enqueue
    return {"status": "render_queued", "render_queue": enqueue(db, job_id, "operator")}


@app.post("/api/highlight/operator-jobs/{job_id}/complete")
def complete_operator_job(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job = _require_operator_job(db, job_id, user)
    if job.status != "done" or not job.export_path or not Path(job.export_path).exists():
        raise HTTPException(status_code=409, detail="완성된 결과물이 아직 없습니다.")
    metadata = dict(job.job_metadata or {})
    # 원본은 완성되면 삭제하고 결과물(export)만 보존한다.
    if job.upload_path:
        try:
            Path(job.upload_path).unlink(missing_ok=True)
        except Exception:
            pass
    # 분석용 선수 기준 이미지도 함께 삭제한다.
    ref = metadata.get("reference_image_path")
    if ref:
        try:
            Path(ref).unlink(missing_ok=True)
        except Exception:
            pass
        metadata.pop("reference_image_path", None)
    metadata["completed"] = True
    metadata["completed_at"] = datetime.utcnow().isoformat()
    update_job(db, job_id, upload_path=None, job_metadata=metadata)
    return {"ok": True}


@app.get("/api/highlight/player-jobs/{job_id}/video")
def serve_player_video(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user_id: str | None = Depends(_get_authenticated_user_id),
):
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    job = _require_player_job(db, job_id)
    metadata = job.job_metadata or {}
    proxy_path = job_dir(job_id) / "proxy.mp4"
    if metadata.get("proxy_file") and proxy_path.exists():
        return _serve_file_with_range(proxy_path, request, "video/mp4")
    video_path = Path(job.upload_path) if job.upload_path else None
    if not video_path or not video_path.exists():
        raise HTTPException(status_code=404, detail="영상 파일을 찾을 수 없습니다.")
    suffix = video_path.suffix.lower()
    media_type = "video/mp4" if suffix in {".mp4", ".m4v", ".mov"} else f"video/{suffix.lstrip('.')}"
    return _serve_file_with_range(video_path, request, media_type)


@app.post("/api/highlight/player-jobs/{job_id}/proxy")
def make_player_proxy(
    job_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user_id: str | None = Depends(_get_authenticated_user_id),
):
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    job = _require_player_job(db, job_id)
    metadata = dict(job.job_metadata or {})
    if metadata.get("proxy_file"):
        proxy_path = job_dir(job_id) / str(metadata["proxy_file"])
        proxy_w, proxy_h = probe_video_dimensions(proxy_path) if proxy_path.exists() else (0, 0)
        if proxy_w > 0 and proxy_h > 0:
            return {"status": "done", "proxy_file": metadata["proxy_file"]}
        metadata["proxy_file"] = None
        metadata["proxy_status"] = "error"
        update_job(db, job_id, job_metadata=metadata)
    if metadata.get("proxy_status") == "running":
        return {"status": "running"}
    metadata["proxy_status"] = "running"
    update_job(db, job_id, job_metadata=metadata)
    background_tasks.add_task(create_player_proxy_for_job, job_id)
    return {"status": "running"}


@app.get("/api/highlight/player-jobs/{job_id}/detections")
def serve_player_detections(
    job_id: str,
    db: Session = Depends(get_db),
    user_id: str | None = Depends(_get_authenticated_user_id),
):
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    job = _require_player_job(db, job_id)
    detections, fps = _load_player_detection(job)
    metadata = job.job_metadata or {}
    frames: dict[int, list[dict]] = {}
    for row in detections.itertuples(index=False):
        frames.setdefault(int(row.frame), []).append({
            "cls": row.class_name,
            "tid": int(row.track_id),
            "cx": float(row.cx),
            "cy": float(row.cy),
            "w": float(row.w),
            "h": float(row.h),
        })
    sorted_frames = sorted(frames.keys())
    stride = sorted_frames[1] - sorted_frames[0] if len(sorted_frames) > 1 else 3
    return {
        "job_id": job_id,
        "fps": fps,
        "stride": int(stride),
        "video_w": int(metadata.get("video_w") or 0),
        "video_h": int(metadata.get("video_h") or 0),
        "frames": frames,
    }


@app.get("/api/highlight/player-jobs/{job_id}/events")
def list_player_possession_events(
    job_id: str,
    db: Session = Depends(get_db),
    user_id: str | None = Depends(_get_authenticated_user_id),
):
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    job = _require_player_job(db, job_id)
    metadata = job.job_metadata or {}
    return {
        "job_id": job_id,
        "fps": float(metadata.get("fps") or 30.0),
        "event_count": len(metadata.get("events") or []),
        "events": metadata.get("events") or [],
    }


@app.post("/api/highlight/player-jobs/{job_id}/preview")
def preview_player_job_clips(
    job_id: str,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user_id: str | None = Depends(_get_authenticated_user_id),
):
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    job = _require_player_job(db, job_id)
    from .player_clip_extract import CLIP_PAD_AFTER, CLIP_PAD_BEFORE, compute_player_segments

    track_ids = [int(track_id) for track_id in (body.get("track_ids") or [])]
    track_windows = body.get("track_windows") or []
    direct_marks = [float(sec) for sec in (body.get("direct_marks") or [])]
    if not track_ids and not track_windows and not direct_marks:
        return {"job_id": job_id, "clip_count": 0, "segments": []}

    detections, fps = _load_player_detection(job)
    segments = compute_player_segments(
        detections,
        fps,
        track_ids,
        pad_before=float(body.get("pad_before", CLIP_PAD_BEFORE)),
        pad_after=float(body.get("pad_after", CLIP_PAD_AFTER)),
        exclude_intervals=[tuple(interval) for interval in (body.get("exclude_intervals") or [])],
        track_windows=_player_track_windows(body, fps),
        extra_involve_secs=direct_marks,
    )
    total_seconds = round(sum(item["end"] - item["start"] for item in segments), 1)
    return {
        "job_id": job_id,
        "clip_count": len(segments),
        "total_seconds": total_seconds,
        "segments": segments,
    }


@app.post("/api/highlight/player-jobs/{job_id}/extract")
def extract_player_job_clips(
    job_id: str,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user_id: str | None = Depends(_get_authenticated_user_id),
):
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    job = _require_player_job(db, job_id)
    from .player_clip_extract import CLIP_PAD_AFTER, CLIP_PAD_BEFORE, extract_player_clips

    track_ids = [int(track_id) for track_id in (body.get("track_ids") or [])]
    track_windows = body.get("track_windows") or []
    direct_marks = [float(sec) for sec in (body.get("direct_marks") or [])]
    if not track_ids and not track_windows and not direct_marks:
        raise HTTPException(status_code=400, detail="선수를 한 명 이상 지정하세요.")
    if not job.upload_path or not Path(job.upload_path).exists():
        raise HTTPException(status_code=400, detail="원본 영상을 찾을 수 없습니다.")

    detections, fps = _load_player_detection(job)
    clip_paths, segment_metadata = extract_player_clips(
        job.upload_path,
        detections,
        fps,
        track_ids,
        str(job_dir(job_id)),
        pad_before=float(body.get("pad_before", CLIP_PAD_BEFORE)),
        pad_after=float(body.get("pad_after", CLIP_PAD_AFTER)),
        exclude_intervals=[tuple(interval) for interval in (body.get("exclude_intervals") or [])],
        track_windows=_player_track_windows(body, fps),
        extra_involve_secs=direct_marks,
    )
    clip_files = [Path(path).name for path in clip_paths]
    metadata = dict(job.job_metadata or {})
    metadata.update({
        "clips": clip_files,
        "selected": {name: False for name in clip_files},
        "clip_timestamps": {
            item["clip"]: {"start": item["start"], "end": item["end"]}
            for item in segment_metadata
            if item.get("clip")
        },
        "player_segments": segment_metadata,
        "extracted_track_ids": track_ids or sorted({int(window[0]) for window in track_windows}),
    })
    update_job(db, job_id, clips_dir=str(clips_dir(job_id)), job_metadata=metadata)
    return {
        "job_id": job_id,
        "clip_count": len(clip_files),
        "clips": clip_files,
        "segments": segment_metadata,
    }


def _serve_file_with_range(path: Path, request: Request, media_type: str, headers: dict[str, str] | None = None):
    file_size = path.stat().st_size
    base_headers = {"Accept-Ranges": "bytes", **(headers or {})}
    range_header = request.headers.get("range")
    if not range_header:
        return FileResponse(str(path), media_type=media_type, headers=base_headers)

    try:
        unit, _, byte_range = range_header.partition("=")
        if unit.strip().lower() != "bytes":
            raise ValueError("unsupported range unit")
        start_raw, _, end_raw = byte_range.partition("-")
        start = int(start_raw) if start_raw.strip() else 0
        end = int(end_raw) if end_raw.strip() else file_size - 1
    except Exception:
        return FileResponse(str(path), media_type=media_type, headers=base_headers)

    start = max(0, start)
    end = min(end, file_size - 1)
    if start > end:
        start = 0
        end = file_size - 1
    length = end - start + 1

    def iter_file():
        with path.open("rb") as file_obj:
            file_obj.seek(start)
            remaining = length
            while remaining > 0:
                chunk = file_obj.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    range_headers = {
        **base_headers,
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Content-Length": str(length),
    }
    return StreamingResponse(iter_file(), status_code=206, headers=range_headers, media_type=media_type)


@app.get("/api/highlight/jobs")
def list_highlight_jobs(
    limit: int = Query(20, ge=1, le=100),
    mode: str | None = Query(None),
    # 종목이 오면 그 종목 것만 준다. 농구 탭에서 축구 결과물이 보이면 안 된다.
    sport: str | None = Query(None),
    # brief=1 이면 무거운 메타데이터(result_payload·clips)를 빼고 개수만 준다.
    # 목록 화면은 그 내용을 안 쓰는데 job 하나가 최대 22KB 라 조회가 초 단위로
    # 늘어졌다. 기존 호출부를 깨지 않으려고 옵트인으로 둔다.
    brief: bool = Query(False),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    query = db.query(HighlightJob)
    if mode:
        query = query.filter(HighlightJob.mode == mode)
    if sport:
        wanted = normalize_sport(sport)
        column = HighlightJob.job_metadata["sport"].astext
        # 거르기는 limit 앞에서 해야 한다. 뒤에서 걸러내면 100건을 읽어 농구 3건만
        # 남는 식으로 목록이 잘린다.
        query = (query.filter(or_(column.is_(None), column == DEFAULT_SPORT))
                 if wanted == DEFAULT_SPORT else query.filter(column == wanted))
    rows = query.order_by(desc(HighlightJob.created_at)).limit(limit).all()
    from .highlight_render_queue import attach_queue_status
    return attach_queue_status(db, [serialize_job(row, brief=brief) for row in rows])


@app.get("/api/highlight/jobs/{job_id}")
def get_highlight_job(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job = db.get(HighlightJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    from .highlight_render_queue import attach_queue_status
    return attach_queue_status(db, [serialize_job(job)])[0]


@app.get("/api/highlight/jobs/{job_id}/clips/{clip_name}")
def serve_highlight_clip(
    job_id: str,
    clip_name: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    if not db.get(HighlightJob, job_id):
        raise HTTPException(status_code=404, detail="Job not found")
    try:
        clip_path = safe_clip_path(job_id, clip_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not clip_path.exists():
        raise HTTPException(status_code=404, detail="Clip not found")
    return _serve_file_with_range(clip_path, request, "video/mp4")


@app.delete("/api/highlight/jobs/{job_id}/clips/{clip_name}")
def delete_highlight_clip(
    job_id: str,
    clip_name: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    job = db.get(HighlightJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    from .highlight_render_queue import ensure_editable
    ensure_editable(db, job)
    try:
        clip_path = safe_clip_path(job_id, clip_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clip_path.unlink(missing_ok=True)
    metadata = dict(job.job_metadata or {})
    metadata["clips"] = [name for name in (metadata.get("clips") or []) if name != clip_name]
    if isinstance(metadata.get("selected"), dict):
        metadata["selected"] = {
            name: value for name, value in metadata["selected"].items()
            if name != clip_name
        }
    if isinstance(metadata.get("clip_timestamps"), dict):
        metadata["clip_timestamps"].pop(clip_name, None)
    update_job(db, job_id, job_metadata=metadata)
    return {"ok": True}


@app.post("/api/highlight/jobs/{job_id}/export")
def export_highlight_job(
    job_id: str,
    body: dict = Body(...),
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    from .highlight_render_queue import active_task, describe, enqueue, lock_job
    job = db.get(HighlightJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job = lock_job(db, job_id)
    existing = active_task(db, job_id)
    if existing:
        return {"ok": True, "export_ready": False, "render_queue": describe(db, existing)}
    if job.status != "done" and not (job.status == "error" and (job.job_metadata or {}).get("export_selection")):
        raise HTTPException(status_code=409, detail="Job is not completed yet")

    selected = body.get("selected", [])
    order = body.get("order", selected)
    if not isinstance(selected, list) or not selected:
        raise HTTPException(status_code=400, detail="No clips selected")
    if not isinstance(order, list):
        raise HTTPException(status_code=400, detail="Invalid clip order")

    selected_set = {str(name) for name in selected}
    clip_paths: list[str] = []
    for raw_name in order:
        name = str(raw_name)
        if name not in selected_set:
            continue
        try:
            path = safe_clip_path(job_id, name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if path.exists():
            clip_paths.append(str(path))

    if not clip_paths:
        raise HTTPException(status_code=400, detail="None of the selected clips exist")

    job.job_metadata = {**(job.job_metadata or {}), "export_selection": [Path(path).name for path in clip_paths]}
    queued = enqueue(db, job_id, "export")
    return {"ok": True, "export_ready": False, "status": "render_queued", "render_queue": queued}


@app.get("/api/highlight/jobs/{job_id}/export/download")
def download_highlight_export(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(_require_session_user),
):
    job = _require_highlight_job_export_access(db, job_id, user)
    export_path = Path(job.export_path)
    if not export_path.exists():
        raise HTTPException(status_code=404, detail="Export file missing")
    filename = f"highlight_{job_id[:8]}.mp4"
    return _serve_file_with_range(
        export_path,
        request,
        "video/mp4",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.delete("/api/highlight/jobs/{job_id}")
def delete_highlight_job(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(_require_superuser),
):
    # Serialize deletion with manual publication before collecting child rows.
    job = db.query(HighlightJob).filter_by(id=job_id).with_for_update().one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    from .highlight_render_queue import ensure_editable
    ensure_editable(db, job)
    if job.mode == "manual":
        clip_ids = [clip.id for clip in db.query(HighlightClip).filter_by(job_id=job_id).all()]
        if clip_ids:
            db.query(HighlightClipAction).filter(HighlightClipAction.clip_id.in_(clip_ids)).delete(synchronize_session=False)
            db.query(HighlightClip).filter(HighlightClip.id.in_(clip_ids)).delete(synchronize_session=False)
    delete_job_files(job)
    db.delete(job)
    db.commit()
    return {"ok": True}

# Futsal video coding shares the canonical one-minute FLA aggregation.
from .futsal_fla_video import create_router as create_fla_video_router
app.include_router(create_fla_video_router(_build_split_halves_dominance))
