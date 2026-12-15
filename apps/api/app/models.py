import uuid
from datetime import datetime
from sqlalchemy import String, Integer, Boolean, DateTime, ForeignKey, Float, BigInteger, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False, default="OPERATOR")


class XfpLabVersion(Base):
    __tablename__ = "xfp_lab_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    author_name: Mapped[str] = mapped_column(String, nullable=False)
    catalog_version: Mapped[str] = mapped_column(String, nullable=False)
    action_version: Mapped[str] = mapped_column(String, nullable=False)
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class XfpLabRelease(Base):
    __tablename__ = "xfp_lab_releases"

    version_id: Mapped[int] = mapped_column(ForeignKey("xfp_lab_versions.id"), primary_key=True)
    artifact: Mapped[dict] = mapped_column(JSONB, nullable=False)


class XfpLabCanonicalRevision(Base):
    __tablename__ = "xfp_lab_canonical_revisions"

    revision: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    version_id: Mapped[int | None] = mapped_column(ForeignKey("xfp_lab_releases.version_id"), nullable=True)
    previous_version_id: Mapped[int | None] = mapped_column(ForeignKey("xfp_lab_releases.version_id"), nullable=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class XfpLabMcpPreview(Base):
    __tablename__ = "xfp_lab_mcp_previews"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    base_version_id: Mapped[int | None] = mapped_column(ForeignKey("xfp_lab_versions.id"), nullable=True)
    snapshot_id: Mapped[str] = mapped_column(String(64), nullable=False)
    catalog_version: Mapped[str] = mapped_column(String, nullable=False)
    action_version: Mapped[str] = mapped_column(String, nullable=False)
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    result_version_id: Mapped[int | None] = mapped_column(ForeignKey("xfp_lab_versions.id"), nullable=True, unique=True)


class FpaCvResource(Base):
    __tablename__ = "fpa_cv_resources"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    review: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    review_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AdminAccount(Base):
    __tablename__ = "admin_accounts"

    login: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class OperatorAccessPolicy(Base):
    __tablename__ = "operator_access_policy"

    id: Mapped[str] = mapped_column(String, primary_key=True, default="operator")
    code_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[str] = mapped_column(String, nullable=False, default=lambda: uuid.uuid4().hex)
    updated_by: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String, nullable=False)
    credential_version: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)


class LoginThrottle(Base):
    __tablename__ = "login_throttles"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_start: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class Match(Base):
    __tablename__ = "matches"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String, nullable=False)
    sport: Mapped[str] = mapped_column(String, nullable=False, default="FOOTBALL", index=True)
    competition_class: Mapped[str] = mapped_column(String, nullable=False, default="K3")
    round_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=45)
    second_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=45)
    extra_first_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    extra_second_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hls_url: Mapped[str | None] = mapped_column(String, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    operator_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class BroadcastChannel(Base):
    """A stable broadcast destination whose selected match can change."""
    __tablename__ = 'broadcast_channels'
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    match_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey('matches.id', ondelete='SET NULL'), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String, nullable=True)


class CourtsideEditor(Base):
    __tablename__ = 'courtside_editors'
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey('matches.id', ondelete='CASCADE'), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)


class CourtsidePresence(Base):
    __tablename__ = 'courtside_presence'
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey('matches.id', ondelete='CASCADE'), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    event_id: Mapped[str | None] = mapped_column(String(24), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)


class ScheduleEntry(Base):
    __tablename__ = "schedule_entries"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    league: Mapped[str] = mapped_column(String, nullable=False, default="", index=True)
    round_label: Mapped[str] = mapped_column(String, nullable=False, default="")
    match_date: Mapped[str] = mapped_column(String, nullable=False, index=True)
    kickoff_time: Mapped[str] = mapped_column(String, nullable=False, index=True)
    home_team: Mapped[str] = mapped_column(String, nullable=False, default="")
    away_team: Mapped[str] = mapped_column(String, nullable=False, default="")
    fla_staff: Mapped[str] = mapped_column(String, nullable=False, default="")
    fpa_home_staff: Mapped[str] = mapped_column(String, nullable=False, default="")
    fpa_away_staff: Mapped[str] = mapped_column(String, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)


class ScheduleNotificationLog(Base):
    __tablename__ = "schedule_notification_logs"
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_schedule_notification_logs_dedupe_key"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String, nullable=False, index=True)
    dedupe_key: Mapped[str] = mapped_column(String, nullable=False, unique=True, index=True)
    schedule_entry_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    target_date: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    message_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class CompetitionClass(Base):
    __tablename__ = "competition_classes"

    code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    first_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=45)
    second_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=45)
    extra_first_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    extra_second_half_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    team_options: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class FcmSubmission(Base):
    __tablename__ = "fcm_submissions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), nullable=False, index=True)
    competition_class: Mapped[str] = mapped_column(String, nullable=False, default="K3")
    round_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    team_side: Mapped[str] = mapped_column(String, nullable=False, default="HOME")
    team_name: Mapped[str] = mapped_column(String, nullable=False, default="")
    player_id: Mapped[str] = mapped_column(String, nullable=False)
    player_name: Mapped[str] = mapped_column(String, nullable=False, default="")
    selected_stats: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    card_type: Mapped[str] = mapped_column(String, nullable=False, default="PLAYER")
    penalty_shootout: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    submitted_by: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)


class FcmTemplate(Base):
    __tablename__ = "fcm_templates"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String, nullable=False)
    competition_class: Mapped[str | None] = mapped_column(String, nullable=True)
    match_regex: Mapped[str] = mapped_column(String, nullable=False)
    image_path: Mapped[str] = mapped_column(Text, nullable=False)
    card_type: Mapped[str] = mapped_column(String, nullable=False, default="PLAYER")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)


class TeamLogo(Base):
    __tablename__ = "team_logos"
    __table_args__ = (UniqueConstraint("competition_class", "team_key", name="uq_team_logos_competition_team"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    competition_class: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    team_key: Mapped[str] = mapped_column(String(160), nullable=False)
    team_name: Mapped[str] = mapped_column(String(160), nullable=False)
    filename: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FpaSavedLog(Base):
    __tablename__ = "fpa_saved_logs"

    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), primary_key=True)
    logs: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    rows: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list)
    teamid_h: Mapped[str] = mapped_column(String, nullable=False, default="")
    teamid_a: Mapped[str] = mapped_column(String, nullable=False, default="")
    saved_by: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)


class State(Base):
    __tablename__ = "states"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), index=True)
    clock_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    running: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    possession_team: Mapped[str] = mapped_column(String, nullable=False, default="NONE")
    selected_team: Mapped[str] = mapped_column(String, nullable=False, default="HOME")
    attack_lr: Mapped[str] = mapped_column(String, nullable=False, default="L2R")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class PossessionSegment(Base):
    __tablename__ = "possession_segments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), index=True)
    team: Mapped[str] = mapped_column(String, nullable=False)
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class LaneSegment(Base):
    __tablename__ = "lane_segments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), index=True)
    team: Mapped[str] = mapped_column(String, nullable=False)
    lane: Mapped[str] = mapped_column(String, nullable=False)
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Event(Base):
    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), index=True)
    type: Mapped[str] = mapped_column(String, nullable=False)
    clock_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    team: Mapped[str] = mapped_column(String, nullable=False)
    lane: Mapped[str | None] = mapped_column(String, nullable=True)
    xg: Mapped[float | None] = mapped_column(Float, nullable=True)
    xgot: Mapped[float | None] = mapped_column(Float, nullable=True)
    player_name: Mapped[str | None] = mapped_column(String, nullable=True)
    player_number: Mapped[str | None] = mapped_column(String, nullable=True)
    is_goal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_own_goal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_on_target: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    shot_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    shot_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    goalmouth_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    goalmouth_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_header: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_weak_foot: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    under_pressure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    one_on_one: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    shot_pace_band: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class DominanceBin(Base):
    __tablename__ = "dominance_bins"

    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), primary_key=True)
    k: Mapped[int] = mapped_column(Integer, primary_key=True)
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    home_poss_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    away_poss_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    home_xg: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    away_xg: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    home_attack_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    away_attack_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    dominance: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class MatchMarker(Base):
    __tablename__ = "match_markers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), index=True)
    marker_type: Mapped[str] = mapped_column(String, nullable=False, index=True)
    clock_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)


class MatchHighlight(Base):
    """운영 중 '지금 장면이 하이라이트다' 고 찍어 둔 시각.

    MatchMarker 와 다르다 — 마커는 타입당 한 줄(전반 종료·연장 시작처럼 한 경기에 한 번뿐인
    경계)이라 같은 타입을 다시 찍으면 **덮어쓴다**. 하이라이트는 한 경기에 여러 번 쌓여야
    하므로 누를 때마다 새 행이 생기는 별도 테이블을 쓴다.
    """

    __tablename__ = "match_highlights"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), index=True)
    # 경기 시계(ms). 영상 편집이 아니라 '경기 몇 분'을 기록하는 것이라 시계 기준이 맞다.
    clock_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    # 누가 눌렀는지 — 여러 명이 붙는 경기에서 되짚을 때 필요하다. 세션이 없으면 비운다.
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class Outbox(Base):
    __tablename__ = "outbox"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    ref_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class WebhookSubscription(Base):
    __tablename__ = "webhook_subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    callback_url: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    events: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    secret: Mapped[str | None] = mapped_column(String, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    actor_name: Mapped[str | None] = mapped_column(String, nullable=True)
    actor_role: Mapped[str | None] = mapped_column(String, nullable=True)
    action: Mapped[str] = mapped_column(String, nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String, nullable=False)
    target_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    match_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    severity: Mapped[str] = mapped_column(String, nullable=False, default="INFO")
    details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class HighlightJob(Base):
    __tablename__ = "highlight_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    owner_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False, default="queued", index=True)
    mode: Mapped[str] = mapped_column(String, nullable=False, default="ai")
    original_filename: Mapped[str] = mapped_column(String, nullable=False, default="")
    upload_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    clips_dir: Mapped[str | None] = mapped_column(Text, nullable=True)
    export_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    job_metadata: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HighlightTagDraft(Base):
    """FinePlay 태깅 임시저장(2026-12-15) — '클립 생성' 전 태그가 브라우저 메모리에만 있던 문제.

    신청(작업) 하나에 한 줄. payload 는 웹이 그대로 다시 까는 아직 안 만든 태그·설정이다.
    revision 은 저장할 때마다 1씩 올라 다른 창·사람이 덮어쓰는 것을 막는다(낙관적 잠금).
    클립 생성이 끝나면 웹이 지운다. 작업 행(job_metadata)과 분리해 렌더 워커의 쓰기와 겹치지 않는다.
    """

    __tablename__ = "highlight_tag_drafts"

    job_id: Mapped[str] = mapped_column(String, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by_id: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_by_name: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class BroadcastOverlayProject(Base):
    """녹화 영상 위에 FLA 방송 그래픽을 편집·합성하기 위한 작업 단위.

    원본 영상은 S3에 직접 올리고, 이 테이블에는 영상과 FLA 시간축을 맞춘 기준점,
    편집자가 만든 오버레이 큐만 저장한다. 무거운 FFmpeg 렌더는 이 프로젝트를 읽는
    별도 미디어 워커가 수행하도록 앱 서버의 요청 처리와 분리한다.
    """

    __tablename__ = "broadcast_overlay_projects"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), nullable=False, index=True)
    owner_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False, default="")
    source_s3_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_filename: Mapped[str] = mapped_column(String, nullable=False, default="")
    source_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 원본 영상 안에서 전·후반이 실제로 시작·종료되는 지점(초). 이 네 지점으로
    # FLA 누적 시간과 영상 시간축을 매칭하고, 최종 추출 구간은 전반 시작부터
    # 후반 종료 + 5초까지로 계산한다.
    first_half_video_start_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    first_half_video_end_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    second_half_video_start_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    second_half_video_end_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    # [{id, asset_type, start_sec, end_sec, fla_clock_ms, goal_event_id?, ...}]
    overlay_items: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String, nullable=False, default="draft", index=True)
    output_s3_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    # GPU worker never receives a long-lived S3 credential.  At render queue
    # time the API issues short-lived URLs for this project only.
    source_download_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_upload_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HighlightClip(Base):
    """하이라이트 클립 — match–clip–action 구조의 가운데 계층.

    PK = clipKey(fpc-{rid}-NNN): FinePlay 왕복 멱등키와 동일해서 재렌더 시 upsert 된다.
    team_side 는 태깅 시점(A=홈/D=어웨이)에 확정된 클립 귀속 팀.
    """

    __tablename__ = "highlight_clips"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(String, ForeignKey("highlight_jobs.id"), nullable=False, index=True)
    match_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("matches.id"), nullable=True, index=True)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    team_side: Mapped[str | None] = mapped_column(String, nullable=True)  # 'home' | 'away'
    source_video_id: Mapped[str] = mapped_column(String, nullable=False, default="")
    start_sec: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    end_sec: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    main_action: Mapped[str | None] = mapped_column(String, nullable=True)
    # 골 클립인가 — 태깅 시점 '골'(Q/R) vs '장면'(W/E) 구분. 앱 전송 payload 에 isGoal 로 실린다.
    is_goal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 운영자가 손으로 붙인 클립 제목. NULL 이면 FPA 대표 액션에서 자동 생성한
    # 제목이 그대로 나간다 — 값이 있을 때만 그 자리를 덮어쓰는 오버라이드다.
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    horizontal_s3_key: Mapped[str | None] = mapped_column(String, nullable=True)
    vertical_s3_key: Mapped[str | None] = mapped_column(String, nullable=True)
    thumbnail_s3_key: Mapped[str | None] = mapped_column(String, nullable=True)
    # dual 태깅 원본 — 저장할 때 받은 장면 구조(savedScenes)를 **손대지 않고** 통째로 둔다.
    # {schema, savedAt, half, direction, teamIdH, teamIdA, scenes:[{rows, logs,
    #  beforeDots, afterDots, passArrows, primary, clipIndex}]}
    #
    # 왜 액션(highlight_clip_actions)에서 되살리지 않나
    # -----------------------------------------------
    # 액션은 '점수를 매기고 앱으로 보내기 위한' 파생형이라 태깅을 되돌릴 정보가 빠진다.
    # StatInput(재채점용 원본 스탯 코드)·로그 텍스트·하프/공격방향이 저장 경로에서
    # 사라지고, _parse_scene_state 는 점 스냅샷만 남기고 scene_index 도 버린다.
    # 그 상태로 화면만 되살리면 다시 저장할 때 재채점이 어긋난다 — 반쪽 복원이
    # 아예 복원 안 되는 것보다 위험하다. 그래서 받은 그대로 따로 보관한다.
    #
    # 이 컬럼이 없던 시절 저장된 클립은 NULL 이다 → 복원 불가로 표시하고, 다시 찍어
    # 저장하면 그때부터 복원된다.
    fpa_scenes: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class HighlightClipAction(Base):
    """클립 안의 개별 액션 — FPA dual 씬 행 1개가 액션 1개로 귀속된다.

    등번호·팀은 FPA 행 기준(클립 team_side 와 다를 수 있음 — 수비 액션 등).
    fpa_* 컬럼은 원본 FPA 행 참조(fpa_saved_logs.rows 의 SceneIndex/SceneActionIndex).
    """

    __tablename__ = "highlight_clip_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    clip_id: Mapped[str] = mapped_column(String, ForeignKey("highlight_clips.id", ondelete="CASCADE"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    action_name: Mapped[str] = mapped_column(String, nullable=False, default="")
    team_side: Mapped[str | None] = mapped_column(String, nullable=True)  # 'home' | 'away'
    jersey: Mapped[str | None] = mapped_column(String, nullable=True)
    player_id: Mapped[str | None] = mapped_column(String, nullable=True)  # FinePlay lineup playerId (등번호 매칭 시)
    player_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # playerId 가 숫자면 실계정 userId — 앱 개인 페이지 "내 액션" 필터가 이걸로 건다.
    # 컬럼이 없던 시절엔 재전송 페이로드에서 통째로 빠져 나갔다(에코 결락).
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    xg: Mapped[float | None] = mapped_column(Float, nullable=True)
    xgot: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 패스를 받은 지점의 기대득점(수비콘 반영) — 실제 슛 지점이 아니다.
    # 받은 뒤의 드리블·돌파는 슈터의 몫이므로 패서 점수에 섞지 않는다.
    # 어시스트/키패스 채점이 이 값을 쓴다 (fpa._reception_chance_xg).
    reception_xg: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 패킹 — 그 패스가 넘어선 상대의 비율(0~1). 어시스트 가산에 쓰인다.
    packing: Mapped[float | None] = mapped_column(Float, nullable=True)
    epv: Mapped[float | None] = mapped_column(Float, nullable=True)
    pc: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 클립 내 시간 구간(초, 클립 시작=0). 기본값은 균등 분할, 운영자가 수동 수정.
    start_offset: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_offset: Mapped[float | None] = mapped_column(Float, nullable=True)
    fpa_match_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    fpa_scene_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fpa_scene_action_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # Tags, Receiver 등 부가 정보
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class HighlightCardTemplate(Base):
    """운영자가 콘솔에서 만든 하이라이트 카드 템플릿.

    내장 템플릿(highlight_card_templates.py)은 코드로 박혀 있어 디자인이 새로 생길 때마다
    배포가 필요하다. 이 표는 그걸 배포 없이 늘리기 위한 것이다 — 배경 그림을 올리고
    기존 템플릿의 자리·크기·색을 손본 결과를 이름 붙여 저장하면 드롭다운에 바로 뜬다.
    """

    __tablename__ = "highlight_card_templates"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    #: 어느 내장 템플릿을 밑그림으로 삼았나. 항목 구성(글자·이미지 칸)을 여기서 물려받는다.
    base_id: Mapped[str] = mapped_column(String(40), nullable=False)
    base_color: Mapped[str] = mapped_column(String(16), nullable=False, default="#FF7400")
    #: 배경 그림 파일명(runtime 디렉터리 안). 비우면 밑그림의 배경을 그대로 쓴다.
    start_bg: Mapped[str | None] = mapped_column(String(120), nullable=True)
    section_bg: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: 항목별로 옮긴 자리·크기. {필드id: {left, top, width, height, size}} 꼴.
    boxes: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    #: 템플릿 에디터가 만든 전체 명세. 있으면 base_id 상속 대신 이것으로 템플릿을
    #: 통째로 짓는다 — 항목·점수판·팀색 영역·효과 영상까지 전부 들어 있다.
    spec: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
