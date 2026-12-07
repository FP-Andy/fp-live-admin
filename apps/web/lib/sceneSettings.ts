/**
 * 씬모션 편집 설정 이어 적용 — 화면 쪽 계산 (서버 apps/api/app/scene_settings.py 와 짝).
 *
 * 클립 N 에서 전후반·홈 공격 방향·명단(교체 반영)을 바꾸면 서버에 '클립 N 부터' 지점으로 남고,
 * 클립을 열 때 서버가 그 클립의 유효값을 준다. 이 파일은 그 값을 화면 상태로 옮기는 규칙만 둔다.
 *
 *  - 이미 씬을 만든 클립: 만들 때 기록된 값(fpa_scenes)을 쓴다. 지점이 이 클립을 바꾸지 않는다.
 *  - 씬이 없는 클립: 유효값을 쓴다. 지점이 없는 항목은 지금 화면 기본값을 그대로 둔다.
 *  - 방향은 서버에 **홈 공격 방향**으로 둔다. 화면 direction 은 '지금 행위 팀' 기준이라(팀을 바꾸면 뒤집힌다)
 *    어웨이 클립에서는 뒤집어 쓴다.
 */

export type Half = '1H' | '2H';
export type Dir = 'left' | 'right';
export type Side = 'home' | 'away';

/** 화면의 교체 반영 한 명(FpaLiveEditor RosterPlayer 와 같은 모양). */
export type CarriedPlayer = {
  jersey: string; name?: string; positionSlot: string; isSubstitute: boolean;
  bib?: boolean; rosterNumber?: string; bibAmbiguous?: boolean; positionInferred?: boolean;
};
export type RosterValue = CarriedPlayer[] | 'original';

export type SettingsPoint = {
  clipId: string; clipNumber?: number | null; labels?: string[];
  half?: Half; homeDirection?: Dir; roster?: Partial<Record<Side, RosterValue>>;
  updatedAt?: string; updatedBy?: string;
};

export type SceneSettingsView = {
  clip: { id: string; number?: number | null };
  effective: { half?: Half; homeDirection?: Dir; roster?: Partial<Record<Side, RosterValue>> };
  sources: { half?: string; homeDirection?: string; roster?: Partial<Record<Side, string>> };
  points: SettingsPoint[];
  has_scenes: boolean;
  recorded: { half?: Half; team?: Side; direction?: Dir; roster?: Partial<Record<Side, CarriedPlayer[]>> };
  roster_imported_from?: string[];
  imported?: boolean;
};

export const flipDir = (d: Dir): Dir => (d === 'right' ? 'left' : 'right');
/** 홈 공격 방향 → 행위 팀 기준 방향. */
export const homeToActing = (home: Dir, team: Side): Dir => (team === 'home' ? home : flipDir(home));
/** 행위 팀 기준 방향 → 홈 공격 방향. */
export const actingToHome = (acting: Dir, team: Side): Dir => (team === 'home' ? acting : flipDir(acting));

/** 클립을 열었을 때 화면에 놓을 값. undefined 항목은 손대지 않는다(지금 화면 기본값 유지).
 *  roster 는 교체 반영 맵 — 항목이 없으면 그 팀은 신청 원본. */
export function resolveClipSettings(view: SceneSettingsView, team: Side): {
  mode: 'recorded' | 'carried';
  half?: Half;
  direction?: Dir;
  roster: Partial<Record<Side, CarriedPlayer[]>>;
} {
  const fromPoints = (): Partial<Record<Side, CarriedPlayer[]>> => {
    const out: Partial<Record<Side, CarriedPlayer[]>> = {};
    for (const side of ['home', 'away'] as const) {
      const v = view.effective.roster?.[side];
      if (Array.isArray(v)) out[side] = v;
    }
    return out;
  };
  if (view.has_scenes) {
    // 만들 때 기록된 값. 하프·방향은 화면이 이미 fpa_scenes 에서 되살린다 — 여기서는 명단만.
    // 명단 기록이 없는 옛 클립(이 기능 전에 저장)은 지점 유효값으로 대신한다.
    return { mode: 'recorded', roster: view.recorded.roster ?? fromPoints() };
  }
  const eff = view.effective;
  return {
    mode: 'carried',
    half: eff.half,
    direction: eff.homeDirection ? homeToActing(eff.homeDirection, team) : undefined,
    roster: fromPoints(),
  };
}

/** 이 클립에 붙은 지점(있으면). */
export const pointAt = (view: SceneSettingsView | null, clipId: string | undefined) =>
  view?.points.find((p) => p.clipId === clipId) ?? null;

/** 화면 한 줄 설명 — '클립 3부터 홈 공격 왼쪽 · 홈 명단'. */
export const describePoint = (p: SettingsPoint) =>
  `클립 ${p.clipNumber ?? '?'}부터 ${(p.labels ?? []).join(' · ')}`;
