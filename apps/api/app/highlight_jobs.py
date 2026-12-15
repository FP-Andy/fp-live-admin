from __future__ import annotations

import base64
import hashlib
import math
import binascii
import io
import json
import logging
import os
import re
import shutil
import subprocess
from .highlight_process import run_media
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from sqlalchemy.orm import Session

from .db import SessionLocal
from .fineplay_client import default_client
from .fineplay_fpa import (
    clip_highlight_team,
    clip_team_fallback_view,
    enrich_result_payload,
    hide_unknown_scene_players,
    is_temp_jersey,
    is_known_member_number,
    scrimmage_opponent_lineup,
    unknown_ref_lookup,
    temp_jerseys_of,
)
from . import fineplay_scrimmage
from . import fineplay_append
from . import fineplay_periods
from .fineplay_plan import prepare_payload, resolve_plan, xfp_enabled
from .fineplay_models import ClipSpec, parse_manifest
from .fineplay_worker import process_job
from .highlight_produce import Segment
from .highlight_produce_job import ProduceSpec, run_produce
from .highlight_storage import default_storage
from .highlight_storage import output_prefix as storage_output_prefix
from .scene_motion import attach_scene_motions
from . import highlight_card_store as card_store
from .highlight_cards import (
    get_template,
    render_board_file,
    render_card,
    render_card_file,
)
from .highlight_card_templates import DEFAULT_BOARD
from .scoreboard import board_placement, render_scoreboard_file
from .watermark import (
    DEFAULT_OPACITY as WM_DEFAULT_OPACITY,
    DEFAULT_POS_X as WM_DEFAULT_POS_X,
    DEFAULT_POS_Y as WM_DEFAULT_POS_Y,
    DEFAULT_SIZE_PCT as WM_DEFAULT_SIZE_PCT,
    mark_placement,
    render_watermark_file,
)
from .models import FpaSavedLog, HighlightClip, HighlightClipAction, HighlightJob

HIGHLIGHT_RUNTIME_DIR = Path(os.getenv("HIGHLIGHT_RUNTIME_DIR", "/app/runtime/highlight")).resolve()
DELETE_UPLOAD_AFTER_SUCCESS = os.getenv("HIGHLIGHT_DELETE_UPLOAD_AFTER_SUCCESS", "1") not in {"0", "false", "False"}
# 인트로 사진을 앞에 보여주는 기본 길이(초)와 인트로 앞뒤 페이드 길이(초).
INTRO_SEC = float(os.getenv("HIGHLIGHT_INTRO_SEC", "1.8"))
INTRO_FADE_SEC = float(os.getenv("HIGHLIGHT_INTRO_FADE_SEC", "0.3"))
# 시작·구간 카드 한 장이 머무는 시간. 화면에서 고칠 수 있고, 이 값이 기본이다.
CARD_SEC = float(os.getenv("HIGHLIGHT_CARD_SEC", "3.0"))
CARD_MIN_SEC = 0.5
CARD_MAX_SEC = 15.0
# 클립과 클립 사이 크로스페이드(디졸브) 길이.
#
# **0 = 하드컷**(지금 기본값). 장면이 바로바로 넘어가는 편이 낫다는 판단이다.
# 되살리려면 env `HIGHLIGHT_XFADE_SEC` 에 초를 넣으면 된다 — 0.4 가 종전 값이다.
# 그때는 겹치는 만큼 전체 길이가 줄고, 짧은 클립이 있는 경계는 그 경계만 페이드를
# 자동으로 줄이거나 하드컷한다(양쪽 클립의 1/3 을 넘지 않게).
XFADE_SEC = float(os.getenv("HIGHLIGHT_XFADE_SEC", "0"))
# 카드가 맞닿는 이음매의 디졸브 길이. 클립끼리는 하드컷이어도 카드는 부드럽게
# 들어오고 나간다 — 장면이 아니라 '구간이 바뀐다'는 신호라서 툭 끊기면 어색하다.
#   시작카드 —페이드— 1쿼터 —페이드— 클립 클립 … —페이드— 2쿼터 —페이드— 클립 …
CARD_FADE_SEC = float(os.getenv("HIGHLIGHT_CARD_FADE_SEC", "0.4"))
# 합본 맨 끝에 붙는 마무리 영상(파인플레이 로고). 레포에 들어 있는 고정 자산이라
# 화면에서 고를 것은 켜고 끄는 것뿐이다.
OUTRO_ASSET = "outro-fineplay.mp4"


def brand_asset(name: str) -> Path | None:
    """도커(/app/assets/brand)와 로컬 실행(<repo>/assets/brand) 양쪽을 본다."""
    mounted = Path("/app/assets/brand") / name
    if mounted.exists():
        return mounted
    module_path = Path(__file__).resolve()
    if len(module_path.parents) > 3:
        local = module_path.parents[3] / "assets" / "brand" / name
        if local.exists():
            return local
    return None
# ── 인코딩 설정 ─────────────────────────────────────────────────────────────
#
# 결과물은 두 번 구워진다: 클립으로 자를 때(중간물)와 이어 붙일 때(최종).
# 중간물은 곧 버리므로 **거의 무손실로 빠르게**, 최종만 **제대로** 굽는다.
# 여기서 아낀 화질은 최종을 무엇으로 굽든 되돌아오지 않는다.
#
# 실제 경기 영상(1080p) 두 구간을 VMAF(사람 눈에 맞춘 지표)로 재서 정했다.
# 2분 30초 완성본 기준:
#
#   자르기 → 최종                VMAF   완성본   비고
#   veryfast23 → veryfast23        88    37MB   예전 값. 90 아래는 원본과 대 보면 티가 난다
#   ultrafast18 → medium23         95    60MB
#   ultrafast18 → medium20         96    89MB   ← 지금 값
#   ultrafast18 → medium18         97   126MB   +0.4 점에 +31% — 꺾이는 지점
#   ultrafast18 → slow18           97   124MB   시간만 65% 더 쓰고 화질은 +0.03
#
# 89MB 가 커 보이지만 **예전 수동 합치기(ultrafast)는 같은 길이에 245MB 를 내보냈다** —
# 비트를 낭비했을 뿐 화질은 지금과 같았다. 즉 전송량은 오히려 준다.
#
# 두 경로(수동 합치기 · FinePlay produce)가 **같은 값을 쓴다.** 예전에는 따로 놀아서
# 어느 쪽으로 만들었느냐에 따라 결과가 달랐다.
CUT_PRESET = os.getenv("HIGHLIGHT_CUT_PRESET", "ultrafast")
CUT_CRF = os.getenv("HIGHLIGHT_CUT_CRF", "18")
FINAL_PRESET = os.getenv("HIGHLIGHT_FINAL_PRESET", "medium")
FINAL_CRF = os.getenv("HIGHLIGHT_FINAL_CRF", "20")
logger = logging.getLogger(__name__)


class NpEncoder(json.JSONEncoder):
    def default(self, o: object) -> object:
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.floating):
            return float(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
        return super().default(o)


def ensure_highlight_runtime_dirs() -> None:
    (HIGHLIGHT_RUNTIME_DIR / "uploads").mkdir(parents=True, exist_ok=True)
    (HIGHLIGHT_RUNTIME_DIR / "jobs").mkdir(parents=True, exist_ok=True)
    (HIGHLIGHT_RUNTIME_DIR / "exports").mkdir(parents=True, exist_ok=True)


def job_dir(job_id: str) -> Path:
    return HIGHLIGHT_RUNTIME_DIR / "jobs" / job_id


def clips_dir(job_id: str) -> Path:
    return job_dir(job_id) / "clips"


def exports_dir() -> Path:
    path = HIGHLIGHT_RUNTIME_DIR / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def upload_dir() -> Path:
    path = HIGHLIGHT_RUNTIME_DIR / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_clip_path(job_id: str, clip_name: str) -> Path:
    if Path(clip_name).name != clip_name:
        raise ValueError("Invalid clip name")
    return clips_dir(job_id) / clip_name


def update_job(db: Session, job_id: str, **kwargs: object) -> HighlightJob | None:
    job = db.get(HighlightJob, job_id)
    if not job:
        return None
    for key, value in kwargs.items():
        setattr(job, key, value)
    job.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(job)
    return job


# 목록 응답에서 빼는 무거운 메타데이터 키.
#
# 태깅이 끝난(done) job 은 result_payload(클립 분석 결과 전문) 8~16KB + clips 2~4KB
# 를 달고 있어 태깅 전 job(~1.2KB)의 10~17배다. 목록 API 는 이걸 쓰지도 않으면서
# 매번 통째로 실어 보냈고, 앱 서버가 t3.medium(2 vCPU 버스터블)이라 클립 렌더로
# CPU 가 스로틀되면 재직렬화 비용이 job 당 0.86초까지 늘어졌다
# (2026-08-05 실측: 31건 조회 13초, 그중 done 11건이 9.5초).
#
# **일을 할수록 느려지는 구조**라 방치하면 안 된다 — job 이 늘어서가 아니라
# 태깅이 끝날수록 무거운 job 의 비율이 올라간다.
HEAVY_METADATA_KEYS = ("result_payload", "clips")


SPORTS = ("FOOTBALL", "BASKETBALL", "FUTSAL")
DEFAULT_SPORT = "FOOTBALL"


def normalize_sport(value: Any) -> str:
    """모르는 값은 축구로 본다.

    sport 를 붙이기 전에 만든 잡에는 이 칸이 아예 없는데, 그때는 축구밖에 없었다.
    그러니 '없음'과 'FOOTBALL' 은 같은 뜻이고, 목록에서 조용히 사라지면 안 된다.
    """
    text = str(value or "").strip().upper()
    return text if text in SPORTS else DEFAULT_SPORT


def serialize_job(job: HighlightJob, brief: bool = False) -> dict[str, Any]:
    metadata = job.job_metadata if isinstance(job.job_metadata, dict) else {}
    progress = metadata.get("progress")
    progress_percent = None
    stage = None
    if isinstance(progress, dict):
        progress_percent = progress.get("percent")
        stage = progress.get("detail") or progress.get("phase")
    elif isinstance(progress, (int, float)):
        progress_percent = progress
    # 내부 파일시스템 경로는 응답에서 제외한다.
    public_metadata = {k: v for k, v in metadata.items() if k != "reference_image_path"}
    if brief:
        # 통째로 빼되 개수는 남긴다 — 목록에서 "클립 N개"를 보여주는 화면이 있다.
        public_metadata = {k: v for k, v in public_metadata.items() if k not in HEAVY_METADATA_KEYS}
        clips = metadata.get("clips")
        if isinstance(clips, list):
            public_metadata["clips_count"] = len(clips)
        result_payload = metadata.get("result_payload")
        if isinstance(result_payload, dict) and isinstance(result_payload.get("clips"), list):
            public_metadata["result_clips_count"] = len(result_payload["clips"])
        # 자체전 묶음별 상태(ADR-X-0010)도 결과 payload 는 빼고 상태만 남긴다.
        if fineplay_scrimmage.META_KEY in public_metadata:
            public_metadata[fineplay_scrimmage.META_KEY] = fineplay_scrimmage.light_metadata(
                public_metadata[fineplay_scrimmage.META_KEY])
    return {
        "id": job.id,
        "owner_id": job.owner_id,
        "status": job.status,
        "mode": job.mode,
        # 산출 지시(하이라이트만 / xFP 분석) — claim 스냅샷이 없는 옛 잡도
        # 매니페스트에서 판정해 항상 채운다. 화면은 이 한 곳만 보면 된다.
        "plan": resolve_plan(metadata) if job.mode == "fineplay" else None,
        "original_filename": job.original_filename,
        "display_name": metadata.get("display_name"),
        "jersey_number": metadata.get("jersey_number"),
        "player_name": metadata.get("player_name"),
        "uniform_color": metadata.get("uniform_color"),
        "has_reference_image": bool(metadata.get("reference_image_path")),
        # 이 결과물이 어느 종목에서 나왔나. 옛 잡은 값이 없어 축구로 읽힌다.
        "sport": normalize_sport(metadata.get("sport")),
        "source_type": metadata.get("source_type"),
        "source_url": metadata.get("source_url"),
        "export_path": job.export_path,
        "error_message": job.error_message,
        "job_metadata": public_metadata,
        "progress": progress_percent,
        "stage": stage,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


def _json_safe(value: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value, cls=NpEncoder))


def _progress_payload(phase: str, percent: int, detail: str | None = None) -> dict[str, Any]:
    return {
        "phase": phase,
        "percent": max(0, min(int(percent), 100)),
        "detail": detail or "",
        "updated_at": datetime.utcnow().isoformat(),
    }


def _update_progress(db: Session, job: HighlightJob, phase: str, percent: int, detail: str | None = None) -> None:
    metadata = dict(job.job_metadata or {})
    metadata["progress"] = _progress_payload(phase, percent, detail)
    updated = update_job(db, job.id, job_metadata=_json_safe(metadata))
    if updated:
        job.job_metadata = updated.job_metadata


def _fineplay_render_progress(db: Session, job_id: str, label: str):
    """process_job 의 on_progress 콜백 — 클립이 끝날 때마다 30→90% 로 올리고,
    원본별 입력 방식 판단(스트리밍/통째 받기)은 job_metadata['source_notes'] 에 남긴다."""

    def _cb(done: int, total: int, note: str) -> None:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})
        percent = 30 + int(60 * done / max(1, total))
        detail = f"{label} {done}/{total}" if done else label
        if note:
            metadata["source_notes"] = note
            detail = f"{detail} · {note}" if len(note) < 120 else detail
        metadata["progress"] = _progress_payload("merging", percent, detail)
        update_job(db, job_id, job_metadata=_json_safe(metadata))

    return _cb


def _delete_upload(video_path: str) -> None:
    if not DELETE_UPLOAD_AFTER_SUCCESS:
        return
    try:
        Path(video_path).unlink(missing_ok=True)
    except Exception:
        pass


def probe_video_dimensions(path: Path) -> tuple[int, int]:
    try:
        result = run_media(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=s=x:p=0",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        width_raw, height_raw = result.stdout.strip().split("x")
        return int(width_raw), int(height_raw)
    except Exception:
        return 0, 0


def make_playback_proxy(src: Path, out: Path, target_h: int = 720) -> bool:
    tmp = out.with_name(f"{out.stem}.tmp{out.suffix}")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        run_media(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(src),
                "-vf",
                f"scale=-2:{target_h}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "28",
                "-an",
                "-movflags",
                "+faststart",
                str(tmp),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        width, height = probe_video_dimensions(tmp)
        if width <= 0 or height <= 0:
            logger.warning("Playback proxy was created but failed validation: %s", tmp)
            tmp.unlink(missing_ok=True)
            return False
        tmp.replace(out)
        return True
    except subprocess.CalledProcessError as ex:
        logger.warning("Playback proxy ffmpeg failed: %s", (ex.stderr or ex.stdout or str(ex))[-2000:])
        tmp.unlink(missing_ok=True)
        return False
    except Exception:
        logger.exception("Playback proxy generation failed")
        tmp.unlink(missing_ok=True)
        return False


def create_player_proxy_for_job(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job or job.mode != "player" or not job.upload_path:
            return
        src = Path(job.upload_path)
        if not src.exists():
            metadata = dict(job.job_metadata or {})
            metadata["proxy_status"] = "error"
            update_job(db, job_id, job_metadata=_json_safe(metadata))
            return
        width, height = probe_video_dimensions(src)
        ok = make_playback_proxy(src, job_dir(job_id) / "proxy.mp4")
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})
        metadata.update({
            "video_w": width or metadata.get("video_w", 0),
            "video_h": height or metadata.get("video_h", 0),
            "proxy_file": "proxy.mp4" if ok else None,
            "proxy_status": "done" if ok else "error",
        })
        update_job(db, job_id, job_metadata=_json_safe(metadata))
    finally:
        db.close()


# 유튜브에서 받을 화질·코덱.
#
# H.264(avc1) 를 먼저 고른다 — 요즘 유튜브는 1080p mp4 를 AV1 로도 주는데, 그러면
# 브라우저 태깅 재생이 무겁고 클립 렌더도 AV1 디코드를 타서 느려진다. 결과물은 어차피
# H.264 라 처음부터 H.264 로 받는 편이 낫다. 없으면 아무거나 받아 온다(못 받는 것보다는 낫다).
# 유튜브가 거는 자바스크립트 챌린지를 푸는 데 필요한 것들.
#
# 런타임(deno)만으로는 부족하고 **해결 스크립트**가 따로 필요하다. 없으면
# "n challenge solving failed" 로 막히거나(쿠키 있을 때) 포맷이 빠진 채 폴백한다.
# yt-dlp 가 권장하는 대로 github 배포본을 받아 쓴다 — 처음 한 번 받고 캐시한다.
YT_JS_ARGS = ["--remote-components", "ejs:github"]

# 유튜브 쿠키 파일(Netscape 형식). 서버 IP 가 막혔을 때 이걸로 푼다.
YT_COOKIES = os.getenv("YTDLP_COOKIES", "").strip()

# PO 토큰 발급기 주소(별도 컨테이너). 비우면 토큰 없이 진행한다.
#
# 유튜브는 데이터센터 IP 에서 오는 요청에 PO 토큰을 요구하고, 없으면 고화질
# 포맷을 목록에서 뺀다. 그러면 yt-dlp 는 360p 만 주는 하위 클라이언트로 밀려난다.
# 실측(2026-09-29, 같은 영상·같은 회선, 클라이언트만 바꿔서):
#
#   visionos(기본)                      1080p  포맷 17개
#   web_embedded                        1080p  포맷 13개
#   mweb · tv_simply · android          360p   포맷 2개    ← 운영에서 받아진 모양
#   web · web_safari · ios              180p   포맷 1개
#
# 운영에서 받아진 것이 정확히 '360p·2개' 였다. 고화질 클라이언트가 죽어 하위로
# 밀린 것이고, 그 시점엔 360p 가 존재하는 유일한 화질이라 고를 여지가 없었다.
YT_POT_BASE_URL = os.getenv("YTDLP_POT_BASE_URL", "").strip()


def youtube_pot_args() -> list[str]:
    """PO 토큰 공급자를 yt-dlp 에 물린다. 주소가 없으면 아무것도 넘기지 않는다."""
    if not YT_POT_BASE_URL:
        return []
    return ["--extractor-args", f"youtubepot-bgutilhttp:base_url={YT_POT_BASE_URL}"]


# 어느 창구로 물어볼지. 기본값에만 기대지 않는다.
#
# yt-dlp 2026.08.19 의 기본 클라이언트는 visionos·web 인데, 이 둘은 데이터센터 IP 에서
# 집중적으로 봇 검사를 받는다. 검사에 걸리면 목록이 통째로 비고, yt-dlp 는 하위
# 클라이언트로 밀린다. 그 하위 클라이언트들은 **PO 토큰이 있어야 고화질을 보여 준다.**
# 실측(2026-09-29, 같은 영상):
#
#             토큰 없이   토큰 있이
#   mweb        360p       1080p
#   tv_simply   360p       1080p
#
# 운영에서 360p 가 받힌 것이 바로 이 상태였다 — 기본 클라이언트가 죽고, 밀려간 곳에서
# 토큰이 없어 360p 만 보였다. 그래서 토큰을 붙이는 것과 별개로, **기본값이 죽어도
# 고화질이 남도록** 창구를 더 세워 둔다. 기본값을 맨 앞에 두므로 평소 동작은 그대로다.
#
#   default,web_embedded,mweb,tv_simply  →  1080p, 포맷 18개
#   (visionos 를 통째로 빼도)             →  1080p, 포맷 13개
YT_PLAYER_CLIENTS = os.getenv(
    "YTDLP_PLAYER_CLIENTS", "default,web_embedded,mweb,tv_simply").strip()


def probe_video_info_url(url: str) -> dict:
    """원격 영상(presigned URL 등)의 실물을 잰다. 통째로 받지 않는다.

    업로드 원본은 유튜브와 달리 우리가 받아 오는 게 아니라 S3 에서 바로 흘려 쓴다.
    그래서 실물을 재는 자리가 없었는데, 그러면 '원본이 흐리다' 를 확인할 방법도 없다 —
    유튜브 쪽에서 그것 때문에 하루를 썼다. 같은 일을 업로드에서 반복하지 않는다.

    ffprobe 는 moov 원자만 읽으면 되므로 통짜 전송이 일어나지 않는다(faststart 면
    앞쪽에 있다). 그래도 느릴 수 있어 시간을 못 박고, 실패하면 빈 값을 돌려준다.
    """
    if not url:
        return {}
    try:
        out = run_media(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,codec_name,bit_rate",
             "-of", "default=nw=1:nk=0", url],
            capture_output=True, text=True, timeout=45,
        ).stdout
    except Exception:  # noqa: BLE001 - 재는 데 실패해도 재생은 된다
        return {}
    got = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def num(key):
        try:
            return int(float(got.get(key, "")))
        except (TypeError, ValueError):
            return None

    info = {"width": num("width"), "height": num("height"),
            "codec": got.get("codec_name") or None, "bitrate": num("bit_rate")}
    return {k: v for k, v in info.items() if v is not None}


def youtube_pot_health() -> str:
    """토큰 발급기가 살아 있나. 한 줄로.

    쿠키와 달리 이건 **사람이 넣는 게 아니라 컨테이너가 떠 있어야** 하는 것이다.
    배포가 api 만 재시작하고 새 서비스를 안 만들면 조용히 없는 상태가 되고, 증상은
    '화질이 낮다' 로만 보인다 — 그 둘을 구별 못 해서 한참 헤맸다(2026-09-29).
    """
    if not YT_POT_BASE_URL:
        return "토큰 발급기 미설정"
    try:
        import json as _json
        import urllib.request
        with urllib.request.urlopen(f"{YT_POT_BASE_URL}/ping", timeout=5) as resp:
            body = _json.loads(resp.read().decode("utf-8", "replace") or "{}")
        ver = str(body.get("version") or "?")
        return f"토큰 발급기 정상(v{ver})"
    except Exception as exc:  # noqa: BLE001 - 닿지 않는 것도 답이다
        return (f"토큰 발급기에 닿지 않음({exc.__class__.__name__}) — "
                f"potoken 컨테이너가 떠 있는지 확인이 필요합니다")


def youtube_client_args() -> list[str]:
    """물어볼 창구 목록. 비우면 yt-dlp 기본값에 맡긴다(예전 동작)."""
    if not YT_PLAYER_CLIENTS:
        return []
    return ["--extractor-args", f"youtube:player_client={YT_PLAYER_CLIENTS}"]


def youtube_cookie_args() -> list[str]:
    """yt-dlp 에 넘길 쿠키 인자. 설정됐는데 파일이 없으면 **소리 내어** 알린다.

    말없이 쿠키 없이 진행하면 '설정이 틀렸다' 와 '유튜브가 막았다' 가 똑같은 증상으로
    보인다 — 실제로 그것 때문에 한참 헤맸다(2026-09-11).
    """
    if not YT_COOKIES:
        return []
    if not Path(YT_COOKIES).exists():
        logger.warning(
            "YTDLP_COOKIES 가 %s 로 설정됐지만 파일이 없다 — 쿠키 없이 진행한다. "
            "컨테이너 안 경로인지, compose 의 environment 에 키가 있는지 확인할 것.",
            YT_COOKIES,
        )
        return []
    return ["--cookies", YT_COOKIES]

# 유튜브에서 받을 화질.
#
# ⚠️ 한때 "HLS(m3u8) 렌디션이 더 고화질인데 avc1 우선 때문에 못 받고 있다" 고 보고
# avc1 조건을 뺐다가 되돌렸다. 목록의 비트레이트(270 이 5592k, 137 이 3970k)만 보고
# 내린 판단이었는데, **실제로 같은 구간을 두 포맷으로 받아 보니 영상 스트림 md5 가
# 완전히 같았다**(HppAqWgGdmE, 10:00~10:30, 둘 다 96d80e05d9eda69e597ee84884f8a018).
# HLS 가 선언하는 BANDWIDTH 는 최대치라 실제 바이트가 아니다. 즉 얻는 것은 없고
# AV1 을 물어 올 위험만 커졌다 — 그래서 avc1 우선을 유지한다.
#
# avc1(H.264) 을 먼저 고르는 이유: 요즘 유튜브는 1080p 를 AV1 로도 주는데, 그러면
# 브라우저 태깅 재생이 무겁고 클립 렌더도 AV1 디코드를 탄다. 결과물은 어차피 H.264 다.
#
# 다만 같은 조건 안에서는 비트레이트가 높은 쪽을 집도록 정렬을 붙인다(-S res:N,br).
# 이건 공짜다 — 렌디션이 실제로 다를 때만 효과가 있고, 같으면 아무 일도 없다.

#: 기본 최대 높이. 운영자가 콘솔에서 건별로 바꿀 수 있다.
YT_MAX_HEIGHT = int(os.getenv("HIGHLIGHT_YT_MAX_HEIGHT", "1080") or 1080)

#: 콘솔에서 고를 수 있는 화질. 원본이 그보다 낮으면 있는 것 중 가장 좋은 것을 받는다.
YT_HEIGHT_CHOICES = (2160, 1440, 1080, 720)


#: 이 밑이면 '쓸 수 없는 화질' 로 본다. 유튜브가 서버를 봇으로 보면 저화질 목록만
#: 내주는데, 그때 조용히 받아지는 게 보통 360p(포맷 18)다.
YT_MIN_USABLE_HEIGHT = 720


def youtube_quality_args(max_height: int | None = None) -> list[str]:
    """받을 화질을 yt-dlp 인자로 만든다.

    높이를 인자로 받는 이유는 **원본이 흐릴 때 운영자가 올려 볼 수 있어야** 해서다.
    유튜브가 4K 를 주는 경기 영상도 있는데 1080p 로 못 박아 두면 그걸 못 쓴다.

    **쓸 만한 화질을 먼저 찾고, 없을 때만 아래로 내려간다.** 예전에는 바로
    `height<=1080` 하나로 골라서, 유튜브가 저화질 목록만 내준 날에 360p 가 조용히
    받아졌다 — 그러고도 '완료' 로 남아 아무도 몰랐다(실제로 그 일이 났다).
    내려간 것 자체는 막지 않는다. 못 받는 것보다는 낫고, 대신 티를 낸다.
    """
    h = int(max_height or YT_MAX_HEIGHT)
    lo = min(YT_MIN_USABLE_HEIGHT, h)

    def tier(extra: str) -> str:
        # 오디오는 **항상 m4a(aac) 를 먼저** 고른다. ba 를 그냥 쓰면 opus(webm) 가
        # 붙을 수 있는데, 그걸 mp4 로 합치면 크롬·사파리 둘 다 소리를 못 낸다 —
        # 화면만 나오고 소리는 없다(실측: av01+opus 조합이 그랬다). 영상 코덱은
        # av1 을 허용해도 오디오만은 브라우저가 읽는 aac 로 못 박는다. m4a 가 없는
        # 영상이면 그제서야 아무 오디오라도 받는다(못 받는 것보다는 낫다).
        return (
            f"bv*[height<={h}]{extra}[vcodec^=avc1]+ba[ext=m4a]"
            f"/b[height<={h}]{extra}[vcodec^=avc1]"
            f"/bv*[height<={h}]{extra}+ba[ext=m4a]"
            f"/bv*[height<={h}]{extra}+ba"
            f"/b[height<={h}]{extra}"
        )

    # 앞 묶음: 쓸 만한 화질. 뒤 묶음: 그것마저 없을 때의 최후 수단.
    return ["-f", f"{tier(f'[height>={lo}]')}/{tier('')}", "-S", f"res:{h},br"]


#: 로그인된 세션에만 들어 있는 쿠키들. 이 중 하나라도 있어야 유튜브가 우리를
#: '로그인한 사람' 으로 본다. 이름만 쓴다 — 값은 읽지도, 남기지도 않는다.
YT_LOGIN_COOKIES = ("SAPISID", "__Secure-3PSID", "__Secure-1PSID", "SID", "LOGIN_INFO")


def youtube_cookie_health() -> str:
    """쿠키 파일이 '로그인된 것' 인지 한 줄로. **값은 절대 읽지 않는다.**

    파일이 있는 것과 쓸모가 있는 것은 다르다. 로그아웃 상태에서 뽑으면 파일은
    멀쩡해도 유튜브 입장에선 익명이라 저화질만 내준다 — 그 둘을 구별 못 해서
    '쿠키는 넣었는데 왜 안 되지' 로 한참 헤맸다(2026-09-11, 2026-09-29).
    """
    if not YT_COOKIES:
        return "쿠키 미설정"
    path = Path(YT_COOKIES)
    if not path.exists():
        return f"쿠키 파일 없음({YT_COOKIES})"
    try:
        names = set()
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("#") or not line.strip():
                    continue
                cols = line.split("\t")
                # 넷스케이프 형식: domain, flag, path, secure, expiry, name, value
                if len(cols) >= 6:
                    names.add(cols[5].strip())
    except OSError as exc:
        return f"쿠키 파일을 읽지 못함({exc.__class__.__name__})"
    found = [n for n in YT_LOGIN_COOKIES if n in names]
    if found:
        return f"로그인 쿠키 있음({', '.join(found)}, 전체 {len(names)}개)"
    if not names:
        # 파일은 있는데 한 줄도 못 읽었다 — 로그아웃과는 다른 문제다(형식/인코딩).
        return "쿠키를 한 개도 읽지 못했습니다 — 넷스케이프 형식이 맞는지 확인이 필요합니다"
    return (f"로그인 쿠키 없음 — 로그아웃 상태로 뽑힌 파일입니다"
            f"(전체 {len(names)}개). 유튜브는 이걸 익명으로 봅니다")


def youtube_available_formats(url: str) -> tuple[str, str]:
    """유튜브가 지금 이 서버에 무엇을 내주고 있는지, 그리고 왜 깎였는지.

    저화질로 떨어졌을 때 '원본이 그것뿐' 인지 '서버가 막혀서' 인지는 목록을 봐야
    갈린다. 그리고 **왜** 깎였는지는 yt-dlp 가 경고로 또박또박 말해 준다 —
    "n challenge solving failed", "missing a GVS PO Token", "Sign in to confirm"
    처럼. 그걸 안 남겨서 원인을 손으로 찾느라 하루를 썼다(2026-09-29).

    돌려주는 것: (화질 목록, 경고 요약).
    """
    try:
        proc = run_media(
            ["yt-dlp", "--list-formats", *YT_JS_ARGS, *youtube_pot_args(),
             *youtube_client_args(), *youtube_cookie_args(), url],
            capture_output=True, text=True, timeout=180,
        )
    except Exception:  # noqa: BLE001 - 진단이 실패해도 받은 건 그대로 쓴다
        return "", ""
    heights = set()
    for line in proc.stdout.splitlines():
        hit = re.search(r"\b(\d{3,4})x(\d{3,4})\b", line)
        if hit:
            heights.add(int(hit.group(2)))
    sizes = ", ".join(f"{x}p" for x in sorted(heights, reverse=True)) if heights else ""

    return sizes, summarize_ytdlp_warnings((proc.stderr or "").splitlines())


def summarize_ytdlp_warnings(lines) -> str:
    """yt-dlp 가 뱉은 줄에서 경고만 추려 한 줄로. 같은 말이 반복되므로 한 번씩만."""
    # WARNING/ERROR 접두어가 붙는 것들, 그리고 접두어 없이 나오지만 원인을 그대로
    # 말해 주는 문구들(SABR 강제·PO 토큰·포맷 누락)을 같이 잡는다.
    keys = re.compile(r"(WARNING|ERROR|SABR|PO Token|missing a URL|"
                      r"formats have been skipped|challenge)", re.I)
    seen: list[str] = []
    for line in lines:
        text = str(line).strip()
        if not text or not keys.search(text):
            continue
        text = re.sub(r"\s+", " ", text)[:220]
        if text not in seen:
            seen.append(text)
        if len(seen) >= 4:
            break
    return " / ".join(seen)


def probe_video_info(path: Path) -> dict:
    """받아 둔 파일이 실제로 무엇인지 읽는다.

    이게 없으면 '왜 화질이 낮게 받아졌나' 를 매번 추측하게 된다 — 실제로 그랬다.
    받은 뒤 한 번 재어 기록으로 남기면 화면에서 바로 보인다.
    """
    try:
        out = run_media(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,codec_name,bit_rate",
             "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=0", str(path)],
            capture_output=True, text=True, timeout=60,
        ).stdout
        # 오디오 코덱은 따로 읽는다 — 소리가 안 나는 원인(opus in mp4)을 잡으려면
        # 영상 코덱만으론 모자라다.
        aout = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True, timeout=60,
        ).stdout.strip()
    except Exception:  # noqa: BLE001 - 재는 데 실패해도 받은 건 멀쩡하다
        return {}
    # 이름으로 읽는다. 자리로 읽으면 순서가 바뀌었을 때 조용히 틀린 값을 집는다.
    got = dict(
        line.split("=", 1) for line in out.splitlines() if "=" in line
    )

    def num(key):
        try:
            return int(float(got.get(key, "")))
        except (TypeError, ValueError):
            return None

    info = {"width": num("width"), "height": num("height"),
            "codec": got.get("codec_name") or None, "bitrate": num("bit_rate"),
            "audio_codec": aout.splitlines()[0] if aout else None}
    return {k: v for k, v in info.items() if v is not None}


#: mp4 로 담았을 때 크롬·사파리가 소리를 내는 오디오 코덱. opus/vorbis 는 webm 전용이라
#: mp4 에 넣으면 화면만 나오고 소리가 없다.
BROWSER_SAFE_AUDIO = {"aac", "mp3", "ac3", "eac3"}


def ensure_browser_audio(path: Path) -> bool:
    """받은 파일의 오디오가 브라우저 비호환(opus 등)이면 그 트랙만 aac 로 바꿔 끼운다.

    영상은 재인코딩하지 않는다(그대로 복사) — 소리만 문제이고, 영상까지 다시 굽는 건
    느리고 화질을 깎는다. 새 규칙이 애초에 aac 를 받으므로 이건 **이미 받아 둔 opus
    파일**을 위한 소급 교정이다. 교정했으면 True.
    """
    info = probe_video_info(path)
    ac = str(info.get("audio_codec") or "")
    if not ac or ac in BROWSER_SAFE_AUDIO:
        return False
    tmp = path.with_name(path.stem + ".aac_fix" + path.suffix)
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(path),
             "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-movflags", "+faststart", str(tmp)],
            check=True, capture_output=True, text=True, timeout=1800,
        )
    except Exception:  # noqa: BLE001 - 교정 실패해도 원본은 둔다(소리만 안 날 뿐)
        tmp.unlink(missing_ok=True)
        logger.warning("오디오 교정 실패 %s (코덱 %s)", path, ac)
        return False
    tmp.replace(path)
    logger.info("오디오를 브라우저 호환으로 교정 %s: %s → aac", path, ac)
    return True


def fineplay_source_dir(job_id: str) -> Path:
    """FPC 신청의 원본을 두는 자리. 유튜브처럼 S3 에 없는 원본이 여기 내려온다."""
    path = job_dir(job_id) / "source"
    path.mkdir(parents=True, exist_ok=True)
    return path


def fineplay_youtube_path(job_id: str, video_id: str) -> Path:
    """그 영상의 로컬 파일 자리. video_id 는 매니페스트 값이라 경로로 새지 않게 씻는다."""
    safe = "".join(ch for ch in str(video_id) if ch.isalnum() or ch in "-_")[:80] or "video"
    return fineplay_source_dir(job_id) / f"{safe}.mp4"


# 유튜브 취득 실패 사유 — FinePlay 쪽 콜백에 그대로 실어 보낼 코드(2026-09-10 가이드 §3 제안).
YT_PRIVATE = "YT_PRIVATE"
YT_DELETED = "YT_DELETED"
YT_RESTRICTED = "YT_RESTRICTED"
YT_FETCH_ERROR = "YT_FETCH_ERROR"
# 서버 IP 가 막힌 경우. 영상은 멀쩡한데 데이터센터 IP 라서 유튜브가 거부한다 —
# 삭제·비공개와 전혀 다른 문제이고, 손쓰는 방법도 다르다(쿠키·프록시).
YT_BLOCKED = "YT_BLOCKED"


def classify_youtube_failure(stderr: str) -> str:
    """yt-dlp 가 뱉은 말에서 사유를 고른다. 못 고르면 그 외 실패로 둔다.

    순서가 중요하다 — 지역 차단은 "Video unavailable. The uploader has not made this
    video available in your country" 처럼 삭제 문구와 함께 오는 일이 잦아서, 삭제보다
    먼저 봐야 지역 제한을 삭제로 잘못 읽지 않는다.
    """
    text = (stderr or "").lower()
    # 봇 차단을 **가장 먼저** 본다. 서버에서 받으면 유튜브가 "Sign in to confirm you're
    # not a bot" 과 함께 "Video unavailable" 을 같이 뱉는 일이 잦은데, 뒤 문구만 보면
    # 멀쩡한 영상을 '삭제됨' 으로 읽는다(2026-09-11 실제로 그렇게 잘못 떴다).
    if ("not a bot" in text or "sign in to confirm" in text
            or "confirm you're not" in text or "cookies" in text
            or "429" in text or "too many requests" in text):
        return YT_BLOCKED
    if "private video" in text or "members-only" in text or "join this channel" in text:
        return YT_PRIVATE
    if "your country" in text or "not available in your location" in text:
        return YT_RESTRICTED
    if "age" in text and ("confirm" in text or "restricted" in text or "verify" in text):
        return YT_RESTRICTED
    if "video unavailable" in text or "has been removed" in text or "does not exist" in text:
        return YT_DELETED
    return YT_FETCH_ERROR


def fetch_youtube_source(url: str, dest: Path, on_progress=None,
                         max_height: int | None = None,
                         use_cookies: bool = True) -> str:
    """유튜브 영상 하나를 dest 로 받는다. 실패하면 사유 코드를 단 예외를 던진다.

    받는 방식은 운영자가 링크를 붙여넣는 기존 기능(download_link_for_job)과 같다 —
    1080p mp4 + m4a 를 aria2c 로 병렬 수신. 굳이 다르게 할 이유가 없고, 한쪽만
    고쳐지는 일도 막는다.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmpl = str(dest.with_suffix("")) + ".%(ext)s"
    cmd = [
        "yt-dlp",
        *youtube_quality_args(max_height),
        *YT_JS_ARGS,
        *youtube_pot_args(),
        *youtube_client_args(),
        # 유튜브는 데이터센터 IP 를 봇으로 본다. 로그인 쿠키를 주면 통과한다 —
        # 그런데 쿠키가 오히려 창구를 죽이는 조합이 있어 끌 수도 있어야 한다(아래 재시도).
        *(youtube_cookie_args() if use_cookies else []),
        "--downloader", "aria2c",
        "--downloader-args", "aria2c:-x 16 -s 16 -k 1M",
        "--merge-output-format", "mp4",
        "--newline",
        "-o", tmpl,
        url,
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except FileNotFoundError as exc:
        raise YoutubeFetchError(YT_FETCH_ERROR, "yt-dlp 실행 파일을 찾을 수 없습니다.") from exc

    tail: list[str] = []
    for line in proc.stdout or []:
        tail.append(line.rstrip())
        if len(tail) > 40:
            del tail[0]
        if on_progress:
            # "[download]  42.3% of ..." 에서 퍼센트만 집어 올린다.
            hit = re.search(r"(\d{1,3}(?:\.\d)?)%", line)
            if hit:
                try:
                    on_progress(float(hit.group(1)))
                except (TypeError, ValueError):
                    pass
    proc.wait()
    detail = "\n".join(tail)
    if proc.returncode != 0:
        # 쿠키를 실제로 썼는지 남긴다. 안 썼는데 '막혔다' 고 나오면 원인이 다르다.
        used = "쿠키 사용함" if youtube_cookie_args() else (
            f"쿠키 없음(YTDLP_COOKIES={YT_COOKIES or '미설정'})")
        raise YoutubeFetchError(classify_youtube_failure(detail),
                                f"[{used}]\n{detail[-500:]}")

    if not dest.exists():
        # 확장자가 다르게 떨어졌으면(webm 등) 그걸 쓴다.
        made = [p for p in dest.parent.glob(dest.stem + ".*") if not p.name.endswith(".part")]
        if not made:
            raise YoutubeFetchError(YT_FETCH_ERROR, "받은 파일을 찾을 수 없습니다.")
        made[0].rename(dest)

    # 성공했어도 경고는 돌려준다. "받긴 받았는데 고화질이 빠졌다" 가 바로 이 경고로
    # 드러나는데, 예전에는 성공하면 통째로 버려서 아무 단서도 남지 않았다.
    return summarize_ytdlp_warnings(tail)


class YoutubeFetchError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def fetch_youtube_sources_for_job(job_id: str, max_height: int | None = None) -> None:
    """FPC 신청에 실린 유튜브 원본을 전부 내려받는다(백그라운드).

    받아 둔 파일은 태깅 화면이 재생하고 클립 렌더가 읽는다 — S3 원본과 같은 자리에서
    같은 흐름을 탄다. 진행 상황은 잡 메타의 youtube_fetch 에 영상별로 남기고,
    화면은 그걸 보고 '받는 중 42%' 를 그린다.

    이미 받아 둔 영상은 건너뛴다 — 다시 폴링하거나 다시 눌러도 되돌아가지 않는다.
    """
    from .fineplay_models import parse_manifest  # 순환 import 를 피해 함수 안에서

    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})
        manifest = parse_manifest(metadata.get("manifest") or {})
        targets = [v for v in manifest.videos if v.is_youtube]
        if not targets:
            return

        state = dict(metadata.get("youtube_fetch") or {})
        # 화질은 인자로 온 것 > 잡에 저장해 둔 것 > 기본값 순으로 정한다.
        height = int(max_height or metadata.get("youtube_max_height") or YT_MAX_HEIGHT)

        # 이미 받는 중이면 손대지 않는다. 받는 중인 파일은 아직 최종 이름이 없어서
        # (yt-dlp 가 임시 이름으로 쓴다) '파일이 있나' 로는 못 걸러진다 — 두 번 부르면
        # 같은 영상을 두 번 받게 된다.
        if any(str((state.get(v.video_id) or {}).get("status")) == "downloading" for v in targets):
            logger.info("유튜브 취득이 이미 돌고 있다 — 건너뜀 (job %s)", job_id)
            return

        def save(video_id: str, **fields) -> None:
            entry = dict(state.get(video_id) or {})
            entry.update(fields)
            entry["updated_at"] = datetime.utcnow().isoformat()
            state[video_id] = entry
            meta = dict((db.get(HighlightJob, job_id).job_metadata) or {})
            meta["youtube_fetch"] = state
            update_job(db, job_id, job_metadata=_json_safe(meta))

        for video in targets:
            dest = fineplay_youtube_path(job_id, video.video_id)
            if dest.exists() and dest.stat().st_size > 0:
                # 예전에 받아 둔 건 실물 기록이 없다 — 이때 한 번 재어 채운다.
                known = (state.get(video.video_id) or {}).get("video") or {}
                save(video.video_id, status="done", percent=100, path=str(dest),
                     size=dest.stat().st_size,
                     video=known or probe_video_info(dest))
                continue
            save(video.video_id, status="downloading", percent=0, url=video.youtube_url)
            # 퍼센트를 매 줄 저장하면 DB 를 너무 두드린다. 5% 단위로만 남긴다.
            last = {"pct": -5.0}

            def on_progress(pct: float, _vid=video.video_id, _last=last) -> None:
                if pct - _last["pct"] >= 5.0:
                    _last["pct"] = pct
                    save(_vid, status="downloading", percent=int(pct))

            try:
                fetch_warnings = fetch_youtube_source(
                    video.youtube_url, dest, on_progress=on_progress, max_height=height)
            except YoutubeFetchError as exc:
                logger.warning("유튜브 취득 실패 %s/%s: %s", job_id, video.video_id, exc.detail[:200])
                save(video.video_id, status="error", code=exc.code, detail=exc.detail[-300:])
                continue
            except Exception as exc:  # noqa: BLE001 - 한 영상 실패가 나머지를 막지 않게
                logger.exception("유튜브 취득 중 예외 %s/%s", job_id, video.video_id)
                save(video.video_id, status="error", code=YT_FETCH_ERROR, detail=str(exc)[-300:])
                continue
            if fetch_warnings:
                logger.warning("유튜브 취득 경고 %s/%s: %s",
                               job_id, video.video_id, fetch_warnings)
            # 소리가 안 나는 조합(opus in mp4)이면 오디오만 aac 로 바꿔 끼운다.
            # 새 규칙은 애초에 aac 를 받지만, 예전에 받아 둔 opus 파일이나 m4a 가
            # 아예 없는 영상을 위한 안전장치다. 영상은 복사만 하므로 화질은 그대로다.
            if dest.exists():
                ensure_browser_audio(dest)
            # 받은 실물을 재어 남긴다. 화면이 이걸 그대로 보여 주므로 '왜 흐린가' 를
            # 파일을 직접 열어 보지 않고도 알 수 있다.
            info = probe_video_info(dest) if dest.exists() else {}
            got = int(info.get("height") or 0)

            # ── 쿠키 없이 재시도 ─────────────────────────────────────────
            # 쿠키를 붙이면 예비 창구가 죽는 조합이 있다(운영 실측, 2026-09-30):
            #   · 쿠키를 못 쓰는 클라이언트(tv_simply)는 통째로 건너뛰어진다
            #   · 쿠키 계정에 SABR 전용 실험이 걸리면 web_embedded 의 포맷이 빠진다
            # 그러면 남는 게 360p 뿐이다. 이때는 **쿠키를 빼고** 한 번 더 받아 본다 —
            # 토큰 발급기(potoken)가 있으면 쿠키 없이도 mweb 이 1080p 를 내준다(실측).
            # 더 나빠질 일은 없다: 재시도 결과가 더 낮으면 처음 것을 그대로 쓴다.
            retried_without_cookies = False
            retry_attempted = False
            if (got and got < min(YT_MIN_USABLE_HEIGHT, height)
                    and youtube_cookie_args()):
                retry_attempted = True
                logger.warning("저화질(%sp)로 받혀 쿠키 없이 다시 받아 봅니다 %s/%s",
                               got, job_id, video.video_id)
                save(video.video_id, status="downloading", percent=0,
                     detail="쿠키 없이 다시 받는 중")
                retry_dest = dest.with_name(dest.stem + ".retry" + dest.suffix)
                try:
                    retry_warn = fetch_youtube_source(
                        video.youtube_url, retry_dest, on_progress=on_progress,
                        max_height=height, use_cookies=False)
                except YoutubeFetchError as exc:
                    logger.warning("쿠키 없는 재시도 실패 %s/%s: %s",
                                   job_id, video.video_id, exc.detail[:200])
                    retry_dest.unlink(missing_ok=True)
                    # 왜 실패했는지도 남긴다 — 첫 시도 경고만 남기면 '쿠키를 뺐을 때
                    # 무슨 일이 났는지' 를 영영 모른다(9-30 진단이 그래서 한 번 막혔다).
                    fetch_warnings = ((fetch_warnings + " ∥ ") if fetch_warnings else "") \
                        + f"[무쿠키 재시도 실패] {exc.detail[-200:]}"
                else:
                    retry_info = probe_video_info(retry_dest) if retry_dest.exists() else {}
                    retry_got = int(retry_info.get("height") or 0)
                    if retry_got > got:
                        retry_dest.replace(dest)
                        info, got = retry_info, retry_got
                        fetch_warnings = retry_warn
                        retried_without_cookies = True
                        logger.info("쿠키 없는 재시도 성공 %s/%s: %sp",
                                    job_id, video.video_id, retry_got)
                    else:
                        retry_dest.unlink(missing_ok=True)
                        # 재시도도 저화질 — 그쪽 경고를 같이 남긴다. 무엇이 그쪽을
                        # 막았는지가 다음 진단의 전부다.
                        if retry_warn:
                            fetch_warnings = ((fetch_warnings + " ∥ ") if fetch_warnings else "") \
                                + f"[무쿠키 재시도({retry_got}p)] {retry_warn[-300:]}"
            fields = {
                "status": "done", "percent": 100, "path": str(dest),
                "size": dest.stat().st_size if dest.exists() else 0,
                "requested_height": height,
                "video": info,
                "cookies_used": bool(youtube_cookie_args()) and not retried_without_cookies,
                # 쿠키가 창구를 죽여 쿠키 없이 받은 경우 — 화면이 이 사정을 말해 준다.
                "retried_without_cookies": retried_without_cookies,
            }
            # 요청한 것보다 한참 아래가 받아졌으면 **티를 낸다.** 조용히 '완료' 로
            # 남으면 운영자가 360p 영상으로 한 시간 태깅하고 나서야 안다 — 실제로
            # 그렇게 한 번 나갔다.
            if got and got < min(YT_MIN_USABLE_HEIGHT, height):
                avail, listed = youtube_available_formats(video.youtube_url)
                # 받을 때 난 경고가 더 믿을 만하다 — 목록 조회는 다른 클라이언트를 탈 수 있다.
                warned = fetch_warnings or listed
                fields["low_quality"] = True
                fields["cookie_health"] = youtube_cookie_health()
                fields["ytdlp_warnings"] = warned
                fields["low_quality_detail"] = (
                    f"{height}p 를 요청했지만 {got}p 를 받았습니다."
                    + (" 쿠키 없이도 다시 받아 봤지만 그대로였습니다."
                       if retry_attempted else "")
                    + (f" 유튜브가 지금 이 서버에 내주는 화질: {avail}." if avail else "")
                    + f" {fields['cookie_health']}."
                    + (f" yt-dlp 경고: {warned}" if warned else "")
                )
                logger.warning("유튜브 저화질 취득 %s/%s: %s",
                               job_id, video.video_id, fields["low_quality_detail"])
            save(video.video_id, **fields)
    finally:
        db.close()


def download_link_for_job(job_id: str) -> None:
    """Download an operator-submitted link into the upload dir via yt-dlp + aria2c."""
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})
        url = metadata.get("source_url")
        if not url:
            update_job(db, job_id, status="error", error_message="다운로드할 링크가 없습니다.")
            return
        # Already downloaded.
        if job.upload_path and Path(job.upload_path).exists():
            return

        out_template = str(upload_dir() / f"{job_id}.%(ext)s")
        metadata["progress"] = _progress_payload("downloading", 5, "링크 다운로드 중")
        update_job(db, job_id, status="downloading", job_metadata=_json_safe(metadata))

        cmd = [
            "yt-dlp",
            # 링크 붙여넣기도 FPC 취득과 같은 규칙으로 받는다 — 한쪽만 고쳐지지 않게.
            *youtube_quality_args(metadata.get("youtube_max_height")),
            *YT_JS_ARGS,
            *youtube_pot_args(),
            *youtube_client_args(),
            *youtube_cookie_args(),
            "--downloader",
            "aria2c",
            "--downloader-args",
            "aria2c:-x 16 -s 16 -k 1M",
            "--merge-output-format",
            "mp4",
            "-o",
            out_template,
            url,
        ]
        try:
            run_media(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as ex:
            detail = (ex.stderr or ex.stdout or str(ex))[-2000:]
            logger.warning("yt-dlp download failed for %s: %s", job_id, detail)
            update_job(db, job_id, status="error", error_message=f"링크 다운로드 실패: {detail[-300:]}")
            return
        except FileNotFoundError:
            update_job(db, job_id, status="error", error_message="yt-dlp 실행 파일을 찾을 수 없습니다.")
            return

        downloaded = sorted(upload_dir().glob(f"{job_id}.*"))
        downloaded = [p for p in downloaded if not p.name.endswith(".part")]
        if not downloaded:
            update_job(db, job_id, status="error", error_message="다운로드된 파일을 찾을 수 없습니다.")
            return

        final_path = downloaded[0]
        metadata = dict((db.get(HighlightJob, job_id).job_metadata) or {})
        metadata["progress"] = _progress_payload("ready", 100, "다운로드 완료")
        update_job(
            db,
            job_id,
            status="ready",
            upload_path=str(final_path),
            original_filename=final_path.name,
            job_metadata=_json_safe(metadata),
        )
    except Exception as exc:
        update_job(db, job_id, status="error", error_message=str(exc))
    finally:
        db.close()


def _ffmpeg_cut(src: Path, out: Path, start: float, duration: float) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        run_media(
            [
                "ffmpeg", "-y",
                "-ss", f"{max(0.0, start):.3f}",
                "-i", str(src),
                "-t", f"{max(0.1, duration):.3f}",
                # 중간물이다 — 곧 버리므로 빠르고 거의 무손실로. 여기서 깎이면
                # 최종을 아무리 잘 구워도 못 되돌린다.
                "-c:v", "libx264", "-preset", CUT_PRESET, "-crf", CUT_CRF,
                "-c:a", "aac",
                "-movflags", "+faststart",
                str(out),
            ],
            check=True, capture_output=True, text=True,
        )
        return out.exists()
    except subprocess.CalledProcessError as ex:
        logger.warning("ffmpeg cut failed: %s", (ex.stderr or ex.stdout or str(ex))[-1000:])
        return False
    except Exception:
        logger.exception("ffmpeg cut crashed")
        return False


def cut_clips_for_job(job_id: str, labels: list[float], before: float, after: float) -> None:
    """Preserve successful outputs and retry only failed cuts of the same plan."""
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job or not job.upload_path or not Path(job.upload_path).exists():
            update_job(db, job_id, status="error", error_message="원본 영상을 찾을 수 없습니다.")
            return
        ordered=sorted(float(x) for x in labels)
        if not ordered or not all(math.isfinite(x) and x>=0 for x in ordered) or not all(math.isfinite(x) and x>=0 for x in (before,after)) or before+after<=0:
            raise ValueError('태그 시각과 앞뒤 길이를 확인하세요.')
        src=Path(job.upload_path);out_dir=clips_dir(job_id);out_dir.mkdir(parents=True,exist_ok=True)
        stamp=src.stat()
        spec=hashlib.sha256(json.dumps([ordered,before,after,str(src),stamp.st_size,stamp.st_mtime_ns]).encode()).hexdigest()[:16]
        metadata=dict(job.job_metadata or {})
        same=metadata.get('cut_spec')==spec
        previous={c['name']:c for c in metadata.get('clip_info',[]) if isinstance(c,dict) and c.get('name')} if same else {}
        if not same and metadata.get('clips'):
            metadata['cut_history']=[*metadata.get('cut_history',[]),{'cut_spec':metadata.get('cut_spec'),'clips':metadata['clips'],'clip_info':metadata.get('clip_info',[])}]
        metadata['cut_spec']=spec
        clip_info=[];failures=[];total=len(ordered)
        for i,label in enumerate(ordered):
            start=max(0.,label-float(before));end=label+float(after);name=f'clip_{spec}_{i+1:03d}.mp4';target=out_dir/name
            existing=previous.get(name)
            if existing and target.is_file() and target.stat().st_size>0:
                clip_info.append(existing)
            elif _ffmpeg_cut(src,target,start,end-start):
                clip_info.append({'name':name,'start':round(start,2),'end':round(end,2),'label':round(label,2)})
            else:
                failures.append({'index':i+1,'label':label,'start':start,'end':end})
            metadata.update(clips=[c['name'] for c in clip_info],clip_info=clip_info,clip_failures=failures)
            metadata['progress']=_progress_payload('cutting',int((i+1)/total*100),f'{i+1}/{total} 확인 · 성공 {len(clip_info)} · 실패 {len(failures)}')
            update_job(db,job_id,status='processing',clips_dir=str(out_dir),job_metadata=_json_safe(metadata))
        status='clips_ready' if not failures else 'clips_partial' if clip_info else 'error'
        detail=f'클립 {len(clip_info)}/{total}개 생성'+(' · 같은 태그로 다시 생성하면 실패 구간만 재시도합니다.' if failures else ' 완료')
        metadata['progress']=_progress_payload(status,int(len(clip_info)/total*100),detail)
        update_job(db,job_id,status=status,clips_dir=str(out_dir),error_message=detail if failures else None,job_metadata=_json_safe(metadata))
    except Exception as exc:
        update_job(db,job_id,status='error',error_message=str(exc))
    finally:
        db.close()


def merge_clips_for_job(job_id: str) -> None:
    """Concatenate the job's current clips (in stored order) into a final export."""
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})
        clip_names = metadata.get("clips") or []
        paths = [clips_dir(job_id) / str(n) for n in clip_names]
        paths = [p for p in paths if p.exists()]
        if not paths:
            update_job(db, job_id, status="error", error_message="합칠 클립이 없습니다.")
            return

        metadata["progress"] = _progress_payload("merging", 50, "클립 합치는 중")
        update_job(db, job_id, status="merging", job_metadata=_json_safe(metadata))

        list_file = job_dir(job_id) / "concat.txt"
        list_file.write_text("".join(f"file '{p.as_posix()}'\n" for p in paths))
        export_path = exports_dir() / f"{job_id}_export.mp4"
        try:
            run_media(
                [
                    "ffmpeg", "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(list_file),
                    "-c:v", "libx264", "-preset", FINAL_PRESET, "-crf", FINAL_CRF,
                    # 원본의 색 태그를 물려준다 — 안 주면 결과물이 unknown 이 되고,
                    # 재생기가 추측해서 기기마다 다르게 보인다.
                    *color_args(paths[0]),
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    "-movflags", "+faststart",
                    str(export_path),
                ],
                check=True, capture_output=True, text=True,
            )
        except subprocess.CalledProcessError as ex:
            update_job(
                db, job_id, status="error",
                error_message=f"합치기 실패: {_ffmpeg_failure_detail(ex)}",
            )
            return

        metadata = dict((db.get(HighlightJob, job_id).job_metadata) or {})
        metadata["progress"] = _progress_payload("done", 100, "하이라이트 제작 완료")
        update_job(db, job_id, status="done", export_path=str(export_path), job_metadata=_json_safe(metadata))
    except Exception as exc:
        update_job(db, job_id, status="error", error_message=str(exc))
    finally:
        db.close()


def _probe_start_time(path: Path) -> float:
    """클립이 원본 타임라인의 어디에서 시작하는지 읽는다.

    브라우저가 `-c copy -copyts` 로 자르기 때문에 클립은 원본 좌표를 그대로 갖고 있고,
    그 값이 곧 ffmpeg 이 실제로 붙잡은 키프레임 위치다.
    """
    try:
        result = run_media(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=start_time",
                "-of", "default=nw=1:nk=1",
                str(path),
            ],
            check=True, capture_output=True, text=True,
        )
        return float((result.stdout or "0").strip())
    except (subprocess.CalledProcessError, ValueError):
        # 시작점을 못 읽으면 0으로 두어 클립을 통째로 쓴다. 잘못 잘라내는 것보다 낫다.
        return 0.0


def color_args(path: Path) -> list[str]:
    """원본의 색 정보를 그대로 물려주는 ffmpeg 인자.

    다시 인코딩하면 색 태그(bt709·tv)가 **통째로 사라진다**. 실제 결과물을 재 보니
    원본은 `bt709 / tv`, 결과물은 전부 `unknown` 이었다. 태그가 없으면 재생하는 쪽이
    추측하는데, 플레이어마다 달라 **같은 파일이 기기마다 다르게 보인다.**

    원본이 안 달고 있으면 HD 는 bt709 로 둔다 — 요즘 촬영물의 사실상 표준이고,
    추측에 맡기는 것보다 명시하는 편이 낫다. SD 는 건드리지 않는다(bt601 일 수 있다).
    """
    try:
        result = run_media(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries",
                "stream=color_primaries,color_transfer,color_space,color_range,height",
                # **이름을 남긴다(nk=0).** ffprobe 는 요청한 순서가 아니라 제 순서로
                # 내놓는다 — 자리로 읽으면 높이를 색공간으로 읽는다(실제로 그랬다).
                "-of", "default=nw=1:nk=0", str(path),
            ],
            check=True, capture_output=True, text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return []

    found: dict[str, str] = {}
    for line in (result.stdout or "").splitlines():
        key, _, value = line.strip().partition("=")
        if key:
            found[key] = value.strip()

    def pick(key: str) -> str:
        value = found.get(key, "")
        return "" if value in ("", "unknown", "N/A") else value

    primaries = pick("color_primaries")
    transfer = pick("color_transfer")
    space = pick("color_space")
    crange = pick("color_range")
    try:
        height = int(found.get("height") or 0)
    except ValueError:
        height = 0

    if not (primaries or transfer or space) and height >= 720:
        primaries = transfer = space = "bt709"
    if not (primaries or transfer or space):
        return []
    args = [
        "-color_primaries", primaries or "bt709",
        "-color_trc", transfer or "bt709",
        "-colorspace", space or "bt709",
    ]
    # 범위는 원본이 말한 것만 쓴다. 틀리게 박으면 밝기가 통째로 어긋난다.
    if crange:
        args += ["-color_range", crange]
    return args


def _probe_video_dims(path: Path) -> tuple[int, int, str]:
    """클립의 가로·세로·프레임레이트를 읽는다. 인트로 이미지를 이 규격에 맞춘다.

    r_frame_rate 는 "30000/1001" 같은 분수 문자열이며 fps 필터가 그대로 받는다.
    읽지 못하면 720p/30fps 로 둔다 — 최악의 경우에도 인트로만 조금 어긋날 뿐이다.
    """
    try:
        result = run_media(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height,r_frame_rate",
                "-of", "default=nw=1:nk=1",
                str(path),
            ],
            check=True, capture_output=True, text=True,
        )
        lines = [ln.strip() for ln in (result.stdout or "").splitlines() if ln.strip()]
        width = int(lines[0])
        height = int(lines[1])
        fps = lines[2] if len(lines) > 2 else ""
        if not fps or fps in {"0/0", "0"}:
            fps = "30"
        return width, height, fps
    except (subprocess.CalledProcessError, ValueError, IndexError):
        return 1280, 720, "30"


def _music_plan(metadata: dict, job_id: str) -> tuple[Path, float, float] | None:
    """깔 음악과 볼륨. 안 깔면 None.

    파일은 업로드 때 잡 폴더에 들어가 있다 — 화면이 들고 있을 수 없는 크기라서다.
    """
    config = metadata.get("music")
    if not isinstance(config, dict) or not config.get("enabled"):
        return None
    name = str(config.get("file") or "").strip()
    if not name:
        return None
    path = clips_dir(job_id) / name
    if not path.exists():
        return None

    def _vol(key: str, fallback: float) -> float:
        try:
            return max(0.0, min(2.0, float(config.get(key))))
        except (TypeError, ValueError):
            return fallback

    return path, _vol("volume", 0.8), _vol("original_volume", 0.2)


def _mix_music(video: Path, music: Path, volume: float, original: float, out: Path) -> Path:
    """합본 위에 음악을 깐다. **영상이 더 길면 음악을 반복**해 끝까지 채운다.

    다 만들어진 합본에 한 번 더 입힌다 — 조각마다 깔면 이음매에서 음악이 끊기고,
    조각별 필터 그래프도 한층 더 복잡해진다.

    `-stream_loop -1` 이 음악을 무한 반복하고, amix 의 duration=first 가 **영상 길이에서**
    끝낸다. 그래서 음악이 짧아도 빈 구간이 없고, 길어도 잘려서 영상보다 길어지지 않는다.

    영상은 다시 인코딩하지 않는다(-c:v copy) — 소리만 얹는 일이다.
    """
    has_original = _has_audio(video) and original > 0
    if has_original:
        graph = (
            f"[1:a]volume={volume:.3f},aresample=async=1[bg];"
            f"[0:a]volume={original:.3f}[og];"
            "[og][bg]amix=inputs=2:duration=first:dropout_transition=0,"
            "alimiter=limit=0.95[a]"
        )
        maps = ["-map", "0:v", "-map", "[a]"]
    else:
        # 원본 소리를 껐거나 아예 없다 — 음악만 깐다. 이때도 영상 길이에서 끝내야 한다.
        graph = f"[1:a]volume={volume:.3f},aresample=async=1[a]"
        maps = ["-map", "0:v", "-map", "[a]", "-shortest"]

    run_media([
        "ffmpeg", "-y", "-nostats",
        "-i", str(video),
        "-stream_loop", "-1", "-i", str(music),
        "-filter_complex", graph,
        *maps,
        "-c:v", "copy", "-c:a", "aac", "-ar", "44100", "-ac", "2",
        "-movflags", "+faststart",
        str(out),
    ], check=True, capture_output=True, text=True)
    return out


def template_asset(name: str) -> Path | None:
    """세트가 가리키는 영상·그림 파일. 내장은 assets/brand 이름, 에디터 것은 절대 경로다."""
    if not name:
        return None
    p = Path(name)
    if p.is_absolute():
        return p if p.exists() else None
    return brand_asset(name)


def _video_segment(path: Path | None, label: str) -> tuple[Path, float, bool] | None:
    """영상 파일 하나를 합본 조각으로 쓸 수 있게 (경로, 길이, 소리있음) 으로 만든다.

    길이는 파일이 정한다 — 설정으로 받지 않는다. 못 읽으면 조용히 빼고 계속한다.
    효과 영상 하나 때문에 하이라이트 자체를 못 만들 이유는 없다.
    """
    if path is None:
        logger.warning("%s 자산을 찾지 못했습니다", label)
        return None
    try:
        length = float(run_media(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            check=True, capture_output=True, text=True,
        ).stdout.strip())
    except (subprocess.CalledProcessError, ValueError):
        logger.warning("%s 길이를 읽지 못했습니다 (%s)", label, path)
        return None
    if length <= 0:
        return None
    return (path, length, _has_audio(path))


def _has_audio(path: Path) -> bool:
    """클립에 오디오 트랙이 있는가. 없으면 무음을 만들어 붙여야 조각 규격이 맞는다."""
    try:
        result = run_media(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=codec_type",
                "-of", "default=nw=1:nk=1",
                str(path),
            ],
            check=True, capture_output=True, text=True,
        )
        return "audio" in (result.stdout or "")
    except subprocess.CalledProcessError:
        return False


def list_manual_clip_info(job_id: str) -> list[dict]:
    """수동 태깅 클립들의 구간 정보를 합칠 순서대로 모아 돌려준다.

    업로드는 병렬이라 job_metadata 대신 클립마다 남긴 사이드카(clip_XXX.json)가 근거다.
    한 요청이 다른 요청의 기록을 덮어쓰지 않도록 파일 단위로 분리해 두었기 때문이다.
    실제 mp4 가 없는 사이드카(중간 실패 등)는 건너뛴다.
    """
    d = clips_dir(job_id)
    if not d.exists():
        return []
    infos: list[dict] = []
    for sidecar in d.glob("clip_*.json"):
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            name = str(data["name"])
            req_start = float(data["requested_start"])
            req_end = float(data["requested_end"])
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
            continue
        if not (d / name).exists():
            continue
        # kind 는 태그 종류(home_goal/home/away/away_goal). tag_offset 은 클립 시작에서
        # 태깅 시점까지의 초 — 점수판이 '그 순간에' 올라가려면 이 위치가 있어야 한다.
        try:
            tag_offset = float(data.get("tag_offset"))
        except (TypeError, ValueError):
            tag_offset = None
        infos.append({
            "name": name,
            "score_before": data.get("score_before"),
            "score_after": data.get("score_after"),
            "requested_start": req_start,
            "requested_end": req_end,
            "order": data.get("order"),
            "kind": str(data.get("kind") or ""),
            "tag_offset": tag_offset,
        })
    # 원본이 여러 개면 requested_start 는 '그 원본 안에서의' 초라 파일이 바뀌면 다시
    # 작아진다. 그래서 순서는 업로드 때 받은 order 로 정하고, order 가 없는 옛 잡만
    # 종전대로 requested_start 로 정렬한다(그때는 원본이 하나뿐이라 결과가 같다).
    infos.sort(key=lambda c: (c["order"] is None, c["order"] or 0, c["requested_start"]))
    return infos


def _ffmpeg_failure_detail(ex: subprocess.CalledProcessError) -> str:
    """ffmpeg 실패를 사람이 읽을 수 있는 한 줄로. 진행률 로그에 원인이 묻히지 않게 한다.

    -9(SIGKILL)/137 은 커널 OOM killer 가 죽인 것이라 stderr 에 아무 설명도 남지 않는다.
    그대로 두면 "합치기 실패: frame=3246 fps=190 ..." 같은 진행률만 보이므로 여기서 못 박는다.
    """
    if ex.returncode in (-9, 137):
        return "메모리가 부족해 인코딩이 중단됐습니다(커널이 ffmpeg 를 종료). 클립 수나 해상도를 줄여 다시 시도해 주세요."
    detail = (ex.stderr or ex.stdout or str(ex)).strip()
    # ffmpeg 은 실패해도 끝에 인코더 통계(x264 의 mb/QP/kb-s 요약)를 잔뜩 뱉는다. 그대로
    # 마지막 줄을 보여주면 "i8c dc,h,v,p: 50% 30% ..." 같은 통계만 보이고 원인은 묻힌다.
    # 진행률·통계를 걷어내고, 원인처럼 보이는 줄을 우선 고른다.
    lines = [
        ln.strip() for ln in detail.splitlines()
        if ln.strip() and not ln.lstrip().startswith("frame=")
    ]
    noise = re.compile(r"^\[libx264 .*\]\s*(frame |mb |i16 |i8c |coded |kb/s|final ratefactor|ref P|8x8|direct|profile|using )", re.I)
    lines = [ln for ln in lines if not noise.search(ln)]
    hints = re.compile(
        r"(error|invalid|could not|cannot|failed|no such|denied|unsupported|out of memory|no space)",
        re.I,
    )
    # "Conversion failed!" 는 결과만 알려줄 뿐 원인이 아니라 뒤로 미룬다.
    picked = [ln for ln in lines if hints.search(ln) and "conversion failed" not in ln.lower()]
    return (" / ".join((picked or lines)[-3:]) or detail)[-300:]


def _decode_logo(data_url: Any, out_dir: Path, name: str = "logo.png") -> Path | None:
    """점수판 대회 로고 dataURL → PNG 파일. 없거나 못 읽으면 None(로고 없이 그린다).

    화면에서 파일을 골라 dataURL 로 실어 보내므로 서버에 따로 업로드 API 를 두지
    않는다 — 로고는 잡 하나에 한 장뿐이고 합치기 때만 쓰인다.
    """
    raw = str(data_url or "")
    if "," not in raw or not raw.startswith("data:"):
        return None
    try:
        payload = base64.b64decode(raw.split(",", 1)[1], validate=True)
    except (ValueError, binascii.Error):
        return None
    if not payload:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    try:
        # 어떤 형식으로 올렸든 PNG(알파 보존)로 통일해 둔다.
        with Image.open(io.BytesIO(payload)) as img:
            img.convert("RGBA").save(path, format="PNG")
    except Exception:
        return None
    return path


def _card_logo(out_dir: Path, slot: str, data_url: Any) -> Path | None:
    """시작 카드에 들어가는 로고 한 장(홈·원정·가운데). 자리마다 파일을 따로 둔다.

    배경 제거(누끼)는 하지 않는다 — 시안 작업 때 피그마에서 직접 따는 쪽이 정확하다.
    """
    return _decode_logo(data_url, out_dir, f"logo_{slot}.png")


def _scoreboard_plan(
    metadata: dict,
    clip_meta: list[dict],
    lengths: list[float],
) -> tuple[dict, list[tuple[int, int]], list[tuple[int, int]], list[float]] | None:
    """점수판 설정과 클립별 점수 상태를 계산한다. 꺼져 있으면 None.

    골 태그는 '태깅한 그 순간' 점수를 올린다. 그래서 클립마다 골 이전 점수(pre)와
    이후 점수(post), 그리고 클립 안에서 점수가 바뀌는 지점(goal_at)을 함께 낸다.
    """
    config = metadata.get("scoreboard")
    if not isinstance(config, dict) or not config.get("enabled"):
        return None

    def _int(key: str) -> int:
        try:
            return max(0, int(config.get(key) or 0))
        except (TypeError, ValueError):
            return 0

    home, away = _int("start_home"), _int("start_away")
    pre: list[tuple[int, int]] = []
    post: list[tuple[int, int]] = []
    goal_at: list[float] = []

    def _pair(raw) -> tuple[int, int] | None:
        """화면이 보낸 [홈, 원정]. 모양이 아니면 None."""
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            return None
        try:
            return max(0, int(raw[0])), max(0, int(raw[1]))
        except (TypeError, ValueError):
            return None

    for k, info in enumerate(clip_meta):
        # 화면이 점수를 보냈으면 그대로 쓴다. 거기엔 **클립을 만들지 않은 골**(상대 골 등)
        # 까지 이미 반영돼 있어서, 여기서 kind 로 다시 쌓으면 그게 빠진다.
        sent_before = _pair(info.get("score_before"))
        sent_after = _pair(info.get("score_after"))
        if sent_before and sent_after:
            pre.append(sent_before)
            post.append(sent_after)
            home, away = sent_after
        else:
            pre.append((home, away))
            kind = str(info.get("kind") or "")
            if kind == "home_goal":
                home += 1
            elif kind == "away_goal":
                away += 1
            post.append((home, away))
        # 태그 시점을 못 받은 옛 클립은 클립 한가운데로 본다(그래도 순서는 맞는다).
        raw = info.get("tag_offset")
        try:
            at = float(raw)
        except (TypeError, ValueError):
            at = lengths[k] / 2.0
        goal_at.append(max(0.0, min(lengths[k], at)))
    return config, pre, post, goal_at


def merge_manual_clips_for_job(job_id: str) -> None:
    """수동 태깅 클립들을 정확한 지점으로 다듬어 하나로 합친다.

    브라우저는 키프레임 경계까지만 자를 수 있어 클립 앞쪽에 최대 한 GOP 만큼 여유가 붙는다.
    각 클립의 start_time 과 요청 구간의 차이가 그 여유분이므로, 입력마다 -ss/-t 를 걸고
    concat 필터로 묶어 재인코딩 한 번에 다듬기와 합치기를 동시에 처리한다.
    """
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})
        # 클립↔클립 전환(디졸브) 길이. 화면 토글 값이 잡 메타에 실려 오면 그걸 쓰고,
        # 없으면 전역 기본(env HIGHLIGHT_XFADE_SEC, 보통 0=하드컷)을 쓴다. 카드 경계
        # 디졸브(CARD_FADE_SEC)는 이 값과 무관하게 늘 유지된다.
        clip_xfade = XFADE_SEC
        if metadata.get("clip_xfade_sec") is not None:
            try:
                clip_xfade = max(0.0, min(2.0, float(metadata["clip_xfade_sec"])))
            except (TypeError, ValueError):
                clip_xfade = XFADE_SEC
        clip_info = list_manual_clip_info(job_id)
        if not clip_info:
            update_job(db, job_id, status="error", error_message="합칠 클립이 없습니다.")
            return

        # 사이드카로 확정한 클립 목록을 metadata 에도 반영한다. "수동 결과물" 페이지가
        # 여기서 클립별 목록·개별 다운로드 링크를 그린다. 병렬 업로드 때는 기록하지
        # 않고, 합치는 이 단일 태스크에서 한 번에 써 경쟁을 피한다.
        metadata["clip_info"] = clip_info
        metadata["clips"] = [c["name"] for c in clip_info]
        metadata["progress"] = _progress_payload("merging", 30, "클립 다듬고 합치는 중")
        update_job(db, job_id, status="merging", job_metadata=_json_safe(metadata))

        # 먼저 쓸 수 있는 클립만 (경로·오프셋·길이) 로 모은다. 인트로 이미지를
        # 클립 해상도에 맞추려면 클립 하나의 규격을 먼저 알아야 하기 때문이다.
        clips_to_use: list[tuple[Path, float, float]] = []
        # 점수판은 클립별 태그 종류(골/하이라이트)와 골 시점이 있어야 그린다.
        used_meta: list[dict] = []
        for info in clip_info:
            path = clips_dir(job_id) / str(info.get("name", ""))
            if not path.exists():
                continue
            try:
                req_start = float(info["requested_start"])
                req_end = float(info["requested_end"])
            except (KeyError, TypeError, ValueError):
                continue
            duration = req_end - req_start
            if duration <= 0:
                continue
            offset = max(0.0, req_start - _probe_start_time(path))
            clips_to_use.append((path, offset, duration))
            used_meta.append(info)

        used = len(clips_to_use)
        if used == 0:
            update_job(db, job_id, status="error", error_message="유효한 클립이 없습니다.")
            return

        # ── 카드 ─────────────────────────────────────────────────────────
        # 합본은 [시작 카드] → 클립들 → [구간 카드] → 클립들 … 순으로 나간다.
        # 구간 카드는 화면에서 T 로 찍은 자리마다 하나씩, '그 다음에 올 클립' 앞에
        # 들어간다. 어느 클립 앞인지는 업로드 순번(order)으로 온다 — 초 단위로 다시
        # 계산하면 원본이 여러 개일 때(파일이 바뀌면 초가 도로 작아진다) 어긋난다.
        cards_cfg = metadata.get("cards") if isinstance(metadata.get("cards"), dict) else {}
        cards_on = bool(cards_cfg.get("enabled"))
        # 대회 세트는 점수판·카드·효과 영상을 한꺼번에 들고 있다. 그래서 **점수판을 잡기
        # 전에** 먼저 정해 둔다 — 카드 만드는 자리에서 뒤늦게 찾으면 점수판이 못 본다.
        # 모르는 id 는 내장으로 떨어진다(결과물은 나와야 한다).
        template = card_store.resolve(db, cards_cfg.get("template")) if cards_on else None

        def _card_dur(key: str) -> float:
            # 시작 카드와 구간 카드는 머무는 시간을 따로 잡는다 — 읽을 거리가 다르다.
            # 옛 잡은 한 값(duration_sec)만 들고 있어 그걸로 떨어진다.
            for candidate in (cards_cfg.get(key), cards_cfg.get("duration_sec")):
                try:
                    return max(CARD_MIN_SEC, min(CARD_MAX_SEC, float(candidate)))
                except (TypeError, ValueError):
                    continue
            return CARD_SEC

        intro_card_dur = _card_dur("intro_duration_sec")
        section_card_dur = _card_dur("section_duration_sec")

        clip_orders = [m.get("order") for m in used_meta]

        def _slot_for(before_order) -> int | None:
            """그 순번보다 앞서지 않는 첫 클립의 자리. 뒤에 클립이 없으면 None."""
            try:
                want = int(before_order)
            except (TypeError, ValueError):
                return None
            for i, order in enumerate(clip_orders):
                if order is None or int(order) >= want:
                    return i
            return None

        # 자리 → 거기 들어갈 구간 카드 이름. 한 자리에 둘이 몰리면 앞엣것만 쓴다
        # (같은 클립 앞에 카드를 두 장 세울 이유가 없다).
        section_at: dict[int, str] = {}
        if cards_on:
            for entry in (cards_cfg.get("sections") or []):
                if not isinstance(entry, dict):
                    continue
                label = str(entry.get("label") or "").strip()
                if not label:
                    continue
                slot = _slot_for(entry.get("before_order"))
                if slot is None or slot in section_at:
                    continue
                section_at[slot] = label

        # 인트로 이미지가 있으면 클립 앞에 정지영상(무음) 세그먼트로 붙인다.
        intro_name = str(metadata.get("intro_image") or "").strip()
        intro_path = clips_dir(job_id) / intro_name if intro_name else None
        try:
            intro_dur = float(metadata.get("intro_duration") or INTRO_SEC)
        except (TypeError, ValueError):
            intro_dur = INTRO_SEC
        has_intro = bool(intro_path) and intro_path.exists() and intro_dur > 0

        # 예전에는 클립 N 개를 한 filter_complex 에 전부 물려 xfade 로 체인했다. 그러면
        # 디코더 컨텍스트 N 개가 동시에 살아 있어야 해서, 3840x800 클립 19 개면 6.1GB 까지
        # 올라가 커널 OOM killer 에 죽었다(앱 서버 t3.medium 은 4GB). 대신 조각으로 나눠 굽는다.
        #
        #   본체_k = 클립_k 에서 앞뒤 크로스페이드 몫을 뺀 구간      (입력 1개)
        #   전환_k = 클립_k 의 꼬리 d 초 + 클립_{k+1} 의 머리 d 초  (입력 2개, xfade)
        #   결과   = 본체_0, 전환_0, 본체_1, 전환_1, …, 본체_{n-1}
        #
        # 마지막에 concat 디먹서로 이어 붙이므로 어느 순간에도 입력이 2개를 넘지 않는다.
        # 보이는 결과는 종전과 같다 — xfade 는 A 의 마지막 d 초와 B 의 처음 d 초에만 걸리고
        # 그 바깥 구간은 원본 그대로이기 때문이다.
        work = job_dir(job_id) / "merge_pieces"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)

        # 인트로 이미지를 맞출 규격이자, 모든 조각을 통일할 규격.
        vw, vh, vfps = _probe_video_dims(clips_to_use[0][0])
        iw, ih, ifps = vw, vh, vfps

        # 조각들은 concat 디먹서로 영상 재인코딩 없이 이어 붙이므로 규격이 한 톨도 달라선
        # 안 된다. 원본이 여러 개면 프레임레이트가 서로 다를 수 있어 -r 로 못 박는다.
        # 원본의 색 태그를 물려준다 — 안 주면 결과물이 unknown 이 되고, 재생하는
        # 쪽이 추측해서 기기마다 다르게 보인다.
        color = color_args(clips_to_use[0][0])
        encode = [
            "-c:v", "libx264", "-preset", FINAL_PRESET, "-crf", FINAL_CRF, *color,
            # 체인 앞쪽의 format=yuv420p 는 xfade 의 '입력' 링크만 묶는다. 출력 링크는 인코더와
            # 다시 협상해 yuv444p(High 4:4:4 Predictive)로 빠지는데, 그 프로파일은 브라우저·
            # 모바일 하드웨어 디코더가 못 읽는다. 출력 픽셀포맷을 여기서 못 박는다.
            "-pix_fmt", "yuv420p", "-r", vfps,
            "-c:a", "aac", "-ar", "44100", "-ac", "2",
        ]

        # xfade 는 두 입력의 해상도·프레임레이트가 같아야 하고, concat 디먹서도 조각 규격이
        # 같아야 무재인코딩으로 붙는다. 원본이 여러 개면 파일마다 다를 수 있으므로 모든
        # 영상 입력을 첫 클립 규격으로 맞춰 둔다(같은 규격이면 사실상 통과 필터다).
        norm_v = (
            f"scale={vw}:{vh}:force_original_aspect_ratio=decrease,"
            f"pad={vw}:{vh}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={vfps},format=yuv420p"
        )

        lengths = [c[2] for c in clips_to_use]
        has_sound = [_has_audio(c[0]) for c in clips_to_use]

        # 이음매마다 걸 페이드 길이는 조각을 다 늘어놓은 뒤에 정한다(아래 joins).
        # 카드도 클립과 같은 조각이라, 페이드를 '클립 k 와 k+1 사이' 로 못 박으면
        # 카드가 끼어들 자리가 없기 때문이다.

        # ── 점수판 ────────────────────────────────────────────────────────
        # 골 태그는 '태깅한 그 순간' 점수를 올린다. 조각(본체/전환)마다 그 안에서
        # 점수가 바뀌는 지점을 찾아, 구간별로 다른 점수판 PNG 를 overlay 로 얹는다.
        # 점수판은 화면에 고정된 판이라 전환 조각에서도 크로스페이드 뒤에 얹어
        # 장면만 디졸브되고 판은 그대로 남게 한다.
        sb = _scoreboard_plan(metadata, used_meta, lengths)
        sb_dir = work / "sb"
        sb_cache: dict[tuple[int, int], Path] = {}
        sb_logo: Path | None = None
        # 점수판 그림을 어느 템플릿으로 그릴지 정한다.
        sb_template = None
        if sb:
            sb_cfg, sb_pre, sb_post, sb_goal = sb
            # ① 점수판 섹션에서 **직접 고른 전용 점수판**(퀸컵처럼 카드 없이 점수판만
            #    있는 세트)이 가장 우선이다 — 카드를 안 켜도 점수판만 새길 수 있다.
            board_tid = str(sb_cfg.get("template") or "").strip()
            if board_tid:
                cand = card_store.resolve(db, board_tid)
                if cand.has_board:
                    sb_template = cand
            # ② 안 골랐으면 카드 세트가 자기 점수판을 들고 있을 때 그걸 쓴다(SUFA).
            if sb_template is None and cards_on and template is not None and template.has_board:
                sb_template = template
            # ③ 그래도 없으면 **기본형 점수판**(DEFAULT_BOARD, 파인플레이 시안)으로 그린다.
            #    예전의 코드로 그리던 기본 점수판(render_scoreboard_file)을 대체한다.
            if sb_template is None:
                sb_template = DEFAULT_BOARD
            sb_logo = _decode_logo(sb_cfg.get("logo_url"), sb_dir)
            # 로고 크기는 화면에서 %로 온다(100 = 시안 원본).
            sb_logo_scale = float(sb_cfg.get("logo_size_pct") or 100) / 100.0
            # 보드 템플릿은 로고(엠블럼)가 판 안의 필드라 세로를 따로 비울 필요가 없다.
            # with_logo 는 코드로 그리는 옛 점수판이 로고를 판 위에 얹을 때만 쓴다 —
            # 지금은 항상 템플릿이라 실질적으로 꺼져 있다.
            sb_has_board = sb_template is not None and sb_template.has_board
            sb_board_w, _sb_h, sb_x, sb_y = board_placement(
                vw, vh,
                float(sb_cfg.get("size_pct") or 28),
                float(sb_cfg.get("pos_x") or 0),
                float(sb_cfg.get("pos_y") or 0),
                with_logo=(not sb_has_board) and sb_logo is not None,
                logo_size=sb_logo_scale,
                # 사람이 적어 넣은 픽셀 좌표. 있으면 이것이 이긴다.
                pos_px_x=sb_cfg.get("pos_px_x"), pos_px_y=sb_cfg.get("pos_px_y"),
            )

        # ── 우리 로고(워터마크) ───────────────────────────────────────────
        # 점수판과 달리 내용에 따라 바뀌지 않으므로 한 장만 굽고 조각마다 돌려 쓴다.
        # 투명도는 PNG 알파에 이미 곱해져 있다.
        wm_cfg = metadata.get("watermark")
        wm_path: Path | None = None
        wm_x = wm_y = 0
        if isinstance(wm_cfg, dict) and wm_cfg.get("enabled"):
            def _wm_num(key: str, fallback: float) -> float:
                try:
                    return float(wm_cfg.get(key))
                except (TypeError, ValueError):
                    return fallback

            wm_w, _wm_h, wm_x, wm_y = mark_placement(
                vw, vh,
                _wm_num("size_pct", WM_DEFAULT_SIZE_PCT),
                _wm_num("pos_x", WM_DEFAULT_POS_X),
                _wm_num("pos_y", WM_DEFAULT_POS_Y),
                # 사람이 적어 넣은 픽셀 좌표. 있으면 이것이 이긴다.
                wm_cfg.get("pos_px_x"), wm_cfg.get("pos_px_y"),
            )
            try:
                wm_path = render_watermark_file(
                    work / "watermark.png", wm_w, _wm_num("opacity", WM_DEFAULT_OPACITY),
                )
            except (OSError, ValueError):
                # 로고 파일이 없거나 깨졌으면 로고만 빼고 계속한다 — 하이라이트 자체를
                # 못 만들 이유는 아니다.
                logger.warning("워터마크를 그리지 못했습니다 (job %s)", job_id)
                wm_path = None

        def mark_args(base: str, idx: int, tag: str = "wm") -> tuple[list[str], list[str], str, int]:
            """로고 한 겹. 점수판 위에 얹는다(점수판을 가리지 않는 자리에 두는 게 전제).

            tag 는 필터 그래프 안에서 쓸 이름이다. 전환 조각은 양쪽을 각각 꾸민 뒤
            섞으므로 한 그래프에서 두 번 부를 수 있고, 그때 이름이 겹치면 안 된다.
            """
            if wm_path is None:
                return [], [], base, idx
            return (
                ["-i", str(wm_path)],
                [f"[{base}][{idx}:v]overlay={wm_x}:{wm_y}[{tag}]"],
                tag,
                idx + 1,
            )

        def sb_image(score: tuple[int, int]) -> Path:
            """그 점수의 점수판 PNG. 같은 점수는 한 번만 굽고 돌려 쓴다."""
            path = sb_cache.get(score)
            if path is None:
                dest = sb_dir / f"sb_{score[0]}_{score[1]}.png"
                if sb_template is not None:
                    # 보드 템플릿(기본형·SUFA·퀸컵)으로 그린다. 팀명·점수는 여기서 넣고,
                    # 팀 색은 시안에 구워진 색을 갈아끼운다. 기본형은 상단 엠블럼이 로고
                    # 필드라, 사용자가 '대회 로고'를 올렸으면 그걸로, 안 올렸으면 시안
                    # 기본 엠블럼으로 그린다(로고 크기 슬라이더는 엠블럼 배율에 반영).
                    board_boxes = (dict(sb_cfg.get("boxes"))
                                   if isinstance(sb_cfg.get("boxes"), dict) else {})
                    emblem_scale = float(sb_cfg.get("logo_size_pct") or 100)
                    if emblem_scale != 100:
                        board_boxes = {**board_boxes,
                                       "emblem": {**(board_boxes.get("emblem") or {}),
                                                  "scale": emblem_scale}}
                    path = render_board_file(
                        dest, sb_template, sb_board_w,
                        values={
                            "round_label": str(sb_cfg.get("round_label") or ""),
                            "home_name": str(sb_cfg.get("home_name") or ""),
                            "away_name": str(sb_cfg.get("away_name") or ""),
                            "home_score": str(score[0]),
                            "away_score": str(score[1]),
                        },
                        logos={"emblem": str(sb_logo)} if sb_logo else None,
                        boxes=board_boxes or None,
                        colors={
                            "home_color": str(sb_cfg.get("home_color") or ""),
                            "away_color": str(sb_cfg.get("away_color") or ""),
                        },
                    )
                else:
                    path = render_scoreboard_file(
                        dest,
                        str(sb_cfg.get("home_name") or ""),
                        str(sb_cfg.get("away_name") or ""),
                        score[0], score[1], sb_board_w,
                        sb_cfg.get("home_color"), sb_cfg.get("away_color"),
                        sb_logo, sb_logo_scale,
                        float(sb_cfg.get("name_size_pct") or 100) / 100.0,
                    )
                sb_cache[score] = path
            return path

        def score_at(k: int, rel_t: float) -> tuple[int, int]:
            """클립 k 의 rel_t 초(요청 구간 시작 기준)에 보여야 할 점수."""
            return sb_post[k] if rel_t >= sb_goal[k] else sb_pre[k]

        def make_segments(cuts: list[float], score_of) -> list[tuple[tuple[int, int], float, float]]:
            """경계 후보로 조각을 나누고, 점수가 같은 이웃 구간은 도로 합친다."""
            if not sb:
                return []
            edges = sorted({round(c, 3) for c in cuts})
            out: list[tuple[tuple[int, int], float, float]] = []
            for a, b in zip(edges, edges[1:]):
                if b - a <= 0.001:
                    continue
                score = score_of((a + b) / 2.0)
                if out and out[-1][0] == score:
                    out[-1] = (score, out[-1][1], b)
                else:
                    out.append((score, a, b))
            return out

        def overlay_args(
            base: str, segs: list[tuple[tuple[int, int], float, float]], idx: int,
            tag: str = "sb",
        ) -> tuple[list[str], list[str], str, int]:
            """점수판 입력·필터 체인. (추가 입력, 추가 체인, 최종 영상 라벨, 다음 입력번호)

            구간이 하나뿐이면 enable 없이 통째로 얹는다. 여러 개면 시간으로 나누는데,
            마지막 구간은 lt/gte 로 열어 둔다 — between 은 끝 프레임이 부동소수 오차로
            살짝 넘어가면 점수판이 한 프레임 사라진다.
            """
            if not segs:
                return [], [], base, idx
            ins: list[str] = []
            chains: list[str] = []
            cur = base
            last = len(segs) - 1
            for i, (score, a, b) in enumerate(segs):
                ins += ["-i", str(sb_image(score))]
                label = f"{tag}{i}"
                if last == 0:
                    enable = ""
                elif i == 0:
                    enable = f":enable='lt(t,{b:.3f})'"
                elif i == last:
                    enable = f":enable='gte(t,{a:.3f})'"
                else:
                    enable = f":enable='between(t,{a:.3f},{b:.3f})'"
                chains.append(f"[{cur}][{idx}:v]overlay={sb_x}:{sb_y}{enable}[{label}]")
                cur = label
                idx += 1
            return ins, chains, cur, idx

        def clip_input(k: int, start: float, dur: float) -> list[str]:
            return ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(clips_to_use[k][0])]

        def silence(dur: float) -> list[str]:
            """무음 입력은 넉넉히 주고 각 조각의 출력 -t로 정확한 길이에 맞춘다.

            딱 맞는 길이로 주면 영상 필터와 같은 그래프에 있을 때 오디오 쪽이 한 프레임도
            내지 못한 채 EOF 로 끝나 "Could not open encoder before EOF" 로 죽는다.
            -shortest는 기본 10초 분량의 프레임을 버퍼링할 수 있어 4K에서 메모리를
            과도하게 쓴다. 조각 길이는 이미 알므로 스트림 종료를 기다릴 필요가 없다.
            """
            return ["-f", "lavfi", "-t", f"{dur + 1.0:.3f}",
                    "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

        # 카드 PNG 는 미리 한 번에 굽는다. 같은 이름의 구간이 여러 번 나와도 파일은
        # 하나만 만들면 된다.
        card_dir = job_dir(job_id) / "cards"
        intro_card: Path | None = None
        section_card: dict[int, Path] = {}
        if cards_on and template is not None:
            # 배경을 갈아입힐 색. 비어 있으면 시안 색 그대로다.
            card_color = str(cards_cfg.get("color") or "")
            intro_cfg = cards_cfg.get("intro")
            if isinstance(intro_cfg, dict) and intro_cfg.get("enabled"):
                values = intro_cfg.get("values") if isinstance(intro_cfg.get("values"), dict) else {}
                logos = {
                    spec.id: _card_logo(card_dir, spec.id, values.get(spec.id))
                    for spec in template.fields("start") if spec.kind == "logo"
                }
                # 사용자가 옮긴 자리. 없으면 시안 그대로다.
                boxes = intro_cfg.get("boxes") if isinstance(intro_cfg.get("boxes"), dict) else {}
                intro_card = render_card_file(card_dir / "start.png", render_card(
                    template, "start", iw, ih, values=values, logos=logos, boxes=boxes,
                    color=card_color,
                ))
            # 효과 영상 세트에서도 구간 카드를 굽기는 한다 — 타임라인이 'T 자리' 를
            # 이 카드의 존재로 알아내기 때문이다. 안 구우면 후반 영상 자리도 사라진다
            # (한 번 그렇게 깨뜨렸다). 카드 자체는 아래에서 타임라인에 넣지 않는다.
            #
            # 다만 **점수판 전용 세트**(구간 카드 항목도 전후반 효과도 없는 것 — 퀸컵)는
            # T 자리에 넣을 것이 아무것도 없다. 그런 세트는 굽지 않는다 — 구워 두면 빈
            # 전체화면 카드가 T 마다 끼어 점수판만 얹으려던 게 깨진다. 구간 카드가 있거나
            # (SUFA·파인플레이) 전후반 효과가 있는 세트는 종전대로 굽는다.
            if (template.fields("section")
                    or template.first_half_video or template.first_half_image
                    or template.second_half_video or template.second_half_image):
                for slot, label in section_at.items():
                    # 구간 카드의 첫 글자 항목이 '구간 이름' 이다 — 템플릿이 그렇게 정의한다.
                    text_fields = [f for f in template.fields("section") if f.kind == "text"]
                    values = {text_fields[0].id: label} if text_fields else {}
                    section_card[slot] = render_card_file(
                        card_dir / f"section_{slot:03d}.png",
                        render_card(template, "section", iw, ih, values=values, color=card_color),
                    )

        # ── 합본에 놓일 조각들을 먼저 늘어놓는다 ─────────────────────────
        # 대회 세트가 들고 있는 전후반 효과 영상. 글자를 얹지 않고 그대로 끼운다.
        #
        # 자리는 운영자가 이미 정해 둔 것을 쓴다 — 시작 카드 뒤에 전반, 구간 마커(T)
        # 자리에 후반. 마커를 여러 번 찍었으면 **첫 마커에만** 후반 효과를 넣는다.
        # 하프타임은 한 경기에 한 번뿐이라, 나머지 마커는 원래대로 구간 카드가 간다.
        # 효과 영상이 없는 세트가 보통이다(파인플레이 기본). 없는 것은 조용히 넘어간다 —
        # 경고는 '세트가 들고 있다고 했는데 파일이 없을 때' 만 뜻이 있다.
        half_first = half_second = None       # ("video", 경로, 길이, 소리) 또는 ("still", 경로)
        if cards_on and template is not None:
            def _half(video_name: str, image_name: str, label: str):
                """전·후반 한 쪽 — 영상이면 그대로, 그림이면 정지 카드로."""
                if video_name:
                    seg = _video_segment(template_asset(video_name), label)
                    return ("video", *seg) if seg else None
                if image_name:
                    path = template_asset(image_name)
                    if path is None:
                        logger.warning("%s 그림 자산을 찾지 못했습니다", label)
                        return None
                    return ("still", path)
                return None

            half_first = _half(template.first_half_video, template.first_half_image,
                               "전반 효과")
            half_second = _half(template.second_half_video, template.second_half_image,
                                "후반 효과")

        # 카드(정지화면)와 클립을 **같은 종류의 조각**으로 본다. 그래야 이음매마다
        # 페이드를 따로 정할 수 있다 — 클립끼리는 하드컷, 카드가 맞닿는 곳은 디졸브.
        #
        #   ("still", PNG, 길이, 워터마크여부, 이름)  또는  ("clip", 클립번호)
        #   ("video", 경로, 길이, 소리있음)
        timeline: list[tuple] = []
        if intro_card is not None:
            # 카드에는 워터마크를 얹지 않는다 — 시안에 이미 'Fine Play' 가 들어 있다.
            timeline.append(("still", intro_card, intro_card_dur, False, "start"))
        if half_first is not None:
            if half_first[0] == "still":
                # 그림 효과 — 구간 카드와 같은 정지 조각. 길이도 그 설정을 따른다.
                timeline.append(("still", half_first[1], section_card_dur, False, "half1"))
            else:
                timeline.append(("video", half_first[1], half_first[2], half_first[3]))
        if has_intro:
            timeline.append(("still", intro_path, intro_dur, True, "intro"))
        second_used = False
        for k in range(used):
            card = section_card.get(k)
            if card is not None:
                if half_second is not None:
                    # 세트에 후반 효과가 있으면 **구간 카드는 아예 안 쓴다** — 클립 뒤
                    # 첫 T 는 후반 영상이 대신하고, 그 밖의 T 는 아무것도 넣지 않는다.
                    #
                    # k > 0 인 이유: 화면은 첫 클립 앞에 T 가 없으면 '전반전' 구간을
                    # 자동으로 만들어 보낸다(파인플레이 카드용). 그게 여기 걸리면
                    # 후반 영상이 **전반 영상 바로 뒤**에 붙는다 — 실제로 그렇게 나갔다.
                    # 하프타임이 첫 클립보다 앞일 수는 없다.
                    if k > 0 and not second_used:
                        if half_second[0] == "still":
                            timeline.append(("still", half_second[1], section_card_dur,
                                             False, "half2"))
                        else:
                            timeline.append(("video", half_second[1], half_second[2],
                                             half_second[3]))
                        second_used = True
                else:
                    timeline.append(("still", card, section_card_dur, False, f"sec{k:03d}"))
            timeline.append(("clip", k))

        # 마무리 영상 — 켜져 있고 파일이 있을 때만. 길이는 파일이 정한다(설정 없음).
        outro: tuple[Path, float, bool] | None = None
        if cards_on and (cards_cfg.get("outro") or {}).get("enabled"):
            # 세트가 자기 마무리 영상을 들고 있으면 그걸 쓴다. 없으면 기본 아웃트로.
            outro_name = template.outro_video if template is not None else ""
            outro = _video_segment(
                template_asset(outro_name) if outro_name else brand_asset(OUTRO_ASSET),
                "마무리 영상")
        if outro is not None:
            timeline.append(("video", outro[0], outro[1], outro[2]))

        def seg_len(item: tuple) -> float:
            # 정지화면·영상은 자기 길이를 들고 있고, 클립은 잘린 구간 길이를 쓴다.
            return lengths[item[1]] if item[0] == "clip" else item[2]

        # 이음매마다 페이드 길이. 양쪽 조각의 1/3 을 넘지 않게 둬서, 어떤 조각도
        # 앞뒤 페이드를 뺀 본체가 반드시 남게 한다.
        joins: list[float] = []
        for i in range(len(timeline) - 1):
            left, right = timeline[i], timeline[i + 1]
            # 클립끼리만 하드컷. 한쪽이라도 카드·마무리 영상이면 디졸브로 잇는다.
            both_clips = left[0] == "clip" and right[0] == "clip"
            want = clip_xfade if both_clips else CARD_FADE_SEC
            d = min(want, seg_len(left) / 3.0, seg_len(right) / 3.0)
            joins.append(0.0 if d <= 0.02 else d)

        def head_d(i: int) -> float:
            return joins[i - 1] if i > 0 else 0.0

        def tail_d(i: int) -> float:
            return joins[i] if i < len(timeline) - 1 else 0.0

        pieces: list[Path] = []
        rendered = 0
        # 페이드가 0 인 이음매는 전환 조각을 만들지 않는다 — 실제로 구울 조각만 센다.
        # (이음매 수를 그대로 쓰면 하드컷일 때 진행률이 절반에서 멈춘 것처럼 보인다.)
        total_pieces = len(timeline) + sum(1 for d in joins if d > 0)

        def bump_progress() -> None:
            nonlocal rendered
            rendered += 1
            percent = 30 + int(60 * rendered / max(1, total_pieces))
            update_job(db, job_id, job_metadata=_json_safe({
                **metadata,
                "progress": _progress_payload(
                    "merging", percent, f"조각 굽는 중 {rendered}/{total_pieces}",
                ),
            }))

        def still_input(path: Path, dur: float) -> list[str]:
            return ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(path)]

        norm_still = (f"scale={iw}:{ih}:force_original_aspect_ratio=decrease,"
                      f"pad={iw}:{ih}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={ifps},format=yuv420p")

        def clip_overlays(k: int, base: str, at: float, dur: float, idx: int, tag: str):
            """클립 한 쪽에 점수판·로고를 얹는다. at 은 그 조각이 클립 안 어디서 시작하나.

            전환 조각에서도 이걸 **섞기 전에** 각 클립 쪽에만 건다. 그래야 카드와
            디졸브될 때 점수판이 카드 위에 뜨지 않고 클립과 함께 스며든다.
            """
            segs = make_segments(
                [0.0, dur, sb_goal[k] - at],
                lambda tau: score_at(k, tau + at),
            ) if sb else []
            sb_ins, sb_chains, label, idx = overlay_args(base, segs, idx, tag=f"sb{tag}")
            wm_ins, wm_chains, label, idx = mark_args(label, idx, tag=f"wm{tag}")
            return sb_ins + wm_ins, sb_chains + wm_chains, label, idx

        AFMT = "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"

        try:
            for i, item in enumerate(timeline):
                head, tail = head_d(i), tail_d(i)

                # ── 본체: 앞뒤 페이드 몫을 뺀 구간 ──
                if item[0] == "still":
                    _, png, full, watermark, name = item
                    dur = full - head - tail
                    out = work / f"p{len(pieces):03d}_card_{name}.mp4"
                    args = ["ffmpeg", "-y", "-nostats", *still_input(png, dur), *silence(dur)]
                    idx = 2
                    # 맨 앞 조각만 검은 화면에서 밝아진다. 뒤쪽 카드는 앞 조각과
                    # 디졸브로 이어지므로 여기서 또 페이드하면 두 번 겹친다.
                    fade_in = f",fade=t=in:st=0:d={INTRO_FADE_SEC:.3f}" if i == 0 else ""
                    chains = [f"[0:v]{norm_still}{fade_in}[v0]"]
                    if watermark:
                        wm_ins, wm_chains, vlabel, idx = mark_args("v0", idx)
                        args += wm_ins
                        chains += wm_chains
                    else:
                        vlabel = "v0"
                    args += [
                        "-filter_complex", ";".join(chains),
                        "-map", f"[{vlabel}]", "-map", "1:a", "-t", f"{dur:.3f}", *encode, str(out),
                    ]
                elif item[0] == "video":
                    # 마무리 영상 — 점수판도 워터마크도 얹지 않는다(카드와 같다).
                    _, src, full, snd = item
                    dur = full - head - tail
                    out = work / f"p{len(pieces):03d}_outro.mp4"
                    args = ["ffmpeg", "-y", "-nostats",
                            "-ss", f"{head:.3f}", "-t", f"{dur:.3f}", "-i", str(src)]
                    idx = 1
                    if snd:
                        audio_map = "0:a"
                    else:
                        args += silence(dur)
                        audio_map = f"{idx}:a"
                        idx += 1
                    args += [
                        "-filter_complex", f"[0:v]{norm_v}[v0]",
                        "-map", "[v0]", "-map", audio_map,
                        "-t", f"{dur:.3f}",
                        *encode, str(out),
                    ]
                else:
                    k = item[1]
                    _, offset, length = clips_to_use[k]
                    dur = length - head - tail
                    out = work / f"p{len(pieces):03d}_body{k:03d}.mp4"
                    args = ["ffmpeg", "-y", "-nostats", *clip_input(k, offset + head, dur)]
                    idx = 1
                    if has_sound[k]:
                        audio_map = "0:a"
                    else:
                        args += silence(dur)
                        audio_map = f"{idx}:a"
                        idx += 1
                    chains = [f"[0:v]{norm_v}[v0]"]
                    # 본체는 클립 안 [head, length-tail] 구간이므로 골 시점도 그만큼 당겨 본다.
                    ins, over, vlabel, idx = clip_overlays(k, "v0", head, dur, idx, "b")
                    args += ins
                    chains += over
                    args += [
                        "-filter_complex", ";".join(chains),
                        "-map", f"[{vlabel}]", "-map", audio_map,
                        "-t", f"{dur:.3f}",
                        *encode, str(out),
                    ]
                run_media(args, check=True, capture_output=True, text=True)
                pieces.append(out)
                bump_progress()

                # ── 전환: 이 조각 꼬리 + 다음 조각 머리를 디졸브 ──
                d = tail
                if d <= 0:
                    continue
                nxt = timeline[i + 1]
                out = work / f"p{len(pieces):03d}_x{i:03d}.mp4"
                args = ["ffmpeg", "-y", "-nostats"]
                chains: list[str] = []
                idx = 0
                sides = []
                for side, seg, tag in (("L", item, "l"), ("R", nxt, "r")):
                    if seg[0] == "still":
                        args += still_input(seg[1], d)
                        chains.append(f"[{idx}:v]{norm_still}[x{tag}]")
                        sides.append({"v": f"x{tag}", "v_in": idx, "audio": None, "tag": tag})
                        idx += 1
                    elif seg[0] == "video":
                        _, src, full, snd = seg
                        at = (full - d) if side == "L" else 0.0
                        args += ["-ss", f"{at:.3f}", "-t", f"{d:.3f}", "-i", str(src)]
                        chains.append(f"[{idx}:v]{norm_v}[x{tag}]")
                        sides.append({
                            "v": f"x{tag}", "v_in": idx, "tag": tag,
                            "audio": f"{idx}:a" if snd else None,
                        })
                        idx += 1
                    else:
                        k = seg[1]
                        _, offset, length = clips_to_use[k]
                        # 왼쪽은 꼬리 d 초, 오른쪽은 머리 d 초.
                        at = (length - d) if side == "L" else 0.0
                        args += clip_input(k, offset + at, d)
                        chains.append(f"[{idx}:v]{norm_v}[x{tag}]")
                        sides.append({
                            "v": f"x{tag}", "v_in": idx, "tag": tag,
                            "audio": f"{idx}:a" if has_sound[k] else None,
                            "clip": k, "at": at,
                        })
                        idx += 1

                # 점수판·로고는 **섞기 전에** 클립 쪽에만 건다.
                for sidespec in sides:
                    if "clip" not in sidespec:
                        continue
                    ins, over, label, idx = clip_overlays(
                        sidespec["clip"], sidespec["v"], sidespec["at"], d, idx, sidespec["tag"],
                    )
                    args += ins
                    chains += over
                    sidespec["v"] = label

                chains.append(
                    f"[{sides[0]['v']}][{sides[1]['v']}]"
                    f"xfade=transition=fade:duration={d:.3f}:offset=0[vout]"
                )

                # 소리가 없는 쪽(카드·무음 클립)은 무음을 만들어 준다.
                for sidespec in sides:
                    if sidespec["audio"] is None:
                        args += silence(d)
                        sidespec["audio"] = f"{idx}:a"
                        idx += 1

                # acrossfade 는 첫 입력 길이가 페이드 길이와 같으면 한 프레임도 못 내고
                # 죽는다(Could not open encoder before EOF). 전환 조각은 정확히 d 초만
                # 쓰므로 늘 그 조건에 걸린다. 같은 결과를 내는 페이드아웃+페이드인
                # 합성으로 바꾼다 — acrossfade 의 기본 곡선(tri)도 afade 기본과 같다.
                # apad→atrim 으로 양쪽을 정확히 d 초로 맞춰 소리가 짧거나 없어도 견딘다.
                chains.append(
                    f"[{sides[0]['audio']}]{AFMT},apad,atrim=duration={d:.3f},asetpts=N/SR/TB,"
                    f"afade=t=out:st=0:d={d:.3f}[la]"
                )
                chains.append(
                    f"[{sides[1]['audio']}]{AFMT},apad,atrim=duration={d:.3f},asetpts=N/SR/TB,"
                    f"afade=t=in:st=0:d={d:.3f}[ra]"
                )
                chains.append(
                    "[la][ra]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0[a]"
                )
                args += [
                    "-filter_complex", ";".join(chains),
                    "-map", "[vout]", "-map", "[a]", "-t", f"{d:.3f}", *encode, str(out),
                ]
                run_media(args, check=True, capture_output=True, text=True)
                pieces.append(out)
                bump_progress()

            # ── 이어 붙이기: 디먹서라 한 번에 한 조각만 연다(메모리 일정) ──
            list_file = work / "concat.txt"
            list_file.write_text(
                "".join(f"file '{p.name}'\n" for p in pieces), encoding="utf-8",
            )
            export_path = exports_dir() / f"{job_id}_export.mp4"
            metadata["progress"] = _progress_payload("merging", 92, "이어 붙이는 중")
            update_job(db, job_id, job_metadata=_json_safe(metadata))
            run_media([
                "ffmpeg", "-y", "-nostats",
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                # 영상은 그대로 복사(재인코딩 없음). 오디오만 다시 인코딩해 조각 경계의
                # AAC 프라이밍 간극으로 '틱' 소리가 나지 않게 한다.
                "-c:v", "copy", "-c:a", "aac", "-ar", "44100", "-ac", "2",
                "-movflags", "+faststart",
                str(export_path),
            ], check=True, capture_output=True, text=True)

            music = _music_plan(metadata, job_id)
            if music is not None:
                metadata["progress"] = _progress_payload("merging", 96, "배경음악 입히는 중")
                update_job(db, job_id, job_metadata=_json_safe(metadata))
                music_path, volume, original = music
                mixed = exports_dir() / f"{job_id}_export_music.mp4"
                _mix_music(export_path, music_path, volume, original, mixed)
                # 갈아끼운다 — 결과물 경로는 하나여야 내려받기·전송이 헷갈리지 않는다.
                export_path.unlink(missing_ok=True)
                mixed.replace(export_path)
        except subprocess.CalledProcessError as ex:
            update_job(
                db, job_id, status="error",
                error_message=f"합치기 실패: {_ffmpeg_failure_detail(ex)}",
            )
            return
        finally:
            shutil.rmtree(work, ignore_errors=True)

        metadata = dict((db.get(HighlightJob, job_id).job_metadata) or {})
        metadata["progress"] = _progress_payload("done", 100, "하이라이트 제작 완료")
        update_job(
            db, job_id,
            status="done",
            export_path=str(export_path),
            job_metadata=_json_safe(metadata),
        )
        # Clip-result publication is opt-in through the existing registration
        # endpoint. Release the render queue as soon as the montage is finished.
    except Exception as exc:
        update_job(db, job_id, status="error", error_message=str(exc))
    finally:
        db.close()


def run_produce_job(job_id: str) -> None:
    """서버사이드 S3 생성 잡(Phase 0): 원본 key + 구간으로 하이라이트를 만들어 S3에 올린다.

    브라우저 컷/클립 업로드가 없는 경로. job_metadata 에서 source_key·segments 를 읽어
    highlight_produce_job.run_produce 로 위임하고, 결과 output_key 를 잡에 기록한다.
    지금은 API BackgroundTask 로 호출하지만, SQS 워커가 그대로 호출하게 옮길 수 있다.
    """
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})

        source_key = str(metadata.get("source_key") or "").strip()
        raw_segments = metadata.get("segments") or []
        if not source_key or not raw_segments:
            update_job(db, job_id, status="error", error_message="source_key 또는 segments 가 없습니다.")
            return

        try:
            segments = [Segment(float(s["start"]), float(s["end"])) for s in raw_segments]
        except (KeyError, TypeError, ValueError):
            update_job(db, job_id, status="error", error_message="segments 형식이 올바르지 않습니다.")
            return

        metadata["progress"] = _progress_payload("merging", 30, "원본 받아 다듬고 합치는 중")
        update_job(db, job_id, status="merging", job_metadata=_json_safe(metadata))

        spec = ProduceSpec(
            source_key=source_key,
            segments=segments,
            output_key=(metadata.get("output_key") or None),
            intro_key=(metadata.get("intro_key") or None),
            intro_duration=float(metadata.get("intro_duration") or INTRO_SEC),
        )

        try:
            result = run_produce(spec, default_storage())
        except Exception as exc:
            update_job(db, job_id, status="error", error_message=f"생성 실패: {exc}")
            return

        metadata = dict((db.get(HighlightJob, job_id).job_metadata) or {})
        metadata["output_key"] = result.output_key
        metadata["output_bytes"] = result.output_bytes
        metadata["output_duration"] = result.duration_sec
        if result.warnings:
            metadata["warnings"] = result.warnings
        metadata["progress"] = _progress_payload("done", 100, "하이라이트 제작 완료")
        update_job(
            db, job_id,
            status="done",
            export_path=result.output_key,
            job_metadata=_json_safe(metadata),
        )
    except Exception as exc:
        update_job(db, job_id, status="error", error_message=str(exc))
    finally:
        db.close()


FINEPLAY_PIPELINE_VERSION = os.getenv("FINEPLAY_PIPELINE_VERSION", "fpc-transport-v0.1")


def _persist_clip_records(
    db: Session,
    job_id: str,
    metadata: dict,
    payload: dict,
    clip_teams: dict[str, str | None],
    action_records: list[dict],
) -> None:
    """렌더 결과를 match–clip–action 구조로 기록한다.

    클립 PK = clipKey 라 재렌더 시 같은 행을 덮어쓰고(upsert),
    액션은 클립 단위 전체 교체라 FPA 재채점·재전송에도 멱등이다.

    **이번 렌더에 없는 옛 클립은 지운다.** clipKey 는 순번이라(fpc-{rid}-001…)
    태그를 줄여 다시 만들면 뒤쪽 키가 그대로 남았다 — 8 개로 만들었다가 5 개로 고치면
    006·007·008 이 DB 에 유령으로 남아 클립 결과 목록에 뜨고 **전송에도 같이 나갔다.**
    S3 의 옛 mp4 도 그대로라 재생까지 돼서, 지운 줄 알았던 장면이 앱으로 갔다.
    """
    match_id = metadata.get("match_id")
    match_uuid = uuid.UUID(str(match_id)) if match_id else None
    actions_by_key = {r["clip_key"]: r for r in action_records or []}

    # 이번 렌더가 만든 키. 아래에서 이 목록에 없는 옛 행을 걷어낸다.
    fresh_keys = {
        str(c.get("clipKey") or c.get("fpcClipId") or "").strip()
        for c in (payload.get("clips") or [])
    }
    fresh_keys.discard("")

    for i, clip in enumerate(payload.get("clips") or []):
        key = str(clip.get("clipKey") or clip.get("fpcClipId") or "").strip()
        if not key:
            continue
        hv = clip.get("highlightVideo") or {}
        row = db.get(HighlightClip, key)
        if row is None:
            row = HighlightClip(id=key, job_id=job_id)
            db.add(row)
        row.job_id = job_id
        row.match_id = match_uuid
        row.order_index = i
        row.team_side = clip_teams.get(key)
        row.source_video_id = str(clip.get("sourceVideoId") or "")
        row.start_sec = float(clip.get("startTime") or 0)
        row.end_sec = float(clip.get("endTime") or 0)
        row.duration_seconds = hv.get("durationSeconds")
        row.main_action = clip.get("mainAction")
        row.is_goal = bool(clip.get("isGoal"))
        row.horizontal_s3_key = hv.get("horizontalS3Key")
        row.vertical_s3_key = hv.get("verticalS3Key")
        row.thumbnail_s3_key = hv.get("thumbnailS3Key")

        db.query(HighlightClipAction).filter(HighlightClipAction.clip_id == key).delete()
        rec = actions_by_key.get(key)
        if rec:
            fpa_uuid = uuid.UUID(str(rec["fpa_match_id"])) if rec.get("fpa_match_id") else None
            for a in rec.get("actions") or []:
                db.add(HighlightClipAction(
                    clip_id=key,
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
                    fpa_match_id=fpa_uuid,
                    fpa_scene_index=rec.get("scene_index"),
                    fpa_scene_action_index=a.get("sceneActionIndex"),
                    extra=a.get("extra"),
                ))

    # 이번에 안 만들어진 옛 클립 정리 — 액션 먼저(FK), 그다음 클립.
    # S3 객체는 건드리지 않는다: 같은 키로 다시 만들면 덮어쓰이고, 안 만들면 보관비
    # 정리('원본 삭제')가 따로 있다. 여기서 지우다 실패하면 DB 만 비는 게 더 나쁘다.
    stale = [
        row.id
        for row in db.query(HighlightClip).filter(HighlightClip.job_id == job_id).all()
        if row.id not in fresh_keys
    ]
    if stale:
        db.query(HighlightClipAction).filter(HighlightClipAction.clip_id.in_(stale)).delete(
            synchronize_session=False
        )
        db.query(HighlightClip).filter(HighlightClip.id.in_(stale)).delete(
            synchronize_session=False
        )
    db.commit()


def _fineplay_clip_key(c: dict, rid: Any, i: int) -> str:
    """정렬된 잡 메타 clips 의 i 번째 항목 키 — clipId 가 없으면 자리 번호(i+1). 렌더·구간 카드가 같은 규칙을 쓴다."""
    return str(c.get("clipId") or f"fpc-{rid}-{i + 1:03d}")


def _fineplay_periods_after_render(metadata: dict, keyed_entries: list[tuple[str, dict]], *, append: bool) -> None:
    """렌더로 클립 키가 정해진 뒤 구간 카드(H-2)를 잡 메타 periods 로 옮긴다(제자리).

    - 태깅 화면의 일반 생성(FROM_ENTRIES_META): 키를 다시 매기므로 생성 요청에 실린 카드로 통째로 바꾼다.
    - 클립 추가: 저장된 카드는 두고 새 클립의 카드만 더한다.
    - 그 밖(편집룸 재편집 등 키 유지): 저장된 카드를 그대로 둔다.
    """
    fresh = fineplay_periods.from_entries(keyed_entries)
    if append:
        metadata[fineplay_periods.META_KEY] = fineplay_periods.merge(fineplay_periods.stored(metadata), fresh)
    elif metadata.pop(fineplay_periods.FROM_ENTRIES_META, None):
        metadata[fineplay_periods.META_KEY] = fresh
    elif fresh:
        metadata[fineplay_periods.META_KEY] = fineplay_periods.merge(fineplay_periods.stored(metadata), fresh)


def _fineplay_clip_specs(
    clips_raw: list[dict], rid: Any, default_video: str,
) -> tuple[list[ClipSpec], dict[str, str | None]]:
    """잡 메타 clips 항목 → 렌더 스펙 + {clipKey: 태깅 팀}. clipId 가 없으면 자리 번호(i+1)가 키다.

    clips_raw 는 이미 (영상 순서, 시작) 으로 정렬돼 있어야 한다 — 자리 번호가 그 순서를 따른다.
    """
    specs: list[ClipSpec] = []
    clip_teams: dict[str, str | None] = {}  # clipKey → 태깅 팀(A/D). match–clip–action 기록·페이로드 공용.
    for i, c in enumerate(clips_raw):
        try:
            start = float(c["start"])
            end = float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end <= start:
            continue
        def _pair(raw) -> tuple[int, int] | None:
            """화면이 보낸 [홈, 원정]. 모양이 아니면 None(점수판을 그리지 않는다)."""
            if not isinstance(raw, (list, tuple)) or len(raw) != 2:
                return None
            try:
                return max(0, int(raw[0])), max(0, int(raw[1]))
            except (TypeError, ValueError):
                return None

        try:
            goal_at = float(c.get("goalAt"))
        except (TypeError, ValueError):
            goal_at = None

        specs.append(ClipSpec(
            source_video_id=str(c.get("sourceVideoId") or default_video),
            start=start,
            end=end,
            clip_id=_fineplay_clip_key(c, rid, i),
            main_action=c.get("mainAction"),
            make_vertical=bool(c.get("makeVertical")),
            # 점수판용 — 클립을 만들지 않은 골까지 화면에서 이미 반영해 보낸다.
            score_before=_pair(c.get("scoreBefore")),
            score_after=_pair(c.get("scoreAfter")),
            goal_at=goal_at,
            is_goal=bool(c.get("isGoal")),
        ))
        team = str(c.get("team") or "").strip().lower()
        clip_teams[specs[-1].clip_id] = team if team in ("home", "away") else None
    return specs, clip_teams


def _persist_appended_clip_records(
    db: Session,
    job_id: str,
    metadata: dict,
    payload: dict,
    clip_teams: dict[str, str | None],
    video_order: dict[str, int],
) -> list[str]:
    """클립 추가 모드 기록 — 새 클립 행만 넣고, 전체 order_index 만 다시 매긴다.

    _persist_clip_records 와 다른 점(일부러):
    - 옛 클립을 지우지 않는다. 액션은 아무 클립 것도 지우거나 넣지 않는다(새 클립은 액션 0개).
    - 기존 행은 order_index 외에 한 칸도 바꾸지 않는다 — 전송 payload 는 행·액션에서 만들어지므로
      기존 클립의 전송 내용(teamView·sceneData)이 그대로 남는다.
    - 새 키가 이미 행으로 있으면 아무것도 쓰지 않고 실패한다(덮어쓰기 금지).
    반환: 새 순서대로의 전체 키 목록.
    """
    existing = db.query(HighlightClip).filter(HighlightClip.job_id == job_id).all()
    # 새 행은 기존 클립과 같은 경기(match)에 묶는다 — 클립 결과·전송이 match_id 로 모은다.
    existing_matches = {r.match_id for r in existing if r.match_id is not None}
    if len(existing_matches) == 1:
        match_uuid = next(iter(existing_matches))
    else:
        match_id = metadata.get("match_id")
        match_uuid = uuid.UUID(str(match_id)) if match_id else None

    new_rows: list[HighlightClip] = []
    for clip in payload.get("clips") or []:
        key = str(clip.get("clipKey") or clip.get("fpcClipId") or "").strip()
        if not key:
            continue
        if db.get(HighlightClip, key) is not None:
            raise RuntimeError(f"이미 있는 클립 키입니다: {key} — 기존 클립은 덮어쓰지 않습니다.")
        hv = clip.get("highlightVideo") or {}
        row = HighlightClip(
            id=key,
            job_id=job_id,
            match_id=match_uuid,
            order_index=0,
            team_side=clip_teams.get(key),
            source_video_id=str(clip.get("sourceVideoId") or ""),
            start_sec=float(clip.get("startTime") or 0),
            end_sec=float(clip.get("endTime") or 0),
            duration_seconds=hv.get("durationSeconds"),
            main_action=clip.get("mainAction"),
            is_goal=bool(clip.get("isGoal")),
            horizontal_s3_key=hv.get("horizontalS3Key"),
            vertical_s3_key=hv.get("verticalS3Key"),
            thumbnail_s3_key=hv.get("thumbnailS3Key"),
        )
        db.add(row)
        new_rows.append(row)

    rows = [{"key": r.id, "source_video_id": r.source_video_id, "start": r.start_sec,
             "prev_order": r.order_index, "new": False} for r in existing]
    rows += [{"key": r.id, "source_video_id": r.source_video_id, "start": r.start_sec,
              "prev_order": 0, "new": True} for r in new_rows]
    ordered = fineplay_append.order_rows(rows, video_order)
    by_id = {r.id: r for r in existing + new_rows}
    for i, key in enumerate(ordered):
        if by_id[key].order_index != i:
            by_id[key].order_index = i
    db.commit()
    return ordered


def _run_fineplay_append(db: Session, job_id: str, metadata: dict, manifest: Any) -> None:
    """클립 추가 모드 렌더 — 대기 키(APPEND_PENDING_META)의 구간만 렌더·업로드·기록한다.

    FPA 매칭·씬모션은 하지 않는다(새 클립은 액션 빈 채로 — 클립 검수에서 찍는다).
    result_payload 도 건드리지 않는다: 새 클립만 든 payload 를 남기면 '기록된 payload 재전송'
    이 그걸 보내고, FinePlay 는 신청 단위 전체 교체라 기존 클립이 지워진다.
    전송은 클립 결과 화면에서 DB 기준으로 전체를 보낸다.
    """
    rid = manifest.analysis_request_id
    default_video = manifest.primary_video.video_id if manifest.primary_video else ""
    video_order = {v.video_id: i for i, v in enumerate(manifest.videos)}
    pending = [str(k) for k in (metadata.get(fineplay_append.APPEND_PENDING_META) or [])]
    entries = [
        c for c in (metadata.get("clips") or [])
        if isinstance(c, dict) and str(c.get("clipId") or "") in pending
    ]
    if not pending or not entries:
        update_job(db, job_id, status="error", error_message="추가할 클립이 없습니다(대기 키 없음).")
        return
    taken = [k for k in pending if db.get(HighlightClip, k) is not None]
    if taken:
        update_job(db, job_id, status="error",
                   error_message=f"이미 있는 클립 키라 추가하지 않습니다: {', '.join(taken)}")
        return

    def _sort_key(c: dict) -> tuple[int, float]:
        vid = str(c.get("sourceVideoId") or default_video)
        try:
            start = float(c.get("start") or 0)
        except (TypeError, ValueError):
            start = 0.0
        return (video_order.get(vid, 0), start)

    specs, clip_teams = _fineplay_clip_specs(sorted(entries, key=_sort_key), rid, default_video)
    if not specs:
        update_job(db, job_id, status="error", error_message="유효한 추가 구간이 없습니다.")
        return

    metadata["progress"] = _progress_payload("merging", 30, f"추가 클립 {len(specs)}개 만드는 중")
    update_job(db, job_id, status="merging", job_metadata=_json_safe(metadata))

    try:
        payload = process_job(
            manifest, specs, default_storage(),
            pipeline_version=FINEPLAY_PIPELINE_VERSION,
            youtube_path=lambda vid: fineplay_youtube_path(job_id, vid),
            # 점수판·로고는 기존 클립을 만들 때 저장된 설정 그대로 — 같은 모양으로 붙는다.
            overlay={
                "scoreboard": metadata.get("scoreboard"),
                "watermark": metadata.get("watermark"),
            } if (metadata.get("scoreboard") or metadata.get("watermark")) else None,
            on_progress=_fineplay_render_progress(db, job_id, "추가 클립 만드는 중"),
        )
    except Exception as exc:
        update_job(db, job_id, status="error", error_message=f"추가 클립 렌더/업로드 실패: {exc}")
        return

    metadata = dict((db.get(HighlightJob, job_id).job_metadata) or {})
    try:
        ordered = _persist_appended_clip_records(db, job_id, metadata, payload, clip_teams, video_order)
        metadata["clip_db_status"] = "ok"
    except Exception as exc:
        db.rollback()
        logger.exception("추가 클립 기록 실패 (job=%s)", job_id)
        update_job(db, job_id, status="error", error_message=f"추가 클립 기록 실패: {exc}")
        return

    made = [str(c.get("clipKey") or "") for c in payload.get("clips") or []]
    _fineplay_periods_after_render(
        metadata, [(str(c.get("clipId") or ""), c) for c in entries if str(c.get("clipId") or "") in made],
        append=True)
    appended = [k for k in (metadata.get(fineplay_append.APPENDED_KEYS_META) or []) if k not in made]
    metadata[fineplay_append.APPENDED_KEYS_META] = appended + made
    metadata.pop(fineplay_append.APPEND_PENDING_META, None)
    metadata.pop("produce_mode", None)
    history = list(metadata.get("append_history") or [])
    history.append({"keys": made, "at": datetime.utcnow().isoformat(), "total_clips": len(ordered)})
    metadata["append_history"] = history[-20:]
    metadata["append_last"] = {"keys": made, "count": len(made), "total_clips": len(ordered)}
    metadata["fpa_enrich_status"] = "skipped (클립 추가 — 새 클립은 클립 검수에서 액션 입력)"
    reason = "held (클립 추가 — 클립 결과에서 전체 전송)"
    if fineplay_scrimmage.bundle_sides(metadata) is not None:
        fineplay_scrimmage.hold_all(metadata, reason)
    metadata["callback_status"] = reason
    metadata["progress"] = _progress_payload("done", 100, f"추가 클립 {len(made)}개 완료 (전체 {len(ordered)}개)")
    update_job(db, job_id, status="done", job_metadata=_json_safe(metadata))


def run_fineplay_produce(job_id: str) -> None:
    """FinePlay 작업(mode=fineplay) 렌더: 태깅된 구간으로 클립별 영상+썸네일을 만들어
    S3(highlights/)에 올리고, 토큰이 설정돼 있으면 결과 콜백까지 보낸다.

    콜백 실패는 잡을 죽이지 않는다 — 영상은 이미 S3에 있고 콜백은 멱등이라
    나중에 재전송하면 되므로, 상태와 사유만 기록한다.
    """
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        metadata = dict(job.job_metadata or {})
        manifest_raw = metadata.get("manifest") or {}
        clips_raw = metadata.get("clips") or []
        if not manifest_raw or not clips_raw:
            update_job(db, job_id, status="error", error_message="manifest 또는 clips 가 없습니다.")
            return

        manifest = parse_manifest(manifest_raw)
        rid = manifest.analysis_request_id
        default_video = manifest.primary_video.video_id if manifest.primary_video else ""
        if metadata.get("produce_mode") == "append":
            # 클립 추가 모드 — 새 구간만. 기존 클립·액션·S3 는 건드리지 않는다(fineplay_append).
            _run_fineplay_append(db, job_id, metadata, manifest)
            return
        # 영상별 타임라인이 각자 0부터 시작하므로 전역 순서는 (영상 순서, 시작시간).
        # 매니페스트 videos[] 순서 = 앱이 보낸 경기 순서. 클립 번호·씬 매칭·order_index 가
        # 전부 이 정렬을 따른다 (영상 1개면 기존과 동일).
        video_order = {v.video_id: i for i, v in enumerate(manifest.videos)}

        def _clip_sort_key(c: dict) -> tuple[int, float]:
            vid = str(c.get("sourceVideoId") or default_video)
            try:
                start = float(c.get("start") or 0)
            except (TypeError, ValueError):
                start = 0.0
            return (video_order.get(vid, 0), start)

        clips_raw = sorted(clips_raw, key=_clip_sort_key)

        specs, clip_teams = _fineplay_clip_specs(clips_raw, rid, default_video)
        if not specs:
            update_job(db, job_id, status="error", error_message="유효한 클립 구간이 없습니다.")
            return

        metadata["progress"] = _progress_payload("merging", 30, "원본 받아 클립 만드는 중")
        update_job(db, job_id, status="merging", job_metadata=_json_safe(metadata))

        try:
            payload = process_job(
                manifest, specs, default_storage(),
                pipeline_version=FINEPLAY_PIPELINE_VERSION,
                # 유튜브 원본은 S3 가 아니라 우리가 받아 둔 파일에서 읽는다.
                youtube_path=lambda vid: fineplay_youtube_path(job_id, vid),
                # 점수판·로고. 없으면 종전대로 아무것도 얹지 않는다.
                overlay={
                    "scoreboard": metadata.get("scoreboard"),
                    "watermark": metadata.get("watermark"),
                } if (metadata.get("scoreboard") or metadata.get("watermark")) else None,
                on_progress=_fineplay_render_progress(db, job_id, "클립 만드는 중"),
            )
        except Exception as exc:
            update_job(db, job_id, status="error", error_message=f"렌더/업로드 실패: {exc}")
            return

        metadata = dict((db.get(HighlightJob, job_id).job_metadata) or {})
        # 구간 카드(H-2) — 이제 클립 키가 정해졌으니 생성 요청에 실린 카드를 키에 붙인다
        _fineplay_periods_after_render(
            metadata, [(_fineplay_clip_key(c, rid, i), c) for i, c in enumerate(clips_raw)], append=False)

        # FPA dual 연결(fpa_link)이 있으면 클립↔씬 순서 매칭으로 분석 필드를 채운다.
        # 실패해도 잡은 죽이지 않는다 — 전송(영상)은 유효하고 분석만 빠진 것이므로.
        fpa_link = metadata.get("fpa_link") or {}
        our_side = str(fpa_link.get("our_side") or "home").strip().lower()
        lineup = list(manifest.raw.get("lineup") or [])
        saved = None
        if fpa_link.get("match_id"):
            try:
                saved = db.get(FpaSavedLog, uuid.UUID(str(fpa_link["match_id"])))
            except Exception:
                saved = None

        # 산출 지시 — 하이라이트만(basic)인 신청은 채점·씬모션을 아예 만들지 않는다.
        # 페이로드에서 빼는 게 아니라 렌더·업로드 단계를 통째로 건너뛴다.
        xfp_on = xfp_enabled(metadata)

        action_records: list[dict] = []
        if not xfp_on:
            metadata["fpa_enrich_status"] = "skipped (하이라이트만 — BASIC_HIGHLIGHT)"
            metadata["scene_motion_status"] = "skipped (하이라이트만)"
        elif saved is not None:
            try:
                warnings, action_records = enrich_result_payload(
                    payload,
                    saved,
                    our_side=our_side,
                    lineup=lineup,
                    clip_teams=clip_teams,
                    video_order=video_order,
                    # 라커룸 자체전이면 반대편(B팀)도 같은 팀 선수로 매칭한다 — 일반 경기는 None
                    opponent_lineup=scrimmage_opponent_lineup(manifest.raw),
                )
                metadata["fpa_enrich_status"] = (
                    f"ok ({'; '.join(warnings)})" if warnings else "ok"
                )
                # FPA 장면 모션 렌더·업로드 — 실패해도 전송은 계속한다.
                motion_warnings: list[str] = []
                clips_by_key = {
                    str(cl.get("clipKey") or cl.get("fpcClipId") or ""): cl
                    for cl in (payload.get("clips") or [])
                }
                for record in action_records:
                    clip_entry = clips_by_key.get(record["clip_key"])
                    if not clip_entry:
                        continue
                    hv = clip_entry.get("highlightVideo") or {}
                    horizontal = str(hv.get("horizontalS3Key") or "")
                    prefix = (
                        horizontal.rsplit("/", 1)[0]
                        if "/" in horizontal
                        else storage_output_prefix()
                    )
                    motion_warnings += attach_scene_motions(
                        record["actions"],
                        (clip_entry.get("teamView") or {}).get("actions"),
                        clip_key=record["clip_key"],
                        storage=default_storage(),
                        prefix=prefix,
                        # mp4 는 콘솔에서 '씬모션 mp4 포함'을 켰을 때만. sceneData 는 항상.
                        render_mp4=bool(metadata.get("include_scene_motion_mp4")),
                        # mp4 에도 번호 모르는 선수 번호를 그리지 않는다(앱과 같게).
                        is_unknown_number=lambda n, _t=temp_jerseys_of(lineup, scrimmage_opponent_lineup(manifest.raw)): is_temp_jersey(n, _t),
                        is_known_number=lambda n, _t=temp_jerseys_of(lineup, scrimmage_opponent_lineup(manifest.raw)): is_known_member_number(n, _t),
                        unknown_ref_for=unknown_ref_lookup(
                            record["actions"], clip_key=record["clip_key"],
                            temp_jerseys=temp_jerseys_of(lineup, scrimmage_opponent_lineup(manifest.raw))),
                    )
                    # 번호 모르는 선수(100번대·확인필요) 점 번호는 FinePlay 로 안 보낸다(연결성/33 §1).
                    # DB 액션(record)의 sceneData 는 원본 그대로 — 콘솔은 103 을 봐야 한다.
                    hide_unknown_scene_players(
                        (clip_entry.get("teamView") or {}).get("actions"),
                        record["actions"],
                        temp_jerseys=temp_jerseys_of(lineup, scrimmage_opponent_lineup(manifest.raw)),
                    )
                if motion_warnings:
                    metadata["scene_motion_status"] = "; ".join(motion_warnings)
                else:
                    metadata["scene_motion_status"] = "ok"
            except Exception as exc:
                metadata["fpa_enrich_status"] = f"failed: {exc}"
        else:
            # FPA 저장 로그가 아직 없어도 태깅 팀 귀속(A/D)만은 페이로드에 담는다.
            team_block = manifest.raw.get("team") or {}
            opp_block = manifest.raw.get("opponent") or {}
            opposite = "away" if our_side == "home" else "home"
            labels = {
                our_side: str(team_block.get("teamName") or ""),
                opposite: str(opp_block.get("name") or ""),
            }
            for clip in payload.get("clips") or []:
                key = str(clip.get("clipKey") or clip.get("fpcClipId") or "")
                view = clip_team_fallback_view(clip_teams.get(key), our_side, labels)
                if view:
                    clip["teamView"] = view
            if fpa_link.get("match_id"):
                metadata["fpa_enrich_status"] = "failed: 저장된 FPA 로그가 없습니다."

        # 클립 최상위 highlightTeam — 하이라이트만·xFP 둘 다(연결성/33 §1). 팀 모르면 생략.
        for clip in payload.get("clips") or []:
            key = str(clip.get("clipKey") or clip.get("fpcClipId") or "")
            highlight_team = clip_highlight_team(clip_teams.get(key), our_side)
            if highlight_team:
                clip["highlightTeam"] = highlight_team

        # match–clip–action 기록. 콜백과 독립 — 실패해도 전송은 계속한다.
        try:
            _persist_clip_records(db, job_id, metadata, payload, clip_teams, action_records)
            metadata["clip_db_status"] = "ok"
        except Exception as exc:
            db.rollback()
            logger.exception("highlight_clips 기록 실패 (job=%s)", job_id)
            metadata["clip_db_status"] = f"failed: {exc}"

        # 전송 관문 — basic 이면 분석 산출물이 남아 있어도 여기서 떨어진다(안전망).
        payload = prepare_payload(payload, metadata)
        metadata["result_payload"] = payload

        client = default_client()
        if metadata.get("standalone"):
            # 사전 작업 — 신청이 없으므로 콜백은 연결 단계까지 보류한다. 결과는 DB·S3 에 전부 보관됨.
            metadata["callback_status"] = "held (사전 작업 — 신청 미연결)"
        elif fineplay_scrimmage.bundle_sides(metadata) is not None:
            # 라커룸 자체전(ADR-X-0010) — 결과는 A 묶음·B 묶음으로 나눠 따로 보내야 한다. 여기 payload 는
            # 양 팀 합본이라 보내면 안 된다(서버가 A 경기 결과로 받는다). 묶음은 DB 클립으로 만들어야
            # 하므로 클립 결과 화면(A팀/B팀 보내기)에서 보낸다. 이미 보낸 묶음도 다시 보내야 하는 상태로 돌린다.
            reason = "held (자체전 — 클립 결과에서 A팀·B팀 따로 보내기)"
            fineplay_scrimmage.hold_all(metadata, reason)
            metadata["callback_status"] = reason
        elif not metadata.get("send_on_produce"):
            # 생성만 — FPA·검수까지 끝낸 뒤 클립 결과 탭에서 명시적으로 전송한다.
            metadata["callback_status"] = "held (생성만 — 클립 결과에서 전송)"
        elif client.configured:
            try:
                client.post_results(payload)
                metadata["callback_status"] = "sent"
            except Exception as exc:
                metadata["callback_status"] = f"failed: {exc}"
        else:
            metadata["callback_status"] = "skipped (FINEPLAY_API_TOKEN 미설정)"

        metadata["progress"] = _progress_payload("done", 100, "클립 제작 완료")
        update_job(db, job_id, status="done", job_metadata=_json_safe(metadata))
    except Exception as exc:
        update_job(db, job_id, status="error", error_message=str(exc))
    finally:
        db.close()


def run_analysis_for_job(job_id: str, yolo_model: object, xgb_model: object | None = None) -> None:
    db = SessionLocal()
    try:
        job = db.get(HighlightJob, job_id)
        if not job:
            return
        if job.mode == "operator":
            # Operator jobs are processed inline by the API, not by AI analysis.
            return
        update_job(
            db,
            job_id,
            status="processing",
            error_message=None,
            job_metadata=_json_safe({
                **(job.job_metadata or {}),
                "progress": _progress_payload("starting", 1, "작업 준비 중"),
            }),
        )

        if yolo_model is None:
            update_job(db, job_id, status="error", error_message="YOLO 모델이 로드되지 않았습니다.")
            return
        if not job.upload_path or not Path(job.upload_path).exists():
            update_job(db, job_id, status="error", error_message="업로드된 영상 파일을 찾을 수 없습니다.")
            return

        metadata = job.job_metadata or {}
        highlight_count = int(metadata.get("highlight_count", 40))
        if job.mode == "player":
            _run_player_detection(db, job, yolo_model)
        elif job.mode == "log_ai":
            _run_log_analysis(db, job, yolo_model, xgb_model, highlight_count)
        else:
            _run_ai_analysis(db, job, yolo_model, xgb_model, highlight_count)
    except Exception as exc:
        update_job(db, job_id, status="error", error_message=str(exc))
    finally:
        db.close()


def _run_player_detection(db: Session, job: HighlightJob, yolo_model: object) -> None:
    import pandas as pd

    from .player_clip_extract import compute_possession_events, run_player_detection

    if not job.upload_path:
        update_job(db, job.id, status="error", error_message="업로드된 영상 파일을 찾을 수 없습니다.")
        return

    src = Path(job.upload_path)
    out_dir = job_dir(job.id)
    out_dir.mkdir(parents=True, exist_ok=True)

    result = run_player_detection(
        str(src),
        str(out_dir),
        yolo_model,
        progress_cb=lambda percent, stage: _update_progress(db, job, "detecting_player", percent, stage),
    )
    if not result.success:
        update_job(db, job.id, status="error", error_message=result.message)
        return

    det_df = pd.read_csv(out_dir / result.detection_file)
    events = compute_possession_events(det_df, result.fps)
    width, height = probe_video_dimensions(src)

    metadata = {
        **(job.job_metadata or {}),
        "mode": "player",
        "fps": result.fps,
        "detection_file": result.detection_file,
        "video_file": src.name,
        "n_frames": result.n_frames,
        "n_player_tracks": result.n_player_tracks,
        "video_w": width,
        "video_h": height,
        "proxy_file": None,
        "proxy_status": None,
        "events": events,
        "clips": [],
        "selected": {},
        "message": result.message,
        "progress": _progress_payload("done", 100, "개인클립 탐지 완료"),
    }
    update_job(
        db,
        job.id,
        status="done",
        clips_dir=str(clips_dir(job.id)),
        job_metadata=_json_safe(metadata),
    )


def _run_ai_analysis(
    db: Session,
    job: HighlightJob,
    yolo_model: object,
    xgb_model: object | None,
    highlight_count: int,
) -> None:
    from .highlight_pipeline import CLIP_DURATION_AFTER, CLIP_DURATION_BEFORE, run_highlight_pipeline

    out_dir = str(clips_dir(job.id))
    result = run_highlight_pipeline(
        video_path=str(job.upload_path),
        output_dir=out_dir,
        yolo_model=yolo_model,
        xgb_model=xgb_model,
        highlight_count=highlight_count,
        progress_callback=lambda payload: _update_progress(
            db,
            job,
            str(payload.get("phase") or "processing"),
            int(payload.get("percent") or 0),
            str(payload.get("detail") or ""),
        ),
    )

    if not result.success:
        update_job(db, job.id, status="error", error_message=result.message)
        return

    fps_val = float(result.fps or 30.0)
    clip_files = [Path(p).name for p in (result.clip_paths or [])]
    clip_scores_by_name: dict[str, float] = {}
    clip_features_by_name: dict[str, str] = {}
    clip_feature_stats_by_name: dict[str, dict] = {}
    clip_timestamps: dict[str, dict] = {}

    frames = result.highlight_frames or []
    feats = result.clip_features or []
    feat_stats = result.clip_feature_stats or {}
    scores = result.clip_scores or {}

    for i, name in enumerate(clip_files):
        frame = frames[i] if i < len(frames) else None
        if frame is not None:
            anchor_sec = frame / fps_val
            clip_timestamps[name] = {
                "start": round(max(0.0, anchor_sec - CLIP_DURATION_BEFORE), 1),
                "end": round(anchor_sec + CLIP_DURATION_AFTER, 1),
            }
            clip_scores_by_name[name] = scores.get(frame, 0.0)
            if frame in feat_stats:
                clip_feature_stats_by_name[name] = feat_stats[frame]
        if i < len(feats):
            clip_features_by_name[name] = feats[i]

    metadata = {
        **(job.job_metadata or {}),
        "progress": _progress_payload("done", 100, "하이라이트 추출 완료"),
        "clips": clip_files,
        "selected": {},
        "clip_scores": clip_scores_by_name,
        "clip_features": clip_features_by_name,
        "clip_feature_stats": clip_feature_stats_by_name,
        "clip_timestamps": clip_timestamps,
        "message": result.message,
    }
    _delete_upload(str(job.upload_path))
    update_job(db, job.id, status="done", upload_path=None, clips_dir=out_dir, job_metadata=_json_safe(metadata))


def _run_log_analysis(
    db: Session,
    job: HighlightJob,
    yolo_model: object,
    xgb_model: object | None,
    highlight_count: int,
) -> None:
    from .highlight_pipeline import (
        CLIP_DURATION_AFTER,
        CLIP_DURATION_BEFORE,
        LOG_CLIP_AFTER,
        LOG_CLIP_BEFORE,
        LOG_CLIP_MINUTE_SPAN,
        run_log_pipeline,
    )

    metadata = job.job_metadata or {}
    out_dir = str(clips_dir(job.id))
    result = run_log_pipeline(
        video_path=str(job.upload_path),
        log_data=metadata.get("log_data", []),
        second_half_start_sec=float(metadata.get("second_half_start_sec", 0.0)),
        output_dir=out_dir,
        target_count=highlight_count,
        yolo_model=yolo_model,
        xgb_model=xgb_model,
        progress_callback=lambda payload: _update_progress(
            db,
            job,
            str(payload.get("phase") or "processing"),
            int(payload.get("percent") or 0),
            str(payload.get("detail") or ""),
        ),
    )

    if not result.success:
        update_job(db, job.id, status="error", error_message=result.message)
        return

    fps_val = float(result.fps or 30.0)
    clip_files = [Path(p).name for p in (result.clip_paths or [])]
    clip_timestamps: dict[str, dict] = {}

    for item in result.events or []:
        if item.get("source") == "log":
            name = item["clip"]
            video_sec = float(item.get("video_sec", 0))
            clip_timestamps[name] = {
                "start": round(max(0.0, video_sec - LOG_CLIP_MINUTE_SPAN - LOG_CLIP_BEFORE), 1),
                "end": round(video_sec + LOG_CLIP_AFTER, 1),
            }

    log_clip_names = set(clip_timestamps.keys())
    ai_names = [name for name in clip_files if name not in log_clip_names]
    ai_frames = result.highlight_frames or []
    for i, name in enumerate(ai_names):
        frame = ai_frames[i] if i < len(ai_frames) else None
        if frame is not None:
            anchor_sec = frame / fps_val
            clip_timestamps[name] = {
                "start": round(max(0.0, anchor_sec - CLIP_DURATION_BEFORE), 1),
                "end": round(anchor_sec + CLIP_DURATION_AFTER, 1),
            }

    merged_metadata = {
        **metadata,
        "progress": _progress_payload("done", 100, "하이라이트 추출 완료"),
        "clips": clip_files,
        "selected": {},
        "clip_scores": result.clip_scores,
        "clip_features": result.clip_features,
        "clip_feature_stats": result.clip_feature_stats,
        "clip_timestamps": clip_timestamps,
        "events": result.events,
        "message": result.message,
    }
    _delete_upload(str(job.upload_path))
    update_job(db, job.id, status="done", upload_path=None, clips_dir=out_dir, job_metadata=_json_safe(merged_metadata))


def delete_job_files(job: HighlightJob) -> None:
    path = job_dir(job.id)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    if job.upload_path:
        try:
            Path(job.upload_path).unlink(missing_ok=True)
        except Exception:
            pass
    if job.export_path:
        try:
            Path(job.export_path).unlink(missing_ok=True)
        except Exception:
            pass
