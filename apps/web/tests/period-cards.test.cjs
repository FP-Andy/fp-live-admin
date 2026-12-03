/* lib/periodCards.ts — 구간 카드(H-2) 문구 정리·종목별 순서·저장 목록. 서버(fineplay_periods.py)와 같은 규칙. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript'), fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../lib/periodCards.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, context);
const m = context.exports;
const plain = (v) => JSON.parse(JSON.stringify(v));

test('normalize — 빈 문구는 기본 문구, 직접 입력은 한 줄 12자, 빈 직접 입력은 카드 없음', () => {
  assert.deepEqual(plain(m.normalizePeriod({ kind: 'SECOND_HALF', label: '' })), { kind: 'SECOND_HALF', label: '후반전' });
  assert.deepEqual(plain(m.normalizePeriod({ kind: 'q2' })), { kind: 'Q2', label: '2쿼터' });
  assert.deepEqual(plain(m.normalizePeriod({ kind: 'CUSTOM', label: '결승\n 토너먼트' })), { kind: 'CUSTOM', label: '결승 토너먼트' });
  assert.equal(m.normalizePeriod({ kind: 'CUSTOM', label: '가나다라마바사아자차카타파하' }).label, '가나다라마바사아자차카타');
  assert.equal(m.normalizePeriod({ kind: 'CUSTOM', label: '  ' }), null);
  assert.deepEqual(plain(m.normalizePeriod({ kind: 'PENALTY', label: '승부차기' })), { kind: 'CUSTOM', label: '승부차기' });
});

test('종목에 맞는 값을 위에 — 축구는 전·후반, 농구는 쿼터', () => {
  assert.deepEqual(plain(m.periodChoices('FOOTBALL')).slice(0, 4), ['FIRST_HALF', 'SECOND_HALF', 'EXTRA_FIRST', 'EXTRA_SECOND']);
  assert.deepEqual(plain(m.periodChoices('BASKETBALL')).slice(0, 4), ['Q1', 'Q2', 'Q3', 'Q4']);
  assert.equal(m.nextPeriodKind([], 'FOOTBALL'), 'FIRST_HALF');
  assert.equal(m.nextPeriodKind(['FIRST_HALF'], 'FOOTBALL'), 'SECOND_HALF');
  assert.equal(m.nextPeriodKind(['Q1', 'Q2'], 'BASKETBALL'), 'Q3');
});

test('저장 목록 — 이미 만든(잠긴) 클립의 카드만 클립 순서대로', () => {
  const tags = [
    { locked: true, clipKey: 'fpc-1-001', period: { kind: 'FIRST_HALF', label: '' } },
    { locked: true, clipKey: 'fpc-1-002' },
    { locked: false, period: { kind: 'SECOND_HALF', label: '' } },
    { locked: true, clipKey: 'fpc-1-003', period: { kind: 'CUSTOM', label: '후반 시작' } },
  ];
  assert.deepEqual(plain(m.storedFromTags(tags)), [
    { beforeClipKey: 'fpc-1-001', kind: 'FIRST_HALF', label: '전반전' },
    { beforeClipKey: 'fpc-1-003', kind: 'CUSTOM', label: '후반 시작' },
  ]);
});
