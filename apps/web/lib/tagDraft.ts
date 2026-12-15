/**
 * FinePlay 태깅 임시저장(2026-12-15).
 *
 * 12-15 01:47 사고 — 로그인 확인 한 번 실패로 화면이 내려가며 '클립 생성' 전 태그 22개가 사라졌다.
 * 태그가 바뀔 때마다 이 브라우저(localStorage)에 바로, 서버(/tag-draft)에는 몇 초 모아서 저장한다.
 * 작업을 다시 열면 둘 중 나중 것을 불러온다.
 *
 * 저장하는 것은 아직 안 만든 태그(잠기지 않은 것)와 점수판 설정뿐이다. 이미 만든 클립은 서버에 있다.
 * baseClipKeys — 저장할 때 이미 있던 클립 키. 그 뒤 클립이 만들어지면(키가 달라지면) 이 저장본의
 * 태그는 이미 클립이 됐을 수 있어 자동으로 불러오지 않는다(중복 클립 방지).
 */

export const TAG_DRAFT_VERSION = 1;
const LOCAL_PREFIX = 'fpc.fineplay.tag-draft.v1.';
const LOCAL_KEEP_MS = 14 * 24 * 3600 * 1000;

export type DraftTagLike = { id: string; locked?: boolean; clipKey?: string; videoIdx: number; videoId?: string; t: number };

export type TagDraft<T extends DraftTagLike = DraftTagLike, S = unknown> = {
  version: number;
  savedAt: string;
  baseClipKeys: string[];
  tags: T[];
  scoreboard?: S;
};

/** 지금 화면의 이미 만든 클립 키 — 정렬해서 비교한다. */
export function lockedClipKeys(tags: DraftTagLike[]): string[] {
  return tags.filter((t) => t.locked && t.clipKey).map((t) => String(t.clipKey)).sort();
}

export function buildDraft<T extends DraftTagLike, S>(tags: T[], scoreboard: S, now: Date = new Date()): TagDraft<T, S> {
  return {
    version: TAG_DRAFT_VERSION,
    savedAt: now.toISOString(),
    baseClipKeys: lockedClipKeys(tags),
    tags: tags.filter((t) => !t.locked),
    scoreboard,
  };
}

/** 바뀌었는지 비교용 — 저장 시각은 빼고 본다. */
export function draftSignature(draft: Pick<TagDraft, 'baseClipKeys' | 'tags' | 'scoreboard'>): string {
  return JSON.stringify([draft.baseClipKeys, draft.tags, draft.scoreboard ?? null]);
}

export function isTagDraft(value: unknown): value is TagDraft {
  if (!value || typeof value !== 'object') return false;
  const d = value as Partial<TagDraft>;
  return d.version === TAG_DRAFT_VERSION && typeof d.savedAt === 'string'
    && Array.isArray(d.baseClipKeys) && Array.isArray(d.tags);
}

/** 서버 것과 이 브라우저 것 중 나중에 저장된 것. 서버 저장이 끊겼던 동안의 태그는 브라우저 쪽이 더 새것이다. */
export function newerDraft(server: unknown, local: unknown): TagDraft | null {
  const a = isTagDraft(server) ? server : null;
  const b = isTagDraft(local) ? local : null;
  if (!a || !b) return a || b;
  return Date.parse(b.savedAt) > Date.parse(a.savedAt) ? b : a;
}

export type RestoreDecision = 'none' | 'restore' | 'stale';

/** 불러올지 — 태그가 없으면 none, 그 뒤 클립이 만들어졌으면 stale(자동으로 안 깐다), 아니면 restore. */
export function restoreDecision(draft: TagDraft | null, currentLockedKeys: string[]): RestoreDecision {
  if (!draft || !draft.tags.length) return 'none';
  const base = [...draft.baseClipKeys].map(String).sort();
  const now = [...currentLockedKeys].sort();
  const same = base.length === now.length && base.every((k, i) => k === now[i]);
  return same ? 'restore' : 'stale';
}

/** 영상 순서가 바뀌었어도 videoId 로 다시 맞춘다. 없는 영상이면 원래 번호를 범위 안으로. */
export function remapDraftTags<T extends DraftTagLike>(tags: T[], videos: { videoId?: string | null }[]): T[] {
  const last = Math.max(0, videos.length - 1);
  return tags.map((t) => {
    const idx = t.videoId ? videos.findIndex((v) => v.videoId === t.videoId) : -1;
    return { ...t, locked: undefined, videoIdx: idx >= 0 ? idx : Math.min(Math.max(0, t.videoIdx || 0), last) };
  });
}

/** 지금 화면 태그에 불러온 태그를 더한다 — 이미 있는 id 는 두고, 시간 순으로. */
export function mergeDraftTags<T extends DraftTagLike>(current: T[], restored: T[]): T[] {
  const ids = new Set(current.map((t) => t.id));
  return [...current, ...restored.filter((t) => !ids.has(t.id))]
    .sort((a, b) => (a.videoIdx - b.videoIdx) || (a.t - b.t));
}

type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'key' | 'length'>;

export function readLocalDraft(storage: StorageLike, jobId: string): TagDraft | null {
  try {
    const value = JSON.parse(storage.getItem(LOCAL_PREFIX + jobId) || 'null');
    return isTagDraft(value) ? value : null;
  } catch {
    return null;
  }
}

/** 저장 — 2주 넘은 다른 작업의 저장본은 이때 같이 치운다. 저장소가 꽉 차도 화면은 멈추지 않는다. */
export function writeLocalDraft(storage: StorageLike, jobId: string, draft: TagDraft, now: number = Date.now()): boolean {
  try {
    storage.setItem(LOCAL_PREFIX + jobId, JSON.stringify(draft));
  } catch {
    return false;
  }
  try {
    const old: string[] = [];
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i);
      if (!key || !key.startsWith(LOCAL_PREFIX) || key === LOCAL_PREFIX + jobId) continue;
      const other = readLocalDraft(storage, key.slice(LOCAL_PREFIX.length));
      if (!other || now - Date.parse(other.savedAt) > LOCAL_KEEP_MS) old.push(key);
    }
    old.forEach((key) => storage.removeItem(key));
  } catch { /* 치우기는 다음에 */ }
  return true;
}

export function clearLocalDraft(storage: StorageLike, jobId: string): void {
  try { storage.removeItem(LOCAL_PREFIX + jobId); } catch { /* 없음 */ }
}
