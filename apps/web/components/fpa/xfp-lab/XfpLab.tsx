'use client';

import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { apiJson, fetchSessionUser, FpcError } from '../../../lib/api';
import { errorMessage } from '../../../lib/error-messages';
import { ConsoleEmpty } from '../../ConsoleTools';
import ErrorNotice from '../../ErrorNotice';
import { useSportContext } from '../../SportContext';
import { LabDistribution } from './LabDistribution';
import { LabEvidenceDiagnostics } from './LabEvidenceDiagnostics';
import { ActionPanel, AxisPanel, EventPanel, RolePanel, ValueModelPanel } from './LabPanels';
import { LabVersions } from './LabVersions';
import {
  axisOverviewHref, labAxisPosition, labHref, labVersionHref, MAX_LAB_REQUESTS, normalizeChanges, parseRequestIds, readDraft, validateChanges,
  type EventDraft, type Fixture, type FixturePage, type LabCanonical, type LabCatalog, type LabChanges, type LabPublished, type LabReplay,
  type LabSavedVersion, type LabScope, type LabSource,
} from './lab-model';
import styles from './lab.module.css';

const API = '/fpa/xfp-lab';
const PUBLISHED_REFRESH_MS = 60_000;
const TABS = [
  { id: 'event', label: '이벤트', english: 'Event' },
  { id: 'action', label: '액션', english: 'Action' },
  { id: 'axis', label: '축', english: 'Axis' },
  { id: 'role', label: '역할', english: 'Role' },
  { id: 'model', label: '가치 모델', english: 'Value Model' },
] as const;
type Tab = typeof TABS[number]['id'];
type Pinned = { scope: LabScope; requestIds: number[]; data: LabSource };
const displayCount = (value?: number) => value == null ? '—' : new Intl.NumberFormat('ko-KR').format(value);

function fixtureUrl(cursor?: string | null) {
  const params = new URLSearchParams({ limit: '16' });
  if (cursor) params.set('cursor', cursor);
  return `${API}/fixtures?${params}`;
}

async function fetchCanonical(signal?: AbortSignal) {
  try {
    return await apiJson<LabCanonical>(`${API}/canonical`, { cache: 'no-store', signal });
  } catch (err) {
    if (err instanceof FpcError && err.status === 404) return null;
    throw err;
  }
}

function XfpLabWorkspace() {
  const router = useRouter();
  const search = useSearchParams();
  const matchedTab = TABS.find(item => item.id === search.get('tab'));
  const tab = matchedTab?.id ?? 'event';
  const detailId = matchedTab ? search.get('id') || null : null;
  const linkedVersion = search.get('version');
  const axisPosition = labAxisPosition(search.get('position'));
  const [boot, setBoot] = useState(0);
  const [catalog, setCatalog] = useState<LabCatalog | null>(null);
  const [canonical, setCanonical] = useState<LabCanonical | null>(null);
  const [canonicalError, setCanonicalError] = useState('');
  const canonicalRef = useRef<LabCanonical | null>(null);
  const comparisonRequest = useRef<AbortController | null>(null);
  const [denied, setDenied] = useState(false);
  const [bootError, setBootError] = useState('');
  const [draftKey, setDraftKey] = useState('');
  const [fixtures, setFixtures] = useState<Fixture[]>([]);
  const [fixtureCursor, setFixtureCursor] = useState<string | null>(null);
  const [fixtureError, setFixtureError] = useState('');
  const [fixtureStatus, setFixtureStatus] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle');
  const [requestInput, setRequestInput] = useState('');
  const [scopeMode, setScopeMode] = useState<LabScope>('all');
  const [readOnly, setReadOnly] = useState(false);
  const [showVersions, setShowVersions] = useState(false);
  const [draftFeedback, setDraftFeedback] = useState('');
  const [changes, setChanges] = useState<LabChanges>({});
  const [pinned, setPinned] = useState<Pinned | null>(null);
  const [comparison, setComparison] = useState<{ data: LabReplay; changesKey: string } | null>(null);
  const [busy, setBusy] = useState<'source' | 'replay' | null>(null);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [published, setPublished] = useState<LabPublished | null>(null);
  const [publishedLoading, setPublishedLoading] = useState(false);
  const [publishedError, setPublishedError] = useState('');
  const [publishedRefresh, refreshPublished] = useState(0);

  const applyCanonical = useCallback((next: LabCanonical) => {
    const previous = canonicalRef.current;
    if (previous && next.revision < previous.revision) return;
    canonicalRef.current = next;
    setCanonical(next);
    if (previous?.revision === next.revision) return;
    comparisonRequest.current?.abort();
    comparisonRequest.current = null;
    setBusy(null);
    setComparison(null);
    if (previous) setFeedback('Lab 정본이 바뀌었습니다. 다음 계산부터 새 정본을 사용합니다.');
  }, []);

  const refreshCanonical = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await fetchCanonical(signal);
      if (!signal?.aborted && next) {
        setCanonicalError('');
        applyCanonical(next);
        return canonicalRef.current;
      }
    } catch (err) {
      if (!signal?.aborted) setCanonicalError(errorMessage(err, '현재 정본을 새로 확인하지 못했습니다.'));
    }
    return null;
  }, [applyCanonical]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setBootError('');

    const start = async () => {
      let restoredDraft = false;
      try {
        const user = await fetchSessionUser();
        if (!active) return;
        if (user.role !== 'SUPERADMIN') {
          setDenied(true);
          return;
        }
        const key = `fpc.xfp-lab.draft.v1:${user.id}`;
        setDraftKey(key);
        try {
          const draft = readDraft(window.localStorage.getItem(key));
          if (draft) {
            restoredDraft = true;
            setRequestInput(draft.requestIds.join(', '));
            if (draft.scope) setScopeMode(draft.scope);
            setChanges(draft.changes);
            setFeedback('이 브라우저에 저장한 초안을 불러왔습니다.');
          }
        } catch { /* Storage may be disabled for this browser. */ }
      } catch (err) {
        if (active) setBootError(errorMessage(err, '관리자 세션을 확인하지 못했습니다.'));
        return;
      }

      try {
        const [result, current] = await Promise.all([
          apiJson<LabCatalog>(`${API}/catalog`, { signal: controller.signal }), fetchCanonical(controller.signal),
        ]);
        if (!active) return;
        if (current) {
          applyCanonical(current);
          if (!restoredDraft) setChanges(current.version?.changes ?? {});
        }
        setCatalog(result);
      } catch (err) {
        if (active) setBootError(errorMessage(err, 'xFP 정의와 정본을 불러오지 못했습니다.'));
      }
    };
    void start();
    return () => { active = false; controller.abort(); };
  }, [applyCanonical, boot]);

  useEffect(() => {
    if (!catalog) return;
    const controller = new AbortController();
    const onVisible = () => {
      if (document.visibilityState === 'visible') void refreshCanonical(controller.signal);
    };
    const timer = window.setInterval(onVisible, PUBLISHED_REFRESH_MS);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [catalog, refreshCanonical]);

  useEffect(() => () => comparisonRequest.current?.abort(), []);

  const requestIds = parseRequestIds(requestInput);
  const selected = new Set(requestIds ?? []);
  const draft = catalog ? normalizeChanges(changes, catalog) : changes;
  const validation = catalog ? validateChanges(draft, catalog) : null;
  const changedRoles = new Set([...Object.keys(draft.roleWeights ?? {}), ...Object.keys(draft.roleDefinitions ?? {})]).size;
  const changedAxes = new Set([...Object.keys(draft.axisWeights ?? {}), ...Object.keys(draft.axisConditions ?? {}),
    ...Object.keys(draft.axisCalibration?.references ?? {})]);
  if (draft.df2TeammateCredit) changedAxes.add('DF2');
  const changedExperiments = [draft.axisCoveragePilot, draft.midfieldOutcomeEvidence, draft.verifiedCoverageEvidence]
    .filter(enabled => enabled === true).length;
  const changedDistance = draft.gkLongDistributionMinMeters === undefined ? 0 : 1;
  const changeCount = [draft.eventDefinitions, draft.actionMeans]
    .reduce((count, group) => count + Object.keys(group ?? {}).length, changedRoles + changedAxes.size + changedExperiments + changedDistance);
  const changesKey = JSON.stringify(draft);
  const canonicalChanges = canonical?.version?.changes ?? {};
  const draftMatchesCanonical = !!catalog && changesKey === JSON.stringify(normalizeChanges(canonicalChanges, catalog));
  const paneCatalog = readOnly ? canonical?.catalog ?? catalog : catalog;
  const comparisonStale = comparison != null && comparison.changesKey !== changesKey;
  const scopeChanged = pinned != null && (pinned.scope !== scopeMode ||
    scopeMode === 'selected' && requestIds?.join(',') !== pinned.requestIds.join(','));
  const replay = comparison?.data ?? null;
  const diagnostics = replay?.diagnostics ?? pinned?.data.snapshot?.diagnostics;
  const loadingFixtures = fixtureStatus === 'loading';
  const hasFixturePanel = paneCatalog != null && (
    tab === 'action' && paneCatalog.actions.some(item => item.id === detailId) ||
    tab === 'axis' && (detailId == null || paneCatalog.axes.some(item => item.id === detailId)) ||
    tab === 'role' && paneCatalog.roles.some(item => item.id === detailId)
  );

  const selectFixture = (requestId: number) => {
    const next = new Set(requestIds ?? []);
    if (next.has(requestId)) next.delete(requestId);
    else next.add(requestId);
    setRequestInput([...next].sort((a, b) => a - b).join(', '));
    setFeedback('');
  };

  const loadFixtures = useCallback(async () => {
    if (loadingFixtures) return;
    setFixtureStatus('loading');
    setFixtureError('');
    try {
      const result = await apiJson<FixturePage>(fixtureUrl(fixtureCursor));
      setFixtures(old => fixtureCursor ? [...old, ...result.matches] : result.matches);
      setFixtureCursor(result.nextCursor ?? null);
      setFixtureStatus('ready');
    } catch (err) {
      setFixtureError(errorMessage(err, '표본 목록을 불러오지 못했습니다.'));
      setFixtureStatus('error');
    }
  }, [fixtureCursor, loadingFixtures]);

  useEffect(() => {
    if (hasFixturePanel && scopeMode === 'selected' && fixtureStatus === 'idle') void loadFixtures();
  }, [fixtureStatus, hasFixturePanel, loadFixtures, scopeMode]);

  useEffect(() => {
    if (!hasFixturePanel) return;
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending || document.visibilityState === 'hidden') return;
      pending = true;
      setPublishedLoading(true);
      try {
        const result = await apiJson<LabPublished>(`${API}/published?limit=0`, {
          cache: 'no-store', signal: controller.signal,
        });
        if (!controller.signal.aborted) {
          setPublished(result);
          setPublishedError('');
        }
      } catch (err) {
        if (!controller.signal.aborted) setPublishedError(errorMessage(err, '게시 점수를 갱신하지 못했습니다.'));
      } finally {
        pending = false;
        if (!controller.signal.aborted) setPublishedLoading(false);
      }
    };
    const visible = () => { if (document.visibilityState === 'visible') void refresh(); };
    void refresh();
    const timer = window.setInterval(() => void refresh(), PUBLISHED_REFRESH_MS);
    document.addEventListener('visibilitychange', visible);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', visible);
      setPublishedLoading(false);
    };
  }, [hasFixturePanel, publishedRefresh]);

  const selectTab = (next: Tab) => {
    const detailPosition = tab === 'axis' ? paneCatalog?.axes.find(axis => axis.id === detailId)?.position : undefined;
    router.push(next === 'axis' ? axisOverviewHref(detailPosition ? labAxisPosition(detailPosition) : axisPosition) : labHref(next));
  };

  const calculate = async (scope: Pinned, input: LabChanges, signal: AbortSignal) => {
    setBusy('replay');
    const result = await apiJson<LabReplay>(`${API}/replay`, {
      method: 'POST',
      signal,
      body: JSON.stringify({
        snapshot_id: scope.data.snapshot_id,
        snapshot_signature: scope.data.snapshot_signature,
        ...(scope.scope === 'all' ? { scope: 'all' } : { snapshot: scope.data.snapshot }),
        changes: input,
      }),
    });
    if (signal.aborted) return;
    if (result.snapshot_id !== scope.data.snapshot_id) throw new Error('다른 표본의 결과를 받았습니다. 표본을 다시 불러와 주세요.');
    if (result.canonicalRevision !== undefined) {
      const current = await refreshCanonical(signal);
      if (signal.aborted) return;
      if (!current || result.canonicalRevision !== current.revision || result.canonicalVersionId !== current.versionId) {
        setComparison(null);
        setFeedback('계산에 사용한 정본을 확인하지 못했습니다. 고정 표본을 다시 계산해 주세요.');
        return;
      }
    }
    setComparison({ data: result, changesKey: JSON.stringify(input) });
    setFeedback('고정된 표본으로 전후 계산을 완료했습니다.');
  };

  const pin = async () => {
    if (busy || !catalog || scopeMode === 'selected' && !requestIds?.length) return;
    setError('');
    setFeedback('');
    setBusy('source');
    const controller = new AbortController();
    comparisonRequest.current = controller;
    try {
      const query = scopeMode === 'all' ? 'scope=all' : `request_ids=${requestIds?.join(',')}`;
      const data = await apiJson<LabSource>(`${API}/source?${query}&fresh=true`, { signal: controller.signal });
      if (controller.signal.aborted) return;
      const scope = { scope: scopeMode, requestIds: scopeMode === 'selected' ? requestIds ?? [] : [], data };
      setPinned(scope);
      setComparison(null);
      await calculate(scope, validation ? canonicalChanges : draft, controller.signal);
    } catch (err) {
      if (!controller.signal.aborted) setError(errorMessage(err, '표본을 불러오거나 계산하지 못했습니다.'));
    } finally {
      if (comparisonRequest.current === controller) {
        comparisonRequest.current = null;
        setBusy(null);
      }
    }
  };

  const repeat = async () => {
    if (!pinned || busy || !readOnly && validation) return;
    setError('');
    setFeedback('');
    const controller = new AbortController();
    comparisonRequest.current = controller;
    try {
      await calculate(pinned, validation ? canonicalChanges : draft, controller.signal);
    } catch (err) {
      if (!controller.signal.aborted) setError(errorMessage(err, '고정 표본을 다시 계산하지 못했습니다.'));
    } finally {
      if (comparisonRequest.current === controller) {
        comparisonRequest.current = null;
        setBusy(null);
      }
    }
  };

  const saveDraft = () => {
    if (!draftKey || validation) return;
    setDraftFeedback('');
    try {
      window.localStorage.setItem(draftKey, JSON.stringify({ scope: scopeMode, requestIds: requestIds ?? [], changes: draft }));
      setDraftFeedback('초안을 이 브라우저에 저장했습니다.');
    } catch {
      setDraftFeedback('이 브라우저에서 개선본을 저장할 수 없습니다.');
    }
  };

  const resetDraft = () => {
    setDraftFeedback('');
    try {
      window.localStorage.removeItem(draftKey);
      setChanges(canonicalChanges);
      setReadOnly(false);
      setDraftFeedback('현재 Lab 정본으로 새 실험을 시작했습니다.');
    } catch {
      setDraftFeedback('이 브라우저에서 저장한 개선본을 지울 수 없습니다.');
    }
  };

  const saveEvent = (id: string, edit?: EventDraft | null) => {
    const eventDefinitions = { ...changes.eventDefinitions };
    if (edit === undefined) delete eventDefinitions[id];
    else eventDefinitions[id] = edit;
    setChanges({ ...changes, eventDefinitions });
    try {
      const previous = readDraft(window.localStorage.getItem(draftKey));
      window.localStorage.setItem(draftKey, JSON.stringify({
        scope: previous?.scope ?? scopeMode,
        requestIds: previous?.requestIds ?? requestIds ?? [],
        changes: {
          ...(previous?.changes ?? canonicalChanges), eventDefinitions,
          df2TeammateCredit: draft.df2TeammateCredit,
          axisCalibration: draft.axisCalibration,
          ...(draft.df2TeammateCredit ? { verifiedCoverageEvidence: true } : {}),
        },
      }));
      setDraftFeedback('이벤트 정의를 이 브라우저의 초안에 저장했습니다.');
    } catch {
      setDraftFeedback('이벤트 정의를 화면에 반영했습니다. 이 브라우저에 저장할 수 없습니다.');
    }
  };

  const loadVersion = useCallback((version: LabSavedVersion) => {
    comparisonRequest.current?.abort();
    comparisonRequest.current = null;
    setBusy(null);
    setChanges(version.changes);
    setScopeMode(version.scope);
    setRequestInput(version.requestIds.join(', '));
    setPinned(null);
    setComparison(null);
    setFeedback('');
    setError('');
    setShowVersions(false);
    setReadOnly(false);
    const differentCatalog = version.catalogVersion !== catalog?.version || version.actionVersion !== catalog?.actionVersion;
    setDraftFeedback(`‘${version.name}’을(를) 불러왔습니다.${differentCatalog ? ' 저장 당시와 현재 xFP 정의 버전이 다릅니다.' : ''}`);
  }, [catalog?.version, catalog?.actionVersion]);

  useEffect(() => {
    if (catalog == null || linkedVersion == null) return;
    if (!/^[1-9][0-9]{0,9}$/.test(linkedVersion) || Number(linkedVersion) > 2147483647) {
      setDraftFeedback('저장본 링크의 버전 번호를 확인해 주세요.');
      return;
    }
    const controller = new AbortController();
    void apiJson<LabSavedVersion>(`${API}/versions/${linkedVersion}`, { signal: controller.signal })
      .then(version => {
        if (!controller.signal.aborted) loadVersion(version);
      })
      .catch(err => {
        if (!controller.signal.aborted) setDraftFeedback(errorMessage(err, '링크의 개선본을 불러오지 못했습니다.'));
      });
    return () => controller.abort();
  }, [catalog, linkedVersion, loadVersion]);

  if (denied) return <ConsoleEmpty title="xFP Lab은 관리자 계정에서 사용할 수 있습니다." />;

  const availableFixtures = fixtures.filter((fixture): fixture is Fixture & { requestId: number } => Number.isSafeInteger(fixture.requestId) && Number(fixture.requestId) > 0);
  const comparisonControls = catalog && paneCatalog && hasFixturePanel && <>
    <section className={`card card-panel ${styles.section}`} aria-label="게시 xFP 연결">
      <div className={styles.heading}>
        <div>
          <h3>{published?.dataMode === 'demo' ? '로컬 합성 게시 점수' : '운영 게시 xFP'}</h3>
          <p className={styles.description}>열려 있는 동안 1분마다 게시 점수를 조회합니다. Lab의 비교 표본은 고정됩니다.</p>
        </div>
        <button type="button" disabled={publishedLoading} onClick={() => refreshPublished(current => current + 1)}>
          {publishedLoading ? '갱신 중…' : '게시 점수 새로고침'}
        </button>
      </div>
      {publishedError && <p className={styles.warning} role="status">{published ? '갱신 실패 · 마지막 조회 결과를 표시합니다.' : '게시 점수에 연결하지 못했습니다.'} {publishedError}</p>}
      {published && <>
        <dl className={styles.metrics}>
          <div><dt>게시 신청</dt><dd>{displayCount(published.summary.publishedRequestsWithActions)}건</dd></div>
          <div><dt>계산된 xFP 점수</dt><dd>{displayCount(published.summary.scoredActionCount)}건</dd></div>
          <div><dt>게시 액션 전체</dt><dd>{displayCount(published.summary.publishedActionCount)}건</dd></div>
          <div><dt>마지막 조회</dt><dd>{new Intl.DateTimeFormat('ko-KR', {
            timeZone: 'Asia/Seoul', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit',
          }).format(new Date(published.capturedAt))}</dd></div>
        </dl>
        {(published.summary.backendInventoryStatus !== 'AVAILABLE' || !!published.summary.scopeStatuses.BACKEND_UNAVAILABLE) &&
          <p className={styles.warning}>일부 범위만 조회됐습니다. 누락된 운영 게시 점수는 집계에 포함되지 않습니다.</p>}
        <details className={styles.diagnostics}>
          <summary>전체 게시 점수 분포</summary>
          {!!published.summary.score.outsideBinRange && <p className={styles.warning}>
            0~100점 범위를 벗어난 {displayCount(published.summary.score.outsideBinRange)}건은 곡선에서 제외했습니다.
          </p>}
          <LabDistribution id={null} compact title="게시 점수 밀도" unit="액션" beforeLabel="게시 점수"
            before={published.summary.score} edges={published.summary.binEdges} densityScores={published.summary.densityScores} />
        </details>
      </>}
    </section>
    <section className={`card card-panel ${styles.section}`}>
      <div className={styles.heading}>
        <div>
          <h3>{published?.dataMode === 'demo' ? '합성 비교 표본' : '실경기 비교 표본'}</h3>
          <p className={styles.description}>같은 경기로 정본과 개선본을 비교합니다.</p>
        </div>
        <span className="status-pill tech">읽기 전용</span>
      </div>
      <div className={styles.controls} role="group" aria-label="경기 범위">
        <button type="button" aria-pressed={scopeMode === 'all'} disabled={!!busy} onClick={() => setScopeMode('all')}>전체 FPC 경기</button>
        <button type="button" aria-pressed={scopeMode === 'selected'} disabled={!!busy} onClick={() => setScopeMode('selected')}>신청 번호로 선택</button>
        {scopeMode === 'all' && <button className="primary" type="button" disabled={!!busy} onClick={() => void pin()}>
          {busy === 'source' ? '전체 경기 읽는 중…' : pinned?.scope === 'all' ? '전체 경기 새로 불러오기' : '전체 경기 불러오기'}
        </button>}
      </div>
      {scopeMode === 'all' && <p className={styles.description}>읽을 수 있는 모든 FPC 경기를 가져옵니다. 축과 역할은 신청 명단에서 선수가 확인된 기록을 사용합니다.</p>}
      {scopeMode === 'selected' && <>
      <div className={styles.controls}>
        <label className={`field-stack ${styles.requests}`}>
          <span className="field-label">FinePlay 신청 번호</span>
          <input value={requestInput} placeholder="예: 474, 470" aria-invalid={requestIds == null}
            onChange={event => { setRequestInput(event.target.value); setFeedback(''); }} />
        </label>
        <button className="primary" type="button" onClick={() => void pin()} disabled={!catalog || !requestIds?.length || busy != null}>
          {busy === 'source' ? '표본 불러오는 중…' : pinned && !scopeChanged ? '표본 다시 불러오기' : '표본 불러오기'}
        </button>
      </div>
      {requestIds == null && <p className={styles.warning}>신청 번호는 최대 {MAX_LAB_REQUESTS}개이며 쉼표로 구분한 양의 정수를 입력하세요.</p>}
      <details className={styles.fixtures} open={pinned ? undefined : true}>
        <summary>최근 표본에서 선택</summary>
        <ErrorNotice message={fixtureError} />
        {!!availableFixtures.length && <div className={styles.fixtureGrid}>
          {availableFixtures.map(fixture => <label className={styles.fixture} key={`${fixture.jobId}:${fixture.side ?? ''}:${fixture.requestId}`}>
            <input type="checkbox" checked={selected.has(fixture.requestId)}
              disabled={!selected.has(fixture.requestId) && selected.size >= MAX_LAB_REQUESTS}
              onChange={() => selectFixture(fixture.requestId)} />
            <span><strong>#{fixture.requestId} · {fixture.matchName ?? 'FinePlay 경기'}</strong>
              {fixture.publishedActionCount != null && <span>게시 액션 {fixture.publishedActionCount}건</span>}
            </span>
          </label>)}
        </div>}
        {loadingFixtures && <p className="field-help" role="status">표본 목록을 불러오는 중입니다.</p>}
        {fixtureStatus === 'ready' && !availableFixtures.length &&
          <p className="field-help">목록에 신청 번호가 없으면 위에서 직접 입력할 수 있습니다.</p>}
        {(fixtureCursor || fixtureError) && <button type="button" disabled={loadingFixtures} onClick={() => void loadFixtures()}>
          {fixtureError ? '목록 다시 불러오기' : '표본 더 보기'}
        </button>}
      </details>
      </>}
    </section>

    <section className={`card card-panel ${styles.section}`} aria-label="고정 표본과 재계산">
      <div className={styles.heading}>
        <h3>고정 표본과 재계산</h3>
        <span className="field-help">{paneCatalog.version}</span>
      </div>
      {tab === 'axis' && !readOnly && catalog?.axisCoverageRules && <label className={styles.replayOption}>
        <input type="checkbox" checked={draft.axisCoveragePilot === true} disabled={!!busy}
          onChange={event => {
            const checked = event.target.checked;
            setChanges(old => ({ ...old, axisCoveragePilot: checked }));
          }} />
        <span><strong>보조 근거 실험</strong><small>직접 근거가 없는 축에만 관련 액션으로 잠정 점수를 계산합니다.</small></span>
      </label>}
      {tab === 'axis' && !readOnly && !!catalog.midfieldOutcomeAxes?.length && <label className={styles.replayOption}>
        <input type="checkbox" checked={draft.midfieldOutcomeEvidence === true} disabled={!!busy}
          onChange={event => {
            const checked = event.target.checked;
            setChanges(old => ({ ...old, midfieldOutcomeEvidence: checked }));
          }} />
        <span><strong>미드필더 이벤트 결과 실험</strong><small>성공한 패스·운반과 수비 개입을 MF2·MF3·MF5의 근거로 반영합니다.</small></span>
      </label>}
      {tab === 'axis' && !readOnly && !!catalog.verifiedCoverageAxes?.length && <label className={styles.replayOption}>
        <input type="checkbox" checked={draft.verifiedCoverageEvidence === true} disabled={!!busy}
          onChange={event => {
            const checked = event.target.checked;
            setChanges(old => ({ ...old, verifiedCoverageEvidence: checked }));
          }} />
        <span><strong>확인된 경기 장면 반영</strong><small>원본에서 확인한 침투·수신, 후방 연결과 실제 수비 가담을 축에 반영합니다.</small></span>
      </label>}
      <div className={styles.workspaceActions}>
        <button className="primary" type="button" onClick={() => void repeat()} disabled={!pinned || busy != null || !readOnly && validation != null}>
          {busy === 'replay' ? '계산 중…' : '고정 표본 재계산'}
        </button>
        {replay && (tab === 'action' || tab === 'axis') &&
          <a className="btn-secondary" href="#xfp-lab-distribution">{detailId ? '분포 그래프 보기 ↓' :
            tab === 'axis' ? '6축 요약 보기 ↓' : '전체 목표 분포 보기 ↓'}</a>}
      </div>
      {comparisonStale && <p className={styles.warning}>아래 결과는 직전 계산입니다. 초안을 반영하려면 재계산하세요.</p>}
      {scopeChanged && <p className={styles.warning}>선택한 경기 범위가 현재 고정 표본과 다릅니다. 표본을 불러오면 교체됩니다.</p>}
      {!!feedback && <p className="field-help" role="status">{feedback}</p>}
      <ErrorNotice message={error} />
      {pinned && <>
        <dl className={styles.metrics}>
          {pinned.scope === 'all'
            ? <div><dt>태깅 있는 경기·작업 / 전체</dt><dd>
              {displayCount(pinned.data.summary?.fpcMatchesWithActions)} / {displayCount(pinned.data.summary?.fpcMatchCount)}
            </dd></div>
            : <div><dt>신청</dt><dd>{pinned.requestIds.map(id => `#${id}`).join(' · ')}</dd></div>}
          <div><dt>재계산 이벤트</dt><dd>{displayCount(replay?.candidate.eventCount ?? pinned.data.summary?.replayEventCount ?? replay?.candidate.events.length)}</dd></div>
          <div><dt>축 계산 표본</dt><dd>{displayCount(replay?.candidate.profileCount ?? pinned.data.summary?.profileCount ?? replay?.candidate.profiles.length)} 선수–경기</dd></div>
          <div><dt>표본 ID</dt><dd><code title={pinned.data.snapshot_id}>{pinned.data.snapshot_id.slice(0, 16)}</code></dd></div>
        </dl>
        {pinned.scope === 'all' && pinned.data.summary && <p className="field-help">
          태깅 있는 작업·팀 측 {displayCount(pinned.data.summary.fpcScopesWithActions)}개
          {' · '}선수 근거가 있는 신청 {displayCount(pinned.data.summary.requestsWithProfileEvents)}건
          {' · '}액션 분포에만 포함된 이벤트 {displayCount(pinned.data.summary.eventOnlyCount)}건
        </p>}
        {tab === 'axis' && <p className="field-help">축 기준점 {paneCatalog.benchmark.mean}점 · 직접 관측 {paneCatalog.benchmark.minEvents}건 · 가중치 관측 범위 {Math.round(paneCatalog.benchmark.minCoverage * 100)}%</p>}
        {tab === 'axis' && replay?.baseline.axisAggregation === 'fixed-total-weight' &&
          replay.candidate.axisAggregation === 'observed-weight' && <p className="field-help">
            정본은 전체 가중치를 기준으로 합산합니다. 개선본은 직접 관측된 가중치로 나눠 점수를 계산합니다.
            {replay.candidate.axisEvidenceVersion === 'event-local-v1' && ' 개선본은 이벤트에서 확인된 수비·압박·골키퍼 근거도 반영합니다.'}
          </p>}
        {diagnostics && <LabEvidenceDiagnostics diagnostics={diagnostics} />}
      </>}
    </section>
  </>;

  return <main className={`page-stack console-page console-flat ${styles.workspace}`}>
    {catalog && <>
    <div className={styles.versionBar}>
      <div className={styles.controls} role="group" aria-label="설정 버전">
        <button type="button" aria-pressed={readOnly} onClick={() => setReadOnly(true)}>정본</button>
        <button type="button" aria-pressed={!readOnly} onClick={() => setReadOnly(false)}>개선본</button>
      </div>
      <span className={styles.description}>
        현재 Lab 정본 {canonical?.version ? <Link href={labVersionHref(canonical.version.id)}>
          #{canonical.version.id} · {canonical.version.name}
        </Link> : '기본 정본'}
        {canonical && <> · 리비전 {canonical.revision}</>}
      </span>
      {!readOnly && <span className={styles.description}>{draftMatchesCanonical ? '정본과 동일한 개선본' : `변경 설정 ${changeCount}건`}</span>}
      {!readOnly && <div className={styles.controls}>
        <button type="button" aria-expanded={showVersions} aria-controls="xfp-lab-saved-versions"
          onClick={() => setShowVersions(open => !open)}>FPC 저장본·정본 관리</button>
        <button type="button" onClick={saveDraft} disabled={!draftKey || !!validation || !!busy}>이 브라우저에 초안 저장</button>
        <button type="button" onClick={resetDraft} disabled={!draftKey || draftMatchesCanonical || !!busy}>정본에서 새 실험</button>
      </div>}
      {draftFeedback && <p className="field-help" role="status">{draftFeedback}</p>}
      {!readOnly && validation && <p className={styles.warning} role="status">{validation}</p>}
    </div>
    {!readOnly && showVersions && <LabVersions scope={scopeMode} requestIds={requestIds} changes={draft}
      canSave={validation == null} comparing={busy != null} onLoad={loadVersion} canonical={canonical}
      onCanonicalChange={applyCanonical} onCanonicalRefresh={refreshCanonical} />}
    <nav className={styles.tabs} aria-label="xFP Lab 탭">
      {TABS.map(item => <button type="button" key={item.id} aria-pressed={tab === item.id} onClick={() => selectTab(item.id)}>
        {item.label}<small>{item.english}</small>
      </button>)}
    </nav>
    </>}
    <ErrorNotice message={bootError} />
    {canonicalError && <div className={styles.controls}>
      <ErrorNotice message={canonicalError} />
      <button type="button" onClick={() => void refreshCanonical()}>정본 다시 확인</button>
    </div>}
    {!paneCatalog ? bootError
      ? <button type="button" onClick={() => setBoot(count => count + 1)}>Lab 다시 불러오기</button>
      : <ConsoleEmpty title="xFP 정의를 불러오는 중입니다." />
      : <>
        {tab === 'event' && <EventPanel catalog={paneCatalog} detailId={detailId} changes={readOnly ? {} : draft} onEventChange={saveEvent}
          readOnly={readOnly} navigate={id => router.push(labHref('event', id))} />}
        {tab === 'action' && <ActionPanel catalog={paneCatalog} detailId={detailId} replay={replay} changes={readOnly ? {} : draft}
          setChanges={setChanges} comparisonControls={comparisonControls} readOnly={readOnly} />}
        {tab === 'axis' && <AxisPanel catalog={paneCatalog} detailId={detailId} position={axisPosition} replay={replay} changes={readOnly ? {} : draft}
          setChanges={setChanges} comparisonControls={comparisonControls} readOnly={readOnly} />}
        {tab === 'role' && <RolePanel catalog={paneCatalog} detailId={detailId} replay={replay} changes={readOnly ? {} : draft}
          setChanges={setChanges} comparisonControls={comparisonControls} readOnly={readOnly} />}
        {tab === 'model' && <ValueModelPanel catalog={paneCatalog} />}
      </>}
  </main>;
}

export default function XfpLab() {
  const { sport, setSport } = useSportContext();
  if (sport === 'FOOTBALL') return <Suspense fallback={<ConsoleEmpty title="xFP Lab을 불러오는 중입니다." />}>
    <XfpLabWorkspace />
  </Suspense>;
  return <ConsoleEmpty title="xFP Lab은 축구 경기 표본을 사용합니다.">
    <button type="button" onClick={() => setSport('FOOTBALL')}>축구로 전환</button>
  </ConsoleEmpty>;
}
