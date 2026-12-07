/* public/kbl-grayzone/gpu-notice.mjs — 창 오른쪽 위 X (12-07). 닫으면 이번 끄기 주기 동안 다시 안 뜨고, GPU 가 켜지면 풀린다. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const tick = () => new Promise((r) => setTimeout(r, 0));

test('X 로 닫으면 예고·끄는 중·꺼짐이 다시 안 뜨고, 켜지면 다시 뜬다', async () => {
  const listeners = {};
  globalThis.document = { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} };
  globalThis.window = { addEventListener() {}, removeEventListener() {}, parent: null };
  globalThis.window.parent = globalThis.window;
  globalThis.location = { pathname: '/admin/highlight', search: '' };
  let phase = 'warning';
  globalThis.fetch = async (url) => ({
    ok: true,
    json: async () => (String(url).endsWith('/status')
      ? { enabled: true, phase, stopInSeconds: 240, idleMinutes: 30, stoppedAt: phase === 'stopping' || phase === 'off' ? '2026-12-07T05:00:00Z' : null }
      : {}),
  });
  const mod = await import(pathToFileURL(path.join(__dirname, '../public/kbl-grayzone/gpu-notice.mjs')).href + '?mode=manual');
  const views = [];
  const inst = mod.startGpuNotice({ surface: 'console', render: (v) => views.push(v), shouldShow: () => true, getPath: () => '/admin/highlight' });
  await tick(); await tick();
  const warning = views.filter(Boolean).at(-1);
  assert.equal(warning.kind, 'warning');
  assert.equal(typeof warning.close, 'function');
  assert.equal(typeof warning.keep, 'function');

  warning.close();
  assert.equal(views.at(-1), null);
  for (const next of ['warning', 'stopping', 'off']) {
    phase = next; views.length = 0;
    inst.refresh(); await tick(); await tick();
    assert.ok(views.length > 0);
    assert.ok(views.every((v) => v === null), `${next} 는 다시 안 뜬다`);
  }

  phase = 'on'; inst.refresh(); await tick(); await tick();
  phase = 'warning'; views.length = 0; inst.refresh(); await tick(); await tick();
  assert.equal(views.filter(Boolean).at(-1)?.kind, 'warning', '다시 켜진 뒤 새 예고는 뜬다');
  inst.stop();
});
