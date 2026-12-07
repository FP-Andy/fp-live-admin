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
  warning: (minutes, clock) => `${minutes}분 동안 GPU 작업이 없어 ${clock} 뒤 GPU를 끕니다. 곧 GPU를 쓸 거면 [계속 사용]을 눌러 주세요.`,
  // 끄는 중에는 GPU 에 작업을 보낼 수 없다 — 코트사이드 작업은 실패로 남고 '이어받기'로 다시 돈다.
  stopping: 'GPU를 끄는 중입니다. 작업을 넣거나 코트사이드 화면을 쓰면 다 꺼진 뒤 다시 켭니다. 그 사이 넣은 코트사이드 작업은 다시 켜진 뒤 \'이어받기\'를 눌러 주세요.',
  stoppingThenStart: 'GPU를 끄는 중입니다. 다 꺼지면 바로 다시 켭니다. 그 사이 넣은 코트사이드 작업은 다시 켜진 뒤 \'이어받기\'를 눌러 주세요.',
  stopped: 'GPU를 껐습니다. 작업하면 다시 켜집니다(약 1분).',
  starting: 'GPU를 켜는 중입니다. 다 켜진 뒤 작업을 넣어 주세요.',
};

/** 진행 막대 — 서버가 준 시작 시각·예상 시간으로 1초마다 계산한다. 예상을 넘으면 99%에서 멈춘다. */
export function phaseProgress(status, statusAt, nowMs = Date.now()) {
  if (!status || !status.phaseStartedAt || !status.expectedSeconds) return null;
  const started = Date.parse(status.phaseStartedAt);
  const serverNow = Date.parse(status.serverNow || '');
  if (!Number.isFinite(started)) return null;
  // 브라우저 시계가 틀려도 되게 서버 기준 경과 시간에 받은 뒤 흐른 시간을 더한다.
  const elapsed = Math.max(0, ((Number.isFinite(serverNow) ? serverNow : statusAt) - started) / 1000 + (nowMs - statusAt) / 1000);
  const expected = status.expectedSeconds;
  const percent = Math.min(99, Math.floor((elapsed / expected) * 100));
  const remaining = Math.max(0, Math.ceil(expected - elapsed));
  const label = remaining > 0 ? `${percent}% · 약 ${formatClock(remaining)} 남음` : `${percent}% · 예상보다 오래 걸리고 있습니다`;
  return { percent, remainingSeconds: remaining, label };
}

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
 * render(view): view = null(닫기) 또는 {kind, text, stopInSeconds, keep(), dismiss(), close()}
 * close(): 창 오른쪽 위 X — 이번 끄기 주기(예고→끄는 중→꺼짐) 동안 창을 다시 띄우지 않는다.
 *   GPU 를 끄는 건 막지 않는다(그건 [계속 사용]). GPU 가 다시 켜지면(on·starting) 풀린다. (12-07 승준)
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
  // X 로 닫은 사람 — 이번 끄기 주기 동안 예고·끄는 중·꺼짐 창을 다시 띄우지 않는다(10초마다 다시 그려도).
  let quietCycle = false;
  let timers = [];
  let stopped = false;
  let pollTimer = null;
  let tickTimer = null;
  let keepBusy = false;

  const onInput = () => {
    if (document.visibilityState !== 'visible') return;
    const first = lastInput === null || Date.now() - lastInput > HEARTBEAT_MS;
    lastInput = Date.now();
    // 예고 중 조작으로 자동 취소하지 않는다(12-02 승준) — GPU 작업 없이 화면만 보고 있으면 끄는 게 목적이라
    // [계속 사용]을 직접 눌러야 이어 간다. 서버가 화면 조작으로 켜 두는 설정(GPU_SCREEN_KEEPS_ON=1)일 때만 예전처럼.
    if (status && status.phase === 'warning' && status.screenKeepsOn && !keepBusy) void keep();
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

  function close() {
    quietCycle = true;
    seenWarningOrStopping = false;
    render(null);
  }

  function draw() {
    if (stopped) return;
    if (!status || !status.enabled || !shouldShow()) { render(null); return; }
    const phase = status.phase;
    if (phase === 'on' || phase === 'starting') quietCycle = false;
    if (quietCycle && (phase === 'warning' || phase === 'stopping' || phase === 'off')) { render(null); return; }
    if (phase === 'warning') {
      seenWarningOrStopping = true;
      const left = Math.max(0, (status.stopInSeconds ?? 0) - (Date.now() - statusAt) / 1000);
      render({ kind: 'warning', stopInSeconds: left,
        text: GPU_NOTICE_TEXT.warning(status.idleMinutes ?? 30, formatClock(left)), keep, dismiss: null, close });
      return;
    }
    if (phase === 'stopping') {
      seenWarningOrStopping = true;
      if (dismissedStopAt === status.stoppedAt) { render(null); return; }
      render({ kind: 'stopping', text: status.startAfterStop ? GPU_NOTICE_TEXT.stoppingThenStart : GPU_NOTICE_TEXT.stopping,
        keep: null, progress: phaseProgress(status, statusAt),
        dismiss: () => { dismissedStopAt = status.stoppedAt; render(null); }, close });
      return;
    }
    if (phase === 'off' && seenWarningOrStopping && shownStoppedFor !== status.stoppedAt) {
      // 화면을 보고 있던 사람에게만 1회.
      render({ kind: 'stopped', text: GPU_NOTICE_TEXT.stopped, keep: null,
        dismiss: () => { shownStoppedFor = status.stoppedAt; seenWarningOrStopping = false; render(null); }, close });
      return;
    }
    if (phase === 'starting') {
      render({ kind: 'starting', text: GPU_NOTICE_TEXT.starting, keep: null, dismiss: null,
        progress: phaseProgress(status, statusAt) });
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

  tickTimer = setInterval(() => { if (['warning', 'stopping', 'starting'].includes(status?.phase)) draw(); }, 1000);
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

export const NOTICE_TITLES = { warning: 'GPU 끄기 예고', stopping: 'GPU 끄는 중', stopped: 'GPU 꺼짐', starting: 'GPU 켜는 중' };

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
      box.innerHTML = '<div class="gpu-notice" role="status" aria-live="polite" aria-labelledby="gpuNoticeTitle">'
        + '<button type="button" class="gpu-notice-close" aria-label="닫기" title="닫기 — GPU 는 예정대로 꺼집니다">×</button>'
        + '<strong id="gpuNoticeTitle">GPU 안내</strong><p></p>'
        + '<div class="gpu-notice-progress" hidden><div class="gpu-notice-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"><span></span></div><small></small></div>'
        + '<div class="gpu-notice-actions"></div></div>';
      document.body.append(box);
    }
    box.dataset.kind = view.kind;
    const closeButton = box.querySelector('.gpu-notice-close');
    closeButton.hidden = !view.close;
    closeButton.onclick = () => view.close?.();
    box.querySelector('strong').textContent = NOTICE_TITLES[view.kind] || 'GPU 안내';
    box.querySelector('p').textContent = view.text;
    const progress = box.querySelector('.gpu-notice-progress');
    progress.hidden = !view.progress;
    if (view.progress) {
      progress.querySelector('.gpu-notice-bar').setAttribute('aria-valuenow', String(view.progress.percent));
      progress.querySelector('span').style.width = `${view.progress.percent}%`;
      progress.querySelector('small').textContent = view.progress.label;
    }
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
  // 콘솔 안에서는 콘솔이 안내창을 띄운다(같은 상태를 두 번 그리지 않게). 신호는 코트사이드로 보낸다.
  globalThis.__fpcGpuNoticeCourtside = startGpuNotice({ surface: 'courtside', render: embeddedInConsole() ? () => {} : domRenderer() });
}
