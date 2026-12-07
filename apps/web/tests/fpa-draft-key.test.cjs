/* lib/fpa-draft.ts — 초안 키: 클립 귀속 모드는 클립마다 따로, 일반 모드는 그대로(12-04). */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript'), fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../lib/fpa-draft.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, context);
const m = context.exports;

test('일반 모드는 지금 키 그대로(나가기 경고가 보는 키)', () => {
  assert.equal(m.fpaDraftKey(null), 'fpa-live-draft-v1');
  assert.equal(m.fpaDraftKey(''), 'fpa-live-draft-v1');
  assert.equal(m.fpaDraftKey(undefined), 'fpa-live-draft-v1');
});

test('클립 귀속 모드는 클립마다 다른 키 — 다른 클립 초안이 되살아나지 않는다', () => {
  assert.equal(m.fpaDraftKey('fpc-461-002'), 'fpa-live-draft-v1:clip:fpc-461-002');
  assert.notEqual(m.fpaDraftKey('fpc-461-002'), m.fpaDraftKey('fpc-461-003'));
  assert.notEqual(m.fpaDraftKey('fpc-461-002'), m.fpaDraftKey(null));
});
