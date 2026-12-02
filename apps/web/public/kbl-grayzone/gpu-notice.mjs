// GPU 자동 끄기 안내 + 화면 활동 신호 (FPC 콘솔·코트사이드 공용, 2026-12-02).
//
// - 열린 화면의 마지막 조작 시각(클릭·키·스크롤·포인터)을 기억하고 1분마다 FPC API에 보낸다.
//   탭이 숨겨져 있으면 조작 시각을 갱신하지 않는다 — 탭을 밤새 열어 둬도 30분 뒤 꺼질 수 있게.
// - GPU 상태(예고·끄는 중·꺼짐·켜는 중)를 읽어 안내창을 띄운다. [계속 사용]은 끄기 예고만 취소한다.
// - 코트사이드 페이지는 이 파일을 불러오는 줄 하나만 추가했다(기존 코트사이드 로직은 그대로).
//   콘솔 안 iframe 으로 열린 코트사이드는 신호만 보내고, 안내창은 콘솔이 띄운다.
// - 콘솔은 `?mode=manual` 로 불러와 startGpuNotice() 에 직접 그리는 함수를 넘긴다.

// 코트사이드 작업대 중계(bridge)는 응답 본문의 "/api/…" 문자열을 자기 경로로 바꿔 쓴다.
// 이 주소는 FPC API 그대로 가야 하므로 문자열을 조립해 그 치환을 피한다.
const API = ['', 'api', 'gpu-notice', ''].join('/');
const HEARTBEAT_MS = 60_000;
const INPUT_EVENTS = ['pointerdown', 'pointermove', 'keydown', 'wheel', 'scroll', 'touchstart'];
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

export const GPU_NOTICE_TEXT = {
  warning: (minutes, clock) => `${minutes}분 동안 사용이 없어 ${clock} 뒤 GPU를 끕니다.`,
  stopping: 'GPU 정리 중입니다. 작업을 넣으면 정리가 끝난 뒤 자동으로 켜고 이어갑니다(최대 약 7분).',
  stopped: 'GPU를 껐습니다. 작업하면 다시 켜집니다(약 20초).',
  starting: 'GPU를 켜는 중입니다(약 20초).',
};

export function formatClock(seconds) {
  const value = Math.max(0, Math.floor(seconds));
  return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, '0')}`;
}

function currentMatchId() {
  const path = location.pathname.match(/\/api\/courtside\/matches\/([0-9a-f-]{36})\//i);
  if (path) return path[1];
  const id = new URLSearchParams(location.search).get('id');
  return id && UUID.test(id) ? id : null;
}

async function call(path, body) {
  const response = await fetch(API + path, body === undefined
    ? { credentials: 'same-origin', cache: 'no-store' }
    : { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

/**
 * @param {{surface:'console'|'courtside', render?:(view:any)=>void, shouldShow?:()=>boolean, getPath?:()=>string}} options
 * render(view): view = null(닫기) 또는 {kind, text, stopInSeconds, keep(), dismiss()}
 */
export function startGpuNotice(options) {
  const surface = options.surface;
  const getPath = options.getPath || (() => location.pathname);
  const shouldShow = options.shouldShow || (() => true);
  const render = options.render || (() => {});
  let lastInput = document.visibilityState === 'visible' ? Date.now() : null; // 화면을 연 것도 조작으로 본다
  let lastSent = null;
  let status = null;
  let statusAt = 0;
  let seenWarningOrStopping = false;
  let dismissedStopAt = null;
  let shownStoppedFor = null;
  let timers = [];
  let stopped = false;
  let pollTimer = null;
  let tickTimer = null;
  let keepBusy = false;

  const onInput = () => {
    if (document.visibilityState !== 'visible') return;
    const first = lastInput === null || Date.now() - lastInput > HEARTBEAT_MS;
    lastInput = Date.now();
    if (status && status.phase === 'warning' && !keepBusy) void keep();  // 예고 중 조작 = 계속 사용
    else if (first) void heartbeat();
  };
  INPUT_EVENTS.forEach((name) => window.addEventListener(name, onInput, { capture: true, passive: true }));
  const onVisible = () => { if (document.visibilityState === 'visible') { onInput(); void poll(); } };
  document.addEventListener('visibilitychange', onVisible);

  async function heartbeat() {
    if (stopped || lastInput === null || lastInput === lastSent) return;
    const value = lastInput;
    try {
      await call('activity', { surface, path: getPath().slice(0, 200), matchId: currentMatchId(), lastInputAt: value });
      lastSent = value;
    } catch { /* 다음 차례에 다시 보낸다 */ }
  }

  async function keep() {
    keepBusy = true;
    try {
      status = await call('keep-using', {});
      statusAt = Date.now();
      seenWarningOrStopping = false;
      draw();
    } catch { /* 화면은 그대로 두고 다음 확인 때 다시 그린다 */ } finally { keepBusy = false; }
    try { window.parent !== window && window.parent.__fpcGpuNotice?.refresh(); } catch { /* 다른 출처 */ }
  }

  function draw() {
    if (stopped) return;
    if (!status || !status.enabled || !shouldShow()) { render(null); return; }
    const phase = status.phase;
    if (phase === 'warning') {
      seenWarningOrStopping = true;
      const left = Math.max(0, (status.stopInSeconds ?? 0) - (Date.now() - statusAt) / 1000);
      render({ kind: 'warning', stopInSeconds: left,
        text: GPU_NOTICE_TEXT.warning(status.idleMinutes ?? 30, formatClock(left)), keep, dismiss: null });
      return;
    }
    if (phase === 'stopping') {
      seenWarningOrStopping = true;
      if (dismissedStopAt === status.stoppedAt) { render(null); return; }
      render({ kind: 'stopping', text: GPU_NOTICE_TEXT.stopping, keep: null,
        dismiss: () => { dismissedStopAt = status.stoppedAt; render(null); } });
      return;
    }
    if (phase === 'off' && seenWarningOrStopping && shownStoppedFor !== status.stoppedAt) {
      // 화면을 보고 있던 사람에게만 1회.
      render({ kind: 'stopped', text: GPU_NOTICE_TEXT.stopped, keep: null,
        dismiss: () => { shownStoppedFor = status.stoppedAt; seenWarningOrStopping = false; render(null); } });
      return;
    }
    if (phase === 'starting') {
      render({ kind: 'starting', text: GPU_NOTICE_TEXT.starting, keep: null, dismiss: null });
      return;
    }
    render(null);
  }

  async function poll() {
    if (stopped) return;
    clearTimeout(pollTimer);
    try {
      status = await call('status');
      statusAt = Date.now();
    } catch { status = null; }
    draw();
    if (stopped) return;
    const phase = status?.phase;
    const delay = !status || !status.enabled ? 300_000 : phase === 'warning' || phase === 'starting' || phase === 'stopping' ? 10_000 : 30_000;
    pollTimer = setTimeout(poll, delay);
  }

  tickTimer = setInterval(() => { if (status?.phase === 'warning') draw(); }, 1000);
  timers.push(setInterval(heartbeat, HEARTBEAT_MS));
  void heartbeat();
  void poll();

  const instance = {
    refresh: () => void poll(),
    stop() {
      stopped = true;
      clearTimeout(pollTimer); clearInterval(tickTimer); timers.forEach(clearInterval); timers = [];
      INPUT_EVENTS.forEach((name) => window.removeEventListener(name, onInput, { capture: true }));
      document.removeEventListener('visibilitychange', onVisible);
      render(null);
    },
  };
  return instance;
}

// ── 코트사이드: 혼자 열린 화면이면 직접 안내창을 그린다 ──
function domRenderer() {
  let box = null;
  return (view) => {
    if (!view) { box?.remove(); box = null; return; }
    if (!box) {
      if (!document.getElementById('gpu-notice-css')) {
        const link = document.createElement('link');
        link.id = 'gpu-notice-css'; link.rel = 'stylesheet'; link.href = new URL('./gpu-notice.css', import.meta.url).href;
        document.head.append(link);
      }
      box = document.createElement('div');
      box.className = 'gpu-notice-backdrop';
      box.innerHTML = '<div class="gpu-notice" role="alertdialog" aria-modal="true" aria-labelledby="gpuNoticeTitle">'
        + '<strong id="gpuNoticeTitle">GPU 안내</strong><p></p><div class="gpu-notice-actions"></div></div>';
      document.body.append(box);
    }
    box.dataset.kind = view.kind;
    box.querySelector('p').textContent = view.text;
    const actions = box.querySelector('.gpu-notice-actions');
    const want = view.keep ? 'keep' : view.dismiss ? 'ok' : '';
    if (actions.dataset.want !== want) {
      actions.dataset.want = want;
      actions.replaceChildren();
      if (view.keep || view.dismiss) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = view.keep ? '계속 사용' : '확인';
        actions.append(button);
      }
    }
    const button = actions.querySelector('button');
    if (button) button.onclick = () => (view.keep ? view.keep() : view.dismiss?.());
  };
}

function embeddedInConsole() {
  try { return window.parent !== window && Boolean(window.parent.__fpcGpuNotice); } catch { return false; }
}

if (new URL(import.meta.url).searchParams.get('mode') !== 'manual' && !globalThis.__fpcGpuNoticeCourtside) {
  globalThis.__fpcGpuNoticeCourtside = true;
  // 콘솔 안에서는 콘솔이 안내창을 띄운다(같은 상태를 두 번 그리지 않게). 신호는 코트사이드로 보낸다.
  startGpuNotice({ surface: 'courtside', render: embeddedInConsole() ? () => {} : domRenderer() });
}
