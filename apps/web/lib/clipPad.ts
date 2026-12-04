/**
 * 클립 기본 앞/뒤 초 — 태깅 화면 공통값과 브라우저 저장.
 *
 * 2026-12-02 앱 회의: 기본 범위를 앞 7초·뒤 3초로(FHL 0.24.0 과 같다). 종전 앞 10초.
 * 신청·태깅 화면은 이 값을 브라우저(localStorage)에 남겨 다음에 그대로 쓴다. 그래서 기본값만
 * 바꾸면 이미 쓰던 브라우저는 저장된 10 을 계속 불러와 새 기본이 안 먹는다.
 *
 * 그래서 저장 키를 v3 로 올리고, v2 에 남은 값을 **한 번만** 옮긴다.
 *  - v2 가 옛 기본(앞 10초)과 같다 → 기본을 안 건드린 것으로 보고 7초로.
 *  - v2 가 다른 값이다 → 사람이 일부러 고른 값이라 그대로.
 * 옮긴 뒤에는 v3 만 읽으므로, 그 뒤에 일부러 10 을 고른 사람은 10 이 유지된다.
 */

export const CLIP_PAD_BEFORE_DEFAULT = 7;
export const CLIP_PAD_AFTER_DEFAULT = 3;
/** 2026-12-02 이전 기본 앞 초. 이 값이 저장돼 있으면 '기본 그대로' 로 본다. */
export const LEGACY_CLIP_PAD_BEFORE_DEFAULT = 10;

export const CLIP_PAD_KEYS = {
  before: 'fp-clip-pad-before-v3',
  after: 'fp-clip-pad-after-v3',
  legacyBefore: 'fp-clip-pad-before-v2',
  legacyAfter: 'fp-clip-pad-after-v2',
} as const;

type PadStorage = Pick<Storage, 'getItem' | 'setItem'>;

const readNumber = (raw: string | null, min: number): number | null => {
  if (raw === null || raw.trim() === '') return null;
  const n = Number(raw);
  return Number.isFinite(n) && n >= min ? n : null;
};

/** v2 에 남은 앞 초를 v3 로 옮길 때의 값. 옛 기본(10)이면 새 기본(7). */
export function migrateClipPadBefore(legacy: number): number {
  return legacy === LEGACY_CLIP_PAD_BEFORE_DEFAULT ? CLIP_PAD_BEFORE_DEFAULT : legacy;
}

/** 저장된 앞/뒤 초를 읽는다. v3 가 있으면 그 값, 없으면 v2 를 옮겨 온 값, 그것도 없으면 기본. */
export function loadClipPads(storage: PadStorage): { before: number; after: number } {
  const before = readNumber(storage.getItem(CLIP_PAD_KEYS.before), 0);
  const after = readNumber(storage.getItem(CLIP_PAD_KEYS.after), 1);
  const legacyBefore = readNumber(storage.getItem(CLIP_PAD_KEYS.legacyBefore), 0);
  const legacyAfter = readNumber(storage.getItem(CLIP_PAD_KEYS.legacyAfter), 1);
  return {
    before: before ?? (legacyBefore === null ? CLIP_PAD_BEFORE_DEFAULT : migrateClipPadBefore(legacyBefore)),
    after: after ?? legacyAfter ?? CLIP_PAD_AFTER_DEFAULT,
  };
}

export function saveClipPads(storage: PadStorage, pad: { before: number; after: number }): void {
  try {
    storage.setItem(CLIP_PAD_KEYS.before, String(pad.before));
    storage.setItem(CLIP_PAD_KEYS.after, String(pad.after));
  } catch {
    /* 저장 못 해도 이번 화면에서는 그대로 쓴다 */
  }
}
