'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import HighlightSubTabs from '../HighlightSubTabs';
import ScheduledSendControl, { ScheduledSendTag, type ScheduledSend } from '../ScheduledSendControl';
import SceneMotionView, { type SceneData } from '../../../../components/SceneMotionView';
import { apiFetch, apiJson, type SessionUser } from '../../../../lib/api';
import { errorDetail, errorFromResponse, errorMessage, foldRaw, FpcError, jobErrorMessage, warnRaw } from '../../../../lib/error-messages';
import { ErrorFold } from '../../../../components/ErrorNotice';

// 클립 결과: match → clip → action 3계층 열람/편집.
// 클립 상세에서 [FPA dual] 새 창으로 씬을 찍어 클립에 귀속시키고,
// 액션별 클립 내 구간(초)을 다듬은 뒤 매치 단위로 FinePlay에 재전송한다.

/** SUFA 2026 네 등급. 기록지 시트 코드의 첫 글자(S/A/B/L)가 그대로 등급이다 —
 *  'A-2R-2' 를 읽으면 대회가 정해진다. 새 시즌이 오면 여기만 고치면 된다. */
/** 아직 안 끝난 전송 상태 — 이때만 전송 버튼을 잠근다.
 *  거절·실패·취소는 **끝난 것**이므로 잠그면 안 된다. 다시 보낼 길이 막힌다. */
const COMP_PENDING = ['queued', 'sending'];

/** 진행률 한 줄. 없으면 빈 문자열 — 부르는 쪽이 그때 기본 문구를 쓴다. */
const compProgressText = (m?: MatchRow | null) => {
  const p = m?.competition_progress;
  if (!p || typeof p.percent !== 'number') return '';
  // 보내는 단계는 한 번에 끝나므로 %로 쪼갤 게 없다 — 그대로 알린다.
  if (p.phase === 'sending') return p.label || '보내는 중';
  return `${p.label || '처리 중'} · ${p.percent}%`;
};

const COMPETITIONS = [
  { grade: 'S', id: 'sufa-2026-S', name: '2026 SUFA SUPREME' },
  { grade: 'A', id: 'sufa-2026-A', name: '2026 SUFA ADVANCE' },
  { grade: 'B', id: 'sufa-2026-B', name: '2026 SUFA BASIC' },
  { grade: 'L', id: 'sufa-2026-L', name: '2026 SUFA LADIES' },
] as const;

/** 기록지에서 읽은 머리글. 전송 양식을 미리 채우는 데 쓴다. */
type RecordSheetMeta = {
  sheet?: string;
  grade?: string;
  round?: string;
  /** YYYY-MM-DD. 기록지에 시간은 없다 — 사람이 직접 넣는다. */
  played_date?: string;
  venue?: string;
};

/** 라커룸 자체전 묶음 하나의 전송 상태(ADR-X-0010). A팀 = 신청 라인업, B팀 = 반대편. */
type ScrimmageBundle = {
  side: 'home' | 'away';
  label: string;
  callback_status?: string | null;
  /** 이 팀 클립 수 / 표시용으로 같이 나간 상대 골 수. 아직 안 보냈으면 없다. */
  clips?: number | null;
  display_clips?: number | null;
  player_match?: string | null;
  /** 지금 클립 기준 이 묶음에 나갈 클립 수(이 팀 클립 / 상대 골 보기용). 서버가 전송과 같은 규칙으로 센다. */
  clip_count?: number | null;
  display_count?: number | null;
};

const SCRIMMAGE_LETTERS = ['A', 'B'] as const;
type ScrimmageLetter = (typeof SCRIMMAGE_LETTERS)[number];
const otherLetter = (letter: ScrimmageLetter): ScrimmageLetter => (letter === 'A' ? 'B' : 'A');

/** 자체전 묶음 이름 — "A팀(홈)". */
function bundleTitle(m: MatchRow, letter: ScrimmageLetter): string {
  return `${letter}팀(${m.scrimmage?.[letter]?.side === 'away' ? '어웨이' : '홈'})`;
}

/** 그 묶음 편의 팀 이름(경기 홈/원정 이름). 없으면 빈 문자열. */
function bundleTeamName(m: MatchRow, letter: ScrimmageLetter): string {
  return (m.scrimmage?.[letter]?.side === 'away' ? m.away_team : m.home_team) || '';
}

/** 묶음 전송 상태 한 단어. 원문은 title 로 본다. */
function bundleStatusText(status?: string | null): string {
  if (!status) return '안 보냄';
  if (status === 'sent') return '보냄';
  if (status.startsWith('failed')) return '실패';
  return status;
}

function bundleStatusColor(status?: string | null): string {
  if (!status) return 'var(--muted, #999)';
  if (status === 'sent') return '#22c55e';
  return status.startsWith('failed') ? '#f87171' : '#f59e0b';
}

/** "클립 3개 + B팀 골 1개" — 이 묶음에 나가는 것. */
function bundleClipText(letter: ScrimmageLetter, own: number, display: number): string {
  return `클립 ${own}개${display ? ` + ${otherLetter(letter)}팀 골 ${display}개` : ''}`;
}

function ScrimmageTag() {
  return (
    <span style={{
      fontSize: 11, fontWeight: 700, padding: '1px 6px', borderRadius: 5, whiteSpace: 'nowrap',
      background: 'rgba(245,158,11,.16)', color: '#f59e0b',
    }}>
      자체전
    </span>
  );
}

type MatchRow = {
  match_id: string | null;
  job_id: string;
  source_mode?: string;
  // 산출 지시 — basic(하이라이트만) 이면 전송에 채점·액션이 실리지 않는다.
  plan?: { tier: 'xfp' | 'basic'; options?: string[]; source?: string } | null;
  name: string;
  home_team: string;
  away_team: string;
  clip_count: number;
  callback_status?: string | null;
  /** 자체전이면 A팀·B팀 묶음별 상태. 자체전이 아니면 null — 전송 버튼이 하나다. */
  scrimmage?: Partial<Record<'A' | 'B', ScrimmageBundle>> | null;
  /** 클립 팀이 받는 팀을 가르는 잡인가 — 사전 작업·자체전·대회는 true, 일반 신청은 false. */
  clip_team_routes?: boolean;
  /** 대회 인입 전송 상태. 'queued'·'sending' 이면 아직 안 끝난 것이다.
   *  그 밖의 값(sent·contract-ok·rejected…·failed…·canceled…)은 전부 끝난 상태라,
   *  다시 보낼 수 있어야 한다. */
  competition_callback_status?: string | null;
  /** 전송이 어디까지 갔는지. **서버에 남는 값**이라 탭을 옮겼다 와도, 새로고침해도,
   *  다른 사람이 봐도 같은 값이 보인다. 안 돌고 있으면 없다. */
  competition_progress?: {
    phase?: string; done?: number; total?: number; percent?: number; label?: string;
  } | null;
  record_sheet?: RecordSheetMeta | null;
  analysis_request_id?: number | string;
  // 아카이브된 잡은 기본 목록에서 빠진다 — '아카이브 포함' 토글이나 아카이브 룸 딥링크로만 보인다.
  archived?: boolean;
  archived_at?: string | null;
  work_done?: boolean;
  work_done_at?: string | null;
  updated_at?: string | null;
};

type ClipRow = {
  id: string;
  order_index: number;
  team_side?: string | null;
  start_sec: number;
  end_sec: number;
  duration_seconds?: number | null;
  main_action?: string | null;
  // 운영자가 지정한 제목(오버라이드). null 이면 FPA 대표 액션 자동 제목이 나간다.
  title?: string | null;
  action_count: number;
  /** 신청 태깅 '클립 추가' 로 나중에 넣은 클립. 액션 없이 만들어지므로 여기서 찍어야 한다. */
  appended?: boolean;
  /** 씬모션 편집 설정이 '이 클립부터' 바뀌는 곳(전후반·홈 공격 방향·명단) — FPA dual 에서 바꾼 것. */
  settings_changes?: string[];
  thumbnail_url?: string;
  /** 자체전 묶음으로 불렀을 때만(?side=A|B) — own = 이 팀 클립, display = 상대 골(보기용). */
  scrimmage_role?: 'own' | 'display';
  is_goal?: boolean;
};

type ActionRow = {
  id?: number;
  seq: number;
  action: string;
  actionLabel: string;
  teamSide?: string | null;
  jersey?: string | null;
  playerId?: string | null;
  playerName?: string | null;
  xg?: number | null;
  xgot?: number | null;
  epv?: number | null;
  pc?: number | null;
  startOffset?: number | null;
  endOffset?: number | null;
  extra?: { isPrimary?: boolean } | null;
  // 24코드 표준 액션 ID(G1~S14) — 서버가 전송 규칙과 같은 로직으로 주석해 준다(검수용).
  actionCode?: string | null;
  // 정본 v0.1 Action xFP — 유효 Effect Action 만 값이 있다. 콘솔 표시 = 앱 전송값.
  xfpScore?: number | null;
  xfpPercentile?: number | null;
};

type ClipDetail = ClipRow & {
  job_id: string;
  match_id: string | null;
  our_side: string;
  team_labels: { home?: string; away?: string };
  /** 클립 팀이 받는 팀을 가르는 잡인가 — 일반 신청은 false(클립은 신청한 팀에게만 간다). */
  clip_team_routes?: boolean;
  video_url?: string;
  // 영상이 없을 때 이유 — NO_RENDERED_CLIP(렌더 클립 없음) | STORAGE_NOT_CONFIGURED(저장소 설정 없음)
  video_unavailable_reason?: string | null;
  actions: ActionRow[];
};

// xFP 검증 링크(?clipId=&t=&ts=) — 그 클립을 열고 t초(클립 시작 기준)부터 재생한다.
// ts: recorded(듀얼 기록 시각) | manual | inferred(추정) | unknown(출처 미상)
type LinkSeek = { clipId: string; t: number; ts: string };
const SEEK_SOURCE_LABEL: Record<string, string> = {
  recorded: '기록된 시각',
  manual: '직접 맞춘 시각',
  inferred: '추정 시각',
  unknown: '출처를 모르는 시각',
};
const VIDEO_REASON_LABEL: Record<string, string> = {
  NO_RENDERED_CLIP: '이 클립은 렌더된 영상이 없어 재생할 수 없습니다.',
  STORAGE_NOT_CONFIGURED: '영상 저장소가 설정되지 않아 재생할 수 없습니다.',
};

const card: React.CSSProperties = {
  background: 'var(--surface-card, #1b1b1f)',
  border: '1px solid var(--border-ghost, #2c2c32)',
  borderRadius: 'var(--radius-card, 10px)',
  padding: 16,
  marginBottom: 16,
};
const btn: React.CSSProperties = {
  fontSize: 13,
  whiteSpace: 'nowrap',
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
  width: 64,
  padding: '4px 6px',
  borderRadius: 6,
  border: '1px solid var(--border-ghost, #3a3a42)',
  background: 'var(--surface-input, #1b1b1f)',
  color: 'var(--text, #eee)',
  fontSize: 12,
};

/** 서버 경고 "scene-motion {clipKey}-a{seq}: {예외}" → 화면 한 줄. 원문은 자세히에 남긴다. */
function sceneMotionWarning(warnings: string[], clipId: string): string {
  const seqs = warnings.map((w) => w.match(/-a(\d+):/)?.[1]).filter((v): v is string => !!v);
  const where = seqs.length ? ` — 액션 ${seqs[0]}번${warnings.length > 1 ? ' 등' : ''}` : '';
  return foldRaw(`씬 모션 ${warnings.length}개를 불러오지 못했습니다${where}`, warnings.join('\n'), { '클립 ID': clipId });
}

function fmt(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '0:00';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

// ── 구간(세그먼트) ────────────────────────────────────────────────────────────
// 액션별 start/end 초를 손으로 치던 것을, 영상을 보며 자르고 끌어다 넣는 방식으로 바꾼다.
//
// **저장 형식은 그대로 '액션별 start/end' 다.** 구간은 화면에서만 쓰는 도구라 서버 API·앱
// 전송 계약이 하나도 안 바뀐다(PUT .../actions 그대로). 그래서 구간 경계는 저장된 액션
// offset 에서 되유도한다 — 액션이 들어 있는 칸은 새로고침해도 그대로 살아난다.
//
// 다만 **아직 액션을 안 넣은 칸**은 offset 에 흔적이 안 남아 되유도가 안 된다. 다 잘라놓고
// 나중에 채우는 방식으로 쓰면 그 빈 칸이 사라지므로, 그것만 브라우저에 따로 기억한다.
// localStorage 를 쓴 건 DB 스키마를 건드리지 않기 위해서고, 그래서 이 기억은 그 브라우저
// 안에서만 유효하다 — 액션이 든 칸은 서버 값에서 복원되니 협업에 문제가 없다.
const SEG_EPS = 0.05;          // 경계 비교 허용 오차(초). 값은 소수 첫째 자리까지만 쓴다.
const SEG_MIN = 0.2;           // 이보다 짧은 칸은 만들지 않는다.
const segStoreKey = (clipId: string) => `fla.clipSegments.${clipId}`;
const round1 = (v: number) => Math.round(v * 10) / 10;
const nearSec = (a: number | null | undefined, b: number) => a != null && Math.abs(a - b) <= SEG_EPS;

type Segment = { start: number; end: number };

// 장면 모션 목록 한 줄. url 은 이미 만든 mp4 가 있을 때만 온다(render_status=completed).
// none = 아직 아무도 다운로드를 누르지 않은 장면 — 화면은 sceneData 로 그린다.
type SceneMotionRow = {
  seq: number;
  url: string | null;
  sceneData?: SceneData | null;
  render_status?: 'none' | 'queued' | 'running' | 'completed' | 'failed' | string;
};

// 다운로드 응답. 200 = ready(url 있음), 202 = 만드는 중/대기열 가득/실패.
type MotionDownloadResponse = {
  status: 'ready' | 'queued' | 'running' | 'deferred' | 'failed' | string;
  url: string | null;
  preview_url?: string;
  filename: string;
  detail?: string;
};
type MotionDownloadState = { status: string; detail: string };

/** 경계 목록 → 칸 목록. 경계가 없으면 클립 전체가 한 칸이다(= 지금 동작). */
function segmentsFrom(splits: number[], duration: number): Segment[] {
  if (!(duration > 0)) return [];
  const bounds = [0, ...splits, duration]
    .filter((v) => Number.isFinite(v) && v >= 0 && v <= duration)
    .sort((a, b) => a - b);
  const out: Segment[] = [];
  for (let i = 0; i < bounds.length - 1; i += 1) {
    if (bounds[i + 1] - bounds[i] >= SEG_MIN) out.push({ start: bounds[i], end: bounds[i + 1] });
  }
  return out.length ? out : [{ start: 0, end: duration }];
}

/** 근접값을 하나로 접고 정렬. 되유도한 경계와 기억해 둔 경계를 합칠 때 쓴다. */
function mergeSplits(values: number[], duration: number): number[] {
  const out: number[] = [];
  for (const v of values.map(round1).sort((a, b) => a - b)) {
    if (!(v > SEG_EPS) || !(v < duration - SEG_EPS)) continue;
    if (out.length && v - out[out.length - 1] <= SEG_EPS) continue;
    out.push(v);
  }
  return out;
}

function TeamBadge({ side, labels }: { side?: string | null; labels?: { home?: string; away?: string } }) {
  if (side !== 'home' && side !== 'away') {
    return <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>팀 미지정</span>;
  }
  const label = side === 'home' ? (labels?.home || '홈') : (labels?.away || '어웨이');
  return (
    <span style={{
      fontSize: 12, fontWeight: 600, padding: '2px 8px', borderRadius: 6, color: '#fff',
      background: side === 'home' ? 'var(--accent, #3b82f6)' : '#7c3aed',
    }}>
      {side === 'home' ? '홈' : '어웨이'} · {label}
    </span>
  );
}

function ArchivedBadge() {
  return (
    <span style={{
      fontSize: 11, fontWeight: 700, padding: '1px 6px', borderRadius: 5,
      background: 'rgba(148,163,184,.18)', color: '#94a3b8',
    }}>
      보관됨
    </span>
  );
}

// 산출 지시 배지 — 작업 탭과 같은 세 갈래로 읽히게 맞춘다. 사전 작업은 tier 가
// xfp 지만 그건 태깅 기준일 뿐이라, 신청이 붙기 전까지 따로 세워야 운영자가
// "이건 아직 산출 범위가 안 정해진 건" 이라는 걸 안다.
function PlanBadge({ plan }: { plan?: MatchRow['plan'] }) {
  const view = plan?.source === 'standalone' ? 'standalone' : plan?.tier === 'basic' ? 'basic' : 'xfp';
  const { label, color, bg, title } = view === 'standalone'
    ? {
        label: '🔵 사전작업',
        color: '#a78bfa',
        bg: 'rgba(167,139,250,.16)',
        title: '사전 작업 — 태깅은 xFP 기준으로 하고, 전송 범위는 연결된 신청의 옵션이 정합니다',
      }
    : view === 'basic'
      ? {
          label: '⚪ 하이라이트만',
          color: '#9ca3af',
          bg: 'rgba(156,163,175,.16)',
          title: '하이라이트만 신청 — 전송에 액션·채점·씬모션이 실리지 않습니다',
        }
      : {
          label: '🟣 xFP',
          color: '#c084fc',
          bg: 'rgba(192,132,252,.16)',
          title: 'xFP 산출 신청 — 채점·씬모션까지 전송됩니다',
        };
  return (
    <span
      style={{
        fontSize: 11, fontWeight: 700, padding: '1px 6px', borderRadius: 5, whiteSpace: 'nowrap',
        background: bg, color,
      }}
      title={title}
    >
      {label}
    </span>
  );
}

// 씬모션 mp4 포함 체크 — 앱이 좌표(sceneData)로 다시 그리므로 분석관 화면에선 숨긴다(12-11 앱 회의).
// 값은 기본 꺼짐 그대로 쓰이고, 필요하면 true 로 되살린다.
const SHOW_SCENE_MOTION_MP4_OPTION = false;

export default function ClipResultsPage() {
  const [matches, setMatches] = useState<MatchRow[]>([]);
  const [selectedMatch, setSelectedMatch] = useState<MatchRow | null>(null);
  // 예약 전송 — 매치 ID별 걸린 예약(없으면 마지막 결과). 매치 목록과 따로 받는다.
  const [schedules, setSchedules] = useState<Record<string, ScheduledSend>>({});
  // 자체전은 A팀·B팀 묶음을 따로 연다(ADR-X-0010). 일반 경기는 null.
  const [selectedLetter, setSelectedLetter] = useState<ScrimmageLetter | null>(null);
  // 방금 상세로 열어 본 클립. 상세는 목록을 덮으므로, 돌아왔을 때 어디까지 봤는지
  // 표시해 둔다 — 같은 줄을 또 열거나 엉뚱한 줄을 지우는 걸 줄인다.
  const [lastOpenedId, setLastOpenedId] = useState<string>('');
  const [clips, setClips] = useState<ClipRow[]>([]);
  const [detail, setDetail] = useState<ClipDetail | null>(null);
  // 영상 src 는 클립이 바뀔 때만 갈아끼운다 — 아래 effect 참고.
  const [videoSource, setVideoSource] = useState<{ clipId: string; url: string } | null>(null);
  const [actions, setActions] = useState<ActionRow[]>([]);
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  const [motions, setMotions] = useState<SceneMotionRow[]>([]);
  const [motionMsg, setMotionMsg] = useState('');
  // 장면별 MP4 다운로드 진행 — 누른 장면만 들어 있다. MP4 는 이때 처음 만들어진다.
  const [motionDownloads, setMotionDownloads] = useState<Record<number, MotionDownloadState>>({});
  const activeClipId = useRef<string | null>(null);
  const motionRequest = useRef(0);
  // 다운로드 대기(폴링) 세대. 다른 클립으로 가거나 닫으면 올려서 이전 대기를 멈춘다 —
  // 같은 클립으로 금방 돌아와도 옛 대기가 살아 있다가 파일을 두 번 받지 않게.
  const motionDownloadEpoch = useRef(0);
  const matchRequest = useRef(0);
  // xFP 게이지 미리보기(iframe). 선택 클립의 actions/길이를 postMessage 로 넣어 준다.
  const gaugeFrame = useRef<HTMLIFrameElement | null>(null);
  const postGaugeClip = useCallback(() => {
    const win = gaugeFrame.current?.contentWindow;
    if (!win) return;
    const dur = detail?.duration_seconds || (detail ? Math.max(0, detail.end_sec - detail.start_sec) : 0);
    win.postMessage({ type: 'xfp-gauge-clip', actions, dur }, '*');
  }, [actions, detail]);
  useEffect(() => {
    const onMsg = (e: MessageEvent) => {
      if (e.data && (e.data as { type?: string }).type === 'xfp-gauge-ready') postGaugeClip();
    };
    window.addEventListener('message', onMsg);
    return () => window.removeEventListener('message', onMsg);
  }, [postGaugeClip]);
  useEffect(() => { postGaugeClip(); }, [postGaugeClip]);
  const closeDetail = () => {
    activeClipId.current = null;
    motionRequest.current += 1;
    motionDownloadEpoch.current += 1;
    setDetail(null);
    setMotions([]);
    setMotionDownloads({});
  };
  // 기본은 앱과 같은 네이티브 렌더. 'MP4로 보기'는 다운로드로 만들어 둔 mp4 가 화면과 같은지
  // 확인하는 용도다 — mp4 가 없는 장면은 서버에 만들라고 하지 않고 네이티브 렌더로 보여 준다.
  const [motionAsMp4, setMotionAsMp4] = useState(false);
  // 클립 팀(홈/어웨이) 수정 — 관리자 전용. 되돌리기 어려운 값이라 팝업으로 한 번 확인받는다.
  const [teamEdit, setTeamEdit] = useState<{ clip: ClipRow | ClipDetail; next: string | null } | null>(null);
  const [teamSaving, setTeamSaving] = useState(false);

  // FinePlay 전송은 SUPERADMIN 전용 — operator 에겐 버튼을 렌더하지 않는다 (서버 resend API 도 superadmin 게이트).
  const [role, setRole] = useState<SessionUser['role'] | null>(null);
  const [fromManualJob, setFromManualJob] = useState(false);
  useEffect(() => {
    setFromManualJob(new URLSearchParams(window.location.search).has('jobId'));
  }, []);
  const [showArchived, setShowArchived] = useState(false);
  // 씬모션 mp4 포함(기본 OFF). 앱은 sceneData 로 씬모션을 네이티브 재렌더하므로 mp4
  // (sceneMotionKey)는 보통 불필요하다 — 켰을 때만 전송 시 mp4 를 렌더·업로드해 싣는다.
  const [includeSceneMotionMp4, setIncludeSceneMotionMp4] = useState(false);
  // 대회 인입(competition-results) 전송 폼 — 사전 작업 매치를 신청 없이 앱으로 보낸다.
  const [compForm, setCompForm] = useState<
    {
      fpcCompetitionId: string; name: string; round: string;
      /** 날짜와 시간을 따로 든다 — 날짜는 기록지에서 오고, 시간은 거기 없어 직접 넣는다.
       *  둘 다 브라우저 기본 입력기를 쓴다(날짜는 달력, 시간은 시계). 값은 ISO 다. */
      playedDate: string; playedTime: string;
      venue: string;
    } | null
  >(null);
  // 제목 편집 중인 클립. null 이면 편집 중 아님. 비워서 저장하면 오버라이드 해제.
  const [titleEdit, setTitleEdit] = useState<{ id: string; value: string } | null>(null);
  const [titleSaving, setTitleSaving] = useState(false);
  // 구간 경계(초). 클립을 열 때 액션 offset + 기억해 둔 빈 칸에서 되유도한다 — 위 주석 참조.
  const [splits, setSplits] = useState<number[]>([]);
  // 드래그 중인 액션의 seq. 구간 칸에 떨어뜨리면 그 칸의 start/end 가 액션에 들어간다.
  const [dragSeq, setDragSeq] = useState<number | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  // 링크로 들어온 재생 시점 — 영상이 뜨면 한 번 옮기고 비운다. 안내 문구는 그 클립을 보는 동안 남긴다.
  const linkSeekRef = useRef<LinkSeek | null>(null);
  const [linkSeek, setLinkSeek] = useState<LinkSeek | null>(null);

  useEffect(() => {
    let active = true;
    apiJson<SessionUser>('/session/me')
      .then((data) => { if (active) setRole(data.role); })
      .catch(() => {});
    return () => { active = false; };
  }, []);

  // 아카이브 룸 '열어서 수정' 등 ?matchId= 딥링크 진입 시 해당 매치를 바로 연다 (최초 1회).
  const deepLinkDone = useRef(false);

  const loadSchedules = useCallback(async () => {
    try {
      const res = await apiJson<{ scheduled_sends: Record<string, ScheduledSend> }>('/highlight/clip-results/scheduled-sends');
      setSchedules(res.scheduled_sends || {});
      return res.scheduled_sends || {};
    } catch {
      // 예약 표시를 못 받아도 목록·전송은 그대로 쓴다.
      return undefined;
    }
  }, []);

  const loadMatches = useCallback(async (): Promise<MatchRow[] | undefined> => {
    // 딥링크 진입은 대상이 아카이브된 잡일 수 있으므로 항상 포함해서 받아온다 (표시는 아래에서 거른다).
    const params = new URLSearchParams(window.location.search);
    const target = deepLinkDone.current ? null : params.get('matchId');
    const targetJob = deepLinkDone.current ? null : params.get('jobId');
    const include = showArchived || !!target || !!targetJob;
    try {
      const rows = await apiJson<MatchRow[]>(
        `/highlight/clip-results/matches${include ? '?include_archived=1' : ''}`,
      );
      setMatches(rows);
      void loadSchedules();
      if (!deepLinkDone.current) {
        const m = targetJob ? rows.find((r) => r.job_id === targetJob)
          : target ? rows.find((r) => r.match_id === target) : null;
        if (m) {
          deepLinkDone.current = true;
          const side = String(params.get('side') || '').toUpperCase();
          const linkClip = params.get('clipId');
          if (linkClip) {
            const t = Number(params.get('t') || 0);
            const seek = { clipId: linkClip, t: Number.isFinite(t) && t > 0 ? t : 0, ts: params.get('ts') || 'unknown' };
            linkSeekRef.current = seek;
            setLinkSeek(seek);
          }
          void openMatch(m, side === 'B' ? 'B' : 'A').then((ok) => {
            if (ok && linkClip) void openClip(linkClip);
          });
        } else if (targetJob) {
          setMsg('아직 등록된 클립이 없습니다. 수동 결과물에서 연결 상태를 확인한 뒤 새로고침하세요.');
        } else {
          deepLinkDone.current = true;
        }
      }
      return rows;
    } catch (err) {
      setMsg(errorMessage(err, '목록을 불러오지 못했습니다. 다시 시도해 주세요.'));
      return undefined;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showArchived]);

  useEffect(() => { void loadMatches(); }, [loadMatches]);

  // 걸린 예약이 있으면 1분마다 다시 본다. 나갔거나 실패하면 전송 상태도 새로 받는다.
  const hasActiveSchedule = Object.values(schedules).some((s) => s.status === 'scheduled' || s.status === 'sending');
  const schedulesRef = useRef(schedules);
  schedulesRef.current = schedules;
  useEffect(() => {
    if (!hasActiveSchedule) return undefined;
    const timer = window.setInterval(() => {
      const before = schedulesRef.current;
      void loadSchedules().then((next) => {
        if (!next) return;
        const finished = Object.entries(next).some(([id, s]) => (s.status === 'sent' || s.status === 'failed')
          && (before[id]?.status === 'scheduled' || before[id]?.status === 'sending'));
        if (!finished) return;
        void loadMatches().then((rows) => {
          setSelectedMatch((prev) => {
            const fresh = prev && rows?.find((r) => r.match_id === prev.match_id);
            return prev && fresh ? { ...prev, ...fresh } : prev;
          });
        });
      });
    }, 60_000);
    return () => window.clearInterval(timer);
  }, [hasActiveSchedule, loadSchedules, loadMatches]);

  const onScheduleChange = (matchId: string, next: ScheduledSend | null, message: string) => {
    setSchedules((prev) => {
      const copy = { ...prev };
      if (next) copy[matchId] = next; else delete copy[matchId];
      return copy;
    });
    setMsg(message);
  };

  // 클립 목록. 자체전 묶음이면 서버가 그 묶음에 실제로 나가는 클립만 역할과 함께 준다 —
  // 화면에서 따로 거르지 않는다(전송과 같은 규칙).
  const fetchClips = (m: MatchRow, letter: ScrimmageLetter | null) => {
    const path = m.match_id ? `matches/${m.match_id}` : `jobs/${m.job_id}`;
    return apiJson<{ clips: ClipRow[] }>(`/highlight/clip-results/${path}/clips${letter ? `?side=${letter}` : ''}`);
  };

  // letter: 자체전이면 열 묶음(기본 A). 일반 경기는 무시된다.
  const openMatch = async (m: MatchRow, letter?: ScrimmageLetter | null) => {
    const request = ++matchRequest.current;
    const bundle = m.scrimmage ? (letter || 'A') : null;
    setSelectedMatch(m);
    setSelectedLetter(bundle);
    closeDetail();
    setClips([]);
    setMsg('');
    try {
      const res = await fetchClips(m, bundle);
      if (request !== matchRequest.current) return false;
      setClips(res.clips);
      return true;
    } catch (err) {
      if (request === matchRequest.current) setMsg(errorMessage(err, '클립 목록을 불러오지 못했습니다. 다시 시도해 주세요.'));
      return false;
    }
  };

  const openClip = useCallback(async (clipId: string) => {
    if (activeClipId.current !== clipId) {
      motionDownloadEpoch.current += 1;
      setDetail(null);
      setMotions([]);
      setMotionDownloads({});
    }
    activeClipId.current = clipId;
    setMsg('');
    try {
      const d = await apiJson<ClipDetail>(`/highlight/clip-results/clips/${clipId}`);
      if (activeClipId.current !== clipId) return;
      setDetail(d);
      setActions(d.actions);
      // 구간은 사람이 직접 나눈다 — 액션 offset 에서 자동으로 나누지 않는다(요청).
      // 저장해 둔 수동 경계(remembered)만 되살린다. 액션 start/end(전송 경계)는 그대로 유지된다.
      const duration = Number(d.duration_seconds || 0);
      let remembered: number[] = [];
      try {
        const raw = JSON.parse(window.localStorage.getItem(segStoreKey(clipId)) || '[]');
        if (Array.isArray(raw)) remembered = raw.filter((v) => typeof v === 'number');
      } catch {
        /* 사파리 프라이빗 등 — 기억이 없으면 구간 없이 통짜 */
      }
      setSplits(mergeSplits(remembered, duration));
    } catch (err) {
      setMsg(errorMessage(err, '클립을 불러오지 못했습니다. 다시 시도해 주세요.', { context: { '클립 ID': clipId } }));
    }
  }, []);

  // 프리사인이 만료(6시간)되거나 네트워크가 끊겨 재생이 실패하면, 그때만 새 서명을 받아 갈아끼우고
  // 보던 위치로 되돌려 놓는다. 평소에는 위 effect 가 URL 을 붙들고 있어 재생이 끊기지 않는다.
  const playedAtRef = useRef(0);      // 지금 보고 있는 위치(초)
  const restoreAtRef = useRef<number | null>(null);  // 재발급 직후 한 번만 되돌릴 위치
  const refreshVideoSource = useCallback(async (clipId: string) => {
    try {
      const d = await apiJson<ClipDetail>(`/highlight/clip-results/clips/${clipId}`);
      if (!d.video_url) return;
      restoreAtRef.current = playedAtRef.current;
      setVideoSource({ clipId, url: d.video_url });
    } catch {
      /* 재발급 실패는 조용히 둔다 — 사용자가 새로고침으로 다시 열 수 있다. */
    }
  }, []);

  // 서버는 좌표(sceneData)와 '이미 만든' mp4 주소만 준다. 상세를 연다고 mp4 를 만들지 않는다 —
  // 화면은 sceneData 로 그리고, mp4 는 'MP4 다운로드'를 누른 장면만 그때 만든다(downloadMotion).
  // 예전엔 열 때마다 장면 전부를 렌더 대기열에 넣어, 열어 보기만 한 클립 때문에 정작 받으려는
  // 장면이 뒤로 밀렸다.
  // mp4 저장소(S3) 사용 가능 여부 — 없으면 장면은 보이되 MP4 다운로드만 막는다(로컬 등).
  const [mp4Storage, setMp4Storage] = useState(true);
  const loadMotions = useCallback(async (clipId: string) => {
    const request = ++motionRequest.current;
    setMotions([]);
    setMotionMsg('장면 모션 불러오는 중…');
    try {
      const res = await apiJson<{ motions: SceneMotionRow[]; warnings: string[]; storage_configured?: boolean }>(
        `/highlight/clip-results/clips/${clipId}/scene-motions`,
      );
      if (activeClipId.current !== clipId || request !== motionRequest.current) return;
      setMotions(res.motions);
      // 필드가 없는 예전 응답은 S3 가 있는 것으로 본다(그때는 S3 가 없으면 목록 자체가 409 였다).
      setMp4Storage(res.storage_configured !== false);
      setMotionMsg(res.motions.length === 0
        ? '장면 모션 없음 — FPA dual 로 찍어 저장한 액션만 모션이 생성됩니다.'
        : (res.warnings?.length ? sceneMotionWarning(res.warnings, clipId) : ''));
    } catch (err) {
      if (activeClipId.current === clipId && request === motionRequest.current) {
        setMotionMsg(errorMessage(err, '장면 모션을 불러오지 못했습니다. 다시 시도해 주세요.', { context: { '클립 ID': clipId } }));
      }
    }
  }, []);

  // MP4 다운로드 = 그때 만들기. 서버가 202(만드는 중)를 주면 몇 초마다 다시 물어 진행을 보여 주고,
  // 다 만들어지면(200) 바로 내려받는다. 같은 장면은 서버 큐가 하나로 묶으므로 다시 눌러도
  // 렌더가 겹치지 않는다. 여러 장면을 동시에 걸어 둘 수 있다(장면별 상태).
  const downloadMotion = async (clipId: string, seq: number) => {
    const epoch = motionDownloadEpoch.current;
    const alive = () => activeClipId.current === clipId && motionDownloadEpoch.current === epoch;
    const setState = (state: MotionDownloadState | null) => {
      if (!alive()) return;
      setMotionDownloads((prev) => {
        const next = { ...prev };
        if (state) next[seq] = state; else delete next[seq];
        return next;
      });
    };
    setState({ status: 'requesting', detail: '' });
    // 워커가 장면 하나에 최대 5분·3번까지 시도한다. 그보다 넉넉히 기다리고 그 뒤엔 다시 누르게 한다.
    const deadline = Date.now() + 20 * 60 * 1000;
    try {
      while (alive()) {
        const res = await apiFetch(`/highlight/clip-results/clips/${clipId}/scene-motions/${seq}/download`);
        if (!res.ok) throw await errorFromResponse(res, { action: 'MP4를 만들지 못했습니다', fallback: 'MP4를 만들지 못했습니다. 1분 뒤 다시 눌러 주세요.', context: { '클립 ID': clipId, '액션': seq } });
        const body = await res.json() as MotionDownloadResponse;
        if (!alive()) return;
        if (res.status === 200 && body.url) {
          // S3 supplies attachment headers. Navigating avoids cross-origin blob/CORS limits.
          const link = document.createElement('a');
          link.href = body.url;
          link.download = body.filename;
          document.body.appendChild(link);
          link.click();
          link.remove();
          // 이제 있으니 'MP4로 보기' 에서도 영상으로 보인다.
          if (body.preview_url) {
            const previewUrl = body.preview_url;
            setMotions((prev) => prev.map((m) => (m.seq === seq ? { ...m, url: previewUrl, render_status: 'completed' } : m)));
          }
          setState(null);
          return;
        }
        if (body.status === 'failed') {
          setState({ status: 'failed', detail: jobErrorMessage(body.detail, 'MP4를 만들지 못했습니다. 1분 뒤 다시 눌러 주세요.', { '클립 ID': clipId, '액션': seq }) });
          return;
        }
        if (Date.now() > deadline) {
          setState({ status: 'failed', detail: '아직 만드는 중입니다. 잠시 뒤 다시 눌러 주세요.' });
          return;
        }
        setState({ status: body.status, detail: body.detail || '' });
        await new Promise((resolve) => window.setTimeout(resolve, 3000));
      }
    } catch (err) {
      setState({ status: 'failed', detail: errorMessage(err, 'MP4를 만들지 못했습니다. 1분 뒤 다시 눌러 주세요.', { context: { '클립 ID': clipId, '액션': seq } }) });
    }
  };

  // 영상 URL 은 S3 프리사인이라 조회할 때마다 서명이 달라진다. 액션을 새로 읽을 때마다(창 포커스,
  // dual 저장 알림, 새로고침 버튼) 새 URL 이 <video src> 에 꽂히면 브라우저가 미디어를 통째로 다시
  // 로드해 재생 위치가 0 으로 돌아간다 — 태깅 중 일시정지했다가 돌아오면 처음부터 재생되던 원인.
  // 같은 클립을 보고 있는 동안에는 처음 받은 URL 을 그대로 붙들어 둔다(유효기간 6시간).
  useEffect(() => {
    const url = detail?.video_url;
    if (!detail || !url) {
      setVideoSource(null);
      return;
    }
    setVideoSource((prev) => {
      if (prev && prev.clipId === detail.id) return prev;
      playedAtRef.current = 0;
      restoreAtRef.current = null;
      return { clipId: detail.id, url };
    });
  }, [detail]);

  // dual 팝업에서 저장하고 돌아오면(창 포커스) 액션을 다시 읽는다.
  useEffect(() => {
    if (!detail) return;
    const onFocus = () => { void openClip(detail.id); };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [detail, openClip]);

  // 분리 창의 FPA dual 에서 "클립에 저장" 시 postMessage 로 알려온다 — 액션 목록 즉시 갱신.
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.origin !== window.location.origin) return;
      const data = e.data as { type?: string; clipId?: string };
      if (data?.type === 'fpa-clip-saved' && detail && data.clipId === detail.id) {
        void openClip(detail.id);
        void loadMotions(detail.id);
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [detail, openClip, loadMotions]);

  // 대표 액션 지정/해제 — 저장 후 재전송하면 제목·mainAction 이 이 액션 기준이 된다.
  const setPrimaryAction = async (seq: number) => {
    if (!detail) return;
    setBusy(true);
    try {
      const res = await apiJson<{ primary_seq: number | null }>(
        `/highlight/clip-results/clips/${detail.id}/primary`,
        { method: 'POST', body: JSON.stringify({ seq }) },
      );
      setActions((prev) => prev.map((a) => ({
        ...a,
        extra: { ...(a.extra || {}), isPrimary: a.seq === res.primary_seq },
      })));
      setMsg(res.primary_seq == null
        ? '대표 지정 해제 — 자동 규칙(골>슈팅>… · 나중 액션 우선)으로 돌아갑니다. 재전송해야 반영됩니다.'
        : `액션 ${res.primary_seq} 를 대표로 지정했습니다. 재전송해야 반영됩니다.`);
    } catch (err) {
      setMsg(errorMessage(err, '대표 액션을 바꾸지 못했습니다. 다시 시도해 주세요.', { context: { '클립 ID': detail.id } }));
    } finally {
      setBusy(false);
    }
  };

  const setOffset = (idx: number, key: 'startOffset' | 'endOffset', value: string) => {
    const num = value === '' ? null : Number(value);
    setActions((prev) => prev.map((a, i) => (i === idx ? { ...a, [key]: Number.isFinite(num as number) ? num : null } : a)));
  };

  // 빈 칸까지 살아남게 경계를 브라우저에 남긴다. 액션이 든 칸은 서버 값에서 복원되므로
  // 이 기억이 없거나 다른 브라우저여도 작업 결과 자체는 안 잃는다.
  useEffect(() => {
    if (!detail) return;
    try {
      window.localStorage.setItem(segStoreKey(detail.id), JSON.stringify(splits));
    } catch {
      /* 저장 못 해도 기능은 그대로 — 빈 칸만 새로고침에서 사라진다 */
    }
  }, [detail, splits]);

  // duration_seconds 가 비어 있는 클립도 있어 start/end 로 보완한다 — 없으면 구간 기능이
  // 통째로 잠긴다.
  const clipDuration = Number(
    detail?.duration_seconds || (detail ? Math.max(0, detail.end_sec - detail.start_sec) : 0),
  );
  const segments = segmentsFrom(splits, clipDuration);
  /** 액션이 어느 칸에 있는가 — 칸 경계와 offset 이 맞으면 그 칸. 아니면 미배정(-1). */
  const segIndexOf = (a: ActionRow) =>
    segments.findIndex((s) => nearSec(a.startOffset, s.start) && nearSec(a.endOffset, s.end));

  const seekTo = (sec: number) => {
    const el = videoRef.current;
    if (!el) return;
    el.currentTime = Math.max(0, sec + 0.01);
  };

  // 재생 위치에서 칸을 나눈다. 잘린 칸에 있던 액션은 **앞쪽** 칸에 남는다 — 뒤로 갈 것만
  // 끌어다 옮기면 되게. (아무 액션도 없던 칸이면 옮길 것도 없다.)
  const splitHere = () => {
    if (!detail) return;
    if (!(clipDuration > 0)) { setMsg('클립 길이를 알 수 없어 구간을 나눌 수 없습니다.'); return; }
    const at = round1(videoRef.current?.currentTime ?? playedAtRef.current);
    if (at < SEG_MIN || at > clipDuration - SEG_MIN) {
      setMsg(`클립 처음·끝 ${SEG_MIN}초 안에서는 나눌 수 없습니다.`);
      return;
    }
    if (splits.some((s) => Math.abs(s - at) <= SEG_EPS)) {
      setMsg(`${at.toFixed(1)}초에는 이미 경계가 있습니다.`);
      return;
    }
    const cut = segments.find((s) => s.start < at && at < s.end);
    if (cut) {
      setActions((prev) => prev.map((a) => (nearSec(a.startOffset, cut.start) && nearSec(a.endOffset, cut.end)
        ? { ...a, endOffset: at }
        : a)));
    }
    setSplits(mergeSplits([...splits, at], clipDuration));
    setMsg(`${at.toFixed(1)}초에서 나눴습니다. 액션을 끌어다 넣으세요.`);
  };

  /** 경계 하나를 지운다 — 양옆 칸이 합쳐지고, 그 칸들의 액션은 합쳐진 칸으로 따라간다. */
  const removeSplit = (at: number) => {
    const merged = segments.filter((s) => nearSec(s.start, at) || nearSec(s.end, at));
    if (merged.length === 2) {
      const start = merged[0].start;
      const end = merged[1].end;
      setActions((prev) => prev.map((a) => (merged.some((s) => nearSec(a.startOffset, s.start) && nearSec(a.endOffset, s.end))
        ? { ...a, startOffset: round1(start), endOffset: round1(end) }
        : a)));
    }
    setSplits(splits.filter((s) => Math.abs(s - at) > SEG_EPS));
  };

  const clearSplits = () => {
    // 모든 액션의 offset 까지 지우므로 한 번 확인받는다 — 손으로 맞춰둔 값도 같이 날아간다.
    if (!window.confirm('구간과 모든 액션의 시작·끝 초를 지웁니다. 계속할까요?')) return;
    setSplits([]);
    setActions((prev) => prev.map((a) => ({ ...a, startOffset: null, endOffset: null })));
    setMsg('구간을 모두 지웠습니다. 저장하면 균등 분할로 나갑니다.');
  };

  /** 드래그한 액션을 칸에 넣는다. segIndex 가 null 이면 미배정으로 되돌린다. */
  const dropOnSegment = (segIndex: number | null) => {
    if (dragSeq == null) return;
    const seg = segIndex == null ? null : segments[segIndex];
    setActions((prev) => prev.map((a) => (a.seq === dragSeq
      ? { ...a, startOffset: seg ? round1(seg.start) : null, endOffset: seg ? round1(seg.end) : null }
      : a)));
    setDragSeq(null);
  };

  const saveOffsets = async () => {
    if (!detail) return;
    setBusy(true);
    try {
      const res = await apiJson<{ actions: ActionRow[] }>(
        `/highlight/clip-results/clips/${detail.id}/actions`,
        { method: 'PUT', body: JSON.stringify({ actions }) },
      );
      setActions(res.actions);
      setMsg('액션 저장 완료');
    } catch (err) {
      setMsg(errorMessage(err, '액션을 저장하지 못했습니다. 다시 시도해 주세요.', { context: { '클립 ID': detail.id } }));
    } finally {
      setBusy(false);
    }
  };

  // 목록 제목은 Match.name → job display_name 순으로 정해진다.
  // 서버가 둘 다 갱신하므로 여기선 잡 기준으로만 보내면 된다.
  const renameMatch = async () => {
    if (!selectedMatch) return;
    const next = window.prompt(
      selectedMatch.scrimmage ? '클립 결과 제목 — A팀·B팀 버전 둘 다 바뀝니다' : '클립 결과 제목',
      selectedMatch.name || '',
    );
    if (next === null) return;
    const name = next.trim();
    if (!name || name === selectedMatch.name) return;
    setBusy(true);
    setMsg('');
    try {
      await apiJson(`/highlight/clip-results/${selectedMatch.job_id}/name`, {
        method: 'PATCH',
        body: JSON.stringify({ name }),
      });
      setSelectedMatch({ ...selectedMatch, name });
      setMsg(`제목을 "${name}" 로 바꿨습니다.`);
      await loadMatches();
    } catch (err) {
      setMsg(errorMessage(err, '제목을 바꾸지 못했습니다. 다시 시도해 주세요.', { context: { '작업 ID': selectedMatch.job_id } }));
    } finally {
      setBusy(false);
    }
  };

  // 작업 완료: 아카이브의 전제다. FPA 가 덜 찍혔으면 서버가 409 로 현황을 알려주고,
  // 여기서 확인을 받아 force 로 다시 부른다 — 누락 방지는 남기되 판단은 사람이 한다.
  const toggleWorkDone = async (done: boolean) => {
    if (!selectedMatch) return;
    setBusy(true);
    setMsg('');
    const call = (force: boolean) => apiJson<{ work_done: boolean; fpa_acted: number; fpa_total: number }>(
      `/highlight/fineplay-jobs/${selectedMatch.job_id}/work-done`,
      { method: 'POST', body: JSON.stringify({ done, force }) },
    );
    try {
      let res;
      try {
        res = await call(false);
      } catch (err) {
        // FPA 미완 경고 — 사용자가 확인하면 그대로 진행한다. 다른 오류는 그대로 띄운다.
        // 번역된 message 가 아니라 서버 원문(detail)으로 판정한다.
        const detail = errorDetail(err);
        if (!done || !detail.includes('FPA 데이터가')) throw err;
        warnRaw('작업 완료 FPA 확인', err instanceof FpcError ? err : { detail });
        const coverage = detail.match(/FPA 데이터가\s*(\d+)\s*\/\s*(\d+)/);
        const counts = coverage ? ` (${coverage[1]}/${coverage[2]} 클립)` : '';
        if (!window.confirm(`FPA 분석이 덜 된 클립이 있습니다${counts}.\n\n그래도 작업 완료로 표시할까요?`)) {
          setMsg('작업 완료를 취소했습니다.');
          return;
        }
        res = await call(true);
      }
      setSelectedMatch({ ...selectedMatch, work_done: res.work_done });
      setMsg(res.work_done
        ? `작업 완료 — FPA ${res.fpa_acted}/${res.fpa_total} 클립. 이제 보관할 수 있습니다.`
        : '작업 완료 해제 — 다시 작업 중으로 표시됩니다.');
      await loadMatches();
    } catch (err) {
      setMsg(errorMessage(err, '작업 완료를 바꾸지 못했습니다. 다시 시도해 주세요.', { context: { '작업 ID': selectedMatch.job_id } }));
    } finally {
      setBusy(false);
    }
  };

  // 잘못 만든 클립 되돌리기. 영상(S3)은 남긴다 — 같은 키로 다시 만들면 덮어쓰이고,
  // 안 만들면 보관비 정리('원본 삭제')가 따로 있다.
  const deleteClip = async (clip: ClipRow) => {
    // 몇 번인지만 묻지 않는다 — 제목과 구간까지 보여 줘야 '아랫줄을 누른' 실수를
    // 이 단계에서 알아챌 수 있다.
    if (!window.confirm(
      `${clip.order_index + 1}번 클립을 지울까요?\n\n`
      + `  ${clip.title || '(제목 없음)'}\n`
      + `  ${fmt(clip.start_sec)} ~ ${fmt(clip.end_sec)}\n\n`
      + `태깅한 액션 ${clip.action_count}개도 같이 지워집니다. 되돌릴 수 없습니다.`
      // 자체전 골 클립은 상대 팀 버전에도 보기용으로 나간다 — 같이 빠진다.
      + (selectedLetter && clip.is_goal ? `\n\n골 클립이라 ${otherLetter(selectedLetter)}팀 버전의 보기용 골도 같이 빠집니다.` : ''),
    )) return;
    setBusy(true);
    setMsg('');
    try {
      await apiJson(`/highlight/clip-results/clips/${clip.id}`, { method: 'DELETE' });
      setMsg(selectedMatch?.source_mode === 'manual'
        ? `클립 ${clip.order_index + 1}번과 해당 분석을 클립 검수·전송에서 지웠습니다. 수동 결과물의 합본과 원본 클립은 유지됩니다.`
        : `클립 ${clip.order_index + 1}번을 지웠습니다 — 다시 만들려면 신청·태깅 탭에서 태깅 후 클립 생성하세요.`);
      closeDetail();
      if (selectedMatch) await openMatch(selectedMatch, selectedLetter);
      await loadMatches();
    } catch (err) {
      setMsg(errorMessage(err, '클립을 지우지 못했습니다. 다시 시도해 주세요.', { context: { '클립 ID': clip.id } }));
    } finally {
      setBusy(false);
    }
  };

  // 처음부터 다시 만들 때 — 클립·액션만 비우고 잡(원본·태깅 설정)은 남긴다.
  const deleteAllClips = async () => {
    if (!selectedMatch) return;
    if (!window.confirm(
      (selectedMatch.scrimmage
        ? '이 자체전의 클립을 A팀·B팀 버전 둘 다 전부 지울까요?\n'
        : `이 매치의 클립 ${clips.length}개를 전부 지울까요?\n`)
      + '태깅한 액션도 같이 지워집니다. 되돌릴 수 없습니다.\n\n'
      + '원본 영상과 작업은 남으므로 신청·태깅 탭에서 다시 태깅할 수 있습니다.',
    )) return;
    setBusy(true);
    setMsg('');
    try {
      const res = await apiJson<{ deleted: number }>(
        `/highlight/clip-results/matches/${selectedMatch.job_id}/clips`,
        { method: 'DELETE' },
      );
      setMsg(`클립 ${res.deleted}개를 지웠습니다 — 신청·태깅 탭에서 다시 태깅하세요.`);
      setDetail(null);
      setSelectedMatch(null);
      setSelectedLetter(null);
      await loadMatches();
    } catch (err) {
      setMsg(errorMessage(err, '클립을 지우지 못했습니다. 다시 시도해 주세요.', { context: { '작업 ID': selectedMatch.job_id } }));
    } finally {
      setBusy(false);
    }
  };


  // 아카이브: 이 매치를 클립 결과·FinePlay 작업 목록에서 빼 '아카이브' 룸으로 보낸다 (데이터는 그대로).
  // 해제하면 양쪽 목록으로 돌아온다. 서버는 '작업 완료' 여부만 본다.
  const toggleArchive = async (archived: boolean) => {
    if (!selectedMatch) return;
    setBusy(true);
    setMsg('');
    try {
      await apiJson(`/highlight/fineplay-jobs/${selectedMatch.job_id}/archive`, {
        method: 'POST',
        body: JSON.stringify({ archived }),
      });
      setSelectedMatch({ ...selectedMatch, archived });
      setMsg(archived
        ? "보관 완료 — 클립 검수·전송 목록에서 빠지고 '보관함' 탭에서 관리합니다. 이 화면에선 계속 수정할 수 있습니다."
        : '보관 해제 — 클립 검수·전송과 신청·태깅 목록으로 돌아왔습니다.');
      await loadMatches();
    } catch (err) {
      setMsg(errorMessage(err, '보관 상태를 바꾸지 못했습니다. 다시 시도해 주세요.', { context: { '작업 ID': selectedMatch.job_id } }));
    } finally {
      setBusy(false);
    }
  };

  // 클립 귀속 팀 변경. 사전 작업·자체전·대회는 이 값이 전송 대상 팀을 가르고(사이드별로 나눠
  // 보낸다), 일반 신청은 앱의 우리 팀 장면/상대 팀 장면만 가른다(clip_team_routes).
  // 태깅 때 잘못 고른 것을 여기서 바로잡는다. 서버가 잡 메타데이터까지 함께 고쳐
  // 클립을 다시 만들어도 되돌아가지 않는다.
  const saveTeam = async () => {
    if (!teamEdit || teamSaving) return;
    setTeamSaving(true);
    try {
      const res = await apiJson<{ clip_id: string; team_side: string | null; metadata_synced: boolean }>(
        `/highlight/clip-results/clips/${teamEdit.clip.id}/team`,
        { method: 'PATCH', body: JSON.stringify({ team_side: teamEdit.next }) },
      );
      setClips((prev) => prev.map((c) => (c.id === res.clip_id ? { ...c, team_side: res.team_side } : c)));
      setDetail((prev) => (prev && prev.id === res.clip_id ? { ...prev, team_side: res.team_side } : prev));
      setTeamEdit(null);
      // 자체전은 팀이 바뀌면 어느 버전에 나가는지도 바뀐다 — 이 버전 목록을 서버에서 다시 받는다.
      let moved = '';
      if (selectedMatch && selectedLetter) {
        const fresh = await fetchClips(selectedMatch, selectedLetter);
        setClips(fresh.clips);
        const still = fresh.clips.find((c) => c.id === res.clip_id);
        if (!still || still.scrimmage_role === 'display') {
          moved = ` · 이제 ${otherLetter(selectedLetter)}팀 클립입니다`;
          if (detail?.id === res.clip_id) closeDetail();
        }
      }
      setMsg(
        `클립 팀 변경 — ${res.team_side === 'home' ? '홈' : res.team_side === 'away' ? '어웨이' : '팀 미지정'}`
        + (res.metadata_synced ? '' : ' (⚠ 작업 메타데이터에서 이 클립을 못 찾아, 클립을 다시 만들면 되돌아갑니다)')
        + moved
        + ' · 앱에 반영하려면 전송하세요.',
      );
    } catch (err) {
      setMsg(errorMessage(err, '팀을 바꾸지 못했습니다. 다시 시도해 주세요.', { context: { '클립 ID': teamEdit.clip.id } }));
    } finally {
      setTeamSaving(false);
    }
  };

  // 저장만 한다 — 앱에 반영하려면 위 'FinePlay로 전송' 을 눌러야 한다.
  // clipKey 가 멱등키라 재전송하면 제목만 바뀐 채로 덮어써진다.
  const saveTitle = async () => {
    if (!titleEdit || titleSaving) return;
    setTitleSaving(true);
    try {
      const res = await apiJson<{ clip_id: string; title: string | null }>(
        `/highlight/clip-results/clips/${titleEdit.id}/title`,
        { method: 'PATCH', body: JSON.stringify({ title: titleEdit.value.trim() }) },
      );
      setClips((prev) => prev.map((c) => (c.id === res.clip_id ? { ...c, title: res.title } : c)));
      // 목록·상세 어느 쪽에서 고쳤든 양쪽 다 맞춘다 — 상세에서 고치고 목록으로
      // 돌아갔을 때 옛 제목이 남아 있으면 저장이 안 된 줄 안다.
      setDetail((prev) => (prev && prev.id === res.clip_id ? { ...prev, title: res.title } : prev));
      setTitleEdit(null);
      setMsg(res.title ? '제목 저장 — 전송해야 앱에 반영됩니다.' : '제목 해제 — 자동 제목으로 돌아갑니다.');
    } catch (err) {
      setMsg(errorMessage(err, '제목을 저장하지 못했습니다. 다시 시도해 주세요.', { context: { '클립 ID': titleEdit.id } }));
    } finally {
      setTitleSaving(false);
    }
  };

  // 클립 목록과 상세에서 같은 편집기를 쓴다 — 어디서 열든 고치는 방법이 같아야 한다.
  const renderTitle = (c: { id: string; title?: string | null; main_action?: string | null }) =>
    (titleEdit?.id === c.id ? (
      <input
        autoFocus
        value={titleEdit.value}
        maxLength={60}
        placeholder={c.main_action || '클립 제목'}
        onChange={(e) => setTitleEdit({ id: c.id, value: e.target.value })}
        onKeyDown={(e) => {
          if (e.key === 'Enter') void saveTitle();
          if (e.key === 'Escape') setTitleEdit(null);
        }}
        onBlur={() => void saveTitle()}
        disabled={titleSaving}
        style={{
          flex: 1, minWidth: 160, fontSize: 13, padding: '3px 6px', borderRadius: 4,
          background: 'var(--surface, #1e1e24)', color: 'inherit',
          border: '1px solid var(--accent, #3b82f6)',
        }}
      />
    ) : (
      // 고칠 수 있다는 걸 보이게 한다 — 점선 밑줄 + 연필. 그냥 텍스트로 두면
      // 눌러서 고치는 자리인 줄 아무도 모른다.
      // 사람이 붙인 제목은 굵게, 자동 제목은 흐리게 — 목록에서 바로 구분된다.
      <button
        type="button"
        onClick={() => setTitleEdit({ id: c.id, value: c.title || '' })}
        title={c.title
          ? `자동 제목: ${c.main_action || '-'} — 눌러서 수정, 비우고 저장하면 자동 제목으로 되돌아갑니다`
          : '눌러서 클립 제목 지정 (앱 카드에 이 제목이 뜹니다)'}
        style={{
          display: 'inline-flex', alignItems: 'center', gap: 4,
          background: 'none', border: 'none', padding: 0, cursor: 'pointer',
          font: 'inherit', fontSize: 13, textAlign: 'left',
          color: c.title ? 'inherit' : 'var(--muted, #999)',
          fontWeight: c.title ? 600 : 400,
          borderBottom: '1px dashed var(--border-ghost, #3a3a42)',
        }}
      >
        {c.title || c.main_action || '제목 없음'}
        <span style={{ fontSize: 11, opacity: 0.55 }}>✎</span>
      </button>
    ));

  // side: 자체전 묶음 하나만 보낼 때 'A'|'B'. 일반 경기는 주지 않는다(서버가 400).
  const resend = async (side?: 'A' | 'B') => {
    if (!selectedMatch?.match_id) return;
    // 추가한 클립에 아직 액션이 없으면 빈 채로 나간다 — 막지는 않고 한 번 묻는다.
    const empty = clips.filter((c) => c.appended && !c.action_count).length;
    if (empty && !window.confirm(`액션을 아직 안 찍은 추가 클립이 ${empty}개 있습니다. 액션 없이 보낼까요?`)) return;
    setBusy(true);
    setMsg('');
    try {
      const res = await apiJson<{
        clips?: number | Record<string, number | null>;
        callback_status?: string | Record<string, string>;
        scrimmage?: boolean;
      }>(
        `/highlight/clip-results/matches/${selectedMatch.match_id}/resend`,
        { method: 'POST', body: JSON.stringify(side ? { includeSceneMotionMp4, side } : { includeSceneMotionMp4 }) },
      );
      // 자체전은 A팀·B팀 묶음별 상태가 온다.
      if (res.scrimmage && res.callback_status && typeof res.callback_status === 'object') {
        const parts = Object.entries(res.callback_status).map(([letter, st]) => (
          `${selectedMatch.scrimmage && (letter === 'A' || letter === 'B') ? bundleTitle(selectedMatch, letter) : `${letter}팀`} ${bundleStatusText(st)}`));
        setMsg(`FinePlay 전송 — ${parts.join(' · ')}`);
      } else if (res.callback_status && typeof res.callback_status === 'object') {
        // 사전 작업 매치는 연결된 신청(홈/어웨이)별로 나가고 사이드별 상태가 온다.
        const parts = Object.entries(res.callback_status)
          .map(([side, st]) => `${side === 'home' ? '홈' : '어웨이'}: ${st}`);
        setMsg(`FinePlay 팀별 전송 — ${parts.join(' · ')}`);
      } else {
        setMsg(`FinePlay 전송 완료 — 클립 ${res.clips}개`);
      }
      // 열려 있는 경기의 전송 상태(자체전 A·B, 사전 작업 홈·어웨이)도 새 목록 값으로 바꾼다 — 안 그러면
      // 버튼 옆 글자가 목록을 다시 열 때까지 '안 보냄'으로 남는다
      const rows = await loadMatches();
      const fresh = rows?.find((r) => r.match_id === selectedMatch.match_id);
      if (fresh) setSelectedMatch((prev) => (prev && prev.match_id === fresh.match_id ? { ...prev, ...fresh } : prev));
    } catch (err) {
      setMsg(errorMessage(err, 'FinePlay로 보내지 못했습니다. 다시 시도해 주세요.', { context: { '경기 ID': selectedMatch.match_id } }));
    } finally {
      setBusy(false);
    }
  };

  // 대회 인입 — 분석 신청 없이 사전 작업 매치를 앱으로 보낸다(수신부 competition-results).
  // 팀은 이름·선수는 등번호로 싣고 매칭은 FinePlay 스테이징에서 한다. fpcMatchId 로 멱등.
  const sendCompetition = async () => {
    if (!selectedMatch?.match_id || !compForm) return;
    if (!compForm.fpcCompetitionId.trim()) { setMsg('대회를 고르세요.'); return; }
    setBusy(true);
    setMsg('');
    try {
      const match: Record<string, string> = {};
      // 날짜만 넣어도 보낸다 — 시간을 모를 때가 있다. 둘 다 있으면 합쳐 보낸다.
      const date = compForm.playedDate.trim();
      const time = compForm.playedTime.trim();
      if (date) match.playedAt = time ? `${date}T${time}` : date;
      if (compForm.venue.trim()) match.venue = compForm.venue.trim();
      const res = await apiJson<{
        callback_status?: string; http_status?: number; sent?: boolean;
        // 전송은 뒤에서 돈다 — 접수 응답은 '몇 개를 처리하는지' 만 알려 준다.
        queued?: boolean; clips?: number;
        summary?: { teams_with_lineup?: number; players?: number; clips?: number; profiles?: number; warnings?: string[] };
      }>(
        `/highlight/clip-results/matches/${selectedMatch.match_id}/send-competition`,
        {
          method: 'POST',
          body: JSON.stringify({
            competition: {
              fpcCompetitionId: compForm.fpcCompetitionId.trim(),
              name: compForm.name.trim(),
              ...(compForm.round.trim() ? { round: compForm.round.trim() } : {}),
            },
            match,
            includeSceneMotionMp4,
          }),
        },
      );
      // 전송은 **뒤에서** 돈다 — 클립마다 씬모션을 렌더·업로드하느라 몇 분이 걸리고,
      // 요청 안에서 기다리면 게이트웨이가 60초에 끊어 아무것도 안 간다.
      // 여기서는 접수만 확인하고, 끝날 때까지 상태를 지켜본다.
      setCompForm(null);
      setMsg(res.callback_status === 'sending' ? '이미 처리 중인 전송입니다. 완료되면 알려 드립니다.' : `대회 전송 대기열에 등록됐습니다 — 클립 ${res.clips ?? ''}개를 접수 순서대로 처리합니다.`);
      await loadMatches();
      void watchCompetitionSend(selectedMatch.job_id);
    } catch (err) {
      // 수신부 400(계약 위반)은 errors 를 담아 던진다 — 본문을 그대로 보여준다.
      setMsg(errorMessage(err, '대회로 보내지 못했습니다. 다시 시도해 주세요.', { context: { '경기 ID': selectedMatch.match_id } }));
    } finally {
      setBusy(false);
    }
  };

  /** 기록지에서 읽은 값으로 전송 양식을 미리 채운다.
   *
   *  라운드·날짜·장소는 라인업을 넣을 때 쓴 기록지에 이미 다 있다. 같은 값을 사람이
   *  다시 타이핑하게 두면 오타가 난다. 대회는 시트 코드의 첫 글자(S/A/B/L)로 정해진다.
   *  **시간만 비워 둔다** — 기록지에 없어서 직접 넣어야 한다. */
  const competitionFormFrom = (match: MatchRow) => {
    const sheet = match.record_sheet || {};
    const picked = COMPETITIONS.find((c) => c.grade === String(sheet.grade || '').toUpperCase());
    return {
      fpcCompetitionId: picked?.id ?? '',
      name: picked?.name ?? '',
      round: sheet.round ?? '',
      playedDate: sheet.played_date ?? '',
      playedTime: '',
      venue: sheet.venue ?? '',
    };
  };

  /** 막힌 전송을 푼다.
   *
   *  전송이 거절되거나 서버가 도중에 죽으면 상태가 'sending' 에 박히고, 그러면 전송
   *  버튼이 영영 잠긴다 — 끝나지 않는 '처리 중' 이 된다. 손으로 풀 수 있어야 한다. */
  const cancelCompetition = async () => {
    if (!selectedMatch?.match_id) return;
    setBusy(true);
    try {
      await apiJson(`/highlight/clip-results/matches/${selectedMatch.match_id}/cancel-competition`,
        { method: 'POST' });
      setMsg('대회 전송을 취소했습니다 — 다시 보낼 수 있습니다.');
      await loadMatches();
    } catch (err) {
      setMsg(errorMessage(err, '대회 전송을 취소하지 못했습니다. 다시 시도해 주세요.', { context: { '경기 ID': selectedMatch.match_id } }));
    } finally {
      setBusy(false);
    }
  };

  /** 대회 인입이 끝날 때까지 상태를 지켜본다. 뒤에서 도는 작업이라 응답만으로는 모른다. */
  const watchCompetitionSend = async (jobId: string) => {
    // 클립이 많으면 몇 분 걸린다. 넉넉히 기다리되, 영원히 붙잡지는 않는다.
    for (let i = 0; i < 120; i += 1) {
      // eslint-disable-next-line no-await-in-loop -- 상태가 바뀔 때까지 차례로 확인한다
      await new Promise((resolve) => { setTimeout(resolve, 5000); });
      try {
        // eslint-disable-next-line no-await-in-loop
        const rows = await apiJson<MatchRow[]>('/highlight/clip-results/matches');
        setMatches(rows);
        const row = rows.find((m) => m.job_id === jobId);
        const status = row?.competition_callback_status || '';
        if (!status || status === 'queued' || status === 'sending') {
          // 아직 도는 중 — 어디까지 갔는지 알려 준다. 몇 분씩 걸려서 아무 소식이 없으면
          // 멈춘 줄 안다.
          const moving = compProgressText(row);
          if (moving) setMsg(`대회 인입 — ${moving}`);
          continue;
        }
        setMsg(status.startsWith('failed') || status.startsWith('rejected')
          ? `대회 인입 실패 — ${status}`
          : `대회 인입 — ${status}`);
        return;
      } catch {
        // 한 번 못 읽었다고 멈추지 않는다 — 다음 차례에 다시 본다.
      }
    }
    setMsg('대회 인입 — 아직 처리 중입니다. 잠시 뒤 목록을 새로고침해 확인하세요.');
  };

  // 딥링크 진입 땐 아카이브 잡까지 받아오므로, 목록 표시는 토글 기준으로 다시 거른다.
  const visibleMatches = showArchived ? matches : matches.filter((m) => !m.archived);
  // 오른쪽 버튼 묶음(전체삭제·작업완료·아카이브)에서 'marginLeft: auto'(묶음을 오른쪽으로
  // 밀기)는 **맨 앞 하나만** 가져야 한다. 전체삭제가 보이면 그쪽이, 아니면 작업완료가 가진다.
  const showDeleteAll = Boolean(clips.length) && Boolean(selectedMatch?.match_id) && !selectedMatch?.archived;
  // 자체전은 'A·B 둘 다' 표시가 오른쪽 묶음 맨 앞에 서서 그쪽이 밀기를 가진다.
  const pushRight = !selectedMatch?.scrimmage;
  // 수동 결과물에서 넘어왔으면(?jobId=) 또는 연 매치가 수동 출처면 탭 줄 옆에 '← 수동 결과물' 을 보인다.
  // 매치를 열고 나면 그 매치의 출처로 판단한다. 수동 결과물은 SUPERADMIN 화면이다.
  const backToResults = role === 'SUPERADMIN'
    && (selectedMatch ? selectedMatch.source_mode === 'manual' : fromManualJob);

  return (
    <div className="console-flat fhl-flat" style={{ width: '100%' }}>
      <HighlightSubTabs backToResults={backToResults} />

      <div style={card}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          <h2 style={{ fontSize: 18, margin: 0 }}>클립 검수·전송</h2>
          {selectedMatch ? (
            <>
              <span style={{ fontSize: 13, color: 'var(--muted, #999)' }}>›</span>
              <button style={smallBtn} onClick={() => { matchRequest.current += 1; setSelectedMatch(null); setSelectedLetter(null); closeDetail(); }}>매치 목록</button>
              <span style={{ fontSize: 14, fontWeight: 600 }}>{selectedMatch.name}</span>
              {selectedLetter ? (
                <>
                  <ScrimmageTag />
                  <span style={{ fontSize: 14, fontWeight: 700, whiteSpace: 'nowrap' }}>
                    {bundleTitle(selectedMatch, selectedLetter)}
                    {bundleTeamName(selectedMatch, selectedLetter) ? (
                      <span style={{ fontWeight: 400, color: 'var(--muted, #999)' }}> · {bundleTeamName(selectedMatch, selectedLetter)}</span>
                    ) : null}
                  </span>
                </>
              ) : null}
              {selectedMatch.archived ? <ArchivedBadge /> : null}
              {role === 'SUPERADMIN' ? (
                <>
                  {selectedMatch.scrimmage ? (
                    // 여기서부터 오른쪽은 경기 단위 — A팀·B팀 버전에 같이 걸린다.
                    <span
                      style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--muted, #999)', whiteSpace: 'nowrap' }}
                      title="이름 수정·클립 전체 삭제·작업 완료·보관은 A팀·B팀 버전에 같이 적용됩니다"
                    >
                      A·B 둘 다
                    </span>
                  ) : null}
                  <button style={smallBtn} onClick={renameMatch} disabled={busy} title="클립 결과 제목 바꾸기">
                    ✎ 이름 수정
                  </button>
                  {selectedMatch.source_mode !== 'manual' ? <>
                  {/* 처음부터 다시 만들 때 — 클립만 비우고 원본·작업은 남는다. */}
                  {showDeleteAll ? (
                    <button
                      style={{ ...smallBtn, marginLeft: pushRight ? 'auto' : undefined, color: '#f87171', borderColor: '#f87171' }}
                      onClick={() => void deleteAllClips()}
                      disabled={busy}
                      title="이 매치의 클립을 전부 지웁니다 — 원본과 작업은 남으므로 다시 태깅할 수 있습니다"
                    >
                      🗑 클립 전체 삭제
                    </button>
                  ) : null}
                  <button
                    style={showDeleteAll
                      ? (selectedMatch.work_done
                        ? { ...smallBtn, borderColor: '#22c55e', color: '#22c55e' }
                        : smallBtn)
                      : (selectedMatch.work_done
                        ? { ...smallBtn, marginLeft: pushRight ? 'auto' : undefined, borderColor: '#22c55e', color: '#22c55e' }
                        : { ...smallBtn, marginLeft: pushRight ? 'auto' : undefined })}
                    onClick={() => void toggleWorkDone(!selectedMatch.work_done)}
                    disabled={busy || selectedMatch.archived}
                    title={selectedMatch.archived
                      ? '보관된 작업입니다 — 먼저 보관을 해제하세요'
                      : selectedMatch.work_done
                        ? '작업 완료 해제 — 다시 작업 중으로 표시합니다'
                        : '이 작업을 완료로 표시합니다 — 보관의 전제입니다'}
                  >
                    {selectedMatch.work_done ? '✓ 작업 완료' : '작업 완료로 표시'}
                  </button>
                  <button
                    style={smallBtn}
                    onClick={() => void toggleArchive(!selectedMatch.archived)}
                    disabled={busy || (!selectedMatch.archived && !selectedMatch.work_done)}
                    title={selectedMatch.archived
                      ? '보관 해제 — 클립 검수·전송과 신청·태깅 목록으로 되돌립니다'
                      : !selectedMatch.work_done
                        ? "먼저 '작업 완료' 를 눌러 주세요 — 완료한 작업만 보관합니다"
                        : '보관함으로 이동 — 목록에서 빠지지만 데이터는 그대로, 언제든 해제 가능'}
                  >
                    {selectedMatch.archived ? '↩ 보관 해제' : '📦 보관'}
                  </button>
                  {selectedMatch.scrimmage ? null : (
                    <button
                      style={primaryBtn}
                      onClick={() => void resend()}
                      disabled={busy}
                      title={selectedMatch.plan?.source === 'standalone'
                        ? '사전 작업 — 연결된 신청(홈/어웨이)마다 그 신청의 옵션대로 전송됩니다'
                        : selectedMatch.plan?.tier === 'basic'
                          ? '하이라이트만 신청 — 클립 영상·썸네일만 전송됩니다(액션·채점 미포함)'
                          : '클립 영상 + 액션·채점·씬모션을 전송합니다'}
                    >
                      ⬆ FinePlay로 전송{selectedMatch.plan?.tier === 'basic' ? ' (영상만)' : ''}
                    </button>
                  )}
                  {selectedMatch.scrimmage || !selectedMatch.match_id ? null : (
                    <ScheduledSendControl
                      matchId={selectedMatch.match_id}
                      schedule={schedules[selectedMatch.match_id]}
                      includeSceneMotionMp4={includeSceneMotionMp4}
                      disabled={busy}
                      buttonStyle={smallBtn}
                      onChange={(next, message) => onScheduleChange(selectedMatch.match_id as string, next, message)}
                    />
                  )}
                  {SHOW_SCENE_MOTION_MP4_OPTION && selectedMatch.plan?.tier !== 'basic' && !selectedMatch.scrimmage ? (
                    <label
                      style={{ fontSize: 13, display: 'inline-flex', alignItems: 'center', gap: 6 }}
                      title="앱은 좌표(sceneData)로 씬모션을 네이티브 재렌더하므로 mp4 는 보통 불필요합니다. 켜면 전송 시 씬모션 mp4 도 렌더·업로드해 함께 보냅니다(sceneData 는 항상 전송)."
                    >
                      <input
                        type="checkbox"
                        checked={includeSceneMotionMp4}
                        onChange={(e) => setIncludeSceneMotionMp4(e.target.checked)}
                        disabled={busy}
                      />
                      씬모션 mp4 포함(기본 꺼짐)
                    </label>
                  ) : null}
                  {selectedMatch.plan?.source === 'standalone' ? (
                    <button
                      style={primaryBtn}
                      onClick={() => setCompForm(competitionFormFrom(selectedMatch))}
                      disabled={busy || COMP_PENDING.includes(selectedMatch.competition_callback_status || '')}
                      title="분석 신청 없이 대회 클립으로 앱에 보냅니다 — 팀·선수 매칭은 FinePlay 스테이징에서 확정합니다"
                    >
                      {selectedMatch.competition_callback_status === 'queued' ? '대회 전송 대기 중'
                        : selectedMatch.competition_callback_status === 'sending'
                          ? (compProgressText(selectedMatch) || '대회 전송 처리 중')
                          : (selectedMatch.competition_callback_status || '').startsWith('rejected')
                            || (selectedMatch.competition_callback_status || '').startsWith('failed')
                            || (selectedMatch.competition_callback_status || '').startsWith('canceled')
                            ? '🏆 대회 인입 다시 보내기'
                            : '🏆 대회 인입 전송'}
                    </button>
                  ) : null}
                  {/* 막힌 전송을 푸는 길. 서버가 도중에 죽으면 상태가 '처리 중' 에
                      박히고, 그러면 전송 버튼이 영영 잠긴다 — 그때 이걸로 푼다. */}
                  {selectedMatch.plan?.source === 'standalone'
                    && COMP_PENDING.includes(selectedMatch.competition_callback_status || '') ? (
                      <button
                        style={smallBtn}
                        onClick={() => void cancelCompetition()}
                        disabled={busy}
                        title="대기·진행 중인 대회 전송을 취소합니다 — 다시 보낼 수 있게 됩니다"
                      >
                        전송 취소
                      </button>
                    ) : null}
                  </> : <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>수동 태깅 · 개별 클립 FPA dual 분석</span>}
                </>
              ) : null}
            </>
          ) : (
            <>
              <button
                style={{
                  ...smallBtn,
                  marginLeft: 'auto',
                  background: showArchived ? 'var(--accent, #3b82f6)' : 'var(--button-dark, #2a2a30)',
                  borderColor: showArchived ? 'transparent' : 'var(--border-ghost, #3a3a42)',
                }}
                onClick={() => setShowArchived((v) => !v)}
                title="보관된 매치까지 함께 보기"
              >
                {showArchived ? '보관함 포함 ✓' : '보관함 포함'}
              </button>
              <button style={btn} onClick={() => void loadMatches()}>새로고침</button>
            </>
          )}
        </div>
        {selectedMatch?.scrimmage && selectedLetter ? (() => {
          // 자체전 묶음 하나 — 이 화면 클립 목록이 그대로 이 팀 경기로 나간다.
          const letter = selectedLetter;
          const other = otherLetter(letter);
          const status = selectedMatch.scrimmage[letter]?.callback_status;
          const otherStatus = selectedMatch.scrimmage[other]?.callback_status;
          const own = clips.filter((c) => c.scrimmage_role === 'own').length;
          const display = clips.filter((c) => c.scrimmage_role === 'display').length;
          const team = bundleTeamName(selectedMatch, letter);
          const canSend = role === 'SUPERADMIN' && selectedMatch.source_mode !== 'manual';
          return (
            <div style={{
              display: 'flex', alignItems: 'center', gap: 12, marginTop: 12, paddingTop: 12,
              borderTop: '1px solid var(--border-ghost, #2c2c32)',
            }}>
              {canSend ? (
                <button
                  style={primaryBtn}
                  onClick={() => void resend(letter)}
                  disabled={busy}
                  title={`${letter}팀 클립과 ${other}팀 골(보기용)을 ${letter}팀 경기로 보냅니다`
                    + (selectedMatch.plan?.tier === 'basic' ? ' — 영상만' : '')
                    + ' · 두 팀 다 보내야 앱에 분석 완료로 뜹니다'}
                >
                  ⬆ FinePlay로 보내기{team ? ` · ${team}` : ''}{selectedMatch.plan?.tier === 'basic' ? ' (영상만)' : ''}
                </button>
              ) : null}
              <span
                style={{ fontSize: 13, color: bundleStatusColor(status), whiteSpace: 'nowrap' }}
                title={[status, selectedMatch.scrimmage[letter]?.player_match
                  ? `선수 연결 ${selectedMatch.scrimmage[letter]?.player_match}` : ''].filter(Boolean).join(' · ') || undefined}
              >
                {bundleStatusText(status)}
              </span>
              <span style={{ fontSize: 12, color: 'var(--muted, #999)', whiteSpace: 'nowrap' }}>
                {bundleClipText(letter, own, display)}
              </span>
              {SHOW_SCENE_MOTION_MP4_OPTION && canSend && selectedMatch.plan?.tier !== 'basic' ? (
                <label
                  style={{ fontSize: 13, display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}
                  title="앱은 좌표(sceneData)로 씬모션을 네이티브 재렌더하므로 mp4 는 보통 불필요합니다. 켜면 전송 시 씬모션 mp4 도 렌더·업로드해 함께 보냅니다(sceneData 는 항상 전송). 마지막 값이 경기에 남아 A팀·B팀 버전이 같이 씁니다."
                >
                  <input
                    type="checkbox"
                    checked={includeSceneMotionMp4}
                    onChange={(e) => setIncludeSceneMotionMp4(e.target.checked)}
                    disabled={busy}
                  />
                  씬모션 mp4 포함(A·B 둘 다)
                </label>
              ) : null}
              {canSend && selectedMatch.match_id ? (
                <ScheduledSendControl
                  matchId={selectedMatch.match_id}
                  schedule={schedules[selectedMatch.match_id]}
                  includeSceneMotionMp4={includeSceneMotionMp4}
                  disabled={busy}
                  hint="정한 시각에 A팀·B팀 둘 다 FinePlay로 보냅니다. 그때까지 고친 내용도 함께 나갑니다."
                  buttonStyle={smallBtn}
                  onChange={(next, message) => onScheduleChange(selectedMatch.match_id as string, next, message)}
                />
              ) : null}
              <button
                style={{ ...smallBtn, marginLeft: 'auto' }}
                onClick={() => void openMatch(selectedMatch, other)}
                disabled={busy}
                title={`${other}팀 클립과 ${letter}팀 골(보기용)이 나가는 ${other}팀 버전으로 바꿉니다`}
              >
                {bundleTitle(selectedMatch, other)} 버전 보기
                <span style={{ color: bundleStatusColor(otherStatus), marginLeft: 6 }}>{bundleStatusText(otherStatus)}</span>
              </button>
            </div>
          );
        })() : null}
        {msg ? <div style={{ fontSize: 12, color: 'var(--muted, #999)', margin: '8px 0 0' }}>{msg}<ErrorFold message={msg} /></div> : null}
      </div>

      {compForm ? (
        <div
          onClick={() => { if (!busy) setCompForm(null); }}
          style={{
            position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.55)', zIndex: 100,
            display: 'flex', alignItems: 'center', justifyContent: 'center',
          }}
        >
          <div onClick={(e) => e.stopPropagation()} style={{ ...card, width: 420, maxWidth: '92vw', marginBottom: 0 }}>
            <h3 style={{ margin: '0 0 4px', fontSize: 16 }}>🏆 대회 인입 전송</h3>
            <p style={{ margin: '0 0 14px', fontSize: 12, color: 'var(--muted, #999)' }}>
              분석 신청 없이 이 사전 작업 매치를 앱으로 보냅니다. 팀·선수 매칭은 FinePlay 스테이징에서 확정합니다.
              {selectedMatch?.record_sheet?.sheet ? (
                <>
                  {' '}대회·라운드·날짜·장소는 기록지(<strong>{selectedMatch.record_sheet.sheet}</strong>)에서
                  가져왔습니다 — <strong>시간만</strong> 직접 넣으세요.
                </>
              ) : (
                ' 기록지를 넣지 않아 미리 채우지 못했습니다 — 직접 고르세요.'
              )}
            </p>
            {(() => {
              const field: React.CSSProperties = {
                width: '100%', padding: '7px 9px', borderRadius: 6, boxSizing: 'border-box',
                border: '1px solid var(--border-ghost, #3a3a42)',
                background: 'var(--surface-input, #1b1b1f)', color: 'var(--text, #eee)',
              };
              const labelStyle: React.CSSProperties = {
                display: 'block', fontSize: 12, marginBottom: 4, color: 'var(--muted, #bbb)',
              };
              // 대회는 ID 와 이름이 한 쌍이다 — 어느 쪽을 고르든 나머지가 따라온다.
              // 따로 두면 'sufa-2026-S' 에 'LADIES' 를 붙이는 사고가 난다.
              const pickCompetition = (id: string) => setCompForm((f) => (f ? {
                ...f,
                fpcCompetitionId: id,
                name: COMPETITIONS.find((c) => c.id === id)?.name ?? '',
              } : f));
              const set = (key: 'round' | 'playedDate' | 'playedTime' | 'venue') =>
                (e: React.ChangeEvent<HTMLInputElement>) =>
                  setCompForm((f) => (f ? { ...f, [key]: e.target.value } : f));
              return (
                <>
                  <label style={{ display: 'block', marginBottom: 10 }}>
                    <span style={labelStyle}>대회 *</span>
                    <select
                      value={compForm.fpcCompetitionId}
                      onChange={(e) => pickCompetition(e.target.value)}
                      style={field}
                    >
                      <option value="">— 고르세요 —</option>
                      {COMPETITIONS.map((c) => (
                        <option key={c.id} value={c.id}>{c.name} ({c.id})</option>
                      ))}
                    </select>
                  </label>

                  <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
                    <label style={{ flex: 1 }}>
                      <span style={labelStyle}>라운드</span>
                      <input type="text" value={compForm.round} placeholder="예: 2R"
                             onChange={set('round')} style={field} />
                    </label>
                    <label style={{ flex: 1 }}>
                      {/* 브라우저 기본 날짜 입력기 — 년·월·일 칸이 고정돼 있고 누르면
                          달력이 뜬다. 기록지에서 읽은 값이 여기 미리 들어가 있다. */}
                      <span style={labelStyle}>경기 날짜</span>
                      <input type="date" value={compForm.playedDate}
                             onChange={set('playedDate')} style={field} />
                    </label>
                    <label style={{ flex: 1 }}>
                      {/* 기록지에 시간은 없다 — 여기만 사람이 채운다. */}
                      <span style={labelStyle}>경기 시간</span>
                      <input type="time" value={compForm.playedTime}
                             onChange={set('playedTime')} style={field} />
                    </label>
                  </div>

                  <label style={{ display: 'block', marginBottom: 10 }}>
                    <span style={labelStyle}>장소</span>
                    <input type="text" value={compForm.venue} placeholder="예: 서울과학기술대학교 잔디구장"
                           onChange={set('venue')} style={field} />
                  </label>
                </>
              );
            })()}
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 12 }}>
              <button style={smallBtn} onClick={() => setCompForm(null)} disabled={busy}>취소</button>
              <button
                style={primaryBtn}
                onClick={() => void sendCompetition()}
                disabled={busy || !compForm.fpcCompetitionId.trim()}
              >
                {busy ? '전송 중…' : '전송'}
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {!selectedMatch ? (
        <div style={card}>
          {visibleMatches.length === 0 ? (
            <p style={{ fontSize: 13, color: 'var(--muted, #999)', margin: 0 }}>
              {matches.length === 0
                ? '추출된 클립이 없습니다. 신청·태깅이나 축구 수동 태깅에서 만든 개별 클립이 여기에 쌓입니다.'
                : "진행 중인 작업이 없습니다 — 모두 보관됨. '보관함 포함'을 켜거나 '보관함' 탭에서 볼 수 있습니다."}
            </p>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {visibleMatches.map((m) => {
                // 한 줄. 자체전은 letter 를 받아 그 묶음(A팀·B팀) 줄이 된다 — 묶음마다 상태·클립 수가 따로다.
                const row = (letter: ScrimmageLetter | null) => {
                  const bundle = letter ? m.scrimmage?.[letter] : null;
                  const team = letter ? bundleTeamName(m, letter) : '';
                  return (
                    <div key={letter ? `${m.job_id}:${letter}` : m.job_id} style={{
                      display: 'flex', alignItems: 'center', gap: 10, fontSize: 13,
                      padding: '8px 10px', borderRadius: 6, background: 'var(--surface-input, #16161a)',
                    }}>
                      {letter ? (
                        <>
                          <ScrimmageTag />
                          <span style={{ fontWeight: 600 }}>
                            {team || m.name} · {bundleTitle(m, letter)}
                          </span>
                          {team && team !== m.name ? (
                            <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>{m.name}</span>
                          ) : null}
                        </>
                      ) : <span style={{ fontWeight: 600 }}>{m.name}</span>}
                      {m.source_mode === 'manual'
                        ? <span style={{ fontSize: 12, color: '#93c5fd' }}>수동 태깅</span>
                        : <PlanBadge plan={m.plan} />}
                      {m.archived ? <ArchivedBadge /> : null}
                      {/* 아카이브 안 해도 어디까지 했는지 목록에서 보인다 — 여럿이 나눠 맡을 때 쓴다. */}
                      {m.work_done && !m.archived ? (
                        <span
                          title={m.work_done_at ? `작업 완료 ${new Date(m.work_done_at).toLocaleString()}` : '작업 완료'}
                          style={{
                            fontSize: 11, fontWeight: 700, padding: '1px 6px', borderRadius: 999,
                            color: '#22c55e', border: '1px solid #22c55e',
                          }}
                        >✓ 완료</span>
                      ) : null}
                      {m.analysis_request_id != null ? <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>#{m.analysis_request_id}</span> : null}
                      <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>
                        {letter
                          ? bundleClipText(letter, bundle?.clip_count ?? 0, bundle?.display_count ?? 0)
                          : `클립 ${m.clip_count}개`}
                      </span>
                      {m.competition_callback_status ? (
                        <span style={{ fontSize: 12, color: '#f59e0b' }}>
                          대회 전송 {m.competition_callback_status === 'queued' ? '대기 중'
                            : m.competition_callback_status === 'sending'
                              ? (compProgressText(m) || '처리 중')
                              : m.competition_callback_status}
                        </span>
                      ) : null}
                      {letter ? (
                        <span
                          style={{ fontSize: 12, color: bundleStatusColor(bundle?.callback_status) }}
                          title={bundle?.callback_status || undefined}
                        >
                          {bundleStatusText(bundle?.callback_status)}
                        </span>
                      ) : m.callback_status ? (
                        <span style={{ fontSize: 12, color: m.callback_status === 'sent' ? '#22c55e' : '#f59e0b' }}>
                          콜백 {m.callback_status}
                        </span>
                      ) : null}
                      {m.match_id ? <ScheduledSendTag schedule={schedules[m.match_id]} /> : null}
                      <button style={{ ...smallBtn, marginLeft: 'auto' }} onClick={() => void openMatch(m, letter)}>열기</button>
                    </div>
                  );
                };
                if (!m.scrimmage) return row(null);
                // 자체전 — 같은 경기 두 버전을 붙여 두고 왼쪽 띠로 묶는다.
                return (
                  <div
                    key={m.job_id}
                    title="자체전 한 경기 — A팀·B팀 버전을 따로 보냅니다"
                    style={{
                      display: 'flex', flexDirection: 'column', gap: 2,
                      borderLeft: '3px solid rgba(245,158,11,.55)', paddingLeft: 4, borderRadius: 4,
                    }}
                  >
                    {SCRIMMAGE_LETTERS.map((letter) => row(letter))}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      ) : null}

      {selectedMatch && !detail ? (
        <div style={card}>
          <p style={{ fontSize: 12, color: 'var(--muted, #999)', margin: '0 0 10px' }}>
            제목(<span style={{ borderBottom: '1px dashed var(--border-ghost, #3a3a42)' }}>밑줄 ✎</span>)을 눌러
            클립 이름을 고칠 수 있습니다. 비워서 저장하면 FPA 자동 제목으로 돌아갑니다.
            {selectedMatch.source_mode === 'manual'
              ? ' 상세에서 각 클립을 열어 FPA dual로 분석하세요.'
              : <> 고친 뒤 <strong>FinePlay로 전송</strong>해야 앱에 반영됩니다.</>}
            {selectedLetter ? (
              <>
                <br />
                이 목록이 그대로 <strong>{bundleTitle(selectedMatch, selectedLetter)}</strong> 경기로 나갑니다.
                {' '}{otherLetter(selectedLetter)}팀 골은 보기용으로 같이 나가고, 고치는 건 {otherLetter(selectedLetter)}팀 버전에서 합니다.
                {' '}골 클립을 고치면 {otherLetter(selectedLetter)}팀 버전의 보기용 골에도 같이 반영돼요.
              </>
            ) : null}
          </p>
          {selectedLetter && clips.length === 0 ? (
            <p style={{ fontSize: 13, color: 'var(--muted, #999)', margin: 0 }}>
              이 버전에 나갈 클립이 없습니다. 그래도 보내야 앱에 분석 완료로 뜹니다.
            </p>
          ) : null}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {clips.map((c) => (c.scrimmage_role === 'display' && selectedLetter ? (
              // 상대 팀 골 — 보기용으로 같이 나간다. 원본은 상대 팀 버전의 클립이라 여기서는 고치지 않는다.
              <div
                key={c.id}
                className={`hl-clip-row${c.id === lastOpenedId ? ' is-opened' : ''}`}
                style={{ opacity: 0.78 }}
              >
                <span style={{ color: 'var(--muted, #999)', width: 24 }}>{c.order_index + 1}</span>
                {c.thumbnail_url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={c.thumbnail_url} alt="" style={{ width: 64, height: 36, objectFit: 'cover', borderRadius: 4 }} />
                ) : null}
                <span style={{
                  fontSize: 12, fontWeight: 600, padding: '2px 8px', borderRadius: 6, whiteSpace: 'nowrap',
                  border: '1px dashed var(--border-ghost, #4a4a52)', color: 'var(--muted, #bbb)',
                }}>
                  {otherLetter(selectedLetter)}팀 골 · 보기용
                </span>
                <span style={{ fontSize: 13, color: 'var(--muted, #bbb)' }}>{c.title || c.main_action || '제목 없음'}</span>
                <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>
                  {fmt(c.start_sec)}~{fmt(c.end_sec)}
                </span>
                <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>선수 연결 없이 나감</span>
                <button
                  style={{ ...smallBtn, marginLeft: 'auto' }}
                  title={`이 골은 ${otherLetter(selectedLetter)}팀 클립입니다 — ${otherLetter(selectedLetter)}팀 버전에서 열어 고칩니다`}
                  onClick={() => {
                    const other = otherLetter(selectedLetter);
                    void openMatch(selectedMatch, other).then((ok) => {
                      if (!ok) return;
                      setLastOpenedId(c.id);
                      void openClip(c.id);
                      void loadMotions(c.id);
                    });
                  }}
                >{otherLetter(selectedLetter)}팀 버전에서 열기</button>
              </div>
            ) : (
              <div
                key={c.id}
                className={`hl-clip-row${c.id === lastOpenedId ? ' is-opened' : ''}`}
              >
                <span style={{ color: 'var(--muted, #999)', width: 24 }}>{c.order_index + 1}</span>
                {c.thumbnail_url ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={c.thumbnail_url} alt="" style={{ width: 64, height: 36, objectFit: 'cover', borderRadius: 4 }} />
                ) : null}
                <TeamBadge side={c.team_side} labels={{ home: selectedMatch.home_team, away: selectedMatch.away_team }} />
                {c.settings_changes?.length ? (
                  <span
                    title="FPA dual 에서 이 클립부터 바꾼 설정 — 뒤 클립(아직 씬이 없는 것)에 이어 적용됩니다. 되돌리기는 dual 화면에서."
                    style={{ fontSize: 11, padding: '1px 7px', borderRadius: 999, border: '1px solid #f59e0b', color: '#f59e0b', whiteSpace: 'nowrap' }}
                  >
                    ⚙ 여기부터 {c.settings_changes.join(' · ')}
                  </span>
                ) : null}
                {/* 목록에서 잘못된 태그가 눈에 띄면 열지 않고 바로 고친다 (관리자 전용). */}
                {role === 'SUPERADMIN' ? (
                  <button
                    style={{ ...smallBtn, padding: '1px 6px', fontSize: 10 }}
                    onClick={(e) => {
                      e.stopPropagation();
                      setTeamEdit({ clip: c, next: c.team_side === 'home' ? 'away' : 'home' });
                    }}
                    title="이 클립의 홈/어웨이 귀속을 고칩니다"
                  >수정</button>
                ) : null}
                {renderTitle(c)}
                <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>
                  {fmt(c.start_sec)}~{fmt(c.end_sec)}
                </span>
                <span style={{ color: 'var(--muted, #999)', fontSize: 12 }}>액션 {c.action_count}개</span>
                {c.appended ? (
                  <span
                    title="신청 태깅에서 나중에 추가한 클립입니다. 기존 클립의 액션은 그대로이고, 이 클립만 액션을 찍으면 됩니다."
                    style={{
                      fontSize: 11, fontWeight: 700, padding: '1px 6px', borderRadius: 5, whiteSpace: 'nowrap',
                      ...(c.action_count
                        ? { color: '#22c55e', border: '1px solid rgba(34,197,94,0.5)' }
                        : { color: '#111', background: '#f59e0b' }),
                    }}
                  >{c.action_count ? '추가됨' : '추가됨 · 액션 입력 필요'}</span>
                ) : null}
                <button
                  style={{ ...smallBtn, marginLeft: 'auto' }}
                  onClick={() => { setLastOpenedId(c.id); void openClip(c.id); void loadMotions(c.id); }}
                >상세</button>
                {role === 'SUPERADMIN' ? (
                  <button
                    className="hl-clip-delete"
                    style={{ ...smallBtn, padding: '1px 6px', fontSize: 10, color: '#f87171', borderColor: '#f87171' }}
                    disabled={busy}
                    onClick={(e) => { e.stopPropagation(); void deleteClip(c); }}
                    title="이 클립을 지웁니다 — 액션도 함께 지워집니다"
                  >삭제</button>
                ) : null}
              </div>
            )))}
          </div>
        </div>
      ) : null}

      {detail ? (
        <div style={card}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
            <button style={smallBtn} onClick={closeDetail}>← 클립 목록</button>
            {/* 클립을 열어 보면서 바로 제목을 붙일 수 있어야 한다 — 목록으로
                되돌아가 고치게 만들면 검수 흐름이 끊긴다. */}
            {renderTitle(detail)}
            <span style={{ fontSize: 11, color: 'var(--muted, #666)' }}>{detail.id}</span>
            <TeamBadge side={detail.team_side} labels={detail.team_labels} />
            {/* 태깅 때 홈/어웨이를 잘못 고른 클립을 여기서 바로잡는다 (관리자 전용). */}
            {role === 'SUPERADMIN' ? (
              <button
                style={{ ...smallBtn, padding: '2px 8px', fontSize: 11 }}
                onClick={() => setTeamEdit({ clip: detail, next: detail.team_side === 'home' ? 'away' : 'home' })}
                title={detail.clip_team_routes === false
                  ? '이 클립을 우리 팀 장면으로 볼지 상대 팀 장면으로 볼지 고칩니다'
                  : '이 클립의 홈/어웨이 귀속을 고칩니다 — 전송 대상 팀이 바뀝니다'}
              >팀 수정</button>
            ) : null}
            <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
              {fmt(detail.start_sec)}~{fmt(detail.end_sec)} · {Math.round(detail.duration_seconds || 0)}초
            </span>
            {/* 클립 사이 이동 — 목록으로 나갔다 다시 들어오지 않고 검수를 이어서 한다.
                순서는 목록과 같다(order_index). 목록 클릭과 같은 동작이라 액션·모션을
                함께 다시 불러온다 — 모션은 detail 변경만으로는 안 갱신된다. */}
            {(() => {
              // 자체전은 이 팀 클립 사이만 오간다 — 보기용 상대 골은 상대 팀 버전에서 연다.
              const navClips = selectedLetter ? clips.filter((c) => c.scrimmage_role !== 'display') : clips;
              const index = navClips.findIndex((c) => c.id === detail.id);
              const prev = index > 0 ? navClips[index - 1] : null;
              const next = index >= 0 && index < navClips.length - 1 ? navClips[index + 1] : null;
              const go = (target: ClipRow | null) => {
                if (!target) return;
                void openClip(target.id);
                void loadMotions(target.id);
              };
              const navBtn = (enabled: boolean): React.CSSProperties => ({
                ...smallBtn,
                opacity: enabled ? 1 : 0.4,
                cursor: enabled ? 'pointer' : 'not-allowed',
              });
              return (
                <>
                  {index >= 0 ? (
                    <span style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--muted, #999)' }}>
                      {index + 1} / {navClips.length}
                    </span>
                  ) : null}
                  <button
                    style={{ ...navBtn(!!prev), ...(index >= 0 ? null : { marginLeft: 'auto' }) }}
                    disabled={!prev}
                    onClick={() => go(prev)}
                    title={prev ? `이전 클립 (${prev.title || prev.id})` : '첫 클립입니다'}
                  >
                    ← 이전 클립
                  </button>
                  <button
                    style={navBtn(!!next)}
                    disabled={!next}
                    onClick={() => go(next)}
                    title={next ? `다음 클립 (${next.title || next.id})` : '마지막 클립입니다'}
                  >
                    다음 클립 →
                  </button>
                </>
              );
            })()}
            <button
              style={primaryBtn}
              onClick={() => {
                // OS 별도 창(dual 도구만) — 영상 옆·다른 모니터에 자유롭게 배치해 보면서 찍는다.
                window.open(
                  `/admin/fpa/live?clipId=${detail.id}&embed=1`,
                  `fpa-dual-${detail.id}`,
                  'width=900,height=950,popup=yes',
                );
              }}
            >
              🎯 FPA dual
            </button>
          </div>

          {linkSeek && linkSeek.clipId === detail.id && detail.video_url ? (
            <p style={{ fontSize: 13, margin: '0 0 6px', color: linkSeek.ts === 'recorded' || linkSeek.ts === 'manual' ? 'var(--text, #ddd)' : '#e0b050' }}
               title={`링크 값: t=${linkSeek.t}초(클립 시작 기준), ts=${linkSeek.ts}`}>
              {linkSeek.t > 0
                ? `${linkSeek.t.toFixed(1)}초부터 재생 · ${SEEK_SOURCE_LABEL[linkSeek.ts] || SEEK_SOURCE_LABEL.unknown}${linkSeek.ts === 'inferred' ? ' (추정)' : ''}`
                : '액션 시각을 몰라 클립 처음부터 재생합니다.'}
            </p>
          ) : null}
          {detail.video_url ? (
            <video
              ref={videoRef}
              src={videoSource?.clipId === detail.id ? videoSource.url : detail.video_url}
              controls
              // 클립을 열면 바로 버퍼링해 둬서 재생 버튼을 눌렀을 때 검은 화면에서 멈추지 않게 한다.
              // 클립은 짧아 미리 받아도 부담이 적다. 로딩 동안엔 검정 대신 썸네일(poster)을 보여 준다.
              preload="auto"
              poster={detail.thumbnail_url || undefined}
              onError={() => { void refreshVideoSource(detail.id); }}
              onTimeUpdate={(e) => { playedAtRef.current = e.currentTarget.currentTime; }}
              onLoadedMetadata={(e) => {
                // 다른 클립으로 넘어간 경우엔 0 부터 — 재발급 때만 위치를 복원한다.
                const at = restoreAtRef.current;
                restoreAtRef.current = null;
                if (at !== null && at > 0) { e.currentTarget.currentTime = at; return; }
                const seek = linkSeekRef.current;
                if (seek && seek.clipId === detail.id) {
                  linkSeekRef.current = null;
                  const end = Number.isFinite(e.currentTarget.duration) ? e.currentTarget.duration : seek.t;
                  if (seek.t > 0) e.currentTarget.currentTime = Math.min(seek.t, Math.max(0, end - 0.05));
                }
              }}
              // 고정 px 대신 화면 높이 비례 — 큰 모니터에서 그만큼 크게 보인다.
              // 아래 액션 목록이 바로 이어지므로 태깅 화면(68vh)보다 조금 낮게 잡는다.
              style={{ width: '100%', maxHeight: '62vh', minHeight: 320, background: '#000', borderRadius: 8 }}
            />
          ) : (
            <p style={{ fontSize: 13, color: 'var(--muted, #999)' }} title={`영상 주소(video_url)가 비어 있습니다${detail.video_unavailable_reason ? ` — ${detail.video_unavailable_reason}` : ' — S3 설정 확인'}`}>
              {(detail.video_unavailable_reason && VIDEO_REASON_LABEL[detail.video_unavailable_reason])
                || '영상을 불러오지 못했습니다. 새로고침해 보고, 계속되면 관리자에게 알려 주세요.'}
            </p>
          )}

          <div style={{ marginTop: 14 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
              <h3 style={{ fontSize: 14, margin: 0 }}>구간 ({segments.length})</h3>
              <button
                style={{ ...smallBtn, background: 'var(--accent, #3b82f6)', borderColor: 'transparent' }}
                onClick={splitHere}
                disabled={!(clipDuration > 0)}
                title="지금 재생 중인 위치에서 구간을 둘로 나눕니다"
              >
                ✂ 재생 위치에서 분리
              </button>
              <button style={smallBtn} onClick={clearSplits} disabled={!splits.length && !actions.some((a) => a.startOffset != null)}>
                구간 초기화
              </button>
              <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                액션을 끌어다 칸에 넣으면 그 칸의 시작·끝 초가 액션에 들어갑니다.
              </span>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 14 }}>
              {segments.map((seg, si) => {
                const inSeg = actions.filter((a) => segIndexOf(a) === si);
                const width = clipDuration > 0 ? ((seg.end - seg.start) / clipDuration) * 100 : 100;
                return (
                  <div
                    key={`seg-${seg.start}-${seg.end}`}
                    onDragOver={(e) => { e.preventDefault(); }}
                    onDrop={(e) => { e.preventDefault(); dropOnSegment(si); }}
                    style={{
                      border: `1px dashed ${dragSeq != null ? 'var(--accent, #3b82f6)' : 'var(--border-ghost, #3a3a42)'}`,
                      borderRadius: 8,
                      padding: '8px 10px',
                      background: 'var(--surface-input, #16161a)',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
                      <span style={{ fontWeight: 700, color: 'var(--text, #eee)' }}>
                        {seg.start.toFixed(1)}s ~ {seg.end.toFixed(1)}s
                      </span>
                      <span style={{ color: 'var(--muted, #999)' }}>({(seg.end - seg.start).toFixed(1)}초)</span>
                      <button style={{ ...smallBtn, padding: '2px 8px' }} onClick={() => seekTo(seg.start)}>
                        ▶ 이 칸부터
                      </button>
                      {si > 0 ? (
                        <button
                          style={{ ...smallBtn, padding: '2px 8px' }}
                          onClick={() => removeSplit(seg.start)}
                          title="앞 칸과 합칩니다"
                        >
                          ↥ 앞과 합치기
                        </button>
                      ) : null}
                      <span style={{ marginLeft: 'auto', color: 'var(--muted, #999)' }}>액션 {inSeg.length}개</span>
                    </div>
                    {/* 칸 길이를 눈으로 — 전체 클립 대비 비율 */}
                    <div style={{ height: 4, borderRadius: 2, background: 'var(--border-ghost, #2c2c32)', margin: '6px 0' }}>
                      <div style={{ width: `${width}%`, height: '100%', borderRadius: 2, background: 'var(--accent, #3b82f6)' }} />
                    </div>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, minHeight: 24, alignItems: 'center' }}>
                      {inSeg.length === 0 ? (
                        <span style={{ fontSize: 12, color: 'var(--muted, #666)' }}>여기로 액션을 끌어다 놓으세요</span>
                      ) : inSeg.map((a) => (
                        <span
                          key={`chip-${a.seq}`}
                          draggable
                          onDragStart={() => setDragSeq(a.seq)}
                          onDragEnd={() => setDragSeq(null)}
                          style={{
                            fontSize: 12, padding: '2px 8px', borderRadius: 6, cursor: 'grab',
                            background: 'var(--button-dark, #2a2a30)', border: '1px solid var(--border-ghost, #3a3a42)',
                          }}
                        >
                          {a.seq}. {a.actionLabel}{a.jersey ? ` #${a.jersey}` : ''}
                        </span>
                      ))}
                    </div>
                  </div>
                );
              })}
              {/* 미배정 — 여기로 끌어다 놓으면 offset 이 비워지고 저장 시 균등 분할로 나간다 */}
              <div
                onDragOver={(e) => { e.preventDefault(); }}
                onDrop={(e) => { e.preventDefault(); dropOnSegment(null); }}
                style={{
                  border: '1px dashed var(--border-ghost, #3a3a42)', borderRadius: 8,
                  padding: '6px 10px', fontSize: 12, color: 'var(--muted, #999)',
                }}
              >
                미배정 ({actions.filter((a) => segIndexOf(a) < 0).length}개) — 여기 있는 액션은 저장 시 균등 분할됩니다
              </div>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
              <h3 style={{ fontSize: 14, margin: 0 }}>액션 ({actions.length})</h3>
              <button style={smallBtn} onClick={() => void openClip(detail.id)}>새로고침</button>
              <button style={{ ...smallBtn, background: 'var(--accent, #3b82f6)', borderColor: 'transparent' }}
                onClick={saveOffsets} disabled={busy || !actions.length}>
                구간 저장
              </button>
              <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                구간은 클립 내 초 (0 ~ {Math.round(detail.duration_seconds || 0)}s). 비우면 균등 분할.
              </span>
            </div>
            {actions.length === 0 ? (
              <p style={{ fontSize: 13, color: 'var(--muted, #999)', margin: 0 }}>
                아직 액션이 없습니다. <strong>FPA dual</strong>에서 씬을 찍고 &quot;클립에 저장&quot;을 누르세요.
              </p>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                {actions.map((a, i) => (
                  <div
                    key={`${a.seq}-${i}`}
                    style={{
                      display: 'flex', alignItems: 'center', gap: 10, fontSize: 13,
                      padding: '6px 10px', borderRadius: 6, background: 'var(--surface-input, #16161a)',
                      opacity: dragSeq === a.seq ? 0.5 : 1,
                    }}
                  >
                    {/* 손잡이만 드래그 대상 — 행 전체를 draggable 로 두면 아래 숫자 입력칸에서
                        텍스트 선택이 막힌다. */}
                    <span
                      draggable
                      onDragStart={() => setDragSeq(a.seq)}
                      onDragEnd={() => setDragSeq(null)}
                      title="끌어서 위 구간 칸에 넣기"
                      style={{ cursor: 'grab', color: 'var(--muted, #666)', fontSize: 14, lineHeight: 1, userSelect: 'none' }}
                    >
                      ⠿
                    </span>
                    <button
                      title="대표 액션 지정 — 클립 제목·mainAction 기준. 다시 누르면 해제(자동 규칙)."
                      style={{
                        ...smallBtn, padding: '2px 6px', fontSize: 14, lineHeight: 1,
                        color: a.extra?.isPrimary ? '#facc15' : 'var(--muted, #666)',
                        background: 'transparent', borderColor: 'transparent',
                      }}
                      disabled={busy}
                      onClick={() => void setPrimaryAction(a.seq)}
                    >
                      {a.extra?.isPrimary ? '★' : '☆'}
                    </button>
                    <span style={{ color: 'var(--muted, #999)', width: 20 }}>{a.seq}</span>
                    {a.actionCode ? (
                      <span style={{
                        fontSize: 11, fontWeight: 700, fontFamily: 'monospace',
                        padding: '1px 6px', borderRadius: 5, width: 34, textAlign: 'center',
                        background: a.actionCode.startsWith('G') ? 'rgba(239,68,68,.18)'
                          : a.actionCode.startsWith('P') ? 'rgba(59,130,246,.18)'
                          : 'rgba(34,197,94,.18)',
                        color: a.actionCode.startsWith('G') ? '#f87171'
                          : a.actionCode.startsWith('P') ? '#60a5fa'
                          : '#4ade80',
                      }}>
                        {a.actionCode}
                      </span>
                    ) : (
                      <span style={{ width: 34 }} />
                    )}
                    <span style={{ width: 72, fontWeight: 600 }}>{a.actionLabel}</span>
                    {a.xfpScore != null ? (
                      <span
                        title={a.xfpPercentile != null ? `백분위 ${(a.xfpPercentile * 100).toFixed(1)}%` : undefined}
                        style={{
                          width: 58, fontSize: 12, fontWeight: 700,
                          color: a.xfpScore >= 95 ? '#facc15' : a.xfpScore >= 80 ? '#4ade80' : 'var(--text, #eee)',
                        }}
                      >
                        xFP {a.xfpScore}
                      </span>
                    ) : (
                      <span style={{ width: 58, fontSize: 12, color: 'var(--muted, #666)' }}>—</span>
                    )}
                    <TeamBadge side={a.teamSide} labels={detail.team_labels} />
                    <span style={{ width: 110 }}>
                      #{a.jersey || '-'}{a.playerName ? ` ${a.playerName}` : ''}
                    </span>
                    <span style={{ fontSize: 12, color: 'var(--muted, #999)', width: 210 }}>
                      {a.xg != null ? `xG ${a.xg} ` : ''}{a.xgot != null ? `xGOT ${a.xgot} ` : ''}
                      {a.epv != null ? `EPV ${a.epv} ` : ''}{a.pc != null ? `PC ${a.pc}` : ''}
                    </span>
                    <span style={{ marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--muted, #999)' }}>
                      <input type="number" step="0.1" min={0} value={a.startOffset ?? ''} style={numInput}
                        onChange={(e) => setOffset(i, 'startOffset', e.target.value)} />
                      s ~
                      <input type="number" step="0.1" min={0} value={a.endOffset ?? ''} style={numInput}
                        onChange={(e) => setOffset(i, 'endOffset', e.target.value)} />
                      s
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div style={{ marginTop: 14 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
              <h3 style={{ fontSize: 14, margin: 0 }}>xFP 게이지 (미리보기)</h3>
              <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                이 클립 actions 로 그린 하이라이트 게이지. 액션을 수정하면 즉시 반영됩니다.
              </span>
            </div>
            <div style={{
              borderRadius: 8, overflow: 'hidden',
              background: 'var(--surface-input, #16161a)', border: '1px solid var(--border-ghost, #2c2c32)',
            }}>
              <iframe
                ref={gaugeFrame}
                src="/gauge/embed.html"
                title="xFP 게이지 미리보기"
                onLoad={postGaugeClip}
                style={{ width: '100%', maxWidth: 760, height: 320, border: 0, display: 'block' }}
              />
            </div>
          </div>

          <div style={{ marginTop: 14 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
              <h3 style={{ fontSize: 14, margin: 0 }}>장면 모션 ({motions.length})</h3>
              <button style={smallBtn} onClick={() => void loadMotions(detail.id)}>모션 새로고침</button>
              <button style={smallBtn} onClick={() => setMotionAsMp4((v) => !v)}>
                {motionAsMp4 ? '앱 화면으로' : 'MP4로 보기'}
              </button>
              <span style={{ fontSize: 12, color: 'var(--muted, #999)' }}>
                {motionAsMp4
                  ? '만들어 둔 MP4가 있는 장면만 영상으로 재생합니다.'
                  : '분석한 장면을 재생합니다. MP4는 다운로드를 누르면 그때 만듭니다.'}
              </span>
            </div>
            {motionMsg ? (
              <div style={{ fontSize: 12, color: 'var(--muted, #999)', margin: '0 0 8px' }}>{motionMsg}<ErrorFold message={motionMsg} /></div>
            ) : null}
            {motions.length > 0 ? (
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
                {motions.map((m) => {
                  const a = actions.find((x) => x.seq === m.seq);
                  const job = motionDownloads[m.seq];
                  const working = !!job && job.status !== 'failed';
                  const label = !mp4Storage ? 'MP4 불가 · S3 미설정'
                    : !job || job.status === 'failed' ? 'MP4 다운로드'
                    : job.status === 'running' ? 'MP4 만드는 중…'
                    : job.status === 'queued' || job.status === 'deferred' ? 'MP4 차례 기다리는 중…'
                    : '확인 중…';
                  return (
                    <div key={m.seq} style={{
                      width: 300, borderRadius: 8, overflow: 'hidden',
                      background: 'var(--surface-input, #16161a)', border: '1px solid var(--border-ghost, #2c2c32)',
                    }}>
                      {/* MP4 는 누가 다운로드해야 생긴다. 'MP4로 보기' 여도 아직 없으면 서버에 만들라고
                          하지 않고 같은 장면을 브라우저에서 그린다(SceneMotionView — MP4 도 이 화면을 캡처한 것). */}
                      {motionAsMp4 && m.url ? (
                        <video src={m.url} muted autoPlay loop playsInline style={{ width: '100%', display: 'block' }} />
                      ) : m.sceneData ? (
                        <div style={{ position: 'relative' }}>
                          <SceneMotionView data={m.sceneData} width={300} />
                          {motionAsMp4 ? (
                            <span style={{
                              position: 'absolute', top: 6, left: 6, padding: '2px 6px', borderRadius: 4,
                              fontSize: 11, background: 'rgba(0,0,0,0.6)', color: '#fff',
                            }}>MP4 없음 · 앱 화면</span>
                          ) : null}
                        </div>
                      ) : (
                        <div style={{
                          height: 194, display: 'flex', alignItems: 'center', justifyContent: 'center',
                          fontSize: 12, color: 'var(--muted, #999)',
                        }}>
                          sceneData 없음
                        </div>
                      )}
                      <div style={{ padding: '6px 10px', fontSize: 12, display: 'flex', gap: 8, alignItems: 'center' }}>
                        <span style={{ color: 'var(--muted, #999)' }}>액션 {m.seq}</span>
                        <span style={{ fontWeight: 600 }}>{a?.actionLabel || ''}</span>
                        {a?.jersey ? <span style={{ color: 'var(--muted, #999)' }}>#{a.jersey}</span> : null}
                      </div>
                      <div style={{ padding: '0 10px 10px' }}>
                        <button style={smallBtn}
                          disabled={working || !mp4Storage}
                          onClick={() => void downloadMotion(detail.id, m.seq)}
                          title={!mp4Storage ? 'S3 저장소가 설정되지 않은 환경이라 MP4를 만들 수 없습니다'
                            : m.url ? '이 장면을 MP4 파일로 저장' : '누르면 MP4를 만들고, 다 되면 저장합니다'}
                        >
                          {label}
                        </button>
                        {job?.status === 'failed' && job.detail ? (
                          <div style={{ fontSize: 11, color: 'var(--danger, #e66)', marginTop: 4 }}>{job.detail}<ErrorFold message={job.detail} /></div>
                        ) : working && job.detail ? (
                          <div style={{ fontSize: 11, color: 'var(--muted, #999)', marginTop: 4 }}>{job.detail} 다 되면 바로 받습니다.</div>
                        ) : null}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* 클립 팀 변경 확인 — 전송 대상 팀이나 앱의 우리/상대 장면이 바뀌는 값이라 한 번 물어본다. */}
      {teamEdit ? ((() => {
        // 상세에서 열면 클립 응답의 라벨을, 목록에서 열면 매치의 팀명을 쓴다.
        const teamEditLabels = detail?.team_labels
          || (selectedMatch ? { home: selectedMatch.home_team, away: selectedMatch.away_team } : undefined);
        // 일반 신청은 클립이 전부 신청한 팀에게 간다 — 모르면(옛 서버) 예전 경고를 그대로 보인다.
        const teamRoutes = (detail && detail.id === teamEdit.clip.id ? detail.clip_team_routes : undefined)
          ?? selectedMatch?.clip_team_routes ?? true;
        return (
        <div
          style={{
            position: 'fixed', inset: 0, zIndex: 60, display: 'grid', placeItems: 'center',
            background: 'rgba(8, 8, 10, 0.66)', padding: 20,
          }}
          onClick={() => { if (!teamSaving) setTeamEdit(null); }}
        >
          <div
            style={{
              width: 'min(440px, 96vw)', borderRadius: 12, padding: 16,
              background: 'var(--surface-card, #303030)', border: '1px solid var(--border-ghost, #444)',
              boxShadow: '0 20px 60px rgba(0,0,0,.55)', display: 'flex', flexDirection: 'column', gap: 12,
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ fontSize: 15, fontWeight: 700 }}>클립 팀 변경</div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
              <span style={{ color: 'var(--muted, #999)', width: 40 }}>클립</span>
              <span style={{ fontFamily: 'ui-monospace, Menlo, monospace' }}>{teamEdit.clip.id}</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 }}>
              <span style={{ color: 'var(--muted, #999)', width: 40 }}>지금</span>
              <TeamBadge side={teamEdit.clip.team_side} labels={teamEditLabels} />
              <span style={{ color: 'var(--muted, #999)' }}>→</span>
              <TeamBadge side={teamEdit.next} labels={teamEditLabels} />
            </div>

            <div style={{ display: 'flex', gap: 6 }}>
              {([['home', '홈'], ['away', '어웨이'], [null, '팀 미지정']] as const).map(([value, label]) => (
                <button
                  key={String(value)}
                  style={{
                    ...smallBtn, flex: 1,
                    borderColor: teamEdit.next === value ? 'var(--accent, #ff7a00)' : undefined,
                    color: teamEdit.next === value ? 'var(--accent, #ff7a00)' : undefined,
                    fontWeight: teamEdit.next === value ? 700 : 400,
                  }}
                  onClick={() => setTeamEdit((prev) => (prev ? { ...prev, next: value } : prev))}
                  disabled={teamSaving}
                >{label}</button>
              ))}
            </div>

            <div style={{
              fontSize: 11, lineHeight: 1.7, color: 'var(--muted, #999)',
              background: 'rgba(255,177,74,.08)', border: '1px solid rgba(255,177,74,.25)',
              borderRadius: 8, padding: '8px 10px',
            }}>
              {teamRoutes ? (
                <>· 이 값이 <b>전송 대상 팀</b>을 가릅니다 — 틀리면 반대 팀에게 클립이 갑니다.<br /></>
              ) : (
                <>· 이 클립을 <b>우리 팀 장면</b>으로 볼지 <b>상대 팀 장면</b>으로 볼지 정합니다. 클립은 신청한 팀에게만 갑니다.<br /></>
              )}
              · 이미 찍어둔 <b>액션의 팀은 바뀌지 않습니다</b> (수비 액션처럼 클립 팀과 달라야 정상인 행이 있습니다).<br />
              · 저장만 됩니다 — 앱에 반영하려면 <b>다시 전송</b>하세요.
            </div>

            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button style={smallBtn} onClick={() => setTeamEdit(null)} disabled={teamSaving}>취소</button>
              <button
                style={{ ...smallBtn, borderColor: 'var(--accent, #ff7a00)', color: 'var(--accent, #ff7a00)', fontWeight: 700 }}
                onClick={() => void saveTeam()}
                disabled={teamSaving || teamEdit.next === teamEdit.clip.team_side}
              >{teamSaving ? '저장 중…' : '변경'}</button>
            </div>
          </div>
        </div>
        );
      })()) : null}

    </div>
  );
}
