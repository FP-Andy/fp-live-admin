const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const model = fs.readFileSync(path.join(__dirname, '../components/fpa/xfp-lab/lab-model.ts'), 'utf8');
const context = { exports: {}, URLSearchParams };
vm.runInNewContext(ts.transpileModule(model, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020,
} }).outputText, context);
const { axisOverviewHref, effectiveLabAxes, LAB_AXIS_POSITIONS, LAB_ULTIMATE_COVERAGE_TARGET, labAxisPosition, labHref, labVersionHref,
  normalizeChanges, parseRequestIds,
  publishedAxisFor, publishedProfileFor, readDraft, validateChanges } = context.exports;
const plain = value => JSON.parse(JSON.stringify(value));

const catalog = {
  events: [{ id: '1', eventType: 'Pass' }],
  actions: [{ id: 'G-SHOT', name: '슛', targetMean: 73, targetMeanMin: 67, targetMeanMax: 73 },
    { id: 'P-PASS', name: '패스', targetMean: 71 }],
  axes: [{ id: 'FW3', name: '오프더볼', weights: { 'G-SHOT': 60, SHOT_POSITION: 40 } }],
  roles: [{ id: 'FW-test-role', name: '테스트 역할', weights: { FW1: 60, FW3: 40 } }],
};

test('fixture scope matches API request ID limits and is sorted and deduplicated', () => {
  assert.deepEqual(plain(parseRequestIds('474, 470 474')), [470, 474]);
  assert.deepEqual(plain(parseRequestIds('  ')), []);
  assert.equal(parseRequestIds('0,470'), null);
  assert.equal(parseRequestIds('00470'), null);
  assert.equal(parseRequestIds('9999999999999999'), null);
  assert.equal(parseRequestIds(Array.from({ length: 26 }, (_, index) => index + 1).join(',')), null);
});

test('local draft restores only IDs and supported edit fields', () => {
  const saved = readDraft(JSON.stringify({ requestIds: [474, 470], snapshot: { private: 'video' }, changes: {
    actionMeans: { 'P-PASS': 80, 'G-SHOT': '70' }, axisWeights: { FW3: { 'G-SHOT': 100 } },
    roleWeights: { 'FW-test-role': { FW1: 0, FW3: 100, unknown: 'ignored' } }, otherSetting: 123,
  } }));
  assert.deepEqual(plain(saved), { requestIds: [470, 474], changes: {
    actionMeans: { 'P-PASS': 80 }, axisWeights: { FW3: { 'G-SHOT': 100 } }, roleWeights: { 'FW-test-role': { FW1: 0, FW3: 100 } },
  } });
  assert.deepEqual(plain(readDraft('{"requestIds":[474],"changes":{}}')), {
    requestIds: [474], changes: { actionMeans: {}, axisWeights: {} },
  });
  assert.equal(readDraft('{'), null);
});

test('axis condition drafts preserve explicit exclusions and valid open bounds', () => {
  const conditions = { FW3: { 'G-SHOT': { enabled: false, outcome: 'goal', startX: [50, null],
    pcDelta: [null, .4], requireRetention: true, invalidCode: 'ignored' },
    SHOT_POSITION: { distanceM: [null, null], outcome: 'forged', requireReceiver: 'true' } } };
  const saved = readDraft(JSON.stringify({ requestIds: [], changes: { axisConditions: conditions } }));
  assert.deepEqual(plain(saved.changes.axisConditions), { FW3: { 'G-SHOT': {
    enabled: false, requireRetention: true, outcome: 'goal', startX: [50, null], pcDelta: [null, .4],
  } } });
  assert.equal(readDraft('{"requestIds":[],"changes":{}}').changes.axisConditions, undefined);
});

test('axis conditions normalize against supported fields and current positive action weights', () => {
  const supported = { ...catalog, axisConditionRanges: { startX: { name: '출발 X', min: 0, max: 105 } } };
  const changes = { axisWeights: { FW3: { 'P-PASS': 100, 'G-SHOT': 0 } }, axisConditions: { FW3: {
    'P-PASS': { outcome: 'success', startX: [null, 60], epvDelta: [.2, null] },
    'G-SHOT': { enabled: false }, 'S-UNKNOWN': { requireReceiver: true },
  } } };
  const draft = normalizeChanges(changes, supported);
  assert.deepEqual(plain(draft.axisConditions), { FW3: { 'P-PASS': { outcome: 'success', startX: [null, 60] } } });
  assert.equal(validateChanges(draft, supported), null);
  assert.equal(normalizeChanges(changes, catalog).axisConditions, undefined);
  assert.match(validateChanges({ axisConditions: { FW3: { 'G-SHOT': { startX: [70, 50] } } } }, supported), /출발 X 범위/);
  assert.match(validateChanges({ axisConditions: { FW3: { 'G-SHOT': { startX: [null, 106] } } } }, supported), /출발 X 범위/);
  assert.match(validateChanges({ axisConditions: { FW3: { 'P-PASS': { enabled: false } } } }, supported), /양의 가중치/);
});

test('goalkeeper distance and gate overrides round trip through supported Lab drafts', () => {
  const supported = {
    ...catalog,
    axes: [...catalog.axes, { id: 'GK4', name: '빌드업', weights: { 'P-PASS': 100 } }],
    axisConditionRanges: {},
    axisConditionOptions: { useDefaultGate: true, excludeGoalsConceded: true },
    gkLongDistribution: { defaultMeters: 30, minMeters: 1, maxMeters: 105 },
  };
  const changes = {
    gkLongDistributionMinMeters: 20,
    axisConditions: { GK4: { 'P-PASS': { useDefaultGate: false, excludeGoalsConceded: true } } },
  };
  const saved = readDraft(JSON.stringify({ requestIds: [], changes }));
  const draft = normalizeChanges(saved.changes, supported);
  assert.deepEqual(plain(draft), changes);
  assert.equal(validateChanges(draft, supported), null);

  const legacy = { ...supported, gkLongDistribution: undefined, axisConditionOptions: undefined };
  assert.deepEqual(plain(normalizeChanges(saved.changes, legacy)), {});
  assert.equal(readDraft('{"requestIds":[],"changes":{"gkLongDistributionMinMeters":"20"}}').changes.gkLongDistributionMinMeters, undefined);
  assert.match(validateChanges({ gkLongDistributionMinMeters: 106 }, supported), /1~105m/);
  assert.match(validateChanges({ axisConditions: changes.axisConditions }, legacy), /지원하지 않는 장면 조건/);
});

test('DF2 teammate credit survives opening and saving a version and can be cleared', () => {
  const supported = {
    ...catalog,
    verifiedCoverageAxes: [{ id: 'DF2' }],
    df2TeammateCredit: {
      defaults: { radiusMeters: 10, maxFactor: 0.9, minFactor: 0.3, maxTeammates: 2 },
      ranges: { radiusMeters: { min: 1, max: 30 }, maxFactor: { min: 0, max: 1 },
        minFactor: { min: 0, max: 1 }, maxTeammates: { min: 1, max: 2 } },
    },
  };
  const changes = { verifiedCoverageEvidence: true, df2TeammateCredit: { radiusMeters: 8, maxFactor: 0.75, maxTeammates: 1 } };
  const draft = normalizeChanges(changes, supported);
  assert.deepEqual(plain(draft), changes);
  assert.equal(validateChanges(draft, supported), null);
  const restored = readDraft(JSON.stringify({ requestIds: [], changes: draft })).changes;
  assert.deepEqual(plain(normalizeChanges(restored, supported)), changes);
  assert.equal(normalizeChanges(restored, catalog).df2TeammateCredit, undefined);
  assert.equal(normalizeChanges({ ...restored, verifiedCoverageEvidence: false }, supported).df2TeammateCredit, undefined);
  assert.equal(normalizeChanges({ ...restored, df2TeammateCredit: null }, supported).df2TeammateCredit, undefined);
  assert.deepEqual(plain(normalizeChanges({ ...restored, df2TeammateCredit: {} }, supported).df2TeammateCredit), {});

  assert.equal(readDraft(JSON.stringify({ requestIds: [], changes: { df2TeammateCredit: { radiusMeters: '8' } } }))
    .changes.df2TeammateCredit, undefined);
  assert.match(validateChanges({ ...changes, df2TeammateCredit: { radiusMeters: 31 } }, supported), /1~30/);
  assert.match(validateChanges({ ...changes, df2TeammateCredit: { maxTeammates: 1.5 } }, supported), /정수/);
  assert.match(validateChanges({ ...changes, df2TeammateCredit: { maxFactor: 0.2 } }, supported), /최소 비율/);
});

test('axis calibration references survive a Lab version and browser draft round trip', () => {
  const supported = {
    ...catalog,
    axes: [...catalog.axes, { id: 'MF4' }],
    axisCalibration: {
      defaults: { targetMean: 75, targetSigma: 8, maxSpreadMultiplier: 1.5 },
      ranges: { targetMean: { min: 60, max: 90 }, targetSigma: { min: 1, max: 20 }, maxSpreadMultiplier: { min: 1, max: 3 } },
      referenceRanges: { mean: { min: 50, max: 100 }, stdev: { min: 0, max: 25, exclusiveMin: true }, players: { min: 2 } },
      referenceStatus: 'provisional', supportsPreserveSpread: true,
    },
  };
  const axisCalibration = { targetMean: 75, targetSigma: 8, maxSpreadMultiplier: 1.5,
    references: { MF4: { mean: 72.6, stdev: 5.2, players: 12, preserveSpread: true },
      FW3: { mean: 68.2, stdev: 3.1, players: 7, preserveSpread: false } } };
  const changes = { axisCalibration };
  const persisted = normalizeChanges(changes, supported);
  assert.deepEqual(plain(persisted), changes);
  const restored = readDraft(JSON.stringify({ requestIds: [], changes: persisted })).changes;
  assert.deepEqual(plain(normalizeChanges(restored, supported)), changes);
  assert.equal(validateChanges(restored, supported), null);
  assert.equal(validateChanges({ axisCalibration: { references: axisCalibration.references } }, supported), null);
  assert.match(validateChanges(restored, { ...supported, axisCalibration: { ...supported.axisCalibration,
    supportsPreserveSpread: undefined } }), /평균만 보정 설정/);
  const malformed = { axisCalibration: { references: { MF4: { ...axisCalibration.references.MF4, preserveSpread: 'true' } } } };
  assert.equal(readDraft(JSON.stringify({ requestIds: [], changes: malformed })).changes.axisCalibration, undefined);
  assert.match(validateChanges(malformed, supported), /유효한 기준 표본/);

  assert.equal(normalizeChanges(restored, catalog).axisCalibration, undefined);
  assert.equal(normalizeChanges({ axisCalibration: null }, supported).axisCalibration, undefined);
  assert.equal(readDraft(JSON.stringify({ requestIds: [], changes: { axisCalibration: { references: {} } } }))
    .changes.axisCalibration, undefined);
  assert.match(validateChanges({ axisCalibration: { ...axisCalibration, maxSpreadMultiplier: 3.1 } }, supported), /범위/);
  assert.match(validateChanges({ axisCalibration: { references: { MF4: { mean: 70, stdev: 0, players: 2 } } } }, supported), /MF4/);
  assert.match(validateChanges({ axisCalibration: { references: { MF4: { mean: 70, stdev: 8, players: 1 } } } }, supported), /MF4/);
});

test('browser drafts retain candidate-only event changes and discard unknown official IDs', () => {
  const entry = { name: '회복 질주', eventType: 'Recovery Sprint', documentedCode: 'qa', tags: ['Success'], description: '실험용' };
  const saved = readDraft(JSON.stringify({ requestIds: [], changes: {
    eventDefinitions: { '1': null, '998': null, 'draft-recovery': entry, 'draft-invalid': { name: '' } },
  } }));
  const normalized = normalizeChanges(saved.changes, catalog);
  assert.deepEqual(plain(normalized.eventDefinitions), { '1': null, 'draft-recovery': entry });
});

test('the opt-in coverage pilot survives a draft only when the Lab supports it', () => {
  const saved = readDraft(JSON.stringify({ requestIds: [], changes: { axisCoveragePilot: true } }));
  const supported = { ...catalog, axisCoverageRules: { FW3: [{ label: '침투 위치의 위협', weight: .35 }] } };
  assert.equal(normalizeChanges(saved.changes, supported).axisCoveragePilot, true);
  assert.equal(normalizeChanges(saved.changes, catalog).axisCoveragePilot, undefined);
  assert.equal(normalizeChanges({ axisCoveragePilot: false }, supported).axisCoveragePilot, undefined);
  assert.equal(readDraft('{"requestIds":[],"changes":{"axisCoveragePilot":"true"}}').changes.axisCoveragePilot, undefined);
});

test('the midfield outcome draft selects only supported alternative axes and position evidence', () => {
  const standard = { id: 'MF2', name: '소유 능력', weights: { 'P-PASS': 100 } };
  const alternative = { ...standard, weights: { 'P-PASS': 60, MF_COMPLETE_PASS: 40 },
    positionEvidence: { MF_COMPLETE_PASS: '성공한 연결' } };
  const supported = { ...catalog, axes: [...catalog.axes, standard], midfieldOutcomeAxes: [alternative] };
  const saved = readDraft(JSON.stringify({ requestIds: [], changes: {
    midfieldOutcomeEvidence: true,
    axisWeights: { MF2: { 'P-PASS': 70, MF_COMPLETE_PASS: 30 }, FW3: { 'G-SHOT': 100, MF_COMPLETE_PASS: 25 } },
  } }));
  const normalized = normalizeChanges(saved.changes, supported);
  assert.deepEqual(plain(normalized), { midfieldOutcomeEvidence: true,
    axisWeights: { MF2: { 'P-PASS': 70, MF_COMPLETE_PASS: 30 }, FW3: { 'G-SHOT': 100 } } });
  assert.equal(validateChanges(normalized, supported), null);
  assert.equal(effectiveLabAxes(supported, normalized)[0], catalog.axes[0]);
  assert.equal(effectiveLabAxes(supported, normalized)[1], alternative);
  assert.equal(effectiveLabAxes(supported, {})[1], standard);
  const switchedOff = normalizeChanges({ ...saved.changes, midfieldOutcomeEvidence: false }, supported);
  assert.deepEqual(plain(switchedOff.axisWeights), { FW3: { 'G-SHOT': 100 } });
  assert.equal(validateChanges(switchedOff, supported), null);
  assert.equal(normalizeChanges(saved.changes, catalog).midfieldOutcomeEvidence, undefined);
  assert.equal(readDraft('{"requestIds":[],"changes":{"midfieldOutcomeEvidence":"true"}}').changes.midfieldOutcomeEvidence, undefined);
  assert.equal(LAB_ULTIMATE_COVERAGE_TARGET, 50);
});

test('verified match evidence preserves existing position weights when the option is off', () => {
  const standard = { ...catalog.axes[0], positionEvidence: { SHOT_POSITION: '슈팅 위치' } };
  const alternative = { ...standard, weights: { 'G-SHOT': 50, SHOT_POSITION: 35, OFF_BALL_RUN_POSITION: 15 },
    positionEvidence: { ...standard.positionEvidence, OFF_BALL_RUN_POSITION: '침투 위치' } };
  const supported = { ...catalog, axes: [standard], verifiedCoverageAxes: [alternative] };
  const { changes } = readDraft(JSON.stringify({ requestIds: [], changes: { verifiedCoverageEvidence: true,
    axisWeights: { FW3: { 'G-SHOT': 60, OFF_BALL_RUN_POSITION: 40 } },
  } }));
  assert.equal(normalizeChanges(changes, supported).verifiedCoverageEvidence, true);
  assert.equal(effectiveLabAxes(supported, changes)[0], alternative);
  assert.equal(validateChanges(normalizeChanges(changes, supported), supported), null);
  assert.equal(normalizeChanges({ ...changes, verifiedCoverageEvidence: false }, supported).axisWeights, undefined);
  const existing = { FW3: { 'G-SHOT': 60, SHOT_POSITION: 40 } };
  assert.deepEqual(plain(normalizeChanges({ axisWeights: existing }, supported).axisWeights), existing);
});

test('axis edits retain only catalog actions and that axis’s position evidence, with a valid total', () => {
  const changes = normalizeChanges({ actionMeans: { 'P-PASS': 80, UNKNOWN: 75 }, axisWeights: {
    FW3: { 'G-SHOT': 0, 'P-PASS': 60, SHOT_POSITION: 40, RECEPTION_POSITION: 30 }, UNKNOWN: { 'P-PASS': 100 },
  } }, catalog);
  assert.deepEqual(plain(changes), { actionMeans: { 'P-PASS': 80 }, axisWeights: {
    FW3: { 'G-SHOT': 0, 'P-PASS': 60, SHOT_POSITION: 40 },
  } });
  assert.equal(validateChanges(changes, catalog), null);
  assert.match(validateChanges({ axisWeights: { FW3: { 'P-PASS': 60, SHOT_POSITION: 30 } } }, catalog), /100%/);
  assert.match(validateChanges({ axisWeights: { FW3: { 'P-PASS': 0, SHOT_POSITION: 100 } } }, catalog), /양의 가중치/);
  assert.match(validateChanges({ actionMeans: { 'G-SHOT': 74 } }, catalog), /67~73/);
});

test('role edits can disable a linked axis, stay within role definitions, and require 100 percent', () => {
  const changes = normalizeChanges({ roleWeights: {
    'FW-test-role': { FW1: 0, FW3: 100, MF1: 20 }, obsolete: { FW3: 100 },
  } }, catalog);
  assert.deepEqual(plain(changes), { roleWeights: { 'FW-test-role': { FW1: 0, FW3: 100 } } });
  assert.equal(validateChanges(changes, catalog), null);
  assert.match(validateChanges({ roleWeights: { 'FW-test-role': { FW1: 60, FW3: 41 } } }, catalog), /100%/);
  assert.match(validateChanges({ roleWeights: { 'FW-test-role': { FW1: -1, FW3: 101 } } }, catalog), /0~100/);
  assert.match(validateChanges({ roleWeights: { 'FW-test-role': { MF1: 100 } } }, catalog), /연결된 축/);
});

test('role definitions persist only editable fields and validate the name and optional description', () => {
  const original = { name: '  이름 수정  ', description: '  ', position: 'GK' };
  const { changes } = readDraft(JSON.stringify({ requestIds: [474], changes: {
    roleDefinitions: { 'FW-test-role': original, obsolete: original, malformed: { name: 'no description' } },
  } }));
  const normalized = normalizeChanges(changes, catalog);
  assert.deepEqual(plain(normalized), { roleDefinitions: { 'FW-test-role': { name: '이름 수정', description: '' } } });
  assert.equal(validateChanges(normalized, catalog), null);
  assert.match(validateChanges({ roleDefinitions: { 'FW-test-role': { name: ' ', description: '' } } }, catalog), /1~120/);
  assert.match(validateChanges({ roleDefinitions: { 'FW-test-role': { name: 'x'.repeat(121), description: '' } } }, catalog), /1~120/);
  assert.match(validateChanges({ roleDefinitions: { 'FW-test-role': { name: '수정', description: 'x'.repeat(1201) } } }, catalog), /1200/);
});

test('official request radar joins only unique matching profile and axis identities', () => {
  const profile = { matchId: 'match-474', actorId: 'player-1', position: 'FW', requestId: 474 };
  const published = { match_id: 'match-474', actor_id: 'player-1', position: 'FW', request_id: 474, radar: [
    { axisId: 'FW1', axis: '다른 표시명', score: 80 },
    { axis: '기회 창출', score: 62 },
    { axisId: 'DF5', axis: '오프더볼', score: 99 },
  ] };
  const replay = { published: { profiles: [{ ...published, request_id: 470 }, published] } };
  assert.equal(publishedProfileFor(replay, profile), published);
  assert.equal(publishedProfileFor(replay, { ...profile, position: 'DF' }), undefined);
  assert.equal(publishedProfileFor({ published: { profiles: [published, published] } }, profile), undefined);
  assert.equal(publishedAxisFor(published, { id: 'FW1', name: '결정력' })?.score, 80);
  assert.equal(publishedAxisFor(published, { id: 'FW2', name: '기회 창출' })?.score, 62);
  assert.equal(publishedAxisFor(published, { id: 'FW3', name: '오프더볼' }), undefined);
});

test('list and detail links stay in Lab and keep stable identifiers', () => {
  assert.equal(labHref('event'), '/admin/fpa/xfp-lab?tab=event');
  assert.equal(labHref('event', '1'), '/admin/fpa/xfp-lab?tab=event&id=1');
  assert.equal(labHref('action', 'P-INTERCEPT'), '/admin/fpa/xfp-lab?tab=action&id=P-INTERCEPT');
  assert.equal(labHref('axis', 'FW1'), '/admin/fpa/xfp-lab?tab=axis&id=FW1');
  assert.equal(labVersionHref(9), '/admin/fpa/xfp-lab?version=9');
});

test('position overview routes cover all four cohorts without changing axis detail identifiers', () => {
  assert.deepEqual(plain(LAB_AXIS_POSITIONS), ['FW', 'MF', 'DF', 'GK']);
  for (const position of LAB_AXIS_POSITIONS) {
    assert.equal(labAxisPosition(position), position);
    assert.equal(axisOverviewHref(position), `/admin/fpa/xfp-lab?tab=axis&position=${position}`);
  }
  assert.equal(labAxisPosition(null), 'FW');
  assert.equal(labAxisPosition('ALL'), 'FW');
  assert.equal(labHref('axis', 'GK6'), '/admin/fpa/xfp-lab?tab=axis&id=GK6');
});
