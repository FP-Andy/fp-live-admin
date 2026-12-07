/* lib/gpuNoticePaths.ts — GPU 끄기 안내창은 GPU 를 쓰는 화면에서만 (12-07). */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript'), fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../lib/gpuNoticePaths.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, context);
const { isGpuNoticePage } = context.exports;

test('GPU 를 쓰는 화면에는 뜬다', () => {
  for (const p of ['/admin/highlight', '/admin/highlight/', '/admin/highlight/upload', '/admin/highlight/player/abc',
    '/admin/highlight/overlay', '/admin/fpa/tracking', '/admin/futsal/fpa/tracking/x', '/admin/basketball/courtside/m1', '/admin/system']) {
    assert.equal(isGpuNoticePage(p), true, p);
  }
});

test('태깅·검수·보관 같은 GPU 안 쓰는 하이라이트 화면에는 안 뜬다', () => {
  for (const p of ['/admin/highlight/fineplay', '/admin/highlight/manual', '/admin/highlight/clips', '/admin/highlight/completed',
    '/admin/highlight/archive', '/admin/highlight/my', '/admin/highlight/process', '/admin/highlight/results',
    '/admin/highlight/template-editor', '/admin/fpa/live', '/admin/dashboard', '/admin/highlightx', '/admin/systemx']) {
    assert.equal(isGpuNoticePage(p), false, p);
  }
});
