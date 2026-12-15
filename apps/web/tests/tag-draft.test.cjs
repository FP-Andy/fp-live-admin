/* lib/tagDraft.ts — FinePlay 태깅 임시저장(12-15 사고 재발 방지). */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript'), fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../lib/tagDraft.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, context);
const m = context.exports;
const plain = (v) => JSON.parse(JSON.stringify(v));

function memoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: (k) => { map.delete(k); },
    key: (i) => [...map.keys()][i] ?? null,
    get length() { return map.size; },
    map,
  };
}

const locked = { id: 'locked-fpc-1-001', t: 10, videoIdx: 0, videoId: 'v1', locked: true, clipKey: 'fpc-1-001' };
const a = { id: 'a', t: 50, team: 'home', videoIdx: 0, videoId: 'v1' };
const b = { id: 'b', t: 20, team: 'away', videoIdx: 1, videoId: 'v2' };

test('저장본 — 안 만든 태그만, 이미 만든 클립 키를 함께 적는다', () => {
  const d = m.buildDraft([locked, a, b], { enabled: true }, new Date('2026-12-15T01:46:00Z'));
  assert.deepEqual(plain(d.tags).map((t) => t.id), ['a', 'b']);
  assert.deepEqual(plain(d.baseClipKeys), ['fpc-1-001']);
  assert.equal(d.savedAt, '2026-12-15T01:46:00.000Z');
  // 시각만 다르면 같은 내용
  const d2 = m.buildDraft([locked, a, b], { enabled: true }, new Date('2026-12-15T02:00:00Z'));
  assert.equal(m.draftSignature(d), m.draftSignature(d2));
  assert.notEqual(m.draftSignature(d), m.draftSignature(m.buildDraft([locked, a], { enabled: true })));
});

test('불러올지 — 그 뒤 클립이 만들어졌으면 자동으로 안 깐다', () => {
  const d = m.buildDraft([locked, a], null);
  assert.equal(m.restoreDecision(d, ['fpc-1-001']), 'restore');
  assert.equal(m.restoreDecision(d, ['fpc-1-001', 'fpc-1-002']), 'stale');
  assert.equal(m.restoreDecision(d, []), 'stale');
  assert.equal(m.restoreDecision(m.buildDraft([locked], null), ['fpc-1-001']), 'none');
  assert.equal(m.restoreDecision(null, []), 'none');
});

test('서버 것과 브라우저 것 중 나중 것', () => {
  const older = { ...m.buildDraft([a], null), savedAt: '2026-12-15T01:00:00Z' };
  const newer = { ...m.buildDraft([a, b], null), savedAt: '2026-12-15T01:05:00Z' };
  assert.equal(m.newerDraft(older, newer), newer);
  assert.equal(m.newerDraft(newer, older), newer);
  assert.equal(m.newerDraft(null, older), older);
  assert.equal(m.newerDraft({ junk: 1 }, null), null);
});

test('영상 순서가 바뀌어도 videoId 로 맞추고, 지금 태그와 겹치지 않게 더한다', () => {
  const videos = [{ videoId: 'v2' }, { videoId: 'v1' }];
  const r = plain(m.remapDraftTags([a, b, { id: 'c', t: 1, videoIdx: 5, videoId: 'gone' }], videos));
  assert.deepEqual(r.map((t) => [t.id, t.videoIdx]), [['a', 1], ['b', 0], ['c', 1]]);
  const merged = plain(m.mergeDraftTags([{ ...a, videoIdx: 1 }], r));
  assert.deepEqual(merged.map((t) => t.id), ['b', 'c', 'a']);
});

test('브라우저 저장 — 읽기·지우기, 2주 넘은 다른 작업 저장본은 치운다', () => {
  const s = memoryStorage();
  const d = m.buildDraft([a], null, new Date('2026-12-15T00:00:00Z'));
  s.setItem('fpc.fineplay.tag-draft.v1.old', JSON.stringify({ ...d, savedAt: '2026-11-01T00:00:00Z' }));
  s.setItem('fpc.fineplay.tag-draft.v1.recent', JSON.stringify({ ...d, savedAt: '2026-12-10T00:00:00Z' }));
  s.setItem('fpc.other', 'x');
  assert.equal(m.writeLocalDraft(s, 'j1', d, Date.parse('2026-12-15T00:00:00Z')), true);
  assert.deepEqual(plain(m.readLocalDraft(s, 'j1')), plain(d));
  assert.equal(s.getItem('fpc.fineplay.tag-draft.v1.old'), null);
  assert.notEqual(s.getItem('fpc.fineplay.tag-draft.v1.recent'), null);
  assert.equal(s.getItem('fpc.other'), 'x');
  m.clearLocalDraft(s, 'j1');
  assert.equal(m.readLocalDraft(s, 'j1'), null);
  s.setItem('fpc.fineplay.tag-draft.v1.bad', '{not json');
  assert.equal(m.readLocalDraft(s, 'bad'), null);
});
