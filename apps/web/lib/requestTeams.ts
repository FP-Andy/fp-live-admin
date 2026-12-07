/**
 * 신청 정보 → 점수판 팀명, 상대 유니폼 색 확인 여부 (신청·태깅 화면).
 *
 * 2026-12-02 앱 회의 결정: 팀명은 신청자가 입력한 그대로 쓴다(바꾸거나 번역하지 않는다).
 * 상대 팀명이 비어 있으면 '상대팀' 으로 쓰고, 유니폼 색을 확인하라고 알린다.
 *
 * 매니페스트 모양(백엔드 FpcJobManifest): team.teamName, opponent.name,
 * opponent.jerseyColorArgb(정하지 않았으면 키가 없다), opponent.uniform.primaryArgb(자체전 B팀 조끼).
 * 신청팀이 홈인지 원정인지는 FPC 가 정한다(fpa_link.our_side, 기본 홈).
 */

export const OPPONENT_FALLBACK_NAME = '상대팀';

export type RequestManifestTeams = {
  team?: {
    teamName?: string | null;
    jerseyColorArgb?: number | null;
    uniform?: { primaryArgb?: number | null } | null;
  } | null;
  opponent?: {
    name?: string | null;
    jerseyColorArgb?: number | null;
    uniform?: { primaryArgb?: number | null } | null;
  } | null;
} | null | undefined;

/** 점수판 홈·원정 이름. 신청 값을 손대지 않고 그대로 쓴다 — 비었을 때만 대체한다. */
export function requestTeamNames(
  manifest: RequestManifestTeams,
  ourSide: 'home' | 'away',
): { home: string; away: string } {
  const ours = manifest?.team?.teamName ?? '';
  const rawOpponent = manifest?.opponent?.name ?? '';
  const opponent = rawOpponent.trim() ? rawOpponent : OPPONENT_FALLBACK_NAME;
  return ourSide === 'home' ? { home: ours, away: opponent } : { home: opponent, away: ours };
}

/** 신청에 상대 유니폼 색이 정해져 있지 않은가. */
export function opponentUniformMissing(manifest: RequestManifestTeams): boolean {
  const opp = manifest?.opponent;
  const argb = opp?.uniform?.primaryArgb ?? opp?.jerseyColorArgb;
  return argb === null || argb === undefined;
}

/** 자동으로 채운 값이 있을 때, 지금 칸에 새 자동값을 넣어도 되는가.
 *  비어 있거나 직전 자동값 그대로면 넣는다. 작업자가 고친 값이면 두고, 다른 작업으로 넘어왔으면 새로 넣는다. */
export function shouldAutofill(current: string, previousAuto: string | undefined, sameJob: boolean): boolean {
  if (!sameJob) return true;
  if (!current.trim()) return true;
  return previousAuto !== undefined && current === previousAuto;
}

/** ARGB 정수(앱 Color.value, 예 0xFF2D7FF9) → `#rrggbb`. 앞 두 자리(알파)는 버린다.
 *  신청·태깅 화면의 색 견본(ColorChip·JerseySwatch 의 argbToCss)과 같은 셈이다. 소문자 — 점수판 색 칸(input type=color)이 소문자로 돌려준다. */
export function argbToHex(argb: number | null | undefined): string | null {
  if (typeof argb !== 'number' || !Number.isFinite(argb)) return null;
  return `#${(argb >>> 0).toString(16).padStart(8, '0').slice(2)}`;
}

/** 신청 유니폼 주색. 유니폼 스냅샷(uniform.primaryArgb)이 먼저, 없으면 옛 jerseyColorArgb. 견본(JerseySwatch)과 같은 순서. */
function uniformHex(side: { jerseyColorArgb?: number | null; uniform?: { primaryArgb?: number | null } | null } | null | undefined): string | null {
  return argbToHex(side?.uniform?.primaryArgb ?? side?.jerseyColorArgb);
}

/** 점수판 홈·원정 색. 신청에 색이 없는 쪽은 null(화면은 기본값을 둔다 — 그러면 상대 유니폼 확인 창이 뜬다).
 *  자체전은 team = A팀 조끼, opponent = B팀 조끼라 같은 규칙이다. */
export function requestTeamColors(
  manifest: RequestManifestTeams,
  ourSide: 'home' | 'away',
): { home: string | null; away: string | null } {
  const ours = uniformHex(manifest?.team);
  const opponent = uniformHex(manifest?.opponent);
  return ourSide === 'home' ? { home: ours, away: opponent } : { home: opponent, away: ours };
}
