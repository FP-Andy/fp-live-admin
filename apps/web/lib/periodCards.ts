/**
 * 하이라이트 구간 카드(H-2, 2026-12-03) — "이 클립 앞에 '후반전' 카드".
 *
 * 카드는 클립 영상에 굽지 않는다. 결과 JSON 최상위 periods 로 위치(클립 키)와 문구만 보내고,
 * FinePlay 앱이 팀 전체 하이라이트 이어보기 때 그 클립 앞에 카드를 끼운다.
 * 서버 정리 규칙은 apps/api/app/fineplay_periods.py, FinePlay 백엔드는 XfpPeriodRules 와 같다.
 */

export type PeriodKind =
  | 'FIRST_HALF' | 'SECOND_HALF' | 'EXTRA_FIRST' | 'EXTRA_SECOND'
  | 'Q1' | 'Q2' | 'Q3' | 'Q4' | 'CUSTOM';

export type PeriodCard = { kind: PeriodKind; label: string };
export type StoredPeriod = PeriodCard & { beforeClipKey: string };

export const PERIOD_MAX_LABEL = 12;

export const PERIOD_DEFAULT_LABEL: Record<Exclude<PeriodKind, 'CUSTOM'>, string> = {
  FIRST_HALF: '전반전',
  SECOND_HALF: '후반전',
  EXTRA_FIRST: '연장 전반',
  EXTRA_SECOND: '연장 후반',
  Q1: '1쿼터',
  Q2: '2쿼터',
  Q3: '3쿼터',
  Q4: '4쿼터',
};

const FOOTBALL: PeriodKind[] = ['FIRST_HALF', 'SECOND_HALF', 'EXTRA_FIRST', 'EXTRA_SECOND'];
const BASKETBALL: PeriodKind[] = ['Q1', 'Q2', 'Q3', 'Q4'];

/** 고를 수 있는 미리 정한 값 — 종목에 맞는 것을 위에 둔다. */
export function periodChoices(sport: 'FOOTBALL' | 'BASKETBALL'): PeriodKind[] {
  return sport === 'BASKETBALL' ? [...BASKETBALL, ...FOOTBALL] : [...FOOTBALL, ...BASKETBALL];
}

/** 한 줄로 합치고 12자에서 자른다. 글자 단위(한글·이모지가 반쪽으로 잘리지 않게). */
export function oneLineLabel(text: string): string {
  return Array.from(text.replace(/\s+/g, ' ').trim()).slice(0, PERIOD_MAX_LABEL).join('').trim();
}

/** 카드 한 장 정리 — 비면 기본 문구, 직접 입력인데 비면 null(카드 없음). 서버 normalize 와 같은 규칙. */
export function normalizePeriod(raw: { kind?: string | null; label?: string | null } | null | undefined): PeriodCard | null {
  if (!raw) return null;
  const k = String(raw.kind || '').trim().toUpperCase();
  const kind: PeriodKind = (k in PERIOD_DEFAULT_LABEL ? k : 'CUSTOM') as PeriodKind;
  const label = oneLineLabel(String(raw.label || '')) || (kind === 'CUSTOM' ? '' : PERIOD_DEFAULT_LABEL[kind]);
  return label ? { kind, label } : null;
}

/** 다음 카드로 고를 만한 값 — 이미 쓴 미리 정한 값 다음 것(전반 → 후반 → 연장 전반 …). */
export function nextPeriodKind(used: PeriodKind[], sport: 'FOOTBALL' | 'BASKETBALL'): PeriodKind {
  const order = sport === 'BASKETBALL' ? BASKETBALL : FOOTBALL;
  const last = [...used].reverse().find((k) => order.includes(k));
  if (!last) return order[0];
  return order[Math.min(order.indexOf(last) + 1, order.length - 1)];
}

/** 저장용 목록 — 잠긴(이미 만든) 클립 키에 붙은 카드만, 클립 순서대로. */
export function storedFromTags(tags: { clipKey?: string; locked?: boolean; period?: PeriodCard | null }[]): StoredPeriod[] {
  const out: StoredPeriod[] = [];
  for (const t of tags) {
    if (!t.locked || !t.clipKey || !t.period) continue;
    const card = normalizePeriod(t.period);
    if (card) out.push({ beforeClipKey: t.clipKey, ...card });
  }
  return out;
}
