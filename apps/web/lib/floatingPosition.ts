// 떠 있는 작은 상태 줄(GPU 안내 등)을 끌어서 옮긴 자리 — 화면 밖으로 나가지 않게 잡고, 브라우저에 기억한다(12-09 승준:
// "특정 UI 를 가리면 안 되므로 드래그해서 위치를 고칠 수 있게").

export type FloatPos = { x: number; y: number };

/** 상태 줄 왼쪽 위 좌표를 창 안으로 맞춘다(가장자리 margin 만큼 띄운다). */
export function clampPos(pos: FloatPos, box: { width: number; height: number },
  viewport: { width: number; height: number }, margin = 8): FloatPos {
  const maxX = Math.max(margin, viewport.width - box.width - margin);
  const maxY = Math.max(margin, viewport.height - box.height - margin);
  return {
    x: Math.round(Math.min(Math.max(pos.x, margin), maxX)),
    y: Math.round(Math.min(Math.max(pos.y, margin), maxY)),
  };
}

export function loadPos(key: string): FloatPos | null {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const v = JSON.parse(raw);
    return Number.isFinite(v?.x) && Number.isFinite(v?.y) ? { x: v.x, y: v.y } : null;
  } catch {
    return null;
  }
}

export function savePos(key: string, pos: FloatPos | null): void {
  try {
    if (pos) window.localStorage.setItem(key, JSON.stringify(pos));
    else window.localStorage.removeItem(key);
  } catch { /* 기억 못 해도 이번 화면에서는 그대로 쓴다 */ }
}
