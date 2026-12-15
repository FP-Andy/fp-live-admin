'use client';

import Link from 'next/link';
import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import HighlightSubTabs from '../HighlightSubTabs';
import HighlightBar from '../HighlightBar';
import { ImportQueuePanel, ManifestRefreshDialog } from './ImportQueuePanel';
import { API_BASE, apiFetch, apiJson } from '../../../../lib/api';
import {
  buildDraft, clearLocalDraft, draftSignature, lockedClipKeys, mergeDraftTags, newerDraft, readLocalDraft,
  remapDraftTags, restoreDecision, writeLocalDraft, type TagDraft,
} from '../../../../lib/tagDraft';
import { errorDetail, errorFromBody, errorFromResponse, errorMessage, foldRaw, FpcError, jobErrorMessage, responseMessage, warnRaw } from '../../../../lib/error-messages';
import { ErrorFold } from '../../../../components/ErrorNotice';
import {
  DEFAULT_SCOREBOARD, DEFAULT_WATERMARK, MARK_RATIO, MARK_SRC,
  OverlayPlacer, boardPlacement, markPlacement,
  type Scoreboard, type Watermark,
} from '../../../../components/HighlightOverlay';
import { ProgressBar, LeaveBadge } from '../../../../components/HlProgress';
import { fitTagRange, parseClock } from '../../../../lib/tagRange';
import { CLIP_PAD_AFTER_DEFAULT, CLIP_PAD_BEFORE_DEFAULT, loadClipPads, saveClipPads } from '../../../../lib/clipPad';
import { opponentUniformMissing, requestTeamColors, requestTeamNames, shouldAutofill } from '../../../../lib/requestTeams';
import {
  PERIOD_DEFAULT_LABEL, PERIOD_MAX_LABEL, nextPeriodKind, normalizePeriod, periodChoices, storedFromTags,
  type PeriodCard, type StoredPeriod,
} from '../../../../lib/periodCards';
import PeriodCardPreview from './PeriodCardPreview';

// FinePlay 연동 태깅: claim 한 작업의 원본을 S3 스트리밍으로 재생하며 태깅하고,
// 구간을 서버로 보내면 서버가 클립 렌더 → S3 업로드 → 결과 콜백까지 처리한다.
// 원본을 내려받지도, 브라우저에서 자르지도 않는다.

/** 앱이 보내는 유니폼 색은 ARGB 정수다(예: 4294901760 = 0xFFFF0000 = 빨강). */
/** 신청에 적힌 최종 스코어 (신청팀 : 상대). 없으면 null.
 *
 * 앱은 신청 1단계에서 ourScore/opponentScore 를 **필수로** 받는다
 * (AnalysisRequest.isStep1Complete). 콘솔은 매니페스트를 통째로 보관하므로 그 값이
 * 넘어오기만 하면 여기 있다. 다만 FinePlay 내부 API 가 어느 키로 실어 보내는지
 * 확정 전이라, 있을 법한 자리를 순서대로 본다. 못 찾으면 화면이 조용히 감춘다.
 */
function requestScore(manifest: unknown): { our: number; opponent: number } | null {
  const m = manifest as Record<string, unknown> | null | undefined;
  if (!m) return null;
  const num = (v: unknown): number | null =>
    typeof v === 'number' && Number.isFinite(v) ? v
      : typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v)) ? Number(v)
        : null;
  const team = m.team as Record<string, unknown> | undefined;
  const opp = m.opponent as Record<string, unknown> | undefined;
  const nested = m.score as Record<string, unknown> | undefined;
  // 실제 신청 매니페스트는 manifest.match.ourScore / opponentScore 에 싣는다
  // (앱 신청 1단계 값). 이게 1순위다 — 나머지는 옛/대체 경로 폴백.
  const match = m.match as Record<string, unknown> | undefined;
  const candidates: [unknown, unknown][] = [
    [match?.ourScore, match?.opponentScore],
    [m.ourScore, m.opponentScore],
    [nested?.our, nested?.opponent],
    [team?.score, opp?.score],
  ];
  for (const [a, b] of candidates) {
    const our = num(a);
    const opponent = num(b);
    if (our !== null && opponent !== null) return { our, opponent };
  }
  return null;
}

function argbToCss(argb?: number | null): string | null {
  if (typeof argb !== 'number' || !Number.isFinite(argb)) return null;
  const hex = (argb >>> 0).toString(16).padStart(8, '0');
  return `#${hex.slice(2)}`;   // 앞 두 자리는 알파 — 스와치에는 쓰지 않는다
}

// 신청 때 고른 유니폼 통째로(FinePlay 2026-11-13 [이사93]) — 일정에서 들어온 신청만 매니페스트에 온다.
// kind HOME | AWAY | VEST · 색 ARGB · imageUrl = 앱이 그린 앞면 PNG(presign 1시간).
type FpUniform = {
  kind?: string | null;
  patternKey?: string | null;
  primaryArgb?: number | null;
  secondaryArgb?: number | null;
  tertiaryArgb?: number | null;
  imageUrl?: string | null;
};

const UNIFORM_KIND_LABEL: Record<string, string> = { HOME: '홈', AWAY: '원정', VEST: '조끼' };

function ColorChip({ argb, title }: { argb?: number | null; title: string }) {
  const css = argbToCss(argb);
  if (!css) return null;
  return (
    <span
      title={`${title} ${css}`}
      style={{
        width: 16, height: 16, borderRadius: 4, display: 'inline-block',
        background: css, border: '1px solid rgba(255,255,255,0.35)',
      }}
    />
  );
}

// 유니폼 견본 — 우리·상대 두 개(2026-11-12 [이사91]). 자체전이면 "A팀 조끼·B팀 조끼".
// 2026-11-13 [이사93]: 유니폼 스냅샷이 있으면 유니폼 그림 + 색 견본 세 개(주·보조·포인트).
// 그림이 없거나(옛 신청·자체전 조끼) 주소가 만료돼 못 읽으면 색 견본만. 색도 없으면 이름표만.
function JerseySwatch({ argb, label, uniform }: { argb?: number | null; label: string; uniform?: FpUniform | null }) {
  const [imageFailed, setImageFailed] = useState(false);
  const kind = uniform?.kind ? UNIFORM_KIND_LABEL[uniform.kind] ?? uniform.kind : null;
  const showImage = Boolean(uniform?.imageUrl) && !imageFailed;
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--muted, #999)' }}>
      {showImage ? (
        // eslint-disable-next-line @next/next/no-img-element -- presign 주소(외부 S3)라 next/image 최적화 대상 아님
        <img
          src={uniform!.imageUrl as string}
          alt={`${label} 유니폼`}
          onError={() => setImageFailed(true)}
          style={{ width: 34, height: 40, objectFit: 'contain' }}
        />
      ) : null}
      {uniform ? (
        <>
          <ColorChip argb={uniform.primaryArgb ?? argb} title={`${label} 주색`} />
          <ColorChip argb={uniform.secondaryArgb} title={`${label} 보조색`} />
          <ColorChip argb={uniform.tertiaryArgb} title={`${label} 포인트색`} />
        </>
      ) : (
        <ColorChip argb={argb} title={`${label} 유니폼 색`} />
      )}
      {kind ? `${label} · ${kind}` : label}
    </span>
  );
}

// 산출 지시 — 신청 옵션(BASIC_HIGHLIGHT / FREE_XFP_TOKEN / XFP_SINGLE / FULL_REPORT)
// 으로 서버가 판정한다. basic 이면 FPA dual 태깅 없이 구간만 잘라 보내면 된다.
type PlanTier = 'xfp' | 'basic';
type JobPlan = { tier: PlanTier; options?: string[]; source?: string };

// 화면에서 가르는 구분. tier 는 "전송에 분석을 싣느냐" 만 답하므로 사전 작업이
// xfp 로 뭉뚱그려진다 — 실제로는 아직 신청이 안 붙어 산출 범위가 미정인 상태라
// 운영자 입장에선 셋째 갈래다. 의미(tier)는 건드리지 않고 표시만 한 겹 나눈다.
type PlanView = PlanTier | 'standalone';

type FpJob = {
  id: string;
  status: string;
  plan?: JobPlan | null;
  original_filename: string;
  display_name?: string | null;
  error_message?: string | null;
  created_at: string;
  job_metadata?: {
    display_name?: string | null;
    analysis_request_id?: number | string;
    // 이 작업이 만든 클립이 묶이는 매치 — 클립 검수 화면 딥링크(?matchId=)에 쓴다.
    match_id?: string | null;
    manifest?: {
      // fhlJob = FHL 합본의 클립 기록(FinePlay 가 job.json 을 정리해 실어 줌, T4 2026-11-25)
      videos?: { durationSeconds?: number; fhlJob?: { clips?: unknown[]; exportDuration?: number | null; ourSide?: string | null } | null }[];
      // 신청한 팀. 홈/어웨이 중 어느 쪽인지는 claim 때 정해진다(컨벤션: 홈 = 신청팀).
      team?: { teamName?: string; jerseyColorArgb?: number; score?: number | null; uniform?: FpUniform | null } | null;
      opponent?: { name?: string; score?: number | null; jerseyColorArgb?: number | null; uniform?: FpUniform | null } | null;
      // 라커룸 자체전(C-21) — A팀 = team, B팀 = opponent(같은 팀 선수)
      matchKind?: string | null;
      lineup?: unknown[];
      // 신청 시 필수로 받는 최종 스코어(앱 AnalysisRequest.isStep1Complete).
      // 키 위치가 확정 전이라 아래 requestScore() 가 후보를 돌며 찾는다.
      ourScore?: number | null;
      opponentScore?: number | null;
      score?: { our?: number | null; opponent?: number | null } | null;
    } | null;
    clips?: { start: number; end: number }[];
    progress?: { detail?: string } | null;
    // FHL 구간 자동 클립 — 대기열에 넣은 기록
    fhl_import?: { status?: string; clips?: number; trimmed?: number } | null;
    result_payload?: { clips?: unknown[] } | null;
    /** 마지막 '클립 추가' 결과 — 새로 만든 키와 전체 클립 수. */
    append_last?: { keys?: string[]; count?: number; total_clips?: number } | null;
    callback_status?: string;
    // 라커룸 자체전 — 결과를 A팀·B팀 묶음으로 나눠 보낸 상태(ADR-X-0010). 보낸 적 없으면 없다.
    scrimmage?: Partial<Record<'A' | 'B', { side?: 'home' | 'away'; callback_status?: string | null }>> | null;
    standalone?: boolean;
    source_deleted?: boolean;
    clip_archived?: boolean;
    fpa_link?: { match_id: string; our_side: 'home' | 'away' } | null;
    fpa_enrich_status?: string;
    // 사전 작업 신청 연결 — 한 태깅본을 홈/어웨이 두 신청으로 내보낸다.
    links?: Partial<Record<'home' | 'away', {
      analysis_request_id?: string;
      team_id?: string | null;
      team_name?: string | null;
      callback_status?: string | null;
      plan?: JobPlan | null;
      plan_tier?: PlanTier;
      player_match?: string;
    }>> | null;
  } | null;
};

/** POST /highlight/fineplay-jobs/{id}/lineup/fill-members 응답. added 가 비면 이미 찼거나 신청 라인업이 없는 작업. */
type MemberFillResult = {
  starters: number; target: number;
  added: { jerseyNumber: string; name: string }[];
  /** 지금 라인업의 '팀원' 전부(번호 101~). 다시 열어도 온다. */
  members?: { jerseyNumber: string; name: string; positionSlot?: string }[];
};

const XFP_OPTION_TYPES = ['FREE_XFP_TOKEN', 'XFP_SINGLE', 'FULL_REPORT'];

function planTier(job: FpJob): PlanTier {
  return job.plan?.tier === 'basic' ? 'basic' : 'xfp';
}

// 사전 작업을 먼저 걸러낸다 — tier 는 xfp 지만 그건 "태깅은 xFP 기준으로 한다" 는
// 작업 지시일 뿐이고, 전송 범위는 연결된 신청의 옵션이 정한다.
function planView(job: FpJob): PlanView {
  if (job.plan?.source === 'standalone') return 'standalone';
  return planTier(job);
}

// 배지 문구 — 옵션명을 그대로 보여줘야 운영자가 "왜 이렇게 판정됐는지" 안다.
function planBadge(job: FpJob): { label: string; color: string; bg: string; title: string } {
  const plan = job.plan;
  const opts = (plan?.options || []).filter((o) => XFP_OPTION_TYPES.includes(o));
  if (plan?.source === 'standalone') {
    return {
      label: '🔵 사전작업 (옵션 대기)',
      color: '#a78bfa',
      bg: 'rgba(167,139,250,.16)',
      title: '사전 작업 — 태깅은 xFP 기준으로 하고, 전송 범위는 연결된 신청의 옵션으로 정해진다',
    };
  }
  if (plan?.tier === 'basic') {
    return {
      label: '⚪ 하이라이트만',
      color: '#9ca3af',
      bg: 'rgba(156,163,175,.16)',
      title: plan?.source === 'none'
        ? '신청 옵션 정보가 없어 하이라이트만으로 판정 (안전 폴백)'
        : 'BASIC_HIGHLIGHT 단독 신청 — FPA dual 태깅 불필요, 클립 영상만 전송된다',
    };
  }
  return {
    label: `🟣 xFP 분석${opts.length ? ` · ${opts.join(', ')}` : ''}`,
    color: '#c084fc',
    bg: 'rgba(192,132,252,.16)',
    title: 'xFP 산출 신청 — FPA dual 태깅까지 하고 채점·씬모션이 함께 전송된다',
  };
}

const badgeStyle: React.CSSProperties = {
  fontSize: 11, fontWeight: 700, padding: '1px 6px', borderRadius: 5, whiteSpace: 'nowrap',
};

// team: 태깅 시점에 확정하는 클립 귀속 팀. 수동 태깅과 키 통일 — W 홈 장면 / E 원정 장면(골은 Q/R).
// padBefore/padAfter: 태그별 앞/뒤 초 오버라이드 — 없으면 전역 기본값을 쓴다.
// videoIdx/videoId: 다중 영상 신청에서 태그가 찍힌 원본(탭). clampEnd: 그 영상 길이(끝 넘김 방지).
type Tag = {
  id: string; t: number; team: 'home' | 'away';
  /** 이 순간이 골인가. 점수판을 올리는 건 골 태그뿐이다. */
  goal?: boolean;
  /** 골이지만 장면은 넣지 않는다 — 점수판만 올린다.
   *  신청팀 하이라이트에서 상대 골이 이것이다(그 팀이 잘한 것만 담아야 하므로). */
  scoreOnly?: boolean;
  padBefore?: number; padAfter?: number;
  videoIdx: number; videoId?: string; clampEnd?: number;
  /** 이미 만든 클립(클립 추가 모드). 구간·팀·종류를 바꿀 수 없고 다시 만들지 않는다. */
  locked?: boolean;
  /** 잠긴 클립의 키(fpc-{신청}-NNN)와 저장된 구간·액션 수 — 화면 표시용. */
  clipKey?: string; fixedStart?: number; fixedEnd?: number; actionCount?: number;
  /** 잠긴 클립이 만들어질 때의 점수(클립 끝). 뒤에 넣는 새 클립의 점수판이 여기서 이어진다. */
  lockedScoreAfter?: [number, number];
  /** 이 클립 앞 구간 카드(H-2) — 영상에 굽지 않고 결과 JSON periods 로만 나간다. */
  period?: PeriodCard | null;
  /** 카드만 있는 자리(2026-12-15 상준 요청 "클립이 없어도 구간 카드를") — 클립을 만들지 않는다.
   *  t 자리에 카드를 두고, 생성할 때 그 뒤 첫 클립 앞으로 넘긴다('점수만' 골과 같은 방식). */
  cardOnly?: boolean;
};

/** 클립을 만드는 태그인가 — '점수만' 골과 카드만 있는 자리는 클립이 아니다. */
const isClipTag = (t: Tag) => !t.scoreOnly && !t.cardOnly;

/** 클립 추가 모드 — 이 신청에 이미 만든 클립과 지운 클립 구간(서버 existing-clips). */
type ExistingClip = {
  key: string; orderIndex: number; sourceVideoId?: string | null;
  start: number; end: number; team?: string | null; isGoal: boolean;
  actionCount: number; appended?: boolean;
  scoreBefore?: [number, number] | null; scoreAfter?: [number, number] | null;
};
type DeletedSegment = {
  sourceVideoId?: string | null; start: number; end: number;
  team?: string | null; isGoal: boolean; formerKey?: string | null;
};
type ExistingClips = {
  clips: ExistingClip[]; deletedSegments: DeletedSegment[]; nextKey?: string | null;
  overlay?: { scoreboard: boolean; watermark: boolean };
};

// 신청 원본 영상 하나 — 앱이 보낸 순서(videos[] index)가 곧 경기 순서(전반/후반 등).
//
// 유튜브 신청은 팀이 링크만 준 것이라 우리가 받아 둬야 재생할 수 있다. 다 받기 전까지
// url 은 null 이고, 그동안 fetch 로 진행 상황이 온다.
type SourceFetch = {
  /** idle = 받기 시작조차 안 한 상태(배포 전에 claim 된 신청). */
  status: 'idle' | 'pending' | 'downloading' | 'done' | 'error';
  percent: number;
  code?: string | null;
  detail?: string | null;
};
type SourceVideo = {
  videoId?: string;
  url: string | null;
  durationSeconds?: number | null;
  source?: 'UPLOAD' | 'YOUTUBE';
  youtubeUrl?: string;
  fetch?: SourceFetch | null;
  /** 실제로 받아 온 것. 받기 전이거나 예전에 받은 건 없다. */
  downloaded?: { width?: number; height?: number; codec?: string; bitrate?: number } | null;
  requestedHeight?: number | null;
  sizeBytes?: number | null;
  s3Key?: string | null;
  /** 요청보다 한참 낮게 받아졌나. 유튜브가 서버를 막았을 때 이렇게 된다. */
  lowQuality?: boolean;
  lowQualityDetail?: string | null;
};

/** 받은 실물을 한 줄로. '왜 흐린가' 를 파일을 열어 보지 않고 알 수 있게. */
function downloadedLabel(v: SourceVideo): string {
  const d = v.downloaded;
  if (!d?.height) return '';
  const parts = [`${d.width ?? '?'}×${d.height}`];
  if (d.codec) parts.push(d.codec);
  if (d.bitrate) parts.push(`${Math.round(d.bitrate / 1000).toLocaleString()}kbps`);
  if (v.sizeBytes) parts.push(`${(v.sizeBytes / 1024 / 1024 / 1024).toFixed(2)}GB`);
  return parts.join(' · ');
}

/** 유튜브 취득 실패 사유를 사람 말로. */
const YT_REASON: Record<string, string> = {
  YT_PRIVATE: '비공개(또는 멤버십 전용)로 바뀐 영상입니다',
  YT_DELETED: '삭제된 영상입니다',
  YT_RESTRICTED: '연령·지역 제한으로 받을 수 없습니다',
  YT_BLOCKED: '유튜브가 서버 접속을 막았습니다 (영상 문제가 아닙니다)',
  YT_FETCH_ERROR: '다운로드에 실패했습니다',
};

type FpaMatch = {
  id: string;
  name: string;
  competition_class: string;
  metadata?: { home_team?: string; away_team?: string } | null;
};

function fpaMatchTeams(match: FpaMatch) {
  const home = match.metadata?.home_team?.trim();
  const away = match.metadata?.away_team?.trim();
  if (home && away) return { home, away };
  const cleaned = match.name.replace(/^\[[^\]]+\]\s*/, '');
  const [h, a] = cleaned.split(/\s+vs\s+/i).map((part) => part.trim());
  return { home: h || 'Home', away: a || 'Away' };
}

const card: React.CSSProperties = {
  background: 'var(--surface-card, #1b1b1f)',
  border: '1px solid var(--border-ghost, #2c2c32)',
  borderRadius: 'var(--radius-card, 10px)',
  padding: 16,
  marginBottom: 16,
};
const btn: React.CSSProperties = {
  fontSize: 13,
  padding: '8px 16px',
  background: 'var(--button-dark, #2a2a30)',
  border: '1px solid var(--border-ghost, #3a3a42)',
  borderRadius: 8,
  cursor: 'pointer',
  color: 'var(--text, #eee)',
};
const smallBtn: React.CSSProperties = { ...btn, padding: '4px 10px', fontSize: 12 };
const primaryBtn: React.CSSProperties = { ...btn, background: 'var(--accent, #3b82f6)', borderColor: 'transparent' };
const numInput: React.CSSProperties = {
  width: 60,
  padding: '4px 6px',
  borderRadius: 6,
  border: '1px solid var(--border-ghost, #3a3a42)',
  background: 'var(--surface-input, #1b1b1f)',
  color: 'var(--text, #eee)',
  fontSize: 13,
};

const SPEEDS = [1, 1.5, 2, 3, 4];

const STATUS_LABEL: Record<string, string> = {
  tagging: '태깅 대기',
  queued: '생성 대기',
  render_queued: '생성 대기',
  merging: '생성 중',
  done: '완료',
  error: '실패',
};

function fmt(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '0:00';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

function moveItem<T>(arr: T[], from: number, to: number): T[] {
  if (to < 0 || to >= arr.length) return arr;
  const next = [...arr];
  const [item] = next.splice(from, 1);
  next.splice(to, 0, item);
  return next;
}

// --- 사전 작업 원본 업로드 ---
// 단일 PUT 은 TCP 연결 하나라, 회선을 다른 트래픽(드라이브 동기화 등)과 나눠 쓰면
// 그대로 주저앉는다. 큰 파일은 멀티파트로 쪼개 파트를 동시에 올린다. 5GB 한도도 사라진다.
const MB = 1024 * 1024;
const MULTIPART_MIN = 64 * MB; // 이보다 작으면 단일 PUT (파트 왕복이 더 비싸다)
const PART_SIZE_MIN = 32 * MB; // S3 최소 5MB. 32MB면 10GB=320파트로 상한(10000) 여유.
const UPLOAD_CONCURRENCY = 4;
const PART_RETRY = 4;
// 업링크가 다른 트래픽에 굶으면 전송이 에러 없이 그냥 멈춘 채로 남는다(진행률 정지).
// 일정 시간 진척이 없으면 그 파트를 끊고 다시 올린다.
const PART_STALL_MS = 60_000;

function partSizeFor(fileSize: number): number {
  // 파트 수 상한 10000 — 초대형 파일이면 파트를 키운다.
  return Math.max(PART_SIZE_MIN, Math.ceil(fileSize / 10000 / MB) * MB);
}

/** 할 일 기준 한 줄 + 서버 사유. 사유가 없으면 "{할 일}. 다시 시도해 주세요." 원문은 자세히. */
function failMessage(err: unknown, action: string, context?: Record<string, string | number | null | undefined>): string {
  return errorMessage(err, `${action}. 다시 시도해 주세요.`, { action, context });
}

// 파트 하나 PUT. ETag 를 돌려줘야 완료 요청에서 순서를 맞출 수 있다.
function putPart(url: string, blob: Blob, onLoaded: (bytes: number) => void): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let lastTick = Date.now();
    const watchdog = setInterval(() => {
      if (Date.now() - lastTick < PART_STALL_MS) return;
      clearInterval(watchdog);
      xhr.abort(); // onabort 가 reject → 상위에서 이 파트만 재시도
    }, 5_000);
    const settle = (fn: () => void) => { clearInterval(watchdog); fn(); };

    xhr.open('PUT', url);
    xhr.upload.onprogress = (e) => {
      lastTick = Date.now();
      if (e.lengthComputable) onLoaded(e.loaded);
    };
    xhr.onload = () => settle(() => {
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new Error(`파트 업로드 실패 (${xhr.status})`));
        return;
      }
      const etag = xhr.getResponseHeader('ETag');
      if (!etag) {
        // 원인(버킷 CORS ExposeHeaders 에 ETag 없음)은 자세히에 남긴다.
        reject(new Error(foldRaw('업로드 설정 문제로 멈췄습니다. 개발팀에 알려 주세요.',
          '파트 ETag 를 읽지 못했습니다 — 버킷 CORS 의 ExposeHeaders 에 ETag 를 추가하세요.')));
        return;
      }
      resolve(etag);
    });
    xhr.onerror = () => settle(() => reject(new Error('파트 네트워크 오류')));
    xhr.onabort = () => settle(() => reject(new Error(`${PART_STALL_MS / 1000}초간 전송 정체 — 파트 재시도`)));
    xhr.send(blob);
  });
}

// 업로드 전 로컬에서 영상 길이를 읽는다 — 매니페스트에 넣어두면 태깅 탭이
// 파일을 로드하기 전에도 길이를 보여준다. 실패해도 0 (선택 항목이라 무해).
function readVideoDuration(file: File): Promise<number> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const el = document.createElement('video');
    const done = (sec: number) => {
      URL.revokeObjectURL(url);
      resolve(Number.isFinite(sec) && sec > 0 ? sec : 0);
    };
    el.preload = 'metadata';
    el.onloadedmetadata = () => done(el.duration);
    el.onerror = () => done(0);
    el.src = url;
  });
}

// 기록지 한 파일(= 한 라운드) 을 사전 작업 여러 건에 한 번에 넣을 때의 시트별 결과.
type BulkSheetSide = { team: string; formation: string; count: number };
type BulkSheetResult = {
  sheet: string;
  matchNo?: string;
  status: 'matched' | 'applied' | 'unmatched' | 'skipped' | 'error';
  reason?: string;
  home?: BulkSheetSide;
  away?: BulkSheetSide;
  job_id?: string;
  job_name?: string;
  swap?: boolean;
  sides?: Record<string, {
    team: string; formation: string; starters: number; subs: number;
    // 눈으로 확인해야 하는 것들 — 조끼 번호를 쓴 선수 수, 자리를 유추한 선수 수.
    bib?: number; bib_ambiguous?: number;
    position_inferred?: number; position_inferred_by?: string;
    // 같은 번호가 겹쳐 명단에서 빠진 선수 수 — 조끼 번호가 원 등번호와 겹치면 생긴다.
    duplicate_dropped?: number;
  }>;
};
type BulkJobOption = { job_id: string; name: string; home_team: string; away_team: string };
type BulkResponse = {
  applied: boolean;
  filename: string;
  total: number;
  matched: number;
  unmatched: number;
  results: BulkSheetResult[];
  jobs: BulkJobOption[];
};

/** 신청팀 줄의 홈/어웨이 알약 — 우리·상대 양쪽에 같은 모양으로 쓴다. */
function SidePill({ side }: { side: 'home' | 'away' }) {
  return (
    <span
      style={{
        fontSize: 12, fontWeight: 700, padding: '2px 8px', borderRadius: 999,
        background: side === 'home' ? 'var(--accent, #3b82f6)' : '#7c3aed',
        color: '#fff', whiteSpace: 'nowrap',
      }}
    >
      {side === 'home' ? '홈' : '어웨이'}
    </span>
  );
}

export default function FineplayJobsPage() {
  const [jobs, setJobs] = useState<FpJob[]>([]);
  // 산출 지시 필터 — 하이라이트만·xFP·사전 작업은 작업 내용이 서로 다르다. 룸을
  // 나누는 대신 한 목록에서 걸러 본다(잡의 tier 는 사전 작업 연결로 바뀔 수 있어서).
  const [tierFilter, setTierFilter] = useState<'all' | PlanView>('all');
  // 잡별 아카이브 준비상태 — 모든 클립에 FPA 데이터가 있어야 버튼 활성화.
  const [readiness, setReadiness] = useState<Record<string, { clip_count: number; clips_with_actions: number; ready: boolean; needs_fpa?: boolean; work_done?: boolean }>>({});
  const [listError, setListError] = useState('');
  // 골라 가져오기(T4) — 미리보기 패널과 [원본 교체 반영] 전 비교 창
  const [importOpen, setImportOpen] = useState(false);
  const [diffJobId, setDiffJobId] = useState<string | null>(null);
  const [fhlBusy, setFhlBusy] = useState(false);
  const [pollMsg, setPollMsg] = useState('');

  // 사전 작업(신청 없이) 생성 — 런칭 전 풀영상을 직접 올려 보관용 잡·매치를 만든다.
  const [preOpen, setPreOpen] = useState(false);
  const [preTeam, setPreTeam] = useState('');
  const [preOpp, setPreOpp] = useState('');
  const [preName, setPreName] = useState('');
  // 영상은 여러 개(전반/후반 분리 촬영 등) — 목록 순서가 곧 경기 순서이자 태깅 탭 순서.
  const [preFiles, setPreFiles] = useState<File[]>([]);
  const [preBusy, setPreBusy] = useState(false);
  const [preProgress, setPreProgress] = useState(0);
  const [preUploadIdx, setPreUploadIdx] = useState(0);
  const [preMsg, setPreMsg] = useState('');

  const [selected, setSelected] = useState<FpJob | null>(null);
  // 다중 영상 신청: 영상 탭으로 전환하며 태깅한다. sourceUrl 은 현재 탭에서 파생.
  const [sourceVideos, setSourceVideos] = useState<SourceVideo[]>([]);
  // 이 신청을 몇 p 로 받을지. 서버가 내려준 값을 그대로 쓰고, 바꾸면 다시 받을 때 적용된다.
  const [ytMaxHeight, setYtMaxHeight] = useState(1080);
  const [ytHeightChoices, setYtHeightChoices] = useState<number[]>([2160, 1440, 1080, 720]);
  // 쿠키가 로그인된 것인지. 이게 죽으면 유튜브가 저화질만 내준다.
  const [ytCookieHealth, setYtCookieHealth] = useState('');
  // 토큰 발급기 상태. 쿠키와 달리 사람이 넣는 게 아니라 컨테이너가 떠 있어야 한다.
  const [ytPotHealth, setYtPotHealth] = useState('');
  const [activeVideoIdx, setActiveVideoIdx] = useState(0);
  const activeVideo = sourceVideos[activeVideoIdx];
  const sourceUrl = activeVideo?.url || '';
  // 유튜브를 받는 중인 영상. 있으면 화면이 진행률을 보여 주고 주기적으로 다시 물어본다.
  const pendingFetch = sourceVideos.find(
    (v) => !v.url && v.source === 'YOUTUBE' && v.fetch?.status !== 'error',
  );
  const failedFetch = sourceVideos.find((v) => !v.url && v.fetch?.status === 'error');
  // 탭 전환 후 이어서 시킹할 시간(다른 영상의 태그 클릭) — 메타데이터 로드 시 적용.
  const pendingSeekRef = useRef<number | null>(null);
  const [sourceError, setSourceError] = useState('');
  // 클립에 새길 오버레이. 수동 태깅과 같은 설정 모양이라 결과물도 같은 그림이 나온다.
  const [scoreboard, setScoreboard] = useState<Scoreboard>(DEFAULT_SCOREBOARD);
  const [watermark, setWatermark] = useState<Watermark>(DEFAULT_WATERMARK);
  // 점수판 미리보기는 수동 태깅과 똑같이 **서버가 기본형(파인플레이 시안)으로 그려** 준다.
  // 로딩 중엔 옛 ScoreboardPreview 를 깜빡 보여주지 않고 빈 자리만 잡는다(깜빡임 방지).
  const [boardPreviewUrl, setBoardPreviewUrl] = useState('');
  const [activeOverlay, setActiveOverlay] = useState<'board' | 'mark'>('board');
  // 오버레이 자리를 잡을 기준 규격. 원본 해상도를 모르면 1080p 로 본다(대부분 그렇다).
  const overlayVideo = { w: 1920, h: 1080 };
  const [duration, setDuration] = useState(0);
  const [current, setCurrent] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);

  const [tags, setTags] = useState<Tag[]>([]);
  // 클립 추가 모드 — 이미 만든 클립이 있는 신청은 그 클립을 잠긴 태그로 깔고 새 태그만 만든다.
  // existing 이 null 이면 아직 못 불러왔거나 클립이 없는 신청(=일반 생성).
  const [existing, setExisting] = useState<ExistingClips | null>(null);
  const [appendMode, setAppendMode] = useState(false);
  const [existingError, setExistingError] = useState('');
  // 기본 앞/뒤 패딩 — 태깅 화면 공통값. 2026-12-02 앱 회의로 앞 10 → 7초(뒤 3초 그대로, FHL 과 같음).
  const [padBefore, setPadBefore] = useState(CLIP_PAD_BEFORE_DEFAULT);
  const [padAfter, setPadAfter] = useState(CLIP_PAD_AFTER_DEFAULT);
  // 전역 앞/뒤 초 기본값 유지 — 브라우저별 저장(서버 설정 아님), 태그별 오버라이드와 별개.
  // 저장 키는 -v3. v2 에 남은 값은 한 번만 옮겨 온다 — 옛 기본(앞 10초)과 같으면 새 기본 7초로,
  // 사람이 일부러 바꾼 값(10 이 아닌 값)은 그대로(lib/clipPad.migrateClipPadBefore).
  // 키를 바꾸는 이유: v2 를 그대로 쓰면 v3 이후에 일부러 10 을 고른 사람도 매번 7 로 돌아간다.
  const padLoadedRef = useRef(false);
  useEffect(() => {
    const pad = loadClipPads(localStorage);
    setPadBefore(pad.before);
    setPadAfter(pad.after);
    padLoadedRef.current = true;
  }, []);
  useEffect(() => {
    // 불러오기 전 첫 렌더의 기본값으로 저장값을 덮지 않는다.
    if (!padLoadedRef.current) return;
    saveClipPads(localStorage, { before: padBefore, after: padAfter });
  }, [padBefore, padAfter]);
  const [makeVertical, setMakeVertical] = useState(false);
  const [producing, setProducing] = useState(false);
  const [produceMsg, setProduceMsg] = useState('');
  // 클립 생성이 끝난 작업 — '클립 검수로 →' 링크를 띄운다(다른 작업을 고르면 지운다).
  const [producedLink, setProducedLink] = useState<{ jobId: string; href: string } | null>(null);
  const [produceError, setProduceError] = useState('');

  // FPA dual 연결 — 선택한 FPA 매치의 씬을 클립에 순서 매칭해 분석 데이터를 함께 보낸다.
  const [fpaPickerOpen, setFpaPickerOpen] = useState(false);
  const [fpaMatches, setFpaMatches] = useState<FpaMatch[]>([]);
  const [fpaMatchId, setFpaMatchId] = useState('');
  const [fpaMatchName, setFpaMatchName] = useState('');
  const [fpaTeams, setFpaTeams] = useState<{ home: string; away: string }>({ home: 'Home', away: 'Away' });
  const [fpaOurSide, setFpaOurSide] = useState<'home' | 'away'>('home');
  // '팀원 N' 채우기 결과 — 이번에 넣은 선수(등번호·이름). 머리띠에 한 줄로 알린다.
  const [memberFill, setMemberFill] = useState<(MemberFillResult & { jobId: string }) | null>(null);
  const [fpaSceneCount, setFpaSceneCount] = useState<number | null>(null);
  const [fpaMsg, setFpaMsg] = useState('');

  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = speed;
  }, [speed, sourceUrl]);

  const loadJobs = useCallback(async () => {
    try {
      // brief=1: 목록은 result_payload(8~16KB)·clips 를 안 쓴다. 이걸 빼지 않으면
      // 태깅이 끝난 job 이 늘수록 목록 조회가 느려진다
      // (2026-08-05 실측: 31건에 13초, 응답 211KB → 41KB).
      // 상세는 아래 /highlight/jobs/{id} 폴링이 따로 가져오므로 화면 동작은 그대로다.
      const rows = await apiJson<FpJob[]>('/highlight/jobs?mode=fineplay&limit=100&brief=1');
      // 아카이브된 작업은 '아카이브' 룸에서 관리 — 작업 목록에선 숨긴다.
      setJobs(rows.filter((j) => !j.job_metadata?.clip_archived));
      setListError('');
      try {
        const r = await apiJson<{ jobs: Record<string, { clip_count: number; clips_with_actions: number; ready: boolean; needs_fpa?: boolean; work_done?: boolean }> }>(
          '/highlight/fineplay-jobs/archive-readiness',
        );
        setReadiness(r.jobs);
      } catch {
        // 준비상태 조회 실패는 목록을 막지 않는다 — 버튼은 비활성으로 남는다.
      }
    } catch (err) {
      setListError(failMessage(err, '목록을 불러오지 못했습니다'));
    }
  }, []);

  useEffect(() => { void loadJobs(); }, [loadJobs]);

  // 파일 하나를 presign 받아 S3 로 직접 올리고 키·길이를 돌려준다.
  // 진행률 표시를 위해 XHR 사용 (presigned URL 이라 쿠키 불필요).
  const uploadSinglePut = async (file: File) => {
    const presign = await apiJson<{ upload_url: string; s3_key: string; content_type: string }>(
      '/highlight/fineplay-jobs/standalone/upload-url',
      { method: 'POST', body: JSON.stringify({ file_name: file.name }) },
    );
    await new Promise<void>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('PUT', presign.upload_url);
      xhr.setRequestHeader('Content-Type', presign.content_type);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) setPreProgress(Math.round((e.loaded / e.total) * 100));
      };
      xhr.onload = () => (xhr.status >= 200 && xhr.status < 300
        ? resolve()
        : reject(new Error(`업로드 실패 — ${file.name} (${xhr.status})`)));
      xhr.onerror = () => reject(new Error(`업로드 네트워크 오류 — ${file.name}`));
      xhr.send(file);
    });
    return presign.s3_key;
  };

  // 큰 파일: 파트를 UPLOAD_CONCURRENCY 개씩 동시에 올린다.
  const uploadMultipart = async (file: File) => {
    const partSize = partSizeFor(file.size);
    const partCount = Math.ceil(file.size / partSize);
    const start = await apiJson<{
      s3_key: string; upload_id: string; urls: { part_number: number; url: string }[];
    }>('/highlight/fineplay-jobs/standalone/multipart/start', {
      method: 'POST',
      body: JSON.stringify({ file_name: file.name, part_count: partCount }),
    });
    const urlOf = new Map(start.urls.map((u) => [u.part_number, u.url]));

    const loaded = new Array<number>(partCount).fill(0);
    const etags = new Array<string>(partCount);
    // 파트 4개가 각자 progress 를 쏘므로 퍼센트가 바뀔 때만 setState.
    let shown = -1;
    const report = () => {
      const sum = loaded.reduce((a, b) => a + b, 0);
      const pct = Math.min(99, Math.round((sum / file.size) * 100));
      if (pct !== shown) { shown = pct; setPreProgress(pct); }
    };

    let nextPart = 0;
    const worker = async () => {
      for (let i = nextPart++; i < partCount; i = nextPart++) {
        const blob = file.slice(i * partSize, Math.min(file.size, (i + 1) * partSize));
        const url = urlOf.get(i + 1);
        if (!url) throw new Error(`파트 URL 누락 (${i + 1})`);
        // 긴 업로드는 파트 하나쯤 끊기거나 멈춘다 — 그 파트만 다시 올린다(전체 재업로드 아님).
        for (let attempt = 1; ; attempt += 1) {
          try {
            etags[i] = await putPart(url, blob, (bytes) => { loaded[i] = bytes; report(); });
            loaded[i] = blob.size;
            report();
            break;
          } catch (err) {
            loaded[i] = 0;
            report();
            if (attempt >= PART_RETRY) throw err;
            // 진행률만 보면 멈춘 것처럼 보이므로 재시도 중임을 알린다.
            setPreMsg(`파트 ${i + 1}/${partCount} 재시도 ${attempt}/${PART_RETRY - 1} — ${
              err instanceof Error ? err.message : String(err)}`);
            await new Promise((r) => setTimeout(r, 1000 * attempt));
          }
        }
      }
    };

    try {
      await Promise.all(
        Array.from({ length: Math.min(UPLOAD_CONCURRENCY, partCount) }, () => worker()),
      );
      await apiJson('/highlight/fineplay-jobs/standalone/multipart/complete', {
        method: 'POST',
        body: JSON.stringify({
          s3_key: start.s3_key,
          upload_id: start.upload_id,
          parts: etags.map((etag, i) => ({ part_number: i + 1, etag })),
        }),
      });
    } catch (err) {
      // 중단해두지 않으면 올라간 파트가 계속 보관비로 남는다.
      try {
        await apiJson('/highlight/fineplay-jobs/standalone/multipart/abort', {
          method: 'POST',
          body: JSON.stringify({ s3_key: start.s3_key, upload_id: start.upload_id }),
        });
      } catch {
        // 중단 실패는 원래 에러를 덮지 않는다 (버킷 수명주기 규칙으로도 정리된다).
      }
      throw err instanceof Error ? new Error(`${file.name}: ${err.message}`) : err;
    }
    setPreProgress(100);
    return start.s3_key;
  };

  const uploadPreFile = async (file: File) => {
    const s3_key = file.size > MULTIPART_MIN
      ? await uploadMultipart(file)
      : await uploadSinglePut(file);
    return { s3_key, duration_seconds: await readVideoDuration(file) };
  };

  const createStandalone = async () => {
    if (!preTeam.trim() || !preOpp.trim() || !preFiles.length) {
      setPreMsg('팀명·상대팀명·영상 파일을 모두 입력하세요.');
      return;
    }
    setPreBusy(true);
    setPreMsg('');
    setPreProgress(0);
    setPreUploadIdx(0);
    try {
      // 순차 업로드 — 동시에 올리면 진행률이 뒤섞이고 업링크만 나눠 먹는다.
      const videos: { s3_key: string; duration_seconds: number }[] = [];
      for (let i = 0; i < preFiles.length; i += 1) {
        setPreUploadIdx(i);
        setPreProgress(0);
        videos.push(await uploadPreFile(preFiles[i]));
      }
      const res = await apiJson<{ job_id: string; analysis_request_id: string }>(
        '/highlight/fineplay-jobs/standalone',
        {
          method: 'POST',
          body: JSON.stringify({
            team_name: preTeam.trim(),
            opponent_name: preOpp.trim(),
            match_name: preName.trim(),
            // 순서 = 경기 순서. 태깅 화면의 영상 탭도 이 순서를 따른다.
            videos,
          }),
        },
      );
      setPreMsg(
        `사전 작업 생성 완료 — ${res.job_id} (영상 ${videos.length}개). 목록에서 태깅을 시작하세요.`,
      );
      setPreTeam('');
      setPreOpp('');
      setPreName('');
      setPreFiles([]);
      await loadJobs();
    } catch (err) {
      setPreMsg(failMessage(err, '사전 작업을 만들지 못했습니다'));
    } finally {
      setPreBusy(false);
    }
  };

  // FinePlay 가 원본을 바꿨을 때 — 매니페스트만 새 claim 으로 갈아끼운다.
  //
  // 렌더러가 무슨 원본을 읽을지는 잡에 박힌 매니페스트가 정한다. 저쪽이 유튜브
  // 링크를 S3 업로드본으로 교체해도 이걸 갱신하지 않으면 영영 옛 원본으로 렌더된다.
  // 잡을 지우면 반영되지만 태깅이 통째로 날아가므로, 매니페스트만 바꾼다.
  const refreshManifest = async (job: FpJob) => {
    // 바꾸기 전에 라인업·경기 정보·영상이 무엇이 바뀌는지 먼저 보여 준다(T4). 적용은 비교 창에서.
    setDiffJobId(job.id);
  };

  // FHL 합본 기록(job.json) 구간으로 클립 만들기 — 신청 태깅을 건너뛴다. 액션·검수는 클립 결과에서 사람이 한다.
  const produceFromFhl = async (job: FpJob, force = false) => {
    const n = (job.job_metadata?.manifest?.videos || []).reduce((a, v) => a + (v.fhlJob?.clips?.length || 0), 0);
    if (!force && !window.confirm(`FHL 기록의 클립 ${n}개를 그대로 만듭니다.\n점수판·워터마크는 FHL 합본에 이미 있어 얹지 않습니다. 보내기는 클립 결과에서 검수 후 하세요.`)) return;
    setFhlBusy(true);
    try {
      const res = await apiJson<{ clips?: number; trimmed?: number }>(
        `/highlight/fineplay-jobs/${job.id}/fhl-clips${force ? '?force=true' : ''}`, { method: 'POST' });
      setPollMsg(`FHL 구간으로 클립 ${res.clips ?? 0}개 만드는 중 (전환 구간 다듬음 ${res.trimmed ?? 0}개)`);
      await loadJobs();
    } catch (err) {
      const text = failMessage(err, 'FHL 구간으로 클립을 만들지 못했습니다', { '작업 ID': job.id });
      if (!force && /이미 만든 클립/.test(text)
          && window.confirm(`${text}\n\n지금 클립을 FHL 구간으로 다시 만들까요? (지금 클립의 액션은 다시 입력해야 합니다)`)) {
        await produceFromFhl(job, true);
        return;
      }
      setPollMsg(text);
    } finally {
      setFhlBusy(false);
    }
  };


  // 사전 작업 원본 삭제 — 보관비 정리. 클립·데이터는 그대로, 재제작만 불가.
  const deleteSource = async (job: FpJob) => {
    const ok = window.confirm(
      '원본 영상을 삭제할까요?\n클립·FPA 데이터는 유지되지만, 원본 재생과 클립 재제작은 불가능해집니다.',
    );
    if (!ok) return;
    try {
      await apiJson(`/highlight/fineplay-jobs/${job.id}/delete-source`, { method: 'POST' });
      setPollMsg(`원본 삭제 완료 — ${job.id}`);
      await loadJobs();
    } catch (err) {
      setPollMsg(failMessage(err, '원본 영상을 삭제하지 못했습니다', { '작업 ID': job.id }));
    }
  };

  // 사전 작업 통째로 삭제 — 잘못 만든 것을 되돌린다. **사전 작업에만 있는 버튼**이고,
  // 서버도 standalone 이 아니면 409 로 막는다(클레임 잡은 FinePlay 가 만든 것이라
  // 우리가 지우면 저쪽 신청이 짝을 잃는다).
  //
  // 목록에서만 빼려는 것이면 아카이브가 맞다 — 그쪽은 데이터가 남는다.
  const deleteStandaloneJob = async (job: FpJob, force = false) => {
    const name = job.job_metadata?.display_name || job.id;
    if (!window.confirm(
      `사전 작업 "${name}" 을 통째로 지울까요?\n\n`
      + '클립·태깅 데이터·매치·원본 영상이 모두 사라집니다. 되돌릴 수 없습니다.\n'
      + "목록에서만 빼려면 '보관' 을 쓰세요.",
    )) return;
    try {
      const res = await apiJson<{ clips: number; match_deleted: boolean; s3_removed: number; s3_failed: number }>(
        `/highlight/fineplay-jobs/${job.id}${force ? '?force=true' : ''}`,
        { method: 'DELETE' },
      );
      setPollMsg(
        `삭제 완료 — ${job.id} (클립 ${res.clips}개`
        + `${res.match_deleted ? ', 매치 삭제' : ''}`
        + `, S3 ${res.s3_removed}개 삭제${res.s3_failed ? ` · ${res.s3_failed}개 실패` : ''})`,
      );
      await loadJobs();
    } catch (err) {
      // 신청이 연결돼 있으면 서버가 409 로 막는다 — 한 번 더 물어보고 강행할 수 있게.
      // 번역된 message 가 아니라 서버 원문(detail)으로 판정한다.
      const detail = errorDetail(err);
      if (!force && detail.includes('신청이 연결')) {
        warnRaw('사전 작업 삭제 — 신청 연결됨', err instanceof FpcError ? err : { detail });
        const sides = detail.match(/\(([^)]*)\)/)?.[1]?.toUpperCase();
        if (window.confirm(`신청이 연결돼 있습니다${sides ? ` (${sides})` : ''}.\n\n그래도 삭제할까요? 앱에 짝 없는 신청이 남을 수 있습니다.`)) {
          await deleteStandaloneJob(job, true);
          return;
        }
      }
      setPollMsg(failMessage(err, '삭제하지 못했습니다', { '작업 ID': job.id }));
    }
  };

  // 잡을 보관함으로 보낸다 — 이 목록과 '클립 검수·전송' 양쪽에서 빠진다(데이터는 그대로).
  // 서버는 '작업 완료' 표시가 있어야 보관한다. 아직 완료가 아니면 여기서 한 번 묻고, 확인하면
  // 완료 표시 → 보관을 이어서 한다(12-11 승준). FPA 가 덜 찍혔으면 서버가 409 로 알려 주므로
  // 그 현황도 같은 확인창에 붙인다.
  const archiveJob = async (job: FpJob) => {
    try {
      const info = readiness[job.id];
      if (!info?.work_done) {
        const fpa = info?.needs_fpa ? `\nFPA 분석: ${info.clips_with_actions}/${info.clip_count} 클립` : '';
        if (!window.confirm(`아직 작업 완료로 표시되지 않은 작업입니다.${fpa}\n\n작업 완료로 표시하고 보관할까요?`)) {
          setPollMsg('보관을 취소했습니다.');
          return;
        }
        const markDone = (force: boolean) => apiJson(`/highlight/fineplay-jobs/${job.id}/work-done`, {
          method: 'POST',
          body: JSON.stringify({ done: true, force }),
        });
        try {
          await markDone(false);
        } catch (err) {
          // FPA 미완 경고 — 위에서 이미 확인을 받았으니 그대로 진행한다. 다른 오류는 그대로 띄운다.
          const detail = errorDetail(err);
          if (!detail.includes('FPA 데이터가')) throw err;
          warnRaw('보관 전 FPA 확인', err instanceof FpcError ? err : { detail });
          await markDone(true);
        }
      }
      await apiJson(`/highlight/fineplay-jobs/${job.id}/archive`, {
        method: 'POST',
        body: JSON.stringify({ archived: true }),
      });
      setPollMsg(`보관 완료 — ${job.id}. 클립 검수·전송 목록에서도 빠지고 '보관함' 탭으로 이동합니다.`);
      await loadJobs();
    } catch (err) {
      setPollMsg(failMessage(err, '보관하지 못했습니다', { '작업 ID': job.id }));
    }
  };

  // 경기기록지(xlsx)에서 라인업 채우기 — 신청이 없는 사전 작업은 라인업이 비어 있어
  // 태깅 등번호 검증이 돌지 않는다. 기록지 시트 하나가 경기 하나에 대응한다.
  type SheetRow = {
    sheet: string; matchNo?: string; usable?: boolean; error?: string;
    home?: { team: string; count: number }; away?: { team: string; count: number };
  };
  const [sheetFile, setSheetFile] = useState<File | null>(null);
  const [sheetRows, setSheetRows] = useState<SheetRow[]>([]);
  const [sheetSwap, setSheetSwap] = useState(false);
  const [sheetBusy, setSheetBusy] = useState(false);
  const [sheetMsg, setSheetMsg] = useState('');

  // sheet 를 비워 보내면 저장 없이 목록만 온다 — 어느 경기인지 고르게 하려고.
  const postSheet = async (job: FpJob, file: File, sheet: string) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('sheet', sheet);
    fd.append('swap', String(sheetSwap));
    const res = await fetch(
      `${API_BASE}/highlight/fineplay-jobs/${job.id}/lineup/from-record-sheet`,
      { method: 'POST', body: fd, credentials: 'include' },
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw errorFromBody(res.status, JSON.stringify(data ?? {}), { fallback: '기록지를 읽지 못했습니다. 다시 시도해 주세요.' });
    return data as { applied: boolean; sheets: SheetRow[]; sides?: Record<string, { team: string; count: number }> };
  };

  const loadSheets = async (job: FpJob, file: File) => {
    setSheetBusy(true); setSheetMsg(''); setSheetRows([]);
    try {
      const data = await postSheet(job, file, '');
      setSheetFile(file);
      setSheetRows(data.sheets || []);
      setSheetMsg(`시트 ${data.sheets?.length ?? 0}개 — 이 경기에 해당하는 시트를 고르세요.`);
    } catch (err) {
      setSheetMsg(failMessage(err, '기록지를 읽지 못했습니다', { '작업 ID': job.id }));
    } finally { setSheetBusy(false); }
  };

  const applySheet = async (job: FpJob, sheet: string) => {
    if (!sheetFile) return;
    setSheetBusy(true); setSheetMsg('');
    try {
      const data = await postSheet(job, sheetFile, sheet);
      const parts = Object.entries(data.sides || {})
        .map(([s, v]) => `${s === 'home' ? '홈' : '어웨이'} ${v.team} ${v.count}명`);
      setSheetMsg(`${sheet} 적용 완료 — ${parts.join(' · ')}`);
      await loadJobs();
    } catch (err) {
      setSheetMsg(failMessage(err, '기록지를 적용하지 못했습니다', { '작업 ID': job.id, '시트': sheet }));
    } finally { setSheetBusy(false); }
  };

  // 사전 작업 신청 연결 — 사이드별(홈/어웨이)로 FinePlay 신청을 붙인다.
  const [linkJobId, setLinkJobId] = useState<string | null>(null);
  const [linkSide, setLinkSide] = useState<'home' | 'away'>('home');
  const [linkRid, setLinkRid] = useState('');
  const [linkTeamId, setLinkTeamId] = useState('');
  const [linkTeamName, setLinkTeamName] = useState('');
  const [linkManual, setLinkManual] = useState(false);
  // 수동 연결의 산출 지시 — claim 이 되면 매니페스트 옵션이 이겨서 이 값은 무시된다.
  // 끄면 그 사이드는 하이라이트만(채점·씬모션 미전송) 나간다.
  const [linkXfp, setLinkXfp] = useState(true);
  const [linkBusy, setLinkBusy] = useState(false);
  const [linkMsg, setLinkMsg] = useState('');

  const saveLink = async (job: FpJob) => {
    if (!linkRid.trim()) {
      setLinkMsg('신청 번호를 입력하세요.');
      return;
    }
    setLinkBusy(true);
    setLinkMsg('');
    try {
      await apiJson(`/highlight/fineplay-jobs/${job.id}/links/${linkSide}`, {
        method: 'PUT',
        body: JSON.stringify({
          analysisRequestId: linkRid.trim(),
          teamId: linkTeamId.trim(),
          teamName: linkTeamName.trim(),
          manual: linkManual,
          options: linkXfp
            ? [{ optionType: 'BASIC_HIGHLIGHT', selected: true }, { optionType: 'XFP_SINGLE', selected: true }]
            : [{ optionType: 'BASIC_HIGHLIGHT', selected: true }],
        }),
      });
      setLinkMsg(`${linkSide === 'home' ? '홈' : '어웨이'} 연결 완료`);
      setLinkRid('');
      setLinkTeamId('');
      setLinkTeamName('');
      await loadJobs();
    } catch (err) {
      setLinkMsg(failMessage(err, '신청을 연결하지 못했습니다', { '작업 ID': job.id, '팀': linkSide.toUpperCase() }));
    } finally {
      setLinkBusy(false);
    }
  };

  const removeLink = async (job: FpJob, side: 'home' | 'away') => {
    try {
      await apiJson(`/highlight/fineplay-jobs/${job.id}/links/${side}`, { method: 'DELETE' });
      await loadJobs();
    } catch (err) {
      setLinkMsg(failMessage(err, '연결을 해제하지 못했습니다', { '작업 ID': job.id, '팀': side.toUpperCase() }));
    }
  };

  // FPA 매치의 저장 로그를 읽어 씬 개수·팀 라벨을 채운다. name 이 없으면 라벨로 대체.
  const applyFpaMatch = async (matchId: string, name?: string) => {
    setFpaMatchId(matchId);
    setFpaMsg('');
    setFpaSceneCount(null);
    try {
      const saved = await apiJson<{ rows: { SceneIndex?: string }[]; teamid_h: string; teamid_a: string }>(
        `/fpa/matches/${matchId}/logs`,
      );
      const sceneIndexes = new Set(
        (saved.rows || []).map((r) => (r.SceneIndex || '').trim()).filter(Boolean),
      );
      setFpaSceneCount(sceneIndexes.size);
      const home = saved.teamid_h?.trim();
      const away = saved.teamid_a?.trim();
      setFpaTeams({ home: home || 'Home', away: away || 'Away' });
      setFpaMatchName(name || (home && away ? `${home} vs ${away}` : matchId.slice(0, 8)));
      if (!sceneIndexes.size) setFpaMsg('이 매치에는 저장된 dual 씬이 없습니다.');
    } catch (err) {
      setFpaMsg(failMessage(err, 'FPA 기록을 불러오지 못했습니다', { '경기 ID': matchId }));
    }
  };

  const clearFpaLink = () => {
    setFpaMatchId('');
    setFpaMatchName('');
    setFpaSceneCount(null);
    setFpaMsg('');
  };

  const openFpaPicker = async () => {
    setFpaPickerOpen(true);
    try {
      const rows = await apiJson<FpaMatch[]>('/matches');
      // FPA 로거로 저장된 매치를 앞에, 나머지는 뒤에 (다른 클래스로 만든 매치도 선택 가능).
      const sorted = [...rows].sort((a, b) =>
        Number(b.competition_class === 'FPA') - Number(a.competition_class === 'FPA'));
      setFpaMatches(sorted);
    } catch (err) {
      setFpaMsg(failMessage(err, '경기 목록을 불러오지 못했습니다'));
    }
  };

  // ── 태깅 임시저장(2026-12-15) ─────────────────────────────────────────
  // 01:47 사고: 로그인 확인 한 번 실패로 화면이 내려가며 '클립 생성' 전 태그 22개가 사라졌다.
  // 태그·점수판이 바뀌면 이 브라우저에 바로, 서버에는 1.5초 모아서 저장한다(lib/tagDraft).
  // 작업을 열면 이미 만든 클립을 깐 뒤 둘 중 나중 저장본을 불러온다.
  type DraftView = { draft: TagDraft<Tag, Scoreboard> | null; revision: number; updatedAt?: string | null; updatedBy?: { id?: string | null; name?: string | null } | null };
  const selectedIdRef = useRef<string | null>(null);
  /** 이 작업의 저장본을 다 불러온 뒤에만 저장한다 — 여는 중의 빈 목록으로 저장본을 덮지 않게. */
  const draftReadyRef = useRef<string | null>(null);
  const draftRevisionRef = useRef(0);
  const lastDraftSigRef = useRef('');
  const draftRetryRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [draftNote, setDraftNote] = useState('');
  const [draftError, setDraftError] = useState('');
  const [draftSavedAt, setDraftSavedAt] = useState<Date | null>(null);
  /** 다른 창·사람이 먼저 저장했다(409) — 고를 때까지 서버 저장을 멈춘다. */
  const [draftConflict, setDraftConflict] = useState<DraftView | null>(null);
  /** 저장 뒤 클립이 만들어져 자동으로 안 깐 저장본 — 사람이 보고 불러올 수 있다. */
  const [staleDraft, setStaleDraft] = useState<TagDraft<Tag, Scoreboard> | null>(null);

  const draftWhen = (iso?: string | null) => {
    const d = iso ? new Date(iso) : null;
    return d && !Number.isNaN(d.getTime())
      ? d.toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })
      : '';
  };

  function applyDraft(draft: TagDraft<Tag, Scoreboard>, videos: SourceVideo[], replaceUnlocked: boolean) {
    const restored = remapDraftTags(draft.tags, videos);
    setTags((prev) => mergeDraftTags(replaceUnlocked ? prev.filter((t) => t.locked) : prev, restored));
    if (draft.scoreboard && typeof draft.scoreboard === 'object') {
      setScoreboard((prev) => ({ ...prev, ...draft.scoreboard }));
    }
  }

  /** 이미 만든 클립을 깐 다음에 부른다. 실패해도 태깅은 막지 않는다. */
  async function restoreDraft(jobId: string, videos: SourceVideo[], lockedKeys: string[]) {
    let view: DraftView = { draft: null, revision: 0 };
    let serverFailed = false;
    try {
      view = await apiJson<DraftView>(`/highlight/fineplay-jobs/${jobId}/tag-draft`);
    } catch {
      serverFailed = true;
    }
    if (selectedIdRef.current !== jobId) return; // 그새 다른 작업을 열었다
    const local = readLocalDraft(localStorage, jobId) as TagDraft<Tag, Scoreboard> | null;
    const pick = newerDraft(view.draft, local) as TagDraft<Tag, Scoreboard> | null;
    draftRevisionRef.current = view.revision || 0;
    const decision = restoreDecision(pick, lockedKeys);
    if (pick && decision === 'restore') {
      applyDraft(pick, videos, false);
      const by = pick === view.draft && view.updatedBy?.name ? ` · ${view.updatedBy.name}` : '';
      setDraftNote(`임시저장한 태그 ${pick.tags.length}개를 불러왔습니다 (${draftWhen(pick.savedAt)}${by}).`);
    } else if (pick && decision === 'stale') {
      setStaleDraft(pick);
    }
    if (serverFailed) setDraftError('서버 임시저장을 확인하지 못했습니다. 이 브라우저에는 계속 저장합니다.');
    // 브라우저 것이 더 새것이면(서버 저장이 끊겼던 동안) 비워 둬서 곧 서버로 다시 올린다.
    lastDraftSigRef.current = pick && decision === 'restore' && pick === view.draft ? draftSignature(pick) : '';
    draftReadyRef.current = jobId;
  }

  async function saveDraftToServer(jobId: string, draft: TagDraft<Tag, Scoreboard>, sig: string, force = false) {
    if (draftRetryRef.current) { clearTimeout(draftRetryRef.current); draftRetryRef.current = null; }
    try {
      const res = await apiFetch(`/highlight/fineplay-jobs/${jobId}/tag-draft`, {
        method: 'PUT',
        body: JSON.stringify({ draft, baseRevision: draftRevisionRef.current, ...(force ? { force: true } : {}) }),
      });
      if (selectedIdRef.current !== jobId) return;
      if (res.status === 409) {
        const body = await res.json().catch(() => null);
        setDraftConflict((body?.detail as DraftView) || { draft: null, revision: 0 });
        return;
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const view = await res.json() as DraftView;
      draftRevisionRef.current = view.revision;
      lastDraftSigRef.current = sig;
      setDraftSavedAt(new Date());
      setDraftError('');
      setDraftConflict(null);
    } catch {
      if (selectedIdRef.current !== jobId) return;
      setDraftError('서버 임시저장이 잠깐 안 됐습니다. 이 브라우저에는 저장돼 있고, 10초 뒤 다시 저장합니다.');
      draftRetryRef.current = setTimeout(() => {
        if (selectedIdRef.current === jobId && draftReadyRef.current === jobId) void saveDraftToServer(jobId, draft, sig, force);
      }, 10000);
    }
  }

  /** 클립 생성이 끝나 태그가 클립이 됐다 — 저장본을 지운다. 못 지워도 baseClipKeys 가 달라 다시 깔리지 않는다. */
  async function discardDraft(jobId: string) {
    draftReadyRef.current = null;
    if (draftRetryRef.current) { clearTimeout(draftRetryRef.current); draftRetryRef.current = null; }
    clearLocalDraft(localStorage, jobId);
    lastDraftSigRef.current = '';
    draftRevisionRef.current = 0;
    setDraftNote('');
    setDraftSavedAt(null);
    setStaleDraft(null);
    try { await apiFetch(`/highlight/fineplay-jobs/${jobId}/tag-draft`, { method: 'DELETE' }); } catch { /* 위 설명 */ }
  }

  // 바뀔 때마다 이 브라우저에 바로, 서버에는 1.5초 모아서. 생성 중·충돌 중에는 서버에 안 보낸다.
  useEffect(() => {
    const jobId = selected?.id;
    if (!jobId || draftReadyRef.current !== jobId || producing) return;
    const draft = buildDraft(tags, scoreboard);
    const sig = draftSignature(draft);
    if (sig === lastDraftSigRef.current) return;
    // 아직 아무것도 저장 안 했고 새 태그도 없으면 저장본을 만들지 않는다(연 작업마다 빈 줄이 생기지 않게).
    if (!draft.tags.length && !lastDraftSigRef.current) return;
    writeLocalDraft(localStorage, jobId, draft);
    if (draftConflict) return;
    const timer = setTimeout(() => { void saveDraftToServer(jobId, draft, sig); }, 1500);
    return () => clearTimeout(timer);
    // saveDraftToServer 는 ref 만 읽어 의존성에 넣지 않는다.
  }, [tags, scoreboard, selected?.id, producing, draftConflict]);

  /** 임시저장 상태 한 줄 + 충돌·지난 저장본 고르기. 태깅 버튼 아래에 둔다. */
  const renderDraftStatus = () => {
    if (!selected) return null;
    const muted = { fontSize: 12, color: 'var(--muted, #999)' } as const;
    return (
      <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4 }}>
        {draftConflict ? (
          <div style={{ ...muted, color: '#f59e0b', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>
              다른 창{draftConflict.updatedBy?.name ? `(${draftConflict.updatedBy.name})` : ''}에서 이 작업 태그를 먼저 저장했습니다
              {draftConflict.updatedAt ? ` (${draftWhen(draftConflict.updatedAt)})` : ''}. 서버 저장을 멈췄습니다.
            </span>
            <button style={smallBtn} onClick={() => {
              const other = draftConflict.draft;
              draftRevisionRef.current = draftConflict.revision;
              setDraftConflict(null);
              if (other) {
                applyDraft(other, sourceVideos, true);
                lastDraftSigRef.current = draftSignature(other);
                setDraftNote(`그 창의 태그 ${other.tags.length}개로 바꿨습니다.`);
              }
            }}>그 창 것으로 바꾸기</button>
            <button style={smallBtn} onClick={() => {
              const draft = buildDraft(tags, scoreboard);
              void saveDraftToServer(selected.id, draft, draftSignature(draft), true);
            }}>지금 화면 것으로 덮어쓰기</button>
          </div>
        ) : null}
        {staleDraft ? (
          <div style={{ ...muted, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span>
              {draftWhen(staleDraft.savedAt)} 임시저장(태그 {staleDraft.tags.length}개)이 있지만, 그 뒤 클립이 만들어져 자동으로 불러오지 않았습니다.
            </span>
            <button style={smallBtn} onClick={() => {
              applyDraft(staleDraft, sourceVideos, false);
              setDraftNote(`지난 임시저장 태그 ${staleDraft.tags.length}개를 더했습니다. 이미 만든 클립과 겹치는지 확인하세요.`);
              setStaleDraft(null);
            }}>그래도 불러오기</button>
            <button style={smallBtn} onClick={() => setStaleDraft(null)}>닫기</button>
          </div>
        ) : null}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <button
            style={smallBtn}
            title="태그는 바뀔 때마다 자동으로 저장됩니다. 지금 바로 저장하려면 누르세요."
            disabled={draftReadyRef.current !== selected.id || producing}
            onClick={() => {
              const draft = buildDraft(tags, scoreboard);
              writeLocalDraft(localStorage, selected.id, draft);
              void saveDraftToServer(selected.id, draft, draftSignature(draft));
            }}
          >임시저장</button>
          <span style={draftError ? { ...muted, color: '#f59e0b' } : muted}>
            {draftError
              || (draftSavedAt
                ? `자동 저장 켜짐 · 마지막 저장 ${draftSavedAt.toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`
                : '자동 저장 켜짐 · 태그를 찍으면 바로 저장됩니다')}
          </span>
        </div>
        {draftNote ? <span style={muted}>{draftNote}</span> : null}
      </div>
    );
  };

  /** 이미 만든 클립을 잠긴 태그로 깐다. 클립이 하나라도 있으면 클립 추가 모드로 연다. */
  const loadExistingClips = async (jobId: string, videos: SourceVideo[]) => {
    try {
      const res = await apiJson<ExistingClips>(`/highlight/fineplay-jobs/${jobId}/existing-clips`);
      setExisting(res);
      if (!res.clips.length) {
        await restoreDraft(jobId, videos, []);
        return;
      }
      const idxOf = (vid?: string | null) => Math.max(0, videos.findIndex((v) => v.videoId === vid));
      const locked: Tag[] = res.clips.map((c) => {
        const videoIdx = idxOf(c.sourceVideoId);
        return {
          id: `locked-${c.key}`,
          t: c.start + (c.end - c.start) * 0.8,
          team: c.team === 'away' ? 'away' : 'home',
          goal: c.isGoal || undefined,
          videoIdx,
          videoId: c.sourceVideoId || videos[videoIdx]?.videoId,
          locked: true,
          clipKey: c.key,
          fixedStart: c.start,
          fixedEnd: c.end,
          actionCount: c.actionCount,
          lockedScoreAfter: c.scoreAfter || undefined,
        };
      });
      setTags(locked.sort((a, b) => (a.videoIdx - b.videoIdx) || (a.t - b.t)));
      setAppendMode(true);
      await loadPeriods(jobId);
      await restoreDraft(jobId, videos, lockedClipKeys(locked));
    } catch (err) {
      // 못 불러오면 잠그지 못한다 — 그 상태로 일반 생성을 누르면 기존 액션이 지워지므로 막는다.
      setExistingError(errorMessage(err, '이미 만든 클립을 불러오지 못했습니다. 새로고침 후 다시 열어 주세요.', { fixed: true, context: { '작업 ID': jobId } }));
      // 생성은 막혀도 태깅은 할 수 있다 — 임시저장은 계속 돌린다(이미 만든 클립을 모르니 지난 저장본은 손으로 불러오게 된다).
      if (selectedIdRef.current === jobId && draftReadyRef.current !== jobId) await restoreDraft(jobId, videos, []);
    }
  };

  /** 지운 클립 구간을 새 태그로 다시 넣는다 — 새 키를 받는다(옛 번호는 다시 쓰지 않는다). */
  const readdDeleted = (seg: DeletedSegment) => {
    const videoIdx = Math.max(0, sourceVideos.findIndex((v) => v.videoId === seg.sourceVideoId));
    const video = sourceVideos[videoIdx];
    const cap = video?.durationSeconds || seg.end;
    const fit = fitTagRange(seg.start, seg.end, { srcStart: 0, srcEnd: Math.max(cap, seg.end) });
    if (!fit) return;
    const tag: Tag = {
      id: `readd-${seg.formerKey || seg.start}-${Date.now()}`,
      t: fit.t, padBefore: fit.before, padAfter: fit.after,
      team: seg.team === 'away' ? 'away' : 'home',
      goal: seg.isGoal || undefined,
      videoIdx, videoId: seg.sourceVideoId || video?.videoId,
      clampEnd: video?.durationSeconds || undefined,
    };
    setTags((prev) => [...prev, tag].sort((a, b) => (a.videoIdx - b.videoIdx) || (a.t - b.t)));
  };

  /** 처음부터 다시 태깅 — 잠긴 태그를 풀어 고칠 수 있게 하고 일반 생성으로 돌아간다.
   *  일반 생성은 클립 전체를 다시 만든다(번호 재부여·액션 삭제) — 예전 동작 그대로다. */
  const leaveAppendMode = () => {
    const ok = window.confirm(
      '잠긴 클립을 풀어 처음부터 다시 만듭니다.\n'
      + '이 상태로 생성하면 클립 번호가 다시 매겨지고 찍어 둔 액션(씬모션)이 모두 지워집니다. 계속할까요?');
    if (!ok) return;
    setAppendMode(false);
    setTags((prev) => prev.map((t) => {
      if (!t.locked) return t;
      const start = t.fixedStart ?? t.t;
      const end = t.fixedEnd ?? t.t;
      return {
        id: t.id, t: t.t, team: t.team, goal: t.goal,
        padBefore: Math.max(0, t.t - start), padAfter: Math.max(0, end - t.t),
        videoIdx: t.videoIdx, videoId: t.videoId,
        clampEnd: sourceVideos[t.videoIdx]?.durationSeconds || undefined,
        // 구간 카드는 따라간다 — 다시 만들 때 새 번호에 다시 붙는다.
        period: t.period,
      };
    }));
  };

  const selectJob = async (job: FpJob) => {
    selectedIdRef.current = job.id;
    draftReadyRef.current = null;
    draftRevisionRef.current = 0;
    lastDraftSigRef.current = '';
    if (draftRetryRef.current) { clearTimeout(draftRetryRef.current); draftRetryRef.current = null; }
    setDraftNote('');
    setDraftError('');
    setDraftSavedAt(null);
    setDraftConflict(null);
    setStaleDraft(null);
    setSelected(job);
    setSourceVideos([]);
    setActiveVideoIdx(0);
    setSourceError('');
    setTags([]);
    setExisting(null);
    setAppendMode(false);
    setExistingError('');
    setPeriodEdit(null);
    setPeriodMsg('');
    setPeriodWarnings([]);
    setDuration(0);
    setCurrent(0);
    setPlaying(false);
    setProduceMsg('');
    setProduceError('');
    setProducedLink(null);
    setFpaPickerOpen(false);
    setMemberFill(null);
    // 라인업이 11명보다 적으면 '팀원 N' 으로 채운다 — 서버(잡 라인업)에 저장돼 모든 클립·작업자에게 같은
    // 등번호로 보인다. 이미 찼으면 서버가 아무것도 안 바꾼다. 실패해도 태깅은 그대로 한다.
    if (job.job_metadata?.manifest?.team) {
      void apiJson<MemberFillResult>(`/highlight/fineplay-jobs/${job.id}/lineup/fill-members`, { method: 'POST' })
        .then((res) => setMemberFill({ jobId: job.id, ...res }))
        .catch(() => setMemberFill(null));
    }
    const link = job.job_metadata?.fpa_link;
    if (link?.match_id) {
      setFpaOurSide(link.our_side === 'away' ? 'away' : 'home');
      void applyFpaMatch(link.match_id);
    } else {
      clearFpaLink();
      setFpaOurSide('home');
    }
    try {
      const res = await apiJson<{
        url: string | null; videoId?: string; videos?: SourceVideo[];
        maxHeight?: number; heightChoices?: number[];
        cookieHealth?: string | null; potHealth?: string | null;
      }>(
        `/highlight/fineplay-jobs/${job.id}/source-url`,
      );
      const videos = res.videos?.length ? res.videos : [{ videoId: res.videoId, url: res.url }];
      setSourceVideos(videos);
      void loadExistingClips(job.id, videos);
      if (res.maxHeight) setYtMaxHeight(res.maxHeight);
      if (res.heightChoices?.length) setYtHeightChoices(res.heightChoices);
      setYtCookieHealth(res.cookieHealth || '');
      setYtPotHealth(res.potHealth || '');
    } catch (err) {
      setSourceError(errorMessage(err, '원본 영상을 불러오지 못했습니다. 새로고침 후 다시 열어 주세요.', { fixed: true, context: { '작업 ID': job.id } }));
    }
  };

  // 유튜브를 받는 동안에는 5초마다 다시 물어본다. 다 받으면 url 이 채워지고 멈춘다.
  // (풀경기는 수 분 걸린다 — 담당자가 화면을 띄워 두면 알아서 재생 가능해진다.)
  useEffect(() => {
    // 받는 중일 때만 다시 물어본다. 시작도 안 한 건 물어봐야 달라질 게 없다.
    if (!selected || !pendingFetch || pendingFetch.fetch?.status === 'idle') return;
    const timer = setInterval(async () => {
      try {
        const res = await apiJson<{ videos?: SourceVideo[] }>(
          `/highlight/fineplay-jobs/${selected.id}/source-url`,
        );
        if (res.videos?.length) setSourceVideos(res.videos);
      } catch {
        /* 잠깐 실패해도 다음 차례에 다시 본다 */
      }
    }, 5000);
    return () => clearInterval(timer);
  }, [selected, pendingFetch]);

  /** 유튜브 취득을 (다시) 시킨다.
   *
   *  force 면 **이미 받아 둔 것까지 지우고** 다시 받는다. 화질을 바꾼 뒤 예전에 받아
   *  둔 영상에 그걸 적용하려면 이 길뿐이다 — 파일이 있으면 건너뛰는 구조라 지우지
   *  않으면 영영 그대로다. */
  const retryYoutubeFetch = async (force = false) => {
    if (!selected) return;
    if (force && !window.confirm(
      `받아 둔 영상을 지우고 ${ytMaxHeight}p 기준으로 다시 받습니다.\n\n`
      + '원본에 그 화질이 없으면 있는 것 중 가장 좋은 것을 받습니다.\n'
      + '받는 시간과 용량이 늘 수 있습니다. 계속할까요?')) return;
    setSourceError('');
    try {
      const qs = new URLSearchParams({ max_height: String(ytMaxHeight) });
      if (force) qs.set('force', 'true');
      await apiJson(
        `/highlight/fineplay-jobs/${selected.id}/fetch-youtube?${qs}`,
        { method: 'POST' },
      );
      setSourceVideos((prev) => prev.map((v) => (
        // force 면 이미 받아 둔 것도 다시 받으므로 전부 '받는 중' 으로 돌린다.
        v.source === 'YOUTUBE' && (force || !v.url)
          ? { ...v, url: force ? '' : v.url, fetch: { status: 'downloading', percent: 0 } }
          : v
      )));
    } catch (err) {
      setSourceError(failMessage(err, '원본을 다시 받지 못했습니다', { '작업 ID': selected.id }));
    }
  };

  // 영상 탭 전환 — 태그는 유지되고, 새로 찍는 태그만 이 영상에 귀속된다.
  const switchVideo = (idx: number, seekT?: number) => {
    if (idx === activeVideoIdx) {
      if (seekT !== undefined) seekTo(seekT);
      return;
    }
    pendingSeekRef.current = seekT ?? null;
    setActiveVideoIdx(idx);
    setDuration(sourceVideos[idx]?.durationSeconds || 0);
    setCurrent(seekT ?? 0);
    setPlaying(false);
  };

  const togglePlay = useCallback(() => {
    const v = videoRef.current;
    if (!v) return;
    if (v.paused) { void v.play(); } else { v.pause(); }
  }, []);

  const seekTo = useCallback((t: number) => {
    const v = videoRef.current;
    if (!v) return;
    v.currentTime = Math.max(0, Math.min(v.duration || t, t));
  }, []);

  // 이 시각에 닿으면 자동으로 멈춘다. 클립 미리보기 중에만 값이 들어간다.
  const stopAtRef = useRef<number | null>(null);
  // 미리보기가 스스로 건 seek 인지 구분한다. 이게 없으면 미리보기 시작 시의 seek 이
  // 자기 자신의 정지 예약을 지워버린다.
  const autoSeekRef = useRef(false);

  // 태그 하나가 실제로 잘려나갈 구간. produce 로 보내는 계산과 반드시 같아야 해서
  // 여기 한 곳에서만 만든다 — 미리보기와 결과물이 어긋나면 태거가 헛것을 보게 된다.
  // 구간 칸을 고치는 동안의 입력값. 글자마다 반영하면 태그가 재정렬돼 줄이 튄다.
  const [rangeDraft, setRangeDraft] = useState<{ key: string; text: string } | null>(null);
  // 눌러서 재생한 태그. 영상으로 시선을 옮겼다가 목록으로 돌아오면 무엇을 눌렀는지
  // 기억이 안 나서, 그 줄을 표시해 둔다.
  //
  // **재생이 끝나도 지우지 않는다.** 끝나는 순간 표시가 사라지면 정작 목록을 볼 때는
  // 없다. 사용자가 직접 스크럽해 그 구간을 벗어날 때만 지운다.
  const [previewTagId, setPreviewTagId] = useState<string | null>(null);

  const clipRangeOf = useCallback((tag: Tag) => {
    if (tag.locked && tag.fixedStart !== undefined && tag.fixedEnd !== undefined) {
      return { start: tag.fixedStart, end: tag.fixedEnd };
    }
    const before = tag.padBefore ?? padBefore;
    const after = tag.padAfter ?? padAfter;
    const cap = tag.clampEnd || (tag.videoIdx === activeVideoIdx ? duration : 0);
    return {
      start: Math.max(0, tag.t - before),
      end: Math.min(cap || tag.t + after, tag.t + after),
    };
  }, [padBefore, padAfter, activeVideoIdx, duration]);

  /** 클립 구간을 직접 옮긴다 — 앞/뒤를 거치지 않고 시작·끝을 그대로 받는다.
   *  태깅 시점은 구간의 **80% 자리**로 따라 움직인다(lib/tagRange 참조).
   */
  const setTagRange = (id: string, rawStart: number, rawEnd: number) => {
    setTags((prev) => {
      const tag = prev.find((x) => x.id === id);
      if (!tag || tag.locked) return prev;
      // 구간은 그 태그가 속한 원본 영상 안을 벗어날 수 없다.
      const cap = tag.clampEnd || (tag.videoIdx === activeVideoIdx ? duration : 0);
      const fit = fitTagRange(
        rawStart, rawEnd,
        { srcStart: 0, srcEnd: cap || Math.max(rawEnd, tag.t + (tag.padAfter ?? padAfter)) },
      );
      if (!fit) return prev;
      const next = prev.map((x) => (
        x.id === id ? { ...x, t: fit.t, padBefore: fit.before, padAfter: fit.after } : x
      ));
      next.sort((a, b) => (a.videoIdx - b.videoIdx) || (a.t - b.t));
      return next;
    });
  };

  /** 구간 칸 확정. 못 읽는 값이면 아무것도 바꾸지 않는다. */
  const commitRange = (tag: Tag, field: 'start' | 'end') => {
    const draft = rangeDraft;
    setRangeDraft(null);
    if (!draft || draft.key !== `${tag.id}:${field}`) return;
    const sec = parseClock(draft.text);
    if (sec === null) return;
    const { start, end } = clipRangeOf(tag);
    setTagRange(tag.id, field === 'start' ? sec : start, field === 'end' ? sec : end);
  };

  // 태그를 누르면 태그 시각이 아니라 "클립 시작"으로 가서 끝까지 재생하고 멈춘다.
  const previewClip = (tag: Tag) => {
    const { start, end } = clipRangeOf(tag);
    autoSeekRef.current = true;
    stopAtRef.current = end;
    setPreviewTagId(tag.id);
    switchVideo(tag.videoIdx ?? 0, start);
    const v = videoRef.current;
    if (!v) return;
    // 태그 목록은 영상 아래에 있다. 목록을 내려보다 눌렀을 때
    // 영상이 화면 밖이면 재생돼도 못 보니 같이 올려준다.
    v.scrollIntoView({ behavior: 'smooth', block: 'center' });
    if ((tag.videoIdx ?? 0) === activeVideoIdx) void v.play();
  };

  const addTag = useCallback((team: 'home' | 'away', opts?: { goal?: boolean; scoreOnly?: boolean }) => {
    const v = videoRef.current;
    if (!v || !sourceUrl) return;
    const t = v.currentTime;
    const tag: Tag = {
      id: `${Date.now()}-${Math.random()}`,
      t,
      team,
      goal: opts?.goal || opts?.scoreOnly || undefined,
      scoreOnly: opts?.scoreOnly || undefined,
      videoIdx: activeVideoIdx,
      videoId: sourceVideos[activeVideoIdx]?.videoId,
      clampEnd: v.duration || sourceVideos[activeVideoIdx]?.durationSeconds || undefined,
    };
    // 전역 순서 = (영상 순서, 시간) — 영상별 타임라인이 각자 0부터라 시간만으론 섞인다.
    setTags((prev) => [...prev, tag]
      .sort((a, b) => (a.videoIdx - b.videoIdx) || (a.t - b.t)));
  }, [sourceUrl, activeVideoIdx, sourceVideos]);

  // ── 구간 카드(H-2) ───────────────────────────────────────────────────
  // "이 클립 앞에 '후반전' 카드". 영상에 굽지 않고 결과 JSON periods 로만 보낸다 — FinePlay 앱이
  // 전체 하이라이트를 이어 볼 때 그 클립 앞에 카드를 보여 준다(클립 하나만 볼 땐 안 나온다).
  // 이미 만든 클립 앞 카드는 바로 서버(잡 메타)에 저장하고, 새 태그 앞 카드는 생성할 때 같이 저장된다.
  const [periodEdit, setPeriodEdit] = useState<{
    tagId: string; draft: PeriodCard; isNew: boolean; fromId?: string;
    /** 새 '카드만' 자리 — 저장할 때 이 시각에 만든다(닫으면 아무것도 안 남는다). */
    newAt?: { t: number; videoIdx: number; videoId?: string };
  } | null>(null);
  const [periodMsg, setPeriodMsg] = useState('');
  const [periodWarnings, setPeriodWarnings] = useState<string[]>([]);
  // FinePlay 매니페스트에 종목 칸이 아직 없다 — 들어오면 농구는 쿼터를 위에 둔다.
  const periodSport: 'FOOTBALL' | 'BASKETBALL' =
    String((selected?.job_metadata?.manifest as { sport?: string } | null | undefined)?.sport || '').toUpperCase() === 'BASKETBALL'
      ? 'BASKETBALL' : 'FOOTBALL';

  async function loadPeriods(jobId: string) {
    try {
      const res = await apiJson<{ periods: StoredPeriod[]; warnings?: string[] }>(`/highlight/fineplay-jobs/${jobId}/periods`);
      const byKey = new Map(res.periods.map((p) => [p.beforeClipKey, { kind: p.kind, label: p.label }]));
      setTags((prev) => prev.map((t) => (t.clipKey && byKey.has(t.clipKey) ? { ...t, period: byKey.get(t.clipKey) } : t)));
      setPeriodWarnings(res.warnings || []);
    } catch (err) {
      setPeriodMsg(errorMessage(err, '구간 카드를 불러오지 못했습니다.', { context: { '작업 ID': jobId } }));
    }
  }

  /** 카드를 붙이거나(card) 뺀다(null). 이미 만든 클립이 바뀌면 서버에 바로 저장한다. */
  const applyPeriod = async (changes: { tagId: string; card: PeriodCard | null }[]) => {
    const next = tags.map((t) => {
      const c = changes.find((x) => x.tagId === t.id);
      return c ? { ...t, period: c.card ? normalizePeriod(c.card) : null } : t;
    }).filter((t) => !(t.cardOnly && !t.period)); // 카드를 뺀 '카드만' 자리는 남길 게 없다
    setTags(next);
    const touchesLocked = changes.some((c) => next.find((t) => t.id === c.tagId)?.locked);
    if (!touchesLocked || !selected) {
      setPeriodMsg('새 클립 앞 카드는 클립을 만들 때 같이 저장됩니다.');
      return;
    }
    try {
      await apiJson(`/highlight/fineplay-jobs/${selected.id}/periods`, {
        method: 'PUT',
        body: JSON.stringify({ periods: storedFromTags(next) }),
      });
      setPeriodMsg('구간 카드를 저장했습니다. 다음 전송부터 들어갑니다.');
    } catch (err) {
      setPeriodMsg(errorMessage(err, '구간 카드를 저장하지 못했습니다.', { context: { '작업 ID': selected.id } }));
    }
  };

  const openPeriodEditor = (tag: Tag) => {
    const used = tags.map((t) => t.period?.kind).filter(Boolean) as PeriodCard['kind'][];
    setPeriodEdit({
      tagId: tag.id,
      draft: tag.period || { kind: nextPeriodKind(used, periodSport), label: '' },
      isNew: !tag.period,
    });
  };

  /** T — 지금 재생 위치에 카드를 둔다. 생성할 때 그 뒤 첫 클립 앞에 붙는다 — 클립을 아직 안 찍었어도 된다
   *  (2026-12-15 상준 요청, FHL 처럼). 다음 클립이 이미 만든(잠긴) 클립이면 예전처럼 그 클립에 바로 붙인다
   *  — 잠긴 클립 카드는 서버에 바로 저장해야 해서다. */
  const addPeriodAtPlayhead = () => {
    const now = videoRef.current?.currentTime ?? current;
    const used = tags.map((t) => t.period?.kind).filter(Boolean) as PeriodCard['kind'][];
    const next = tags.find((t) => isClipTag(t) && (
      t.videoIdx > activeVideoIdx
      || (t.videoIdx === activeVideoIdx && clipRangeOf(t).start >= now - 1)));
    if (next?.locked) {
      openPeriodEditor(next);
      return;
    }
    setPeriodEdit({
      tagId: '',
      draft: { kind: nextPeriodKind(used, periodSport), label: '' },
      isNew: true,
      newAt: { t: now, videoIdx: activeVideoIdx, videoId: sourceVideos[activeVideoIdx]?.videoId },
    });
  };

  /** 하이라이트 바 깃발(12-08 승준) — 지금 영상의 클립을 시작 순으로, 카드는 앞 클립 끝과 이 클립 시작 사이에 꽂는다. */
  const barClips = tags
    .filter((t) => isClipTag(t) && (t.videoIdx ?? 0) === activeVideoIdx)
    .map((t) => ({ tag: t, range: clipRangeOf(t) }))
    .sort((a, b) => a.range.start - b.range.start);
  const barPeriods = barClips.flatMap(({ tag, range }, i) => {
    if (!tag.period) return [];
    const prevEnd = i > 0 ? barClips[i - 1].range.end : range.start;
    const at = prevEnd < range.start ? (prevEnd + range.start) / 2 : range.start;
    return [{ id: tag.id, at, label: tag.period.label, title: `구간 카드 '${tag.period.label}' — 클립 ${i + 1} 앞 · 끌어서 다른 클립 사이로 옮기기 · 눌러서 고치기` }];
  }).concat(tags
    .filter((t) => t.cardOnly && t.period && (t.videoIdx ?? 0) === activeVideoIdx)
    .map((t) => ({ id: t.id, at: t.t, label: t.period!.label, title: `구간 카드 '${t.period!.label}' — 이 자리 뒤 첫 클립 앞에 나옵니다 · 끌어서 옮기기 · 눌러서 고치기` })));

  /** 깃발을 놓은 자리 뒤 첫 클립 앞으로 카드를 옮긴다. 그 클립에 이미 카드가 있으면 안 옮긴다(덮어쓰기 방지). */
  const movePeriodOnBar = (tagId: string, t: number) => {
    const from = tags.find((x) => x.id === tagId);
    if (!from?.period) return;
    if (from.cardOnly) {
      // 카드만 있는 자리는 놓은 시각으로 옮긴다(앞뒤 클립이 없어도 된다).
      setTags((prev) => prev.map((x) => (x.id === tagId ? { ...x, t: Math.max(0, t) } : x))
        .sort((a, b) => (a.videoIdx - b.videoIdx) || (a.t - b.t)));
      return;
    }
    const target = barClips.find(({ range }) => range.start >= t - 0.5)?.tag;
    if (!target) {
      setPeriodMsg('구간 카드는 클립 앞에만 둘 수 있어요 — 마지막 클립 뒤에는 못 둡니다.');
      return;
    }
    if (target.id === tagId) return;
    if (target.period) {
      setPeriodMsg(`그 클립 앞에는 이미 '${target.period.label}' 카드가 있어요. 먼저 빼거나 고치세요.`);
      return;
    }
    void applyPeriod([{ tagId, card: null }, { tagId: target.id, card: from.period }]);
  };

  /** 클립 줄 위에 끼는 카드 줄 — 앱에서 이 클립 앞에 나오는 화면. */
  const renderPeriodRow = (tag: Tag) => {
    if (!tag.period) return null;
    return (
      <div style={{
        display: 'flex', alignItems: 'center', gap: 8, fontSize: 13,
        padding: '5px 10px', borderRadius: 6,
        background: 'rgba(20,184,166,0.08)', border: '1px dashed rgba(20,184,166,0.6)',
      }}>
        <span style={{ ...badgeStyle, background: 'rgba(20,184,166,.18)', color: '#14B8A6' }}>구간 카드</span>
        <strong>{tag.period.label}</strong>
        <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
          {tag.cardOnly
            ? `${fmt(tag.t)} 자리 · 앱 전체 하이라이트에서 이 뒤 첫 클립 앞에 나옵니다`
            : '앱 전체 하이라이트에서 아래 클립 앞에 나옵니다'}
        </span>
        <button style={{ ...smallBtn, marginLeft: 'auto' }} onClick={() => openPeriodEditor(tag)}>미리보기·고치기</button>
        <button style={smallBtn} onClick={() => void applyPeriod([{ tagId: tag.id, card: null }])}>빼기</button>
      </div>
    );
  };

  /** 카드 고치기 창 — Figma 디자인 그대로 미리보기 + 문구 고르기/직접 입력 + 위치. */
  const renderPeriodEditor = () => {
    if (!periodEdit) return null;
    const { draft } = periodEdit;
    const preview = normalizePeriod(draft)?.label || '';
    const clipOptions = tags.map((t, i) => ({ t, i })).filter(({ t }) => isClipTag(t));
    const editing = tags.find((t) => t.id === (periodEdit.fromId ?? periodEdit.tagId));
    const target = tags.find((t) => t.id === periodEdit.tagId);
    const custom = draft.kind === 'CUSTOM';
    const save = () => {
      const card = normalizePeriod(draft);
      if (!card) return;
      if (periodEdit.newAt) {
        const at = periodEdit.newAt;
        setTags((prev) => [...prev, {
          id: `card-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          t: at.t, team: 'home' as const, videoIdx: at.videoIdx, videoId: at.videoId,
          cardOnly: true, period: card,
        }].sort((a, b) => (a.videoIdx - b.videoIdx) || (a.t - b.t)));
        setPeriodEdit(null);
        setPeriodMsg(`${fmt(at.t)} 자리에 '${card.label}' 카드를 넣었습니다. 이 뒤 첫 클립 앞에 나옵니다.`);
        return;
      }
      const changes: { tagId: string; card: PeriodCard | null }[] = [{ tagId: periodEdit.tagId, card }];
      // 위치를 옮겼으면 원래 자리 카드는 뺀다.
      const from = tags.find((t) => t.period && t.id !== periodEdit.tagId && t.id === periodEdit.fromId);
      if (from) changes.push({ tagId: from.id, card: null });
      setPeriodEdit(null);
      void applyPeriod(changes);
    };
    return (
      <div
        role="dialog"
        aria-label="구간 카드"
        style={{ position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,0.6)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}
        onClick={() => setPeriodEdit(null)}
      >
        <div
          style={{ ...card, width: 'min(720px, 94vw)', display: 'flex', flexDirection: 'column', gap: 12 }}
          onClick={(e) => e.stopPropagation()}
        >
          <strong style={{ fontSize: 15 }}>구간 카드</strong>
          <PeriodCardPreview label={preview} width="100%" />
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {periodChoices(periodSport).map((k) => (
              <button
                key={k}
                style={draft.kind === k
                  ? { ...smallBtn, background: '#14B8A6', borderColor: 'transparent', color: '#04211d' }
                  : smallBtn}
                onClick={() => setPeriodEdit({ ...periodEdit, draft: { kind: k, label: '' } })}
              >
                {PERIOD_DEFAULT_LABEL[k as Exclude<PeriodCard['kind'], 'CUSTOM'>]}
              </button>
            ))}
          </div>
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
            직접 입력
            <input
              type="text"
              value={custom ? draft.label : ''}
              placeholder={`한 줄, ${PERIOD_MAX_LABEL}자까지`}
              onChange={(e) => {
                const label = Array.from(e.target.value.replace(/\s+/g, ' ')).slice(0, PERIOD_MAX_LABEL).join('');
                setPeriodEdit({ ...periodEdit, draft: { kind: 'CUSTOM', label } });
              }}
              style={{ ...numInput, width: 220, textAlign: 'left' }}
            />
            <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
              {custom ? `${Array.from(draft.label).length}/${PERIOD_MAX_LABEL}` : ''}
            </span>
          </label>
          {periodEdit.newAt ? (
            <span style={{ fontSize: 13 }}>
              위치 <strong>{fmt(periodEdit.newAt.t)}</strong> — 이 뒤 첫 클립 앞에 나옵니다. 클립은 나중에 찍어도 됩니다.
            </span>
          ) : (
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
            위치
            <select
              value={periodEdit.tagId}
              onChange={(e) => setPeriodEdit({ ...periodEdit, tagId: e.target.value, fromId: periodEdit.fromId ?? periodEdit.tagId })}
              style={{ ...numInput, width: 'auto', textAlign: 'left' }}
            >
              {editing?.cardOnly ? (
                <option value={editing.id}>{`${fmt(editing.t)} 자리 (이 뒤 첫 클립 앞)`}</option>
              ) : null}
              {clipOptions.map(({ t, i }) => (
                <option key={t.id} value={t.id}>
                  {`클립 ${i + 1} 앞`}{t.clipKey ? ` (${t.clipKey})` : ''}{t.period && t.id !== periodEdit.tagId ? ` — 지금 '${t.period.label}'` : ''}
                </option>
              ))}
            </select>
            {target?.period && periodEdit.fromId && target.id !== periodEdit.fromId ? (
              <span style={{ fontSize: 12, color: '#f59e0b' }}>이 클립 앞 카드 '{target.period.label}'를 바꿉니다</span>
            ) : null}
          </label>
          )}
          <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
            카드는 클립 영상에 넣지 않습니다. FinePlay 앱에서 전체 하이라이트를 이어 볼 때 이 클립 앞에 3초 나옵니다.
          </span>
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
            {!periodEdit.isNew ? (
              <button style={{ ...smallBtn, marginRight: 'auto' }} onClick={() => {
                const id = periodEdit.fromId ?? periodEdit.tagId;
                setPeriodEdit(null);
                void applyPeriod([{ tagId: id, card: null }]);
              }}>카드 빼기</button>
            ) : null}
            <button style={smallBtn} onClick={() => setPeriodEdit(null)}>닫기</button>
            <button style={primaryBtn} disabled={!preview} onClick={save}>저장</button>
          </div>
        </div>
      </div>
    );
  };

  /** 이미 만든 클립 줄 — 보기·재생만 된다. 고치거나 지우려면 클립 검수에서 한다. */
  const renderLockedTag = (tag: Tag, i: number) => {
    const range = clipRangeOf(tag);
    const needsAction = !tag.actionCount;
    return (
      <div key={tag.id} style={{
        display: 'flex', alignItems: 'center', gap: 10, fontSize: 13,
        padding: '6px 10px', borderRadius: 6, opacity: 0.8,
        background: tag.id === previewTagId ? 'rgba(59,130,246,0.14)' : 'var(--surface, #101014)',
        border: '1px dashed var(--border-ghost, #2c2c32)',
        boxShadow: tag.id === previewTagId ? 'inset 3px 0 0 var(--accent, #3b82f6)' : undefined,
      }}>
        <span style={{ color: 'var(--muted, #999)', width: 24 }}>{i + 1}</span>
        {sourceVideos.length > 1 ? (
          <span style={{ fontSize: 12, color: 'var(--muted, #999)', width: 40 }}>영상{(tag.videoIdx ?? 0) + 1}</span>
        ) : null}
        <span title="이미 만든 클립 — 여기서는 바꿀 수 없습니다" style={{ fontSize: 12 }}>🔒</span>
        <span style={{ ...badgeStyle, background: tag.team === 'home' ? 'var(--accent, #3b82f6)' : '#2158E8' }}>
          {tag.team === 'home' ? '홈' : '어웨이'}
        </span>
        <span style={{ ...badgeStyle, border: '1px solid var(--border-ghost, #2c2c32)' }}>{tag.goal ? '골' : '장면'}</span>
        {renderClipScore(i, tag.goal)}
        <button
          style={tag.id === previewTagId
            ? { ...smallBtn, color: 'var(--accent, #3b82f6)', borderColor: 'var(--accent, #3b82f6)' }
            : smallBtn}
          title="클립 시작으로 이동해 끝까지 재생"
          onClick={() => previewClip(tag)}
        >
          {fmt(range.start)} → {fmt(range.end)}
        </button>
        <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--muted, #999)', fontVariantNumeric: 'tabular-nums' }}>
          {fmt(Math.max(0, range.end - range.start))}
        </span>
        <span style={{ fontSize: 12, color: 'var(--muted, #999)', fontFamily: 'monospace' }}>{tag.clipKey}</span>
        <span style={{ marginLeft: 'auto', fontSize: 12, color: needsAction ? '#f59e0b' : 'var(--muted, #999)' }}>
          {needsAction ? '액션 입력 필요' : `액션 ${tag.actionCount}개 유지`}
        </span>
      </div>
    );
  };

  /** 장면으로 만들 태그. '점수만' 은 빠진다. 클립 추가 모드면 잠긴(이미 만든) 태그도 빠진다. */
  const clipTags = tags.filter((t) => isClipTag(t) && !(appendMode && t.locked));

  /** 태그마다 그 시점의 점수(그 태그까지 반영). 점수만 반영하는 골도 여기서 센다. */
  const runningScores = (() => {
    let home = scoreboard.startHome;
    let away = scoreboard.startAway;
    return tags.map((tag) => {
      // 이미 만든 클립은 그때 그린 점수가 있다 — 그 뒤 새 클립은 거기서 잇는다
      // (그 사이 '점수만' 골도 이미 반영된 숫자다).
      if (tag.locked && tag.lockedScoreAfter) {
        [home, away] = tag.lockedScoreAfter;
        return [home, away] as [number, number];
      }
      if (tag.goal) {
        if (tag.team === 'home') home += 1;
        else away += 1;
      }
      return [home, away] as [number, number];
    });
  })();
  /** 클립 줄의 '그 클립이 끝난 시점의 점수'(홈 : 원정) — FHL 클립 목록과 같은 표시(12-02 요청 'fpc 하이라이트 클립
   *  점수 설정'). 그 클립의 골까지 반영한 값이라 점수판·전송(scoreAfter)과 같다. 골 줄은 진하게. */
  const renderClipScore = (i: number, goal?: boolean) => {
    const sc = runningScores[i];
    if (!sc) return null;
    return (
      <span
        title="이 클립이 끝난 시점의 점수(홈 : 원정)"
        style={{
          fontSize: 12, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap',
          color: goal ? 'var(--text, #eee)' : 'var(--muted, #999)',
          fontWeight: goal ? 700 : 400,
        }}
      >
        {sc[0]} : {sc[1]}
      </span>
    );
  };

  const finalScore = runningScores.length
    ? runningScores[runningScores.length - 1]
    : ([scoreboard.startHome, scoreboard.startAway] as [number, number]);

  /** 신청에 적힌 최종 스코어를 홈/어웨이 순서로 돌려놓은 것. 없으면 null.
      매니페스트는 '신청팀 : 상대' 라, 신청팀이 어웨이면 뒤집어야 한다. */
  const requestedScore = (() => {
    const sc = requestScore(selected?.job_metadata?.manifest);
    if (!sc) return null;
    return fpaOurSide === 'home'
      ? ([sc.our, sc.opponent] as [number, number])
      : ([sc.opponent, sc.our] as [number, number]);
  })();
  /** 찍은 골이 신청 스코어와 어긋나는가 — 골 태그를 빠뜨렸다는 신호다. */
  const scoreMismatch = requestedScore !== null
    && (requestedScore[0] !== finalScore[0] || requestedScore[1] !== finalScore[1]);

  const toggleTagGoal = (id: string) => {
    setTags((prev) => prev.map((tag) => (tag.id === id && !tag.locked
      // 일반 → 골 → 골(점수만) → 일반 으로 돌아간다.
      ? (!tag.goal
        ? { ...tag, goal: true, scoreOnly: undefined }
        : (!tag.scoreOnly
          ? { ...tag, goal: true, scoreOnly: true }
          : { ...tag, goal: undefined, scoreOnly: undefined }))
      : tag)));
  };

  const toggleTagTeam = (id: string) => {
    setTags((prev) => prev.map((tag) =>
      tag.id === id && !tag.locked ? { ...tag, team: tag.team === 'home' ? 'away' : 'home' } : tag));
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!videoRef.current || !sourceUrl) return;
      const target = e.target as HTMLElement | null;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')) return;
      if (e.code === 'Space') { e.preventDefault(); togglePlay(); return; }
      if (e.code === 'ArrowLeft') { e.preventDefault(); seekTo(videoRef.current.currentTime - 5); return; }
      if (e.code === 'ArrowRight') { e.preventDefault(); seekTo(videoRef.current.currentTime + 5); return; }
      // 수동 태깅과 키를 통일한다(기준=수동 태깅): Q 홈 골 · W 홈 장면 · E 원정 장면 · R 원정 골.
      // e.code 는 자판 배열과 무관하게 물리 키 위치를 주므로 한글 자판에서도 그대로 잡힌다.
      // 수동의 일반(S) 태깅은 신청 작업엔 팀 없는 장면이 없어 넣지 않는다. '점수만'은
      // 버튼·단축키 모두 빼고(수동과 동일) 태그 목록의 종류 토글로만 바꾼다.
      if (e.code === 'KeyQ' || e.key === 'q' || e.key === 'Q' || e.key === 'ㅂ') {
        e.preventDefault();
        addTag('home', { goal: true });
        return;
      }
      if (e.code === 'KeyW' || e.key === 'w' || e.key === 'W' || e.key === 'ㅈ') {
        e.preventDefault();
        addTag('home');
        return;
      }
      if (e.code === 'KeyE' || e.key === 'e' || e.key === 'E' || e.key === 'ㄷ') {
        e.preventDefault();
        addTag('away');
        return;
      }
      if (e.code === 'KeyR' || e.key === 'r' || e.key === 'R' || e.key === 'ㄱ') {
        e.preventDefault();
        addTag('away', { goal: true });
        return;
      }
      // 구간 카드 — 수동 태깅과 같은 T(한글 ㅅ).
      if (e.code === 'KeyT' || e.key === 't' || e.key === 'T' || e.key === 'ㅅ') {
        e.preventDefault();
        addPeriodAtPlayheadRef.current();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [togglePlay, seekTo, addTag, sourceUrl]);
  // 키 처리기는 위 의존성으로만 다시 걸린다 — 카드 열기는 늘 최신 태그를 보도록 ref 로 부른다.
  const addPeriodAtPlayheadRef = useRef(addPeriodAtPlayhead);
  addPeriodAtPlayheadRef.current = addPeriodAtPlayhead;

  // 점수판 팀명·팀 색 자동 채우기 — 신청에 적힌 팀명 그대로(lib/requestTeams), 상대가 비었으면 '상대팀'.
  // 팀 색은 신청 유니폼 주색(uniform.primaryArgb → jerseyColorArgb). 색이 없는 쪽은 기본값으로 둔다 —
  // 그러면 아래 '상대 유니폼 색 확인' 이 그대로 뜬다. (2026-12-03 승준 요청)
  // 작업자가 고친 칸은 두고, 비었거나 직전에 자동으로 넣은 값 그대로인 칸만 채운다. 다른 신청으로 넘어오면 새로 채운다.
  // 우리 팀이 원정으로 바뀌면(FPA 연결의 우리 팀) 두 쪽이 자리를 바꾼다.
  const autoNamesRef = useRef<{
    jobId: string; home: string; away: string; homeColor: string; awayColor: string;
  } | null>(null);
  const manifestTeamName = selected?.job_metadata?.manifest?.team?.teamName;
  const manifestOpponentName = selected?.job_metadata?.manifest?.opponent?.name;
  const manifestTeamArgb = selected?.job_metadata?.manifest?.team?.uniform?.primaryArgb
    ?? selected?.job_metadata?.manifest?.team?.jerseyColorArgb;
  const manifestOpponentArgb = selected?.job_metadata?.manifest?.opponent?.uniform?.primaryArgb
    ?? selected?.job_metadata?.manifest?.opponent?.jerseyColorArgb;
  useEffect(() => {
    const manifest = selected?.job_metadata?.manifest;
    if (!selected || !manifest?.team) return;
    const names = requestTeamNames(manifest, fpaOurSide);
    const colors = requestTeamColors(manifest, fpaOurSide);
    const auto = {
      jobId: selected.id,
      ...names,
      homeColor: colors.home ?? DEFAULT_SCOREBOARD.homeColor,
      awayColor: colors.away ?? DEFAULT_SCOREBOARD.awayColor,
    };
    const prev = autoNamesRef.current;
    const sameJob = prev?.jobId === selected.id;
    setScoreboard((p) => ({
      ...p,
      // 태깅하기·다시 열기로 다른 작업을 열면 점수판은 켜진 채로 시작한다(12-11 승준). 같은 작업 안에서
      // 작업자가 끈 것은 그대로 둔다.
      enabled: sameJob ? p.enabled : true,
      homeName: shouldAutofill(p.homeName, prev?.home, sameJob) ? auto.home : p.homeName,
      awayName: shouldAutofill(p.awayName, prev?.away, sameJob) ? auto.away : p.awayName,
      homeColor: shouldAutofill(p.homeColor, prev?.homeColor, sameJob) ? auto.homeColor : p.homeColor,
      awayColor: shouldAutofill(p.awayColor, prev?.awayColor, sameJob) ? auto.awayColor : p.awayColor,
    }));
    autoNamesRef.current = auto;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 이름·색과 작업·우리 팀 쪽이 바뀔 때만
  }, [selected?.id, manifestTeamName, manifestOpponentName, manifestTeamArgb, manifestOpponentArgb, fpaOurSide]);

  // 상대 유니폼 색 확인 — 신청에 색이 없고 점수판의 상대 색도 기본값 그대로면 만들기 전에 한 번 묻는다(막지는 않음).
  // 한 작업에서 한 번 확인하면 다시 묻지 않는다.
  const opponentColorKey = fpaOurSide === 'home' ? 'awayColor' : 'homeColor';
  const needsUniformCheck = !!selected?.job_metadata?.manifest?.team
    && opponentUniformMissing(selected?.job_metadata?.manifest)
    && scoreboard[opponentColorKey] === DEFAULT_SCOREBOARD[opponentColorKey];
  const uniformCheckedRef = useRef<Set<string>>(new Set());

  // 점수판 기본형(fineplay-default)을 서버가 그려 미리보기로 준다 — 수동 태깅과 동일한 그림.
  // 팀명·점수·색이 바뀔 때마다 다시 그린다(400ms 디바운스). 끄면 비운다.
  useEffect(() => {
    if (!scoreboard.enabled) {
      setBoardPreviewUrl((prev) => { if (prev) URL.revokeObjectURL(prev); return ''; });
      return undefined;
    }
    let alive = true;
    const timer = setTimeout(async () => {
      try {
        const res = await fetch(`${API_BASE}/highlight/card-preview`, {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            template: 'fineplay-default', kind: 'board', width: 960,
            values: {
              round_label: '',
              home_name: scoreboard.homeName, away_name: scoreboard.awayName,
              home_score: String(finalScore[0]), away_score: String(finalScore[1]),
            },
            colors: { home_color: scoreboard.homeColor, away_color: scoreboard.awayColor },
          }),
        });
        if (!res.ok) throw await errorFromResponse(res, '점수판 미리보기를 그리지 못했습니다.');
        const url = URL.createObjectURL(await res.blob());
        if (!alive) { URL.revokeObjectURL(url); return; }
        setBoardPreviewUrl((prev) => { if (prev) URL.revokeObjectURL(prev); return url; });
      } catch {
        if (alive) setBoardPreviewUrl((prev) => { if (prev) URL.revokeObjectURL(prev); return ''; });
      }
    }, 400);
    return () => { alive = false; clearTimeout(timer); };
    // finalScore 는 매 렌더 새 배열이라 값(점수)으로 의존해야 재생 중 불필요한 재요청이 없다.
  }, [scoreboard.enabled, scoreboard.homeName, scoreboard.awayName,
      scoreboard.homeColor, scoreboard.awayColor, finalScore[0], finalScore[1]]);

  // 생성만 한다. FinePlay 전송은 클립 결과 탭에서만 — 여기서 sendCallback 을
  // 켤 일이 없어 아예 상수로 굳힌다(전송 창구는 한 곳이어야 한다).
  const produce = async () => {
    const sendCallback = false;
    if (!selected || !clipTags.length || producing) return;
    // 이미 만든 클립을 못 불러온 채로 일반 생성을 하면 기존 액션이 지워진다 — 막는다.
    if (existingError) return;
    if (needsUniformCheck && !uniformCheckedRef.current.has(selected.id)) {
      const ok = window.confirm(
        '상대팀 유니폼 색을 확인했나요?\n\n'
        + '신청에 상대 유니폼 색이 없고, 점수판 상대 색도 기본값 그대로입니다.\n'
        + '영상에서 상대 옷 색을 보고 점수판 색을 맞추면 좋습니다.\n\n'
        + '[확인]을 누르면 지금 설정으로 만듭니다.',
      );
      if (!ok) return;
      uniformCheckedRef.current.add(selected.id);
    }
    // 카드만 있는 자리 뒤에 새로 만들 클립이 없으면 그 카드는 갈 곳이 없다 — 알리고 확인받는다.
    const strandedCards = tags.filter((t, i) => t.cardOnly && t.period
      && !tags.slice(i + 1).some((n) => isClipTag(n) && !(appendMode && n.locked)));
    if (strandedCards.length && !window.confirm(
      `뒤에 클립이 없는 구간 카드 ${strandedCards.length}장(${strandedCards.map((t) => `'${t.period?.label}'`).join(', ')})은 빠집니다.\n\n`
      + '[확인]을 누르면 그대로 만듭니다.')) return;
    setProducing(true);
    setProduceError('');
    setProducedLink(null);
    try {
      // '점수만' 태그는 장면을 만들지 않는다 — 점수판에만 반영된다(위 runningScores).
      // 구간 카드가 '점수만' 태그(클립 없음)에 붙어 있으면 다음 클립 앞으로 넘긴다.
      let carryPeriod: PeriodCard | null = null;
      const clips = tags.flatMap((tag, ti) => {
        if (!isClipTag(tag)) {
          carryPeriod = carryPeriod || tag.period || null;
          return [];
        }
        // 클립 추가 모드 — 이미 만든 클립은 보내지 않는다(서버도 같은 구간을 거절한다).
        // 그 클립 카드는 이미 서버에 저장돼 있다(PUT periods).
        if (appendMode && tag.locked) { carryPeriod = null; return []; }
        const period = normalizePeriod(tag.period || carryPeriod);
        carryPeriod = null;
        // 화면에서 미리보기로 확인한 구간과 정확히 같은 값을 보낸다.
        const { start, end } = clipRangeOf(tag);
        const after = runningScores[ti] ?? [scoreboard.startHome, scoreboard.startAway];
        const before = ti > 0
          ? (runningScores[ti - 1] ?? [scoreboard.startHome, scoreboard.startAway])
          : [scoreboard.startHome, scoreboard.startAway];
        return [{
          start,
          end,
          team: tag.team,
          makeVertical,
          sourceVideoId: tag.videoId,
          // 점수판용 — 클립을 만들지 않은 골까지 이미 반영된 숫자다.
          scoreBefore: before,
          scoreAfter: after,
          // 클립 시작에서 골까지의 초. 그 지점에서 점수가 바뀐다.
          goalAt: tag.goal ? Math.max(0, tag.t - start) : undefined,
          // 골 클립('골' Q/R) vs 주요장면('장면' W/E) — 앱이 골을 가릴 수 있게 필드로 보낸다.
          isGoal: !!tag.goal,
          // 구간 카드(H-2) — 키는 서버가 렌더 때 정하므로 클립 항목에 실어 보낸다.
          ...(period ? { period } : {}),
        }];
      });
      await apiJson(`/highlight/fineplay-jobs/${selected.id}/produce`, {
        method: 'POST',
        // fpaMatchId: '' 는 연결 해제 — 서버는 키가 있을 때만 링크를 갱신한다.
        body: JSON.stringify({
          clips, fpaMatchId, fpaOurSide, sendCallback,
          // 클립 추가 모드: 새 구간만 새 키로. 서버는 FPA 연결·점수판 설정을 기존 그대로 둔다.
          ...(appendMode ? { append: true } : {}),
          // 클립에 새길 오버레이. 수동 태깅과 같은 모양이라 서버도 같은 코드로 그린다.
          scoreboard: scoreboard.enabled ? {
            enabled: true,
            // 수동 태깅과 같은 기본형 점수판으로 그린다. 위치·크기도 같은 기본값(픽셀 95,60 · 29%).
            template: 'fineplay-default',
            home_name: scoreboard.homeName,
            away_name: scoreboard.awayName,
            home_color: scoreboard.homeColor,
            away_color: scoreboard.awayColor,
            size_pct: scoreboard.sizePct,
            pos_x: scoreboard.posX,
            pos_y: scoreboard.posY,
            // 사람이 끌어 옮기지 않았으면 픽셀 기본값이 그대로 — 규격이 달라도 자리가 지켜진다.
            pos_px_x: scoreboard.posPxX,
            pos_px_y: scoreboard.posPxY,
          } : { enabled: false },
          watermark: watermark.enabled ? {
            enabled: true,
            size_pct: watermark.sizePct,
            opacity: watermark.opacity,
            pos_x: watermark.posX,
            pos_y: watermark.posY,
          } : { enabled: false },
        }),
      });
      setProduceMsg('서버에서 클립 만드는 중...');

      for (;;) {
        await new Promise((r) => setTimeout(r, 2000));
        const job = await apiJson<FpJob>(`/highlight/jobs/${selected.id}`);
        if (job.status === 'done') {
          const meta = job.job_metadata || {};
          if (appendMode) {
            const last = meta.append_last;
            setProduceMsg(`완료 — 새 클립 ${last?.count ?? clips.length}개 추가 (전체 ${last?.total_clips ?? '-'}개). `
              + '클립 검수에서 새 클립에 액션을 찍은 뒤 전송하세요.');
          } else {
            const n = meta.result_payload?.clips?.length ?? tags.length;
            const fpaNote = meta.fpa_enrich_status ? `, FPA: ${meta.fpa_enrich_status}` : '';
            setProduceMsg(`완료 — 클립 ${n}개 업로드, 콜백: ${meta.callback_status || '-'}${fpaNote}`);
          }
          // 클립 검수 화면은 ?matchId=(매치로 묶인 클립) 또는 ?jobId=(매치 없는 클립)로 그 경기를 바로 연다.
          const matchId = meta.match_id || selected.job_metadata?.match_id;
          setProducedLink({
            jobId: selected.id,
            href: matchId
              ? `/admin/highlight/clips?matchId=${encodeURIComponent(matchId)}`
              : `/admin/highlight/clips?jobId=${encodeURIComponent(selected.id)}`,
          });
          break;
        }
        if (job.status === 'error') throw new Error(jobErrorMessage(job.error_message, '클립을 만들지 못했습니다. 다시 시도해 주세요.', { '작업 ID': selected.id }));
        setProduceMsg(job.job_metadata?.progress?.detail || '처리 중...');
      }
      // 태그가 클립이 됐다 — 임시저장을 지운다(다시 열 때 같은 태그가 또 깔리지 않게).
      await discardDraft(selected.id);
      await loadJobs();
      // 방금 만든 클립까지 잠긴 태그로 다시 깐다 — 같은 태그로 또 누르면 중복이 되므로.
      setTags([]);
      setAppendMode(false);
      await loadExistingClips(selected.id, sourceVideos);
    } catch (err) {
      setProduceError(errorMessage(err, '클립을 만들지 못했습니다. 다시 시도해 주세요.', { context: { '작업 ID': selected.id } }));
      setProduceMsg('');
    } finally {
      setProducing(false);
    }
  };

  // ── 기록지 일괄 등록 (사전 작업 전용) ──────────────────────────────────────
  // 한 라운드가 한 파일이고 시트 하나가 경기 하나라, 6경기를 한 번에 넣는다.
  // 먼저 미리보기(저장 없음)로 어느 시트가 어느 작업에 붙는지 확인한 뒤 적용한다.
  const [bulkFile, setBulkFile] = useState<File | null>(null);
  const [bulkResult, setBulkResult] = useState<BulkResponse | null>(null);
  const [bulkPicks, setBulkPicks] = useState<Record<string, string>>({});
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkMsg, setBulkMsg] = useState('');

  /** metaOnly 면 라인업은 그대로 두고 대회·라운드·날짜·장소만 새로 읽는다.
   *  머리글을 남기기 전에 올린 경기의 날짜·장소를 채우려는 것이다 — 그걸 채우자고
   *  기록지를 통째로 다시 적용하면 그 사이에 손본 라인업까지 덮어쓴다. */
  const runBulkSheet = async (file: File, apply: boolean, metaOnly = false) => {
    setBulkBusy(true);
    setBulkMsg(apply ? (metaOnly ? '머리글 갱신 중…' : '기록지 적용 중…') : '기록지 읽는 중…');
    try {
      const form = new FormData();
      form.append('file', file);
      form.append('apply', apply ? 'true' : 'false');
      if (metaOnly) form.append('meta_only', 'true');
      // 자동 매칭이 실패했거나 잘못 붙은 시트만 수동 지정으로 덮어쓴다.
      const picks = Object.fromEntries(Object.entries(bulkPicks).filter(([, v]) => v));
      if (Object.keys(picks).length) form.append('assignments', JSON.stringify(picks));
      const res = await fetch(`${API_BASE}/highlight/record-sheet/lineup/bulk`, {
        method: 'POST', credentials: 'include', body: form,
      });
      if (!res.ok) {
        setBulkMsg(await responseMessage(res, { action: '기록지를 처리하지 못했습니다', fallback: '기록지를 처리하지 못했습니다. 다시 시도해 주세요.' }));
        return;
      }
      const data = await res.json() as BulkResponse;
      setBulkResult(data);
      const applied = data.results.filter((r) => r.status === 'applied').length;
      setBulkMsg(apply
        ? (metaOnly
          ? `머리글 갱신 완료 — ${applied}건 (라인업은 그대로)${data.unmatched ? ` · 미매칭 ${data.unmatched}건` : ''}`
          : `적용 완료 — 시트 ${data.total}장 중 ${applied}건 등록${data.unmatched ? ` · 미매칭 ${data.unmatched}건` : ''}`)
        : `미리보기 — 시트 ${data.total}장 중 ${data.matched}건 자동 매칭${data.unmatched ? ` · ${data.unmatched}건은 작업을 직접 고르세요` : ''}`);
      if (apply) void loadJobs();
    } catch (err) {
      setBulkMsg(failMessage(err, '기록지를 처리하지 못했습니다'));
    } finally {
      setBulkBusy(false);
    }
  };

  return (
    <div className="console-flat fhl-flat" style={{ width: '100%' }}>
      <HighlightSubTabs />

      <div style={card}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 4 }}>
          <h2 style={{ fontSize: 18, margin: 0 }}>신청·태깅</h2>
          <button style={{ ...btn, marginLeft: 'auto' }} onClick={() => setPreOpen((v) => !v)}>
            {preOpen ? '－ 사전 작업 닫기' : '＋ 사전 작업 (신청 없이)'}
          </button>
          <button style={btn} onClick={() => setImportOpen((v) => !v)}>
            {importOpen ? '－ 대기열 닫기' : '↺ 새 작업 가져오기'}
          </button>
          <button style={btn} onClick={() => void loadJobs()}>새로고침</button>
        </div>
        {importOpen ? (
          <ImportQueuePanel
            onClose={() => setImportOpen(false)}
            onImported={async (msg) => { setPollMsg(msg); await loadJobs(); }}
          />
        ) : null}
        {diffJobId ? (
          <ManifestRefreshDialog
            jobId={diffJobId}
            onClose={() => setDiffJobId(null)}
            onApplied={async (msg) => {
              setPollMsg(msg);
              await loadJobs();
              if (selected?.id === diffJobId) await selectJob(selected);
            }}
          />
        ) : null}
        <div style={{ marginTop: 12, padding: 10, borderRadius: 8, border: '1px dashed var(--border-ghost, #2c2c32)', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontWeight: 600 }}>📋 기록지 일괄 등록</span>
            <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>한 파일의 모든 시트를 사전 작업에 한 번에 — 시트 1장 = 경기 1건</span>
            <input
              type="file"
              accept=".xlsx,.xlsm"
              disabled={bulkBusy}
              style={{ fontSize: 12, marginLeft: 'auto' }}
              onChange={(e) => {
                const f = e.target.files?.[0] || null;
                setBulkFile(f);
                setBulkResult(null);
                setBulkPicks({});
                setBulkMsg('');
                if (f) void runBulkSheet(f, false);
              }}
            />
          </div>

          {bulkResult ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              {bulkResult.results.map((r) => {
                const tone = r.status === 'applied' ? '#4ade80'
                  : r.status === 'matched' ? 'var(--muted, #999)'
                    : r.status === 'unmatched' ? '#fbbf24' : '#f87171';
                return (
                  <div key={r.sheet} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, flexWrap: 'wrap' }}>
                    <span style={{ width: 74, color: 'var(--muted, #999)' }}>{r.sheet}</span>
                    <span style={{ minWidth: 260, flex: 1 }}>
                      {r.home ? `${r.home.team} (${r.home.formation || '-'}) vs ${r.away?.team} (${r.away?.formation || '-'})` : r.reason}
                    </span>
                    {r.status === 'unmatched' ? (
                      <select
                        value={bulkPicks[r.sheet] || ''}
                        disabled={bulkBusy}
                        style={{ fontSize: 12, maxWidth: 260 }}
                        onChange={(e) => setBulkPicks((prev) => ({ ...prev, [r.sheet]: e.target.value }))}
                      >
                        <option value="">작업 직접 고르기…</option>
                        {bulkResult.jobs.map((j) => (
                          <option key={j.job_id} value={j.job_id}>{j.name}</option>
                        ))}
                      </select>
                    ) : (
                      <span style={{ color: tone }}>
                        {r.status === 'applied' ? '✓ 등록됨' : r.status === 'matched' ? '→ ' : ''}
                        {r.job_name || ''}{r.swap ? ' (홈/어웨이 뒤집어 적용)' : ''}
                      </span>
                    )}
                    {r.status === 'unmatched' ? (
                      <span style={{ color: tone }} title={r.reason}>⚠ {r.reason}</span>
                    ) : null}
                    {/* 조끼 번호·유추 자리는 기록지를 그대로 믿으면 안 되는 부분이라
                        등록됐다고만 하고 넘어가면 아무도 확인하지 않는다. */}
                    {(() => {
                      const notes: string[] = [];
                      Object.entries(r.sides || {}).forEach(([side, info]) => {
                        const label = side === 'home' ? '홈' : '어웨이';
                        if (info.bib) notes.push(`${label} 조끼번호 ${info.bib}명`);
                        if (info.bib_ambiguous) notes.push(`${label} 조끼 판정 불가 ${info.bib_ambiguous}명`);
                        if (info.position_inferred) {
                          const how = info.position_inferred_by === 'count' ? '인원수' : '포메이션';
                          notes.push(`${label} 자리 유추 ${info.position_inferred}명(${how})`);
                        }
                        if (info.duplicate_dropped) notes.push(`${label} 번호 중복 ${info.duplicate_dropped}명 제외`);
                      });
                      return notes.length ? (
                        <span
                          style={{ color: '#fbbf24' }}
                          title="기록지에 조끼 번호가 빨간 글자로 적혔거나 포지션 칸이 비어 있어 자리를 유추했습니다 — 명단 탭에서 확인하세요"
                        >
                          ⚠ {notes.join(' · ')}
                        </span>
                      ) : null;
                    })()}
                  </div>
                );
              })}
              <div style={{ display: 'flex', gap: 8, marginTop: 4 }}>
                <button
                  style={smallBtn}
                  disabled={bulkBusy || !bulkFile}
                  onClick={() => bulkFile && void runBulkSheet(bulkFile, false)}
                >다시 미리보기</button>
                <button
                  style={smallBtn}
                  disabled={bulkBusy || !bulkFile || !bulkResult.results.some((r) => r.status === 'matched')}
                  onClick={() => bulkFile && void runBulkSheet(bulkFile, true)}
                  title="매칭된 시트의 라인업을 각 사전 작업에 저장합니다"
                >매칭된 것 모두 등록</button>
                <button
                  style={smallBtn}
                  disabled={bulkBusy || !bulkFile || !bulkResult.results.some((r) => r.status === 'matched')}
                  onClick={() => bulkFile && void runBulkSheet(bulkFile, true, true)}
                  title="라인업은 그대로 두고 대회·라운드·날짜·장소만 다시 읽습니다"
                >머리글만 갱신 (라인업 유지)</button>
              </div>
            </div>
          ) : null}

          {bulkMsg ? <div style={{ fontSize: 12, color: 'var(--muted, #999)', margin: 0 }}>{bulkMsg}<ErrorFold message={bulkMsg} /></div> : null}
          <p style={{ fontSize: 12, color: 'var(--muted, #777)', margin: 0 }}>
            홈/어웨이 팀명 두 개로 사전 작업을 찾습니다. 제목은 바뀔 수 있어 쓰지 않습니다.
            이미 등록한 경기의 대회 인입 양식이 비어 있으면 <strong>머리글만 갱신</strong>을 쓰세요 —
            라인업은 건드리지 않고 대회·라운드·날짜·장소만 다시 읽습니다.
            기록지의 포지션(LCB·RDM 등)이 그대로 저장돼 dual 태깅의 “before 에 배치”가 그 자리에 깝니다.
          </p>
        </div>

        <p style={{ fontSize: 13, color: 'var(--muted, #999)', margin: 0 }}>
          FinePlay 사용자가 신청한 분석 영상을 가져와(claim) 태깅하고, 서버가 클립을 만들어
          돌려보냅니다. 원본은 S3 스트리밍으로 재생되며 내려받지 않습니다.
        </p>
        {/* 사유가 여러 줄로 올 수 있다 — 줄바꿈이 보여야 '왜 0건인지' 를 읽을 수 있다. */}
        {pollMsg ? (
          <div style={{
            fontSize: 12, color: 'var(--muted, #999)', margin: '6px 0 0',
            whiteSpace: 'pre-wrap',
          }}>
            {pollMsg}
            <ErrorFold message={pollMsg} />
          </div>
        ) : null}
        {listError ? <div style={{ fontSize: 12, color: '#ef4444', margin: '6px 0 0' }}>{listError}<ErrorFold message={listError} /></div> : null}
      </div>

      {preOpen ? (
        <div style={card}>
          <h3 style={{ fontSize: 15, margin: '0 0 4px' }}>사전 작업 만들기</h3>
          <p style={{ fontSize: 12, color: 'var(--muted, #999)', margin: '0 0 10px' }}>
            런칭 전 보관용 — 신청 없이 풀영상으로 하이라이트·FPA 작업을 해두면, 나중에 신청과
            연결해서 앱으로 전송합니다. 전송 전까지 콜백은 보류(held) 상태로 유지돼요.
          </p>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <input
              style={{ ...numInput, width: 160 }}
              placeholder="팀명 (우리 팀 = 홈)"
              value={preTeam}
              onChange={(e) => setPreTeam(e.target.value)}
              disabled={preBusy}
            />
            <input
              style={{ ...numInput, width: 160 }}
              placeholder="상대팀명"
              value={preOpp}
              onChange={(e) => setPreOpp(e.target.value)}
              disabled={preBusy}
            />
            <input
              style={{ ...numInput, width: 240 }}
              placeholder="매치명 (비우면 자동: [FPA | 사전] 팀 vs 상대)"
              value={preName}
              onChange={(e) => setPreName(e.target.value)}
              disabled={preBusy}
            />
            <input
              type="file"
              accept="video/mp4,video/*"
              multiple
              // 여러 번 나눠 고를 수 있게 이어붙인다. 같은 파일을 다시 고르면
              // onChange 가 안 뜨므로 value 를 비워 재선택도 받는다.
              style={{ fontSize: 12 }}
              onChange={(e) => {
                const picked = Array.from(e.target.files || []);
                if (picked.length) setPreFiles((prev) => [...prev, ...picked]);
                e.target.value = '';
              }}
              disabled={preBusy}
            />
            <button style={primaryBtn} onClick={() => void createStandalone()} disabled={preBusy}>
              {preBusy
                ? `업로드 중 ${preUploadIdx + 1}/${preFiles.length} — ${preProgress}%`
                : '생성'}
            </button>
          </div>
          {preFiles.length ? (
            <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                위에서부터 경기 순서 — 태깅 화면의 영상 탭 순서가 됩니다.
              </span>
              {preFiles.map((f, i) => (
                <div
                  key={`${f.name}-${f.size}-${i}`}
                  style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}
                >
                  <span style={{ color: 'var(--muted, #999)', minWidth: 46 }}>영상 {i + 1}</span>
                  <span style={{ flex: 1, wordBreak: 'break-all' }}>{f.name}</span>
                  <span style={{ color: 'var(--muted, #999)' }}>
                    {(f.size / 1024 / 1024).toFixed(0)}MB
                  </span>
                  <button
                    style={smallBtn}
                    disabled={preBusy || i === 0}
                    onClick={() => setPreFiles((prev) => moveItem(prev, i, i - 1))}
                  >
                    ↑
                  </button>
                  <button
                    style={smallBtn}
                    disabled={preBusy || i === preFiles.length - 1}
                    onClick={() => setPreFiles((prev) => moveItem(prev, i, i + 1))}
                  >
                    ↓
                  </button>
                  <button
                    style={smallBtn}
                    disabled={preBusy}
                    onClick={() => setPreFiles((prev) => prev.filter((_, j) => j !== i))}
                  >
                    삭제
                  </button>
                </div>
              ))}
            </div>
          ) : null}
          {preMsg ? <div style={{ fontSize: 12, color: 'var(--muted, #999)', margin: '8px 0 0' }}>{preMsg}<ErrorFold message={preMsg} /></div> : null}
        </div>
      ) : null}

      {jobs.length === 0 ? (
        <div style={card}>
          <p style={{ fontSize: 13, color: 'var(--muted, #999)', margin: 0 }}>
            가져온 작업이 없습니다. <strong>새 작업 가져오기</strong>로 FinePlay 대기열을 확인하세요.
          </p>
        </div>
      ) : (
        <div style={card}>
          <div className="fhl-seg" style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
            {([
              ['all', `전체 ${jobs.length}`],
              ['xfp', `🟣 xFP ${jobs.filter((j) => planView(j) === 'xfp').length}`],
              ['basic', `⚪ 하이라이트만 ${jobs.filter((j) => planView(j) === 'basic').length}`],
              ['standalone', `🔵 사전작업 ${jobs.filter((j) => planView(j) === 'standalone').length}`],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                style={{
                  ...smallBtn,
                  background: tierFilter === key ? 'var(--button-dark, #2a2a30)' : 'transparent',
                  border: `1px solid ${tierFilter === key ? 'var(--accent, #3b82f6)' : 'var(--border-ghost, #2c2c32)'}`,
                }}
                onClick={() => setTierFilter(key)}
              >
                {label}
              </button>
            ))}
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {jobs.filter((j) => tierFilter === 'all' || planView(j) === tierFilter).map((job) => {
              const meta = job.job_metadata || {};
              const active = selected?.id === job.id;
              const badge = planBadge(job);
              return (
                <div key={job.id}>
                <div
                  style={{
                    display: 'flex', alignItems: 'center', gap: 10, fontSize: 13,
                    padding: '8px 10px', borderRadius: 6,
                    background: active ? 'var(--button-dark, #2a2a30)' : 'var(--surface-input, #16161a)',
                    border: active ? '1px solid var(--accent, #3b82f6)' : '1px solid transparent',
                  }}
                >
                  <span style={{ fontWeight: 600 }}>{meta.display_name || job.original_filename}</span>
                  <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>#{meta.analysis_request_id}</span>
                  <span style={{ ...badgeStyle, background: badge.bg, color: badge.color }} title={badge.title}>
                    {badge.label}
                  </span>
                  {String(meta.analysis_request_id || '').startsWith('pre-') ? (
                    <span style={{
                      fontSize: 11, fontWeight: 700, padding: '1px 6px', borderRadius: 5,
                      background: 'rgba(245,158,11,.18)', color: '#f59e0b',
                    }}>
                      사전
                    </span>
                  ) : null}
                  <span style={{
                    fontSize: 12,
                    color: job.status === 'error' ? '#ef4444' : job.status === 'done' ? '#22c55e' : 'var(--muted, #999)',
                  }}>
                    {STATUS_LABEL[job.status] || job.status}
                  </span>
                  {meta.scrimmage && Object.keys(meta.scrimmage).length ? (
                    <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                      · {(['A', 'B'] as const)
                        .map((letter) => {
                          const st = meta.scrimmage?.[letter]?.callback_status || '';
                          return `${letter}팀 ${st === 'sent' ? '보냄' : st || '안 보냄'}`;
                        })
                        .join(' · ')}
                    </span>
                  ) : meta.callback_status ? (
                    <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>· 콜백 {meta.callback_status}</span>
                  ) : null}
                  {meta.source_deleted ? (
                    <span style={{ fontSize: 12, color: 'var(--muted, #777)' }}>· 원본 삭제됨</span>
                  ) : null}
                  {job.status === 'done' ? (
                    <span style={{ marginLeft: 'auto', display: 'inline-flex', gap: 6 }}>
                      {meta.standalone && !meta.source_deleted ? (
                        <button
                          style={{ ...smallBtn, color: '#f87171' }}
                          title="원본 영상 삭제 — 클립·데이터는 남지만 클립을 다시 만들 수는 없습니다"
                          onClick={() => void deleteSource(job)}
                        >
                          원본 삭제
                        </button>
                      ) : null}
                      {/* 보관 전제인 '작업 완료' 가 아직이면 누를 때 묻고 함께 처리한다. FPA 진행도는 참고로만 붙인다. */}
                      <button
                        style={smallBtn}
                        title={readiness[job.id]?.work_done
                          ? '보관함으로 이동 — 이 목록과 클립 검수·전송에서 빠집니다. 데이터는 그대로, 언제든 해제·수정 가능'
                          : '작업 완료로 표시하고 보관함으로 이동 — 누르면 한 번 확인합니다'
                            + (readiness[job.id]?.needs_fpa
                              ? ` (FPA ${readiness[job.id]?.clips_with_actions ?? 0}/${readiness[job.id]?.clip_count ?? '?'} 클립)`
                              : '')}
                        onClick={() => void archiveJob(job)}
                      >
                        📦 보관{readiness[job.id] && !readiness[job.id].work_done && readiness[job.id].needs_fpa
                          ? ` (${readiness[job.id].clips_with_actions}/${readiness[job.id].clip_count})`
                          : ''}
                      </button>
                    </span>
                  ) : null}
                  {meta.standalone ? (
                    <button
                      style={{ ...smallBtn, color: '#f87171', borderColor: '#f87171' }}
                      title="사전 작업 삭제 — 클립·태깅·매치·원본이 모두 사라집니다. 목록에서만 빼려면 보관을 쓰세요"
                      onClick={() => void deleteStandaloneJob(job)}
                    >
                      🗑 삭제
                    </button>
                  ) : null}
                  {meta.standalone ? (
                    <button
                      style={smallBtn}
                      title="FinePlay 신청을 홈/어웨이 사이드별로 연결 — 전송 시 각 팀 관점으로 나간다"
                      onClick={() => {
                        setLinkMsg('');
                        setLinkJobId((prev) => (prev === job.id ? null : job.id));
                      }}
                    >
                      🔗 신청 연결{meta.links ? ` (${Object.keys(meta.links).length}/2)` : ''}
                    </button>
                  ) : null}
                  <button
                    style={{ ...smallBtn, marginLeft: job.status === 'done' ? 0 : 'auto' }}
                    onClick={() => void selectJob(job)}
                  >
                    {active ? '선택됨' : job.status === 'done' ? '다시 열기' : '태깅하기'}
                  </button>
                </div>
                {meta.standalone && linkJobId === job.id ? (
                  <div style={{
                    margin: '4px 0 4px 12px', padding: '10px 12px', borderRadius: 6,
                    background: 'var(--surface-input, #16161a)', border: '1px dashed var(--border-ghost, #2c2c32)',
                    display: 'flex', flexDirection: 'column', gap: 8, fontSize: 13,
                  }}>
                    {(['home', 'away'] as const).map((side) => {
                      const link = meta.links?.[side];
                      return (
                        <div key={side} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                          <span style={{ width: 44, fontWeight: 600 }}>{side === 'home' ? '홈' : '어웨이'}</span>
                          {link ? (
                            <>
                              <span>#{link.analysis_request_id}</span>
                              {link.team_name ? <span style={{ color: 'var(--muted, #999)' }}>{link.team_name}</span> : null}
                              <span style={{
                                ...badgeStyle,
                                background: (link.plan?.tier ?? link.plan_tier) === 'basic' ? 'rgba(156,163,175,.16)' : 'rgba(192,132,252,.16)',
                                color: (link.plan?.tier ?? link.plan_tier) === 'basic' ? '#9ca3af' : '#c084fc',
                              }}>
                                {(link.plan?.tier ?? link.plan_tier) === 'basic' ? '하이라이트만' : 'xFP'}
                              </span>
                              {link.player_match ? (
                                <span
                                  style={{ fontSize: 12, color: link.player_match.startsWith('0/') ? '#f59e0b' : 'var(--muted, #999)' }}
                                  title="전송 시 이 팀 라인업으로 재매칭된 액션 수 — 0 이면 등번호가 라인업과 안 맞는 것"
                                >
                                  · 선수매칭 {link.player_match}
                                </span>
                              ) : null}
                              {link.callback_status ? (
                                <span style={{ fontSize: 12, color: link.callback_status === 'sent' ? '#22c55e' : 'var(--muted, #999)' }}>
                                  · {link.callback_status}
                                </span>
                              ) : null}
                              <button style={{ ...smallBtn, color: '#f87171' }} onClick={() => void removeLink(job, side)}>해제</button>
                            </>
                          ) : (
                            <span style={{ color: 'var(--muted, #777)' }}>미연결</span>
                          )}
                        </div>
                      );
                    })}
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <select
                        value={linkSide}
                        onChange={(e) => setLinkSide(e.target.value as 'home' | 'away')}
                        style={{ fontSize: 13, padding: '6px 8px', borderRadius: 6, background: 'var(--surface-card, #1b1b1f)', color: 'inherit', border: '1px solid var(--border-ghost, #2c2c32)' }}
                        disabled={linkBusy}
                      >
                        <option value="home">홈</option>
                        <option value="away">어웨이</option>
                      </select>
                      <input
                        value={linkRid}
                        onChange={(e) => setLinkRid(e.target.value)}
                        placeholder="analysisRequestId"
                        style={{ fontSize: 13, padding: '6px 8px', borderRadius: 6, background: 'var(--surface-card, #1b1b1f)', color: 'inherit', border: '1px solid var(--border-ghost, #2c2c32)', width: 160 }}
                        disabled={linkBusy}
                      />
                      <input
                        value={linkTeamId}
                        onChange={(e) => setLinkTeamId(e.target.value)}
                        placeholder="teamId (claim 실패 시 수동)"
                        style={{ fontSize: 13, padding: '6px 8px', borderRadius: 6, background: 'var(--surface-card, #1b1b1f)', color: 'inherit', border: '1px solid var(--border-ghost, #2c2c32)', width: 170 }}
                        disabled={linkBusy}
                      />
                      <input
                        value={linkTeamName}
                        onChange={(e) => setLinkTeamName(e.target.value)}
                        placeholder="팀명 (수동)"
                        style={{ fontSize: 13, padding: '6px 8px', borderRadius: 6, background: 'var(--surface-card, #1b1b1f)', color: 'inherit', border: '1px solid var(--border-ghost, #2c2c32)', width: 120 }}
                        disabled={linkBusy}
                      />
                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--muted, #999)' }}>
                        <input type="checkbox" checked={linkManual} onChange={(e) => setLinkManual(e.target.checked)} disabled={linkBusy} />
                        수동 (claim 생략)
                      </label>
                      <label
                        style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--muted, #999)' }}
                        title="이 사이드에 xFP(채점·씬모션)를 함께 보낼지 — claim 이 되면 신청 옵션이 우선한다. 끄면 클립 영상만 나간다"
                      >
                        <input type="checkbox" checked={linkXfp} onChange={(e) => setLinkXfp(e.target.checked)} disabled={linkBusy} />
                        xFP 산출
                      </label>
                      <button style={primaryBtn} onClick={() => void saveLink(job)} disabled={linkBusy}>
                        {linkBusy ? '연결 중…' : '연결'}
                      </button>
                    </div>
                    {linkMsg ? <div style={{ fontSize: 12, color: 'var(--muted, #999)', margin: 0 }}>{linkMsg}<ErrorFold message={linkMsg} /></div> : null}

                    <div style={{ borderTop: '1px dashed var(--border-ghost, #2c2c32)', paddingTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <span style={{ fontWeight: 600 }}>📋 경기기록지에서 라인업</span>
                        <input
                          type="file"
                          accept=".xlsx,.xlsm"
                          disabled={sheetBusy}
                          onChange={(e) => {
                            const f = e.target.files?.[0];
                            if (f) void loadSheets(job, f);
                          }}
                          style={{ fontSize: 12 }}
                        />
                        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--muted, #999)' }}>
                          <input type="checkbox" checked={sheetSwap} onChange={(e) => setSheetSwap(e.target.checked)} disabled={sheetBusy} />
                          홈/어웨이 뒤집기
                        </label>
                      </div>
                      {sheetRows.length ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          {sheetRows.map((s) => (
                            <div key={s.sheet} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
                              <span style={{ width: 74, color: 'var(--muted, #999)' }}>{s.sheet}</span>
                              {s.error ? (
                                <span style={{ color: '#f87171' }}>{s.error}</span>
                              ) : (
                                <>
                                  <span style={{ flex: 1 }}>
                                    {s.home?.team} ({s.home?.count}) vs {s.away?.team} ({s.away?.count})
                                  </span>
                                  <button
                                    style={smallBtn}
                                    disabled={sheetBusy || !s.usable}
                                    title={s.usable ? '이 시트의 라인업을 홈/어웨이에 넣는다' : '선수명단이 비어 있어 넣을 수 없습니다'}
                                    onClick={() => void applySheet(job, s.sheet)}
                                  >
                                    {s.usable ? '적용' : '명단 없음'}
                                  </button>
                                </>
                              )}
                            </div>
                          ))}
                        </div>
                      ) : null}
                      {sheetMsg ? <div style={{ fontSize: 12, color: 'var(--muted, #999)', margin: 0 }}>{sheetMsg}<ErrorFold message={sheetMsg} /></div> : null}
                      <p style={{ fontSize: 12, color: 'var(--muted, #777)', margin: 0 }}>
                        신청이 없는 사전 작업은 라인업이 비어 태깅 등번호 검증이 돌지 않습니다. 기록지 시트 하나가 경기 하나입니다.
                      </p>
                    </div>

                    <p style={{ fontSize: 12, color: 'var(--muted, #777)', margin: 0 }}>
                      전송(클립 검수·전송 탭)하면 연결된 사이드별로 각 팀 클립만, 그 팀 라인업으로 재매칭돼 나갑니다. 상대편 액션은 익명 처리됩니다.
                    </p>
                  </div>
                ) : null}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {selected ? (
        <div style={card}>
          <h3 style={{ fontSize: 15, margin: '0 0 8px', display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>태깅 — {selected.job_metadata?.display_name || selected.original_filename}</span>
            <span
              style={{ ...badgeStyle, background: planBadge(selected).bg, color: planBadge(selected).color }}
              title={planBadge(selected).title}
            >
              {planBadge(selected).label}
            </span>
          </h3>
          {planTier(selected) === 'basic' ? (
            <p style={{
              fontSize: 12, color: '#9ca3af', margin: '0 0 10px', padding: '8px 10px', borderRadius: 6,
              background: 'rgba(156,163,175,.10)', border: '1px dashed var(--border-ghost, #2c2c32)',
            }}>
              하이라이트만 신청입니다 — 태깅·클립 생성은 똑같이 하고 <strong>클립 검수·전송에 그대로 보관</strong>됩니다.
              다만 전송할 때 FPA 채점·씬모션이 실리지 않으니, <strong>FPA 를 찍지 않아도 됩니다</strong>(찍어두면
              나중에 유료 전환 시 재전송만으로 나갑니다).
            </p>
          ) : null}
          {/* ── 신청팀 ─────────────────────────────────────────────────
              영상만 보고 어느 팀을 담아야 하는지 매번 되짚지 않도록, 신청한 팀이 어느
              쪽이고 무슨 색 옷인지 태깅 내내 눈에 둔다. */}
          {selected?.job_metadata?.manifest?.team ? (
            <div
              style={{
                display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
                marginBottom: 10, padding: '8px 12px', borderRadius: 8,
                background: 'var(--surface-input, #16161a)',
                border: '1px solid var(--border-ghost, #2c2c32)',
              }}
            >
              {/* 우리(신청팀) 옷·이름·홈/어웨이 → vs → 상대 옷·이름 순서. 상대 옷 색이 우리 쪽에 붙어 있어
                  헷갈린다는 지적(12-11 앱 회의)으로 상대 표시를 상대 이름 옆으로 옮겼다. */}
              <JerseySwatch
                key={`team-${selected.id}`}
                argb={selected.job_metadata.manifest.team.jerseyColorArgb}
                uniform={selected.job_metadata.manifest.team.uniform}
                label={selected.job_metadata.manifest.matchKind === 'SCRIMMAGE' ? 'A팀 조끼' : '신청팀(우리)'}
              />
              <strong style={{ fontSize: 14 }}>
                {selected.job_metadata.manifest.team.teamName || '(팀명 없음)'}
              </strong>
              <SidePill side={fpaOurSide === 'home' ? 'home' : 'away'} />
              <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>vs</span>
              <JerseySwatch
                key={`opponent-${selected.id}`}
                argb={selected.job_metadata.manifest.opponent?.jerseyColorArgb}
                uniform={selected.job_metadata.manifest.opponent?.uniform}
                label={selected.job_metadata.manifest.matchKind === 'SCRIMMAGE' ? 'B팀 조끼' : '상대'}
              />
              {selected.job_metadata.manifest.opponent?.name ? (
                <>
                  <strong style={{ fontSize: 14 }}>{selected.job_metadata.manifest.opponent.name}</strong>
                  <SidePill side={fpaOurSide === 'home' ? 'away' : 'home'} />
                </>
              ) : null}
              {/* 신청에 적힌 최종 스코어 — 앱에 들어가 확인하지 않아도 되게. */}
              {requestedScore ? (
                <span
                  title="신청서에 적힌 최종 스코어 (홈 : 어웨이)"
                  style={{
                    fontSize: 13, fontWeight: 700, padding: '2px 10px', borderRadius: 6,
                    background: 'var(--surface, #101014)',
                    border: '1px solid var(--border-ghost, #2c2c32)',
                  }}
                >
                  최종 {requestedScore[0]} : {requestedScore[1]}
                </span>
              ) : null}
              {opponentUniformMissing(selected.job_metadata.manifest) ? (
                <span
                  style={{ fontSize: 12, color: '#f59e0b' }}
                  title="신청에 상대 유니폼 색이 없습니다. 영상에서 상대 옷 색을 보고 점수판 색을 맞추세요."
                >
                  상대 유니폼 색 없음 · 영상에서 확인
                </span>
              ) : null}
              {memberFill && memberFill.jobId === selected.id && (memberFill.members?.length || memberFill.added.length) ? (
                <span
                  style={{ fontSize: 12, color: '#b94b00', fontWeight: 600 }}
                  title={'신청 라인업에서 번호를 모르는 선발 자리입니다(앱의 \'정보 없는 선수\'). 이 작업의 모든 클립에 같은 번호로 보입니다.\n'
                    + '번호를 모르는 동안은 이 번호로 찍고(예: 103ss7), 영상에서 번호를 알아보면 그 번호로 찍으세요.\n'
                    + (memberFill.members ?? memberFill.added).map((p) => `${p.jerseyNumber} ${p.name}`).join('\n')}
                >
                  {(() => {
                    const list = memberFill.members?.length ? memberFill.members : memberFill.added;
                    const first = list[0];
                    const last = list[list.length - 1];
                    return list.length > 1
                      ? `번호 모르는 선수 ${list.length}명 = ${first.name}~${last.name.replace(/^\D+/, '')} (${first.jerseyNumber}~${last.jerseyNumber}) · 번호를 알아보면 그 번호로`
                      : `번호 모르는 선수 = ${first.name} (${first.jerseyNumber}) · 번호를 알아보면 그 번호로`;
                  })()}
                </span>
              ) : null}
              <span style={{ fontSize: 12, color: 'var(--muted, #666)', marginLeft: 'auto' }}>
                이 팀이 잘한 장면을 담습니다
              </span>
            </div>
          ) : null}

          {/* 유튜브 원본의 화질 — 무엇을 받았는지 보여 주고, 다시 받을 수 있게 한다.
              받은 실물을 여기 적는 이유: 이게 없으면 '원본이 흐리다' 를 파일을 직접
              열어 보기 전까지 확인할 방법이 없다 — 실제로 그것 때문에 한참 헤맸다. */}
          {sourceVideos.some((v) => v.source === 'YOUTUBE') ? (
            <div style={{
              margin: '0 0 10px', padding: '8px 10px', borderRadius: 8,
              background: 'var(--surface, #101014)',
              border: '1px solid var(--border-ghost, #2c2c32)',
              display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
            }}>
              <span style={{ fontSize: 12, fontWeight: 700 }}>유튜브 화질</span>
              <select
                value={ytMaxHeight}
                onChange={(e) => setYtMaxHeight(Number(e.target.value))}
                style={{
                  fontSize: 12, padding: '3px 6px', borderRadius: 6,
                  background: 'var(--bg, #0b0b0e)', color: 'inherit',
                  border: '1px solid var(--border-ghost, #2c2c32)',
                }}
              >
                {ytHeightChoices.map((h) => (
                  <option key={h} value={h}>{h}p 까지</option>
                ))}
              </select>
              <span style={{ fontSize: 11, color: 'var(--muted, #777)' }}>
                원본에 그 화질이 없으면 있는 것 중 가장 좋은 것을 받습니다
              </span>

              {/* 실제로 받아 온 것 */}
              {sourceVideos.filter((v) => v.source === 'YOUTUBE').map((v) => {
                const label = downloadedLabel(v);
                if (!label) return null;
                const low = (v.downloaded?.height ?? 0) < 720;
                return (
                  <span
                    key={v.videoId}
                    title="실제로 받아 온 영상"
                    style={{
                      fontSize: 11, padding: '2px 8px', borderRadius: 999,
                      background: low ? '#3b1d1d' : 'var(--bg, #0b0b0e)',
                      color: low ? '#fca5a5' : 'var(--muted, #999)',
                      border: '1px solid var(--border-ghost, #2c2c32)',
                    }}
                  >
                    받은 실물 {label}
                  </span>
                );
              })}

              {sourceVideos.some((v) => v.source === 'YOUTUBE' && v.url) ? (
                <button
                  style={{ ...smallBtn, marginLeft: 'auto' }}
                  onClick={() => void retryYoutubeFetch(true)}
                >
                  ↻ 이 화질로 다시 받기
                </button>
              ) : null}

              {/* 쿠키 상태. 파일이 있는 것과 쓸모가 있는 것은 다르다 — 로그아웃
                  상태로 뽑은 쿠키는 파일이 멀쩡해도 유튜브에겐 익명이라 저화질만
                  받힌다. 받기 전에 보이게 둔다. */}
              {ytCookieHealth ? (
                <span
                  style={{
                    fontSize: 11, padding: '2px 8px', borderRadius: 999,
                    background: ytCookieHealth.startsWith('로그인 쿠키 있음')
                      ? 'var(--bg, #0b0b0e)' : '#3b1d1d',
                    color: ytCookieHealth.startsWith('로그인 쿠키 있음')
                      ? 'var(--muted, #999)' : '#fca5a5',
                    border: '1px solid var(--border-ghost, #2c2c32)',
                  }}
                >
                  {ytCookieHealth}
                </span>
              ) : null}

              {/* 토큰 발급기. 이게 죽어 있으면 유튜브가 고화질 목록을 아예 안 준다 —
                  그래서 쿠키가 멀쩡해도 360p 가 받힌다. 실제로 그 일이 났다. */}
              {ytPotHealth ? (
                <span
                  style={{
                    fontSize: 11, padding: '2px 8px', borderRadius: 999,
                    background: ytPotHealth.startsWith('토큰 발급기 정상')
                      ? 'var(--bg, #0b0b0e)' : '#3b1d1d',
                    color: ytPotHealth.startsWith('토큰 발급기 정상')
                      ? 'var(--muted, #999)' : '#fca5a5',
                    border: '1px solid var(--border-ghost, #2c2c32)',
                  }}
                >
                  {ytPotHealth}
                </span>
              ) : null}

              {/* 저화질로 떨어졌으면 태깅을 시작하기 전에 알린다. 이걸 모르고
                  한 시간 태깅한 뒤에 알면 그 시간이 통째로 날아간다. */}
              {sourceVideos.filter((v) => v.lowQuality).map((v) => (
                <p
                  key={`low-${v.videoId}`}
                  style={{
                    flexBasis: '100%', margin: '2px 0 0', fontSize: 12,
                    color: '#fca5a5', lineHeight: 1.5,
                  }}
                >
                  ⚠ {v.lowQualityDetail || '요청한 화질보다 낮게 받아졌습니다.'}
                  {' '}원본 자체가 그 화질이 아니라면 유튜브가 이 서버를 막은 것입니다.
                  {' '}위 경고에 potoken·SABR 가 보이면 토큰 발급기 컨테이너부터 확인하세요.
                </p>
              ))}
            </div>
          ) : null}

          {/* 원본 실물 — 유튜브든 업로드든, 지금 이 작업이 무슨 영상을 쓰고 있는지.
              매니페스트가 UPLOAD 로 바뀌면 유튜브 상자가 사라지는데, 그때도 원본이
              무엇인지는 봐야 한다 — 그게 안 보여서 '흐리다' 의 원인을 또 못 짚었다. */}
          {sourceVideos.length ? (
            <p style={{
              margin: '0 0 8px', display: 'flex', alignItems: 'center',
              gap: 8, flexWrap: 'wrap', fontSize: 11, color: 'var(--muted, #888)',
            }}>
              {sourceVideos.map((v) => {
                const label = downloadedLabel(v);
                const low = (v.downloaded?.height ?? 0) > 0 && (v.downloaded?.height ?? 0) < 720;
                return (
                  <span
                    key={`src-${v.videoId}`}
                    title={v.s3Key || v.youtubeUrl || ''}
                    style={{
                      padding: '2px 8px', borderRadius: 999,
                      background: low ? '#3b1d1d' : 'var(--surface, #101014)',
                      color: low ? '#fca5a5' : 'inherit',
                      border: '1px solid var(--border-ghost, #2c2c32)',
                    }}
                  >
                    원본 {v.source === 'YOUTUBE' ? '유튜브' : '업로드'}
                    {' · '}{label || '실물 미측정'}
                  </span>
                );
              })}
            </p>
          ) : null}

          {/* FinePlay 가 원본을 바꿨을 때 — 태깅을 살린 채 원본만 갈아끼운다.
              클레임 잡은 지울 수 없고(저쪽 신청이 짝을 잃는다), 지울 수 있어도
              태깅이 통째로 날아간다. 그래서 매니페스트만 새로 받아 덮는다. */}
          {selected && (selected.job_metadata?.manifest?.videos || []).some((v) => v.fhlJob?.clips?.length) ? (
            <p style={{ margin: '0 0 10px', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 12, color: '#22c55e' }}>
                FHL 기록 있음 — 클립 {(selected.job_metadata?.manifest?.videos || []).reduce((a, v) => a + (v.fhlJob?.clips?.length || 0), 0)}개
                {selected.job_metadata?.fhl_import?.status === 'queued' ? ' · 그 구간으로 만들었음' : ''}
              </span>
              <button style={smallBtn} disabled={fhlBusy} onClick={() => void produceFromFhl(selected)}>
                {fhlBusy ? '만드는 중…' : 'FHL 구간으로 클립 만들기'}
              </button>
            </p>
          ) : null}

          {selected && !selected.job_metadata?.standalone ? (
            <p style={{
              margin: '0 0 10px', display: 'flex', alignItems: 'center',
              gap: 10, flexWrap: 'wrap',
            }}>
              <span style={{ fontSize: 12, color: 'var(--muted, #777)' }}>
                FinePlay 가 이 신청의 원본을 교체했다면, 태깅을 살린 채 원본만 바꿀 수 있습니다
              </span>
              <button style={smallBtn} onClick={() => void refreshManifest(selected)}>
                ⇵ 원본 교체 반영
              </button>
            </p>
          ) : null}

          {sourceError ? (
            <div style={{ fontSize: 13, color: '#ef4444', margin: '13px 0' }}>{sourceError}<ErrorFold message={sourceError} /></div>
          ) : failedFetch ? (
            <div
              style={{
                padding: 12, borderRadius: 8, fontSize: 13,
                background: 'rgba(239,68,68,0.12)', border: '1px solid rgba(239,68,68,0.4)',
                display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
              }}
            >
              <span>
                유튜브 영상을 받지 못했습니다 —{' '}
                <strong>{YT_REASON[String(failedFetch.fetch?.code)] || '다운로드에 실패했습니다'}</strong>
              </span>
              {failedFetch.youtubeUrl ? (
                <a
                  href={failedFetch.youtubeUrl}
                  target="_blank"
                  rel="noreferrer"
                  style={{ ...smallBtn, textDecoration: 'none' }}
                >
                  링크 열어 보기
                </a>
              ) : null}
              {/* onClick 이 넘기는 이벤트가 force 로 들어가면 안 된다 — 감싸서 부른다. */}
              <button style={smallBtn} onClick={() => void retryYoutubeFetch()}>다시 받기</button>
              {failedFetch.fetch?.code === 'YT_BLOCKED' ? (
                <span style={{ width: '100%', fontSize: 12, opacity: 0.85 }}>
                  영상은 멀쩡합니다. 서버 IP 가 막힌 것이라 다시 눌러도 같을 수 있습니다 —
                  유튜브 로그인 쿠키(YTDLP_COOKIES)를 서버에 두면 풀립니다.
                </span>
              ) : null}
              {/* 실제로 yt-dlp 가 뱉은 말. 분류가 틀릴 수 있으므로 원문을 같이 보여준다 —
                  '삭제됨' 이라는데 링크를 열면 멀쩡한 경우가 실제로 있었다. */}
              {failedFetch.fetch?.detail ? (
                <details style={{ width: '100%', fontSize: 11, opacity: 0.75 }}>
                  <summary style={{ cursor: 'pointer' }}>자세한 오류 보기</summary>
                  <pre style={{ whiteSpace: 'pre-wrap', margin: '6px 0 0', maxHeight: 160, overflow: 'auto' }}>
                    {failedFetch.fetch.detail}
                  </pre>
                </details>
              ) : null}
            </div>
          ) : pendingFetch ? (
            <div style={{ fontSize: 13, color: 'var(--muted, #999)' }}>
              {pendingFetch.fetch?.status === 'idle' ? (
                <p style={{ margin: '0 0 8px', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <span>
                    아직 받기 시작하지 않았습니다.
                    {' '}<span style={{ opacity: 0.75 }}>(이 기능이 생기기 전에 접수된 신청입니다)</span>
                  </span>
                  <button style={smallBtn} onClick={() => void retryYoutubeFetch()}>받기 시작</button>
                </p>
              ) : (
                <p style={{ margin: '0 0 8px' }}>
                  유튜브 영상을 받는 중입니다 — <strong>{pendingFetch.fetch?.percent ?? 0}%</strong>
                  {'  '}(풀경기는 몇 분 걸립니다. 이 화면을 열어 두면 다 받는 대로 재생됩니다)
                </p>
              )}
              <div
                style={{
                  height: 6, borderRadius: 3, background: 'var(--border-ghost, #2c2c32)',
                  display: pendingFetch.fetch?.status === 'idle' ? 'none' : 'block',
                }}
              >
                <div
                  style={{
                    width: `${Math.max(2, pendingFetch.fetch?.percent ?? 0)}%`,
                    height: '100%', borderRadius: 3, background: 'var(--accent, #3b82f6)',
                    transition: 'width .4s',
                  }}
                />
              </div>
            </div>
          ) : !sourceUrl ? (
            <p style={{ fontSize: 13, color: 'var(--muted, #999)' }}>원본 주소 가져오는 중...</p>
          ) : (
            <>
              {sourceVideos.length > 1 ? (
                <div style={{ display: 'flex', gap: 6, marginBottom: 8, flexWrap: 'wrap' }}>
                  {sourceVideos.map((v, i) => (
                    <button
                      key={v.videoId || i}
                      style={{
                        ...smallBtn,
                        ...(i === activeVideoIdx
                          ? { background: 'var(--accent, #3b82f6)', borderColor: 'transparent' }
                          : {}),
                      }}
                      onClick={() => switchVideo(i)}
                    >
                      {v.source === 'YOUTUBE' ? '▶ ' : ''}영상 {i + 1}
                      {v.durationSeconds ? ` (${fmt(v.durationSeconds)})` : ''}
                      {' · 태그 '}
                      {tags.filter((tag) => isClipTag(tag) && tag.videoIdx === i).length}
                    </button>
                  ))}
                  <span style={{ fontSize: 12, color: 'var(--muted, #999)', alignSelf: 'center' }}>
                    앱이 보낸 순서 = 경기 순서 — 클립 번호도 이 순서를 따릅니다
                  </span>
                </div>
              ) : null}
              {/* 유튜브 신청은 원본이 저쪽에 있다 — 태깅하다 원본을 확인해야 할 때
                  (화질·구간·소리) 주소를 찾으러 나가지 않게 여기 띄운다.
                  우리가 받아 둔 파일로 재생 중이라 이 링크는 '원본 보기' 용이다. */}
              {activeVideo?.source === 'YOUTUBE' && activeVideo.youtubeUrl ? (
                <div
                  style={{
                    display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8,
                    padding: '6px 10px', borderRadius: 6, fontSize: 12,
                    background: 'var(--surface-input, #16161a)',
                    border: '1px solid var(--border-ghost, #2c2c32)',
                  }}
                >
                  <span style={{ color: 'var(--muted, #999)' }}>유튜브 원본</span>
                  <a
                    href={activeVideo.youtubeUrl}
                    target="_blank"
                    rel="noreferrer"
                    style={{ color: 'var(--accent, #3b82f6)', wordBreak: 'break-all' }}
                  >{activeVideo.youtubeUrl}</a>
                  <button
                    style={{ ...smallBtn, padding: '1px 8px', fontSize: 11, marginLeft: 'auto' }}
                    onClick={() => {
                      void navigator.clipboard?.writeText(activeVideo.youtubeUrl as string);
                      setProduceMsg('유튜브 주소를 복사했습니다.');
                    }}
                  >복사</button>
                </div>
              ) : null}
              <video
                ref={videoRef}
                src={sourceUrl}
                controls
                // 태깅은 화면을 오래 들여다보는 작업이라 영상을 최대한 크게 띄운다.
                // 고정 px 대신 화면 높이 비례 — 아래 태깅 버튼·타임라인이 잘리지 않는 선.
                style={{ width: '100%', maxHeight: '68vh', minHeight: 360, background: '#000', borderRadius: 8 }}
                onLoadedMetadata={(e) => {
                  setDuration(e.currentTarget.duration || 0);
                  e.currentTarget.playbackRate = speed;
                  if (pendingSeekRef.current !== null) {
                    e.currentTarget.currentTime = pendingSeekRef.current;
                    pendingSeekRef.current = null;
                  }
                }}
                onTimeUpdate={(e) => {
                  const v = e.currentTarget;
                  setCurrent(v.currentTime);
                  // '보고 있는 클립' 표시는 재생 머리가 그 구간을 ±0.25초 넘어 벗어나면 푼다
                  // (끝에서 멈춘 뒤 다시 재생해 계속 흘러가는 경우). 스크럽은 onSeeking 이 푼다.
                  if (previewTagId) {
                    const seen = tags.find((t) => t.id === previewTagId);
                    if (!seen || (seen.videoIdx ?? 0) !== activeVideoIdx) {
                      if (!seen) setPreviewTagId(null);
                    } else {
                      const r = clipRangeOf(seen);
                      if (v.currentTime < r.start - 0.25 || v.currentTime > r.end + 0.25) setPreviewTagId(null);
                    }
                  }
                  // 클립 미리보기 중이면 끝시간에서 멈춘다
                  const stop = stopAtRef.current;
                  if (stop !== null && v.currentTime >= stop) {
                    stopAtRef.current = null;
                    v.pause();
                    // 끝점으로 되감는 이 seek 은 onSeeking 을 다시 때리는데, 그걸
                    // 사용자 스크럽으로 오인하면 방금 누른 태그 하이라이트(previewTagId)가
                    // 구간 끝나는 순간 꺼진다. 자가 유발로 표시해 보호한다(초기 seek 과 동일).
                    // 이미 정확히 끝점이면 쓰지 않는다 — 안 그러면 플래그가 남아 다음
                    // 사용자 스크럽을 삼킨다(no-op 쓰기는 seek 이벤트를 안 낸다).
                    if (v.currentTime > stop) {
                      autoSeekRef.current = true;
                      v.currentTime = stop;
                    }
                  }
                }}
                // 사용자가 직접 스크럽하면 미리보기 정지 예약을 푼다 —
                // 나중에 엉뚱한 지점에서 갑자기 멈추는 걸 막는다.
                // 미리보기가 스스로 건 seek 은 예외.
                onSeeking={() => {
                  if (autoSeekRef.current) { autoSeekRef.current = false; return; }
                  stopAtRef.current = null;
                  // 다른 데로 옮겼으니 더는 그 태그 구간이 아니다.
                  setPreviewTagId(null);
                }}
                onPlay={() => setPlaying(true)}
                onPause={() => setPlaying(false)}
              />
              {/* 하이라이트 바 — 수동 태깅·FHL 0.20.0 과 같은 모양(공용 컴포넌트).
                  영상마다 타임라인이 0부터라 **지금 틀고 있는 영상의 태그만** 그린다.
                  클립 추가 모드의 이미 만든 클립도 잠긴 태그(같은 영상 좌표)라 함께 보인다. */}
              <HighlightBar
                duration={duration}
                current={current}
                onSeek={(t) => seekTo(t)}
                viewingId={previewTagId}
                marks={tags
                  .filter((tag) => !tag.cardOnly && (tag.videoIdx ?? 0) === activeVideoIdx)
                  .map((tag) => {
                    const r = clipRangeOf(tag);
                    const side = tag.team === 'away' ? '원정' : '홈';
                    return {
                      id: tag.id,
                      t: tag.t,
                      color: tag.team === 'away' ? '#2158E8' : '#FF7400',
                      label: tag.scoreOnly ? `${side} 골(점수만)` : tag.goal ? `${side} 골` : `${side} 장면`,
                      goal: !!(tag.goal || tag.scoreOnly),
                      clip: tag.scoreOnly ? null : [r.start, r.end] as [number, number],
                    };
                  })}
                legend={[
                  { color: '#FF7400', label: '홈' },
                  { color: '#2158E8', label: '원정' },
                ]}
                periods={barPeriods}
                onPeriodDrop={movePeriodOnBar}
                onPeriodClick={(id) => { const t = tags.find((x) => x.id === id); if (t) openPeriodEditor(t); }}
              />
              {periodMsg ? <div style={{ marginTop: 6, fontSize: 12, color: 'var(--muted, #999)' }}>{periodMsg}</div> : null}
              {renderDraftStatus()}
              {/* 카드 창 — 태그가 하나도 없어도 열려야 한다(클립 전에 카드부터 두는 경우). */}
              {renderPeriodEditor()}
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginTop: 12 }}>
                <button style={btn} onClick={togglePlay}>{playing ? '⏸ 정지' : '▶ 재생'}</button>
                <label style={{ fontSize: 12, color: 'var(--muted, #999)', display: 'flex', alignItems: 'center', gap: 6 }}>
                  배속
                  <select
                    value={speed}
                    onChange={(e) => setSpeed(parseFloat(e.target.value))}
                    style={{ ...smallBtn, padding: '4px 6px' }}
                  >
                    {SPEEDS.map((s) => <option key={s} value={s}>{s}x</option>)}
                  </select>
                </label>
                {/* 버튼·단축키를 수동 태깅과 통일한다(기준=수동 태깅). 순서·키·색 모두 같게:
                    Q 홈 골 · W 홈 장면 · E 원정 장면 · R 원정 골. 수동의 일반(S) 태깅은
                    신청 작업엔 팀 없는 장면이 없어 넣지 않는다. '점수만'은 버튼에서 빼고
                    (수동과 동일) 아래 태그 목록의 종류 토글(장면→골→골·점수만)로만 바꾼다. */}
                <button
                  style={{ ...smallBtn, padding: '8px 12px', borderColor: '#FF7400' }}
                  title="홈 골 — Q (한글 ㅂ). 클립도 만들고 점수판도 올린다"
                  onClick={() => addTag('home', { goal: true })}
                >
                  <span style={{ color: '#FF7400', fontWeight: 700 }}>Q</span> 홈 골
                </button>
                <button
                  style={{ ...smallBtn, padding: '8px 12px', borderColor: '#FF7400' }}
                  title="홈 장면 — W (한글 ㅈ)"
                  onClick={() => addTag('home')}
                >
                  <span style={{ color: '#FF7400', fontWeight: 700 }}>W</span> 홈 장면
                </button>
                <button
                  style={{ ...smallBtn, padding: '8px 12px', borderColor: '#2158E8' }}
                  title="원정 장면 — E (한글 ㄷ)"
                  onClick={() => addTag('away')}
                >
                  <span style={{ color: '#2158E8', fontWeight: 700 }}>E</span> 원정 장면
                </button>
                <button
                  style={{ ...smallBtn, padding: '8px 12px', borderColor: '#2158E8' }}
                  title="원정 골 — R (한글 ㄱ). 클립도 만들고 점수판도 올린다"
                  onClick={() => addTag('away', { goal: true })}
                >
                  <span style={{ color: '#2158E8', fontWeight: 700 }}>R</span> 원정 골
                </button>
                <button
                  style={{ ...smallBtn, padding: '8px 12px', borderColor: '#14B8A6', borderStyle: 'dashed' }}
                  title="구간 카드 — T (한글 ㅅ). 지금 위치에 '전반전'·'후반전' 같은 카드를 둔다. 그 뒤 첫 클립 앞에 나온다(영상에 넣지 않음, 클립을 먼저 안 찍어도 됨)"
                  onClick={addPeriodAtPlayhead}
                >
                  <span style={{ color: '#14B8A6', fontWeight: 700 }}>T</span> 구간 카드
                </button>
                <span style={{ fontSize: 13, color: 'var(--muted, #999)' }}>
                  {fmt(current)} / {fmt(duration)}
                </span>
                <label style={{ fontSize: 12, color: 'var(--muted, #999)', display: 'inline-flex', alignItems: 'center', gap: 6, marginLeft: 'auto' }}>
                  앞 <input type="number" value={padBefore} min={0} max={60}
                    onChange={(e) => setPadBefore(Math.max(0, Number(e.target.value) || 0))} style={numInput} /> 초
                </label>
                <label style={{ fontSize: 12, color: 'var(--muted, #999)', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  뒤 <input type="number" value={padAfter} min={1} max={60}
                    onChange={(e) => setPadAfter(Math.max(1, Number(e.target.value) || 1))} style={numInput} /> 초
                </label>
              </div>

              {/* 지금까지 태깅한 클립으로 하이라이트를 만들면 몇 분짜리가 나오는지 —
                  '점수만' 태그는 클립을 안 만드니 뺀다(produce 와 같은 규칙). 버튼 줄과
                  클립 목록 사이에 둬서 태깅하면서 총 길이를 바로 확인하게 한다. */}
              {tags.some(isClipTag) ? (() => {
                const total = tags.reduce((sum, t) => {
                  if (!isClipTag(t)) return sum;
                  const r = clipRangeOf(t);
                  return sum + Math.max(0, r.end - r.start);
                }, 0);
                const clipCount = tags.filter(isClipTag).length;
                return (
                  <div style={{
                    marginTop: 10, display: 'flex', alignItems: 'center', gap: 8,
                    fontSize: 13, padding: '6px 10px', borderRadius: 6,
                    background: 'var(--surface, #101014)',
                    border: '1px solid var(--border-ghost, #2c2c32)',
                  }}>
                    <span style={{ color: 'var(--muted, #999)' }}>하이라이트 총 길이</span>
                    <strong style={{ fontSize: 15, fontVariantNumeric: 'tabular-nums' }}>{fmt(total)}</strong>
                    <span style={{ color: 'var(--muted, #666)' }}>· 클립 {clipCount}개</span>
                  </div>
                );
              })() : null}

              {existingError ? (
                <div style={{ marginTop: 10, fontSize: 13, color: '#f87171' }}>
                  {existingError}<ErrorFold message={existingError} />
                </div>
              ) : null}
              {appendMode && existing ? (
                <div style={{
                  marginTop: 10, padding: '8px 10px', borderRadius: 6, fontSize: 13,
                  border: '1px solid rgba(34,197,94,0.4)', background: 'rgba(34,197,94,0.06)',
                  display: 'flex', flexDirection: 'column', gap: 6,
                }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <strong>클립 추가</strong>
                    <span>
                      이미 만든 클립 {existing.clips.length}개는 잠겨 있습니다(번호·영상·액션 그대로).
                      새로 찍은 태그만 만들고, 번호는 {existing.nextKey || '다음 번호'}부터 붙습니다.
                    </span>
                    <button style={{ ...smallBtn, marginLeft: 'auto' }} onClick={leaveAppendMode}
                      title="잠긴 클립을 풀어 전체를 다시 만듭니다 — 찍어 둔 액션이 지워집니다">
                      처음부터 다시 태깅
                    </button>
                  </div>
                  <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                    시간 순서는 자동으로 맞춰집니다. 점수판·로고는 기존 클립과 같은 설정으로 그립니다
                    {existing.overlay ? ` (점수판 ${existing.overlay.scoreboard ? '켬' : '끔'} · 로고 ${existing.overlay.watermark ? '켬' : '끔'})` : ''}.
                    새 클립은 액션 없이 만들어지니 클립 검수에서 액션을 찍은 뒤 전송하세요.
                  </span>
                  {existing.deletedSegments.length ? (
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', fontSize: 12 }}>
                      <span style={{ color: 'var(--muted, #999)' }}>지운 클립 구간:</span>
                      {existing.deletedSegments.map((seg) => {
                        const vIdx = Math.max(0, sourceVideos.findIndex((v) => v.videoId === seg.sourceVideoId));
                        const added = tags.some((t) => !t.locked && t.videoIdx === vIdx
                          && Math.abs(clipRangeOf(t).start - seg.start) < 0.05
                          && Math.abs(clipRangeOf(t).end - seg.end) < 0.05);
                        return (
                          <button
                            key={`${seg.sourceVideoId}-${seg.start}`}
                            style={smallBtn}
                            disabled={added}
                            title={`${seg.formerKey ? `예전 ${seg.formerKey} · ` : ''}다시 넣으면 새 번호를 받습니다`}
                            onClick={() => readdDeleted(seg)}
                          >
                            {added ? '✓ ' : '+ '}
                            {sourceVideos.length > 1 ? `영상${vIdx + 1} ` : ''}
                            {fmt(seg.start)}~{fmt(seg.end)}
                            {seg.formerKey ? ` (${seg.formerKey.split('-').pop()})` : ''}
                          </button>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              ) : null}

              {tags.length ? (
                <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 6 }}>
                  {periodMsg || periodWarnings.length ? (
                    <div style={{ fontSize: 12, color: 'var(--muted, #999)', display: 'flex', flexDirection: 'column', gap: 2 }}>
                      {periodMsg ? <span>{periodMsg}</span> : null}
                      {periodWarnings.map((w) => <span key={w} style={{ color: '#f59e0b' }}>지난 전송: {w}</span>)}
                    </div>
                  ) : null}
                  {tags.map((tag, i) => <Fragment key={`row-${tag.id}`}>{renderPeriodRow(tag)}{tag.cardOnly ? null : tag.locked ? renderLockedTag(tag, i) : (
                    <div key={tag.id} style={{
                      display: 'flex', alignItems: 'center', gap: 10, fontSize: 13,
                      padding: '6px 10px', borderRadius: 6,
                      // 눌러서 재생한 줄 — 영상을 보다 돌아왔을 때 어디였는지 알 수 있게.
                      background: tag.id === previewTagId
                        ? 'rgba(59,130,246,0.14)'
                        : 'var(--surface-input, #16161a)',
                      boxShadow: tag.id === previewTagId
                        ? 'inset 3px 0 0 var(--accent, #3b82f6)'
                        : undefined,
                    }}>
                      <span style={{ color: 'var(--muted, #999)', width: 24 }}>{i + 1}</span>
                      {sourceVideos.length > 1 ? (
                        <span style={{ fontSize: 12, color: 'var(--muted, #999)', width: 40 }}>
                          영상{(tag.videoIdx ?? 0) + 1}
                        </span>
                      ) : null}
                      <button
                        style={{
                          ...smallBtn,
                          background: tag.team === 'home' ? 'var(--accent, #3b82f6)' : '#2158E8',
                          borderColor: 'transparent',
                        }}
                        title="클릭하면 홈/어웨이 전환"
                        onClick={() => toggleTagTeam(tag.id)}
                      >
                        {tag.team === 'home' ? '홈' : '어웨이'}
                      </button>
                      <button
                        style={{
                          ...smallBtn,
                          ...(tag.goal
                            ? { background: tag.scoreOnly ? 'transparent' : '#16a34a',
                                borderColor: tag.scoreOnly ? '#16a34a' : 'transparent',
                                color: tag.scoreOnly ? '#16a34a' : undefined }
                            : {}),
                        }}
                        title="일반 → 골 → 골(점수만) 순으로 바뀝니다. '점수만' 은 클립을 만들지 않고 점수판만 올립니다"
                        onClick={() => toggleTagGoal(tag.id)}
                      >
                        {tag.scoreOnly ? '골·점수만' : tag.goal ? '골' : '장면'}
                      </button>
                      {renderClipScore(i, tag.goal)}
                      <button
                        style={tag.id === previewTagId
                          ? { ...smallBtn, color: 'var(--accent, #3b82f6)', borderColor: 'var(--accent, #3b82f6)' }
                          : smallBtn}
                        title="클립 시작으로 이동해 끝까지 재생 — 실제 잘릴 구간을 그대로 확인"
                        onClick={() => previewClip(tag)}
                      >
                        {fmt(clipRangeOf(tag).start)} → {fmt(clipRangeOf(tag).end)}
                      </button>
                      {/* 이 클립이 몇 초짜리로 만들어지는지 — 수동 태깅처럼 길이를 바로 보여 준다. */}
                      <span
                        title="이 클립 길이(앞/뒤 패딩 반영)"
                        style={{ fontSize: 12, fontWeight: 700, color: 'var(--muted, #999)', fontVariantNumeric: 'tabular-nums' }}
                      >
                        {(() => { const r = clipRangeOf(tag); return fmt(Math.max(0, r.end - r.start)); })()}
                      </span>
                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 12, color: 'var(--muted, #999)' }}>
                        앞 <input
                          type="number" min={0} max={60}
                          value={tag.padBefore ?? ''}
                          placeholder={String(padBefore)}
                          title="이 클립만 앞 초 오버라이드 — 비우면 전역 기본값"
                          onChange={(e) => {
                            const v = e.target.value === '' ? undefined : Math.max(0, Number(e.target.value) || 0);
                            setTags((prev) => prev.map((x) => (x.id === tag.id ? { ...x, padBefore: v } : x)));
                          }}
                          style={numInput}
                        />
                      </label>
                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 12, color: 'var(--muted, #999)' }}>
                        뒤 <input
                          type="number" min={1} max={60}
                          value={tag.padAfter ?? ''}
                          placeholder={String(padAfter)}
                          title="이 클립만 뒤 초 오버라이드 — 비우면 전역 기본값"
                          onChange={(e) => {
                            const v = e.target.value === '' ? undefined : Math.max(1, Number(e.target.value) || 1);
                            setTags((prev) => prev.map((x) => (x.id === tag.id ? { ...x, padAfter: v } : x)));
                          }}
                          style={numInput}
                        />
                      </label>
                      {/* 구간을 직접 고친다. 앞/뒤 칸이 '시점 고정, 길이 조절' 이라면
                          이쪽은 '구간 고정, 시점은 80% 자리로 따라감' 이다. */}
                      {(() => {
                        const range = clipRangeOf(tag);
                        const timeCell: React.CSSProperties = {
                          ...numInput, width: 58, textAlign: 'center',
                          fontVariantNumeric: 'tabular-nums',
                        };
                        const box = (field: 'start' | 'end', value: number) => {
                          const key = `${tag.id}:${field}`;
                          return (
                            <input
                              type="text"
                              inputMode="numeric"
                              style={timeCell}
                              title={field === 'start' ? '클립 시작 (m:ss)' : '클립 끝 (m:ss)'}
                              value={rangeDraft?.key === key ? rangeDraft.text : fmt(value)}
                              onChange={(e) => setRangeDraft({ key, text: e.target.value })}
                              onFocus={(e) => e.currentTarget.select()}
                              onBlur={() => commitRange(tag, field)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter') { e.preventDefault(); e.currentTarget.blur(); }
                                if (e.key === 'Escape') { setRangeDraft(null); e.currentTarget.blur(); }
                              }}
                            />
                          );
                        };
                        return (
                          <span style={{
                            color: 'var(--muted, #999)', fontSize: 12,
                            display: 'inline-flex', alignItems: 'center', gap: 4,
                          }}>
                            클립 {box('start', range.start)} ~ {box('end', range.end)}
                          </span>
                        );
                      })()}
                      <button
                        style={{ ...smallBtn, marginLeft: 'auto' }}
                        onClick={() => setTags((prev) => prev.filter((x) => x.id !== tag.id))}
                      >
                        삭제
                      </button>
                      {appendMode ? (
                        <span style={{ ...badgeStyle, background: 'rgba(34,197,94,0.15)', color: '#22c55e' }}>새 클립</span>
                      ) : null}
                    </div>
                  )}</Fragment>)}
                </div>
              ) : (
                <p style={{ fontSize: 12, color: 'var(--muted, #999)', margin: '10px 0 0' }}>
                  영상을 보며 <strong>A</strong>(홈팀) / <strong>D</strong>(어웨이팀) 키 또는
                  태깅 버튼으로 하이라이트 지점을 찍으세요.
                </p>
              )}

              {/* 등급과 무관하게 태깅·클립 생성은 똑같이 한다 — 클립 결과에는 어느 쪽이든
                  그대로 보관되고, basic 은 '전송할 때 FPA 를 싣지 않는다' 는 차이뿐이다. */}
              <div style={{
                marginTop: 16, paddingTop: 16, borderTop: '1px solid var(--border-ghost, #2c2c32)',
              }}>
                <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 4 }}>
                  <span style={{ fontSize: 13, fontWeight: 600 }}>FPA dual 연결</span>
                  {fpaMatchId ? (
                    <>
                      <span style={{ fontSize: 13 }}>{fpaMatchName}</span>
                      <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                        씬 {fpaSceneCount ?? '?'}개
                      </span>
                      <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>우리 팀:</span>
                      {(['home', 'away'] as const).map((side) => (
                        <button
                          key={side}
                          style={fpaOurSide === side ? { ...smallBtn, background: 'var(--accent, #3b82f6)', borderColor: 'transparent' } : smallBtn}
                          onClick={() => setFpaOurSide(side)}
                        >
                          {fpaTeams[side]}
                        </button>
                      ))}
                      <button style={smallBtn} onClick={clearFpaLink}>해제</button>
                    </>
                  ) : (
                    <button style={smallBtn} onClick={() => void openFpaPicker()}>FPA 매치 연결</button>
                  )}
                </div>
                {!appendMode && fpaMatchId && fpaSceneCount !== null && clipTags.length > 0 && fpaSceneCount !== clipTags.length ? (
                  <p style={{ fontSize: 12, color: '#f59e0b', margin: '0 0 8px' }}>
                    클립 {clipTags.length}개 ↔ 씬 {fpaSceneCount}개 — 개수가 다르면 앞에서부터 순서대로만 매칭됩니다.
                  </p>
                ) : null}
                {fpaMsg ? (
                  <div style={{ fontSize: 12, color: '#f59e0b', margin: '0 0 8px' }}>{fpaMsg}<ErrorFold message={fpaMsg} /></div>
                ) : null}
                {fpaPickerOpen && !fpaMatchId ? (
                  <div style={{
                    margin: '4px 0 10px', maxHeight: 220, overflowY: 'auto', borderRadius: 6,
                    border: '1px solid var(--border-ghost, #2c2c32)',
                  }}>
                    {fpaMatches.length === 0 ? (
                      <p style={{ fontSize: 12, color: 'var(--muted, #999)', margin: 0, padding: 10 }}>
                        매치 목록 불러오는 중이거나 저장된 매치가 없습니다.
                      </p>
                    ) : fpaMatches.map((m) => (
                      <div key={m.id} style={{
                        display: 'flex', alignItems: 'center', gap: 8, fontSize: 13,
                        padding: '6px 10px', borderBottom: '1px solid var(--border-ghost, #2c2c32)',
                      }}>
                        <span style={{ fontSize: 11, color: 'var(--muted, #999)', width: 46 }}>{m.competition_class}</span>
                        <span>{m.name}</span>
                        <button
                          style={{ ...smallBtn, marginLeft: 'auto' }}
                          onClick={() => { setFpaPickerOpen(false); void applyFpaMatch(m.id, fpaMatchTeams(m).home + ' vs ' + fpaMatchTeams(m).away); }}
                        >
                          선택
                        </button>
                      </div>
                    ))}
                  </div>
                ) : null}
                {/* ── 오버레이 ─────────────────────────────────────────────
                    클립마다 새길 점수판과 우리 로고. 수동 태깅과 같은 코드로 그리므로
                    여기서 본 자리가 결과물의 자리다. */}
                <div
                  style={{
                    marginBottom: 14, padding: 12, borderRadius: 8,
                    background: 'var(--surface-input, #16161a)',
                    border: '1px solid var(--border-ghost, #2c2c32)',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                    <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        checked={scoreboard.enabled}
                        onChange={(e) => setScoreboard((p) => ({ ...p, enabled: e.target.checked }))}
                      />
                      점수판 새기기
                    </label>
                    <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                      {scoreboard.enabled
                        ? `골 태그를 찍은 순간 점수가 올라갑니다 — 최종 ${finalScore[0]} : ${finalScore[1]}`
                        : '클립마다 그 시점의 점수를 새깁니다.'}
                    </span>
                    {/* 찍은 골이 신청 스코어와 다르면 골 태그를 빠뜨렸다는 뜻이다.
                        막지는 않는다 — 시작 점수를 일부러 다르게 둔 경우도 있다. */}
                    {scoreboard.enabled && scoreMismatch && requestedScore ? (
                      <span
                        title="신청서의 최종 스코어와 다릅니다 — 골 태그를 빠뜨렸는지 확인하세요"
                        style={{ fontSize: 12, fontWeight: 700, color: '#f59e0b' }}
                      >
                        ⚠ 신청은 {requestedScore[0]} : {requestedScore[1]}
                      </span>
                    ) : null}

                    <span style={{ width: 1, height: 16, background: 'var(--border-ghost, #2c2c32)' }} />

                    <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13, fontWeight: 600 }}>
                      <input
                        type="checkbox"
                        checked={watermark.enabled}
                        onChange={(e) => setWatermark((p) => ({ ...p, enabled: e.target.checked }))}
                      />
                      우리 로고
                    </label>
                    {watermark.enabled ? (
                      <>
                        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
                          <span style={{ color: 'var(--muted, #999)' }}>투명도</span>
                          <input
                            type="range" min={5} max={100} step={5}
                            value={Math.round(watermark.opacity * 100)}
                            onChange={(e) => setWatermark((p) => ({ ...p, opacity: Number(e.target.value) / 100 }))}
                            style={{ width: 110 }}
                          />
                          <span style={{ color: 'var(--muted, #999)', width: 34 }}>
                            {Math.round(watermark.opacity * 100)}%
                          </span>
                        </label>
                        <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12 }}>
                          <span style={{ color: 'var(--muted, #999)' }}>크기</span>
                          <input
                            type="number" min={1} max={25} step={0.5}
                            value={watermark.sizePct}
                            onChange={(e) => setWatermark((p) => ({
                              ...p, sizePct: Math.max(1, Math.min(25, Number(e.target.value) || 1)),
                            }))}
                            style={{ ...smallBtn, width: 60, cursor: 'text' }}
                          />
                          <span style={{ color: 'var(--muted, #999)' }}>%</span>
                        </label>
                      </>
                    ) : null}
                  </div>

                  {scoreboard.enabled || watermark.enabled ? (
                    <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', alignItems: 'flex-start', marginTop: 12 }}>
                      {scoreboard.enabled ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                          {([
                            ['home', '홈', scoreboard.homeName, scoreboard.homeColor],
                            ['away', '원정', scoreboard.awayName, scoreboard.awayColor],
                          ] as const).map(([side, label, nameValue, colorValue]) => (
                            <div key={side} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                              <span style={{ fontSize: 12, color: 'var(--muted, #999)', width: 32 }}>{label}</span>
                              <input
                                type="text" maxLength={20}
                                placeholder={side === 'home' ? 'HOME' : 'AWAY'}
                                value={nameValue}
                                onChange={(e) => setScoreboard((p) => (side === 'home'
                                  ? { ...p, homeName: e.target.value }
                                  : { ...p, awayName: e.target.value }))}
                                style={{ ...smallBtn, width: 140, cursor: 'text' }}
                              />
                              <input
                                type="color" value={colorValue}
                                title={`${label} 팀 색`}
                                onChange={(e) => setScoreboard((p) => (side === 'home'
                                  ? { ...p, homeColor: e.target.value }
                                  : { ...p, awayColor: e.target.value }))}
                                style={{ width: 30, height: 26, padding: 0, border: 'none', background: 'none' }}
                              />
                            </div>
                          ))}
                          {boardPreviewUrl ? (
                            // eslint-disable-next-line @next/next/no-img-element
                            <img src={boardPreviewUrl} alt="점수판"
                                 style={{ width: 420, maxWidth: '100%', display: 'block' }} />
                          ) : (
                            // 서버 점수판 로딩 중 — 옛 ScoreboardPreview 를 깜빡 보여주지 않는다.
                            <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>점수판 그리는 중…</span>
                          )}
                          <p style={{ fontSize: 11, color: 'var(--muted, #999)', margin: 0 }}>
                            새겨질 점수판 (최종 점수 기준 · 기본형)
                          </p>
                        </div>
                      ) : null}

                      <OverlayPlacer
                        videoW={overlayVideo.w}
                        videoH={overlayVideo.h}
                        frameUrl=""
                        selected={activeOverlay}
                        onSelect={setActiveOverlay}
                        items={[
                          ...(scoreboard.enabled ? [{
                            key: 'board' as const,
                            label: '점수판',
                            place: boardPlacement(overlayVideo.w, overlayVideo.h,
                              scoreboard.sizePct, scoreboard.posX, scoreboard.posY,
                              false, scoreboard.logoSizePct, scoreboard.posPxX, scoreboard.posPxY),
                            recompute: (pct: number) =>
                              boardPlacement(overlayVideo.w, overlayVideo.h, pct, 0, 0,
                                false, scoreboard.logoSizePct),
                            sizePct: scoreboard.sizePct,
                            sizeRange: [10, 60] as [number, number],
                            // 끌면 비율로 잡고 적어 둔 픽셀 좌표는 푼다 — 안 그러면 제자리에 붙어 고장처럼 보인다.
                            onMove: (posX: number, posY: number) =>
                              setScoreboard((p) => ({ ...p, posX, posY, posPxX: null, posPxY: null })),
                            onResize: (sizePct: number, posX: number, posY: number) =>
                              setScoreboard((p) => ({ ...p, sizePct, posX, posY, posPxX: null, posPxY: null })),
                            render: (width: number) => (
                              boardPreviewUrl ? (
                                // eslint-disable-next-line @next/next/no-img-element
                                <img src={boardPreviewUrl} alt="점수판" style={{ width, display: 'block' }} />
                              ) : (
                                // 로딩 중엔 옛 점수판을 그리지 않고 자리만 잡는다(깜빡임 방지).
                                <div style={{ width, height: Math.round(width * 125 / 568) }} aria-hidden />
                              )
                            ),
                          }] : []),
                          ...(watermark.enabled ? [{
                            key: 'mark' as const,
                            label: '로고',
                            place: markPlacement(overlayVideo.w, overlayVideo.h,
                              watermark.sizePct, watermark.posX, watermark.posY),
                            recompute: (pct: number) =>
                              markPlacement(overlayVideo.w, overlayVideo.h, pct, 0, 0),
                            sizePct: watermark.sizePct,
                            sizeRange: [1, 25] as [number, number],
                            onMove: (posX: number, posY: number) => setWatermark((p) => ({ ...p, posX, posY })),
                            onResize: (sizePct: number, posX: number, posY: number) =>
                              setWatermark((p) => ({ ...p, sizePct, posX, posY })),
                            render: (width: number) => (
                              // eslint-disable-next-line @next/next/no-img-element
                              <img
                                src={MARK_SRC} alt="로고" draggable={false}
                                style={{ width, height: width * MARK_RATIO, opacity: watermark.opacity, display: 'block' }}
                              />
                            ),
                          }] : []),
                        ]}
                      />
                    </div>
                  ) : null}
                </div>

                <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                  {/* 전송 버튼은 두지 않는다 — FinePlay 전송은 클립 결과 탭 한 곳에서만
                      한다. 여기서 바로 보내면 구간을 다듬기 전에 나가고, 전송 창구가
                      둘로 갈려 무엇이 언제 나갔는지 한 곳에서 안 보인다. */}
                  <button style={primaryBtn} onClick={() => void produce()} disabled={producing || !clipTags.length || !!existingError}>
                    {producing ? '처리 중...' : appendMode
                      ? `➕ 새 클립 ${clipTags.length}개만 추가 생성 (기존 ${tags.filter((t) => t.locked).length}개는 그대로)`
                      : `🎬 클립 ${clipTags.length}개 생성 (클립 검수·전송에 보관)`}
                  </button>
                  <label style={{ fontSize: 13, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                    <input type="checkbox" checked={makeVertical} onChange={(e) => setMakeVertical(e.target.checked)} />
                    세로(9:16)도 생성
                  </label>
                  {produceMsg ? (
                    <span style={{ fontSize: 13, color: producing ? 'var(--muted, #999)' : '#22c55e' }}>{produceMsg}</span>
                  ) : null}
                  {!producing && producedLink && producedLink.jobId === selected.id ? (
                    <Link href={producedLink.href} style={{ fontSize: 13, fontWeight: 600 }}>클립 검수로 →</Link>
                  ) : null}
                </div>
                {producing ? (
                  <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                      <span style={{ fontSize: 13, fontWeight: 600 }}>서버에서 클립 렌더 · 업로드 중</span>
                      <LeaveBadge canLeave />
                    </div>
                    <ProgressBar indeterminate color="#22c55e" />
                    <p style={{ fontSize: 12, color: 'var(--muted, #999)', margin: 0 }}>
                      태깅한 구간만 서버로 보냈습니다. 렌더와 업로드는 서버가 하므로 탭을 닫아도 됩니다.
                    </p>
                  </div>
                ) : null}
                {produceError ? (
                  <div style={{
                    marginTop: 12, padding: 12, borderRadius: 8, fontSize: 13,
                    background: 'rgba(239,68,68,0.12)', border: '1px solid rgba(239,68,68,0.4)',
                  }}>
                    {produceError}
                    <ErrorFold message={produceError} />
                  </div>
                ) : null}
              </div>
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}
