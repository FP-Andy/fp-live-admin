'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useState, type Dispatch, type ReactNode, type SetStateAction } from 'react';
import { ConsoleEmpty } from '../../ConsoleTools';
import { histogram, LabDistribution, type AxisHistogram } from './LabDistribution';
import { LabAxisOverviewCharts } from './LabAxisOverviewCharts';
import { LabCalibration } from './LabCalibration';
import { LabCalibrationIndex } from './LabCalibrationIndex';
import {
  AXIS_CONDITION_OUTCOMES, AXIS_CONDITION_RANGES, axisOverviewHref, effectiveLabAxes, LAB_AXIS_POSITIONS, LAB_ULTIMATE_COVERAGE_TARGET, labAxisPosition, labHref, mean,
  profileKey, publishedAxisFor, publishedProfileFor, roleDefinitionError, targetRange,
  type AxisCondition, type AxisConditionOutcome, type AxisConditionRange, type EventDraft, type LabEventDefinition, type LabAction, type LabAxis, type LabCatalog, type LabChanges, type LabDefinition, type LabProfile, type LabRole,
  type LabAxisPosition, type LabReplay, type LabReplayEvent, type LabVariant, type PublishedProfile, type RoleDraft,
} from './lab-model';
import styles from './lab.module.css';
import catalogStyles from './lab-catalog.module.css';

const format = (value?: number | null, digits = 1) =>
  value == null || !Number.isFinite(value) ? '—' : new Intl.NumberFormat('ko-KR', { maximumFractionDigits: digits }).format(value);
const diff = (before?: number | null, after?: number | null) =>
  before == null || after == null ? '—' : `${after > before ? '+' : ''}${format(after - before)}`;
const percent = (ratio?: number) => ratio == null ? '—' : `${format(ratio * 100)}%`;
const statuses: Record<string, string> = {
  OBSERVED: '관측 충족', NEEDS_EVIDENCE: '근거 부족', UNOBSERVED: '미관측',
};
const locations: Record<string, string> = {
  CENTRAL_FORWARD: '중앙 공격수', WIDE_FORWARD: '측면 공격수', MIDFIELDER: '미드필더',
  CENTRAL_DEFENDER: '중앙 수비수', WIDE_DEFENDER: '측면 수비수', GOALKEEPER: '골키퍼',
};
const shotOutcomes: Record<string, string> = { goal: '득점', on_target: '유효 슛', off_target: '빗나간 슛', blocked: '차단된 슛' };
const shotOrder = ['blocked', 'off_target', 'on_target', 'goal'];
const actionGroups = [
  { id: 'G', title: '득점·기회' }, { id: 'P', title: '전진' },
  { id: 'S', title: '소유' }, { id: 'D', title: '상대 위협 차단' },
];
const status = (value?: string) => value ? statuses[value] ?? value : '—';
const location = (name?: string | null) => name ? locations[name] ?? name.replace(/_/g, ' ') : '위치 미확인';
const profileLabel = (profile: LabProfile) => `${profile.label ?? profile.actorId} · ${profile.requestId != null ? `#${profile.requestId}` : profile.matchId}`;
const positionEvidenceNames: Record<string, string> = { RECEPTION_POSITION: '수신 위치', SHOT_POSITION: '슛 준비 위치' };

function Select({ label, ariaLabel, value, onChange, children }: {
  label: string; ariaLabel?: string; value: string; onChange: (value: string) => void; children: ReactNode;
}) {
  return <label className="field-stack">
    <span className="field-label">{label}</span>
    <select aria-label={ariaLabel} value={value} onChange={event => onChange(event.target.value)}>{children}</select>
  </label>;
}

function Table({ caption, headers, children }: { caption: string; headers: string[]; children: ReactNode }) {
  return <div className={styles.tableScroll}>
    <table className={`console-reference-table ${styles.table}`}>
      <caption className={styles.srOnly}>{caption}</caption>
      <thead><tr>{headers.map(header => <th key={header} scope="col">{header}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  </div>;
}

function Panel({ title, tools, children }: { title: string; tools?: ReactNode; children: ReactNode }) {
  return <section className={`card card-panel ${styles.section}`}>
    <div className={styles.heading}><h2>{title}</h2>{tools}</div>
    {children}
  </section>;
}

function Explanation({ item }: { item?: LabDefinition }) {
  return item?.description ? <p className={styles.description}>{item.description}</p> : null;
}

function PairValue({ before, after }: { before?: number | null; after?: number | null }) {
  return <strong className={styles.pairValue}>{format(before)} <span aria-hidden="true">→</span> {format(after)}</strong>;
}

type DetailTab = 'event' | 'action' | 'axis' | 'role';
type PanelProps = { catalog: LabCatalog; replay: LabReplay | null; detailId: string | null };
const sectionNames = { event: '이벤트', action: '액션', axis: '축', role: '역할' };

function BackToList({ tab }: { tab: DetailTab }) {
  return <Link className="btn-secondary" href={labHref(tab)}>{sectionNames[tab]} 목록</Link>;
}

function DefinitionNotFound({ tab }: { tab: DetailTab }) {
  return <ConsoleEmpty title="이 정의를 찾을 수 없습니다."><BackToList tab={tab} /></ConsoleEmpty>;
}

function DefinitionLink({ tab, id, children }: { tab: DetailTab; id: string; children: ReactNode }) {
  return <Link className={styles.catalogLink} href={labHref(tab, id)}>{children}</Link>;
}

function CatalogList({ kind, label, columns, children }: {
  kind: 'event' | 'action'; label: string; columns: string[]; children: ReactNode;
}) {
  return <div className={`${catalogStyles.catalog} ${catalogStyles[kind]}`}>
    <div className={catalogStyles.headers} aria-hidden="true">{columns.map(column => <span key={column}>{column}</span>)}</div>
    <ul className={catalogStyles.list} aria-label={label} role="list">{children}</ul>
  </div>;
}

function CatalogField({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return <span className={`${catalogStyles.field}${className ? ` ${className}` : ''}`}>
    <span className={catalogStyles.fieldLabel}>{label}</span>{children}
  </span>;
}

function CatalogEntry({ tab, id, title, meta, children }: {
  tab: 'event' | 'action'; id: string; title: string; meta?: ReactNode; children: ReactNode;
}) {
  const titleId = `xfp-lab-${tab}-${id}-title`;
  return <li>
    <Link className={catalogStyles.entry} href={labHref(tab, id)} aria-labelledby={titleId}>
      <span className={catalogStyles.identity}>
        <strong id={titleId}>{title}</strong>
        {meta && <span className={catalogStyles.meta}>{meta}</span>}
      </span>
      {children}
      <span className={catalogStyles.detail} aria-hidden="true">상세 <span>→</span></span>
    </Link>
  </li>;
}

type EventPanelProps = Pick<PanelProps, 'catalog' | 'detailId'> & {
  changes: LabChanges; onEventChange: (id: string, edit?: EventDraft | null) => void;
  readOnly: boolean; navigate: (id?: string) => void;
};

const blankEvent: EventDraft = { name: '', eventType: '', documentedCode: '', tags: [], description: '' };
const modelEventKey = (value: string) => {
  const token = value.toLowerCase().replace(/[^a-z0-9]/g, '');
  return token === 'gain' ? 'acquisition' : token === 'interception' ? 'intercept' : token;
};

function EventEditor({ item, catalog, onSave, onCancel }: {
  item?: LabEventDefinition; catalog: LabCatalog; onSave: (value: EventDraft) => void; onCancel: () => void;
}) {
  const [fields, setFields] = useState<EventDraft>(item ? {
    name: item.name, eventType: item.eventType, documentedCode: item.documentedCode ?? '',
    tags: item.tags ?? [], description: item.description,
  } : blankEvent);
  const [tagText, setTagText] = useState(fields.tags.join(', '));
  const [error, setError] = useState('');
  const update = (field: keyof Omit<EventDraft, 'tags'>, value: string) => setFields(old => ({ ...old, [field]: value }));

  return <form className={styles.inset} onSubmit={event => {
    event.preventDefault();
    const value = { name: fields.name.trim(), eventType: fields.eventType.trim(),
      description: fields.description.trim(), documentedCode: fields.documentedCode.trim(),
      tags: [...new Set(tagText.split(',').map(tag => tag.trim()).filter(Boolean))] };
    if (!value.name || !value.eventType || !value.description) {
      setError('이벤트 이름, 유형, 설명을 입력하세요.');
      return;
    }
    if (!item && ([...catalog.events, ...(catalog.runtimeEvents ?? [])].some(
      row => modelEventKey(row.eventType) === modelEventKey(value.eventType),
    ) || !/^[A-Za-z][A-Za-z0-9 _-]*$/.test(value.eventType))) {
      setError('유형은 중복되지 않는 영문으로 시작하고 영문·숫자·공백·하이픈·밑줄만 쓸 수 있습니다.');
      return;
    }
    if (value.tags.length > 20 || value.tags.some(tag => tag.length > 64)) {
      setError('태그는 최대 20개, 한 태그는 64자 이내로 입력하세요.');
      return;
    }
    onSave(value);
  }}>
    <div className={styles.eventFields}>
      <label className="field-stack"><span className="field-label">이벤트 이름</span>
        <input required maxLength={120} value={fields.name} onChange={event => update('name', event.target.value)} />
      </label>
      <label className="field-stack"><span className="field-label">이벤트 유형</span>
        <input required maxLength={64} readOnly={!!item} value={fields.eventType} placeholder="예: Recovery Sprint"
          onChange={event => update('eventType', event.target.value)} />
      </label>
      <label className="field-stack"><span className="field-label">기록 코드</span>
        <input maxLength={64} value={fields.documentedCode} onChange={event => update('documentedCode', event.target.value)} />
      </label>
      <label className="field-stack"><span className="field-label">결과 태그 (쉼표로 구분)</span>
        <input value={tagText} onChange={event => setTagText(event.target.value)} />
      </label>
    </div>
    <label className="field-stack"><span className="field-label">이벤트 설명</span>
      <textarea required rows={4} maxLength={1200} value={fields.description}
        onChange={event => update('description', event.target.value)} />
    </label>
    <p className="field-help">이름, 설명, 기록 코드와 태그는 이 브라우저의 개선본에 저장됩니다. 계산은 기존 이벤트 유형과 연결된 액션 규칙을 따릅니다.</p>
    {error && <p className={styles.warning} role="alert">{error}</p>}
    <div className={styles.controls}>
      <button type="submit" className="primary">개선본에 저장</button>
      <button type="button" onClick={onCancel}>취소</button>
    </div>
  </form>;
}

export function EventPanel({ catalog, detailId, changes, onEventChange: setEvent, readOnly, navigate }: EventPanelProps) {
  const [editing, setEditing] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const definitions = changes.eventDefinitions ?? {};
  const originals = new Map(catalog.events.map(item => [item.id, item]));
  const active = readOnly ? catalog.events : [
    ...catalog.events.flatMap(item => {
      const edit = definitions[item.id];
      return edit === null ? [] : [{ ...item, ...edit }];
    }),
    ...Object.entries(definitions).flatMap(([id, edit]) =>
      id.startsWith('draft-') && edit ? [{ id, actionIds: [], taggingCodes: [], ...edit }] : []),
  ];
  const removed = catalog.events.filter(item => definitions[item.id] === null);
  if (detailId === 'new' && !readOnly) return <Panel title="이벤트 추가" tools={<BackToList tab="event" />}>
    <p className={styles.description}>새 이벤트 정의를 개선본에 추가합니다. 새 유형에 연결된 채점 액션이 있을 때 점수를 계산합니다.</p>
    <EventEditor catalog={{ ...catalog, events: [...catalog.events, ...active.filter(item => !originals.has(item.id))] }} onCancel={() => navigate()}
      onSave={value => {
        const id = 'draft-' + crypto.randomUUID();
        setEvent(id, value);
        navigate(id);
      }} />
  </Panel>;

  if (!detailId) return <Panel title={`이벤트 정의 ${active.length}종`}
    tools={!readOnly && <Link className="btn-secondary" href={labHref('event', 'new')}>이벤트 추가</Link>}>
    <CatalogList kind="event" label="이벤트 정의 목록" columns={['이벤트', '기록 코드', '결과 태그', '연결 액션']}>
      {active.map(item => <CatalogEntry key={item.id} tab="event" id={item.id} title={item.name}
        meta={!readOnly && definitions[item.id] ? <span className={catalogStyles.edited}>{originals.has(item.id) ? '수정' : '추가'}</span> : undefined}>
        <CatalogField label="기록 코드"><code>{item.documentedCode || '—'}</code></CatalogField>
        <CatalogField label="결과 태그" className={catalogStyles.tags}>{item.tags?.join(' · ') || '—'}</CatalogField>
        <CatalogField label="연결 액션">{item.actionIds.length}개</CatalogField>
      </CatalogEntry>)}
    </CatalogList>
    {!readOnly && removed.length > 0 && <details className={styles.diagnostics}>
      <summary>삭제한 이벤트 {removed.length}종</summary>
      {removed.map(item => <div key={item.id} className={styles.heading}>
        <span>{item.name}</span><button type="button" onClick={() => setEvent(item.id)}>복원</button>
      </div>)}
    </details>}
  </Panel>;

  const item = active.find(event => event.id === detailId);
  if (!item) return <DefinitionNotFound tab="event" />;
  if (!readOnly && editing === item.id) return <Panel title={`${item.name} 수정`} tools={<BackToList tab="event" />}>
    <EventEditor key={item.id} item={item} catalog={catalog} onCancel={() => setEditing(null)}
      onSave={value => { setEvent(item.id, value); setEditing(null); }} />
  </Panel>;

  const actions = catalog.actions.filter(action => item.actionIds.includes(action.id));
  return <Panel title={item.name} tools={<BackToList tab="event" />}>
    <dl className={styles.metrics}>
      <div><dt>이벤트 유형</dt><dd>{item.eventType}</dd></div>
      <div><dt>정의의 기록 코드</dt><dd><code>{item.documentedCode || '—'}</code></dd></div>
      <div><dt>현재 FPA 입력 코드</dt><dd><code>{item.taggingCodes?.join(' · ') || '—'}</code></dd></div>
      <div><dt>결과 태그</dt><dd>{item.tags?.join(' · ') || '—'}</dd></div>
    </dl>
    <Explanation item={item} />
    {!readOnly && <div className={styles.controls}>
      <button type="button" onClick={() => { setConfirmDelete(null); setEditing(item.id); }}>이벤트 수정</button>
      <button type="button" onClick={() => setConfirmDelete(item.id)}>이벤트 삭제</button>
      {originals.has(item.id) && definitions[item.id] && <button type="button" onClick={() => setEvent(item.id)}>정본 값으로 되돌리기</button>}
    </div>}
    {!readOnly && confirmDelete === item.id && <div className={styles.inset}>
      <p className={styles.warning}>이 이벤트의 점수와 연결 액션 {actions.length}종이 개선본 재계산에서 제외됩니다.</p>
      <div className={styles.controls}>
        <button type="button" onClick={() => {
          setEvent(item.id, originals.has(item.id) ? null : undefined);
          setConfirmDelete(null);
          navigate();
        }}>개선본에서 삭제</button>
        <button type="button" onClick={() => setConfirmDelete(null)}>취소</button>
      </div>
    </div>}
    {actions.length ? <Table caption="이벤트에 연결된 액션" headers={['연결 액션', '가치 모델', '목표 평균']}>
      {actions.map(action => <tr key={action.id} className={styles.catalogRow}>
        <th scope="row"><DefinitionLink tab="action" id={action.id}>{action.name} <code>{action.id}</code></DefinitionLink></th>
        <td>{action.modelIds.join(' · ')}</td><td>{format(action.targetMean)}점</td>
      </tr>)}
    </Table> : <p className="field-help">연결된 채점 액션이 없습니다.</p>}
  </Panel>;
}

function actionScores(events: LabReplayEvent[] | undefined, actionId: string, effectType: 'effects' | 'axisOnlyEffects', outcome?: string) {
  return (events ?? []).flatMap(event => !outcome || event.outcome === outcome
    ? (event[effectType] ?? []).filter(effect => effect.actionId === actionId).map(effect => effect.score)
    : []);
}

type EditableProps = PanelProps & {
  changes: LabChanges;
  setChanges: Dispatch<SetStateAction<LabChanges>>;
  comparisonControls?: ReactNode;
  readOnly?: boolean;
};

export function ActionPanel(props: EditableProps) {
  const { catalog, detailId, replay, readOnly, changes, comparisonControls } = props;
  const displayed = readOnly ? replay?.baseline : replay?.candidate;
  if (!detailId) return <Panel title={`액션 정의 ${catalog.actions.length}종`}>
    {comparisonControls}
    {catalog.actionDistribution && <LabCalibrationIndex
      id="xfp-lab-distribution" title={`전체 ${catalog.actions.length}개 액션의 목표 분포`}
      groups={actionGroups} sigma={catalog.actionDistribution.sigma} halfWidth={catalog.actionDistribution.halfWidth}
      items={catalog.actions.map(action => {
        const stats = displayed?.distributions?.actions[action.id];
        const configured = readOnly ? action.targetMean : changes.actionMeans?.[action.id] ?? action.targetMean;
        const targets = action.outcomeMeans ? shotOrder.flatMap(outcome => {
          const base = action.outcomeMeans?.[outcome];
          const observed = stats?.byOutcome?.[outcome];
          return base == null ? [] : [{ mean: observed?.targetMean ?? base + configured - action.targetMean,
            observedMean: observed?.mean }];
        }) : [{ mean: stats?.targetMean ?? configured, observedMean: stats?.mean }];
        return {
          id: action.id, group: action.id[0], href: labHref('action', action.id),
          title: `${action.id} ${action.name.split('(')[0].trim()}`, targets,
        };
      })} />}
    <CatalogList kind="action" label="액션 정의 목록" columns={['액션', '의미', '연결 이벤트', '가치 모델', '목표 평균']}>
      {catalog.actions.map(item => <CatalogEntry key={item.id} tab="action" id={item.id} title={item.name} meta={<code>{item.id}</code>}>
        <CatalogField label="의미" className={catalogStyles.meaning}>{item.description || '—'}</CatalogField>
        <CatalogField label="연결 이벤트">{catalog.events.find(event => event.id === item.eventId)?.name ?? item.eventType}</CatalogField>
        <CatalogField label="가치 모델">{item.modelIds.join(' · ')}</CatalogField>
        <CatalogField label="목표 평균">{format(item.targetMean)}점</CatalogField>
      </CatalogEntry>)}
    </CatalogList>
  </Panel>;
  const item = catalog.actions.find(action => action.id === detailId);
  return item ? <ActionDetail key={item.id} {...props} item={item} /> : <DefinitionNotFound tab="action" />;
}

function ActionDetail({ catalog, replay, changes, setChanges, comparisonControls, readOnly, item }: EditableProps & { item: LabAction }) {
  const router = useRouter();
  const [outcome, setOutcome] = useState(item.outcomeMeans?.blocked != null ? 'blocked' : '');
  const event = catalog.events.find(entry => entry.id === item.eventId);
  const eventEdit = readOnly ? undefined : changes.eventDefinitions?.[item.eventId];
  const summary = (variant?: LabVariant) => {
    const stats = variant?.distributions?.actions[item.id];
    if (stats) return (outcome ? stats.byOutcome?.[outcome] : stats) ?? histogram([]);
    const events = variant?.events ?? [];
    return histogram(variant?.eventCount != null && variant.eventCount > events.length
      ? [] : actionScores(events, item.id, 'effects', outcome));
  };
  const before = summary(replay?.baseline);
  const after = summary(replay?.candidate);
  const candidateStats = replay?.candidate.distributions?.actions[item.id];
  const candidateTarget = outcome ? candidateStats?.byOutcome?.[outcome]?.targetMean : candidateStats?.targetMean;
  const axisOnlyBefore = actionScores(replay?.baseline.events, item.id, 'axisOnlyEffects');
  const axisOnlyAfter = actionScores(replay?.candidate.events, item.id, 'axisOnlyEffects');
  const eventsLimited = replay?.candidate.eventCount != null && replay.candidate.eventCount > replay.candidate.events.length;
  const { min, max } = targetRange(item);
  const value = readOnly ? item.targetMean : changes.actionMeans?.[item.id] ?? item.targetMean;
  const shownDistributions = (readOnly ? replay?.baseline : replay?.candidate)?.distributions;
  const shownStats = shownDistributions?.actions[item.id];
  const selectedStats = outcome ? shownStats?.byOutcome?.[outcome] : shownStats;
  const selectedHistogram = readOnly ? before : after;
  const calibrationEdges = shownDistributions?.actionCalibrationBinEdges;
  const calibrationBins = selectedStats?.calibrationBins;
  const hasCalibrationBins = calibrationEdges != null && calibrationBins?.length === calibrationEdges.length - 1;
  const resultTarget = item.outcomeMeans?.[outcome];
  const visualTarget = item.outcomeMeans
    ? resultTarget == null ? undefined : shownStats?.byOutcome?.[outcome]?.targetMean ?? resultTarget + value - item.targetMean
    : shownStats?.targetMean ?? value;
  const showCalibration = visualTarget != null && catalog.actionDistribution;
  const edges = replay?.candidate.distributions?.binEdges ?? replay?.baseline.distributions?.binEdges;
  const edit = (next: number) => setChanges(old => {
    const actionMeans = { ...old.actionMeans };
    if (next === item.targetMean) delete actionMeans[item.id];
    else actionMeans[item.id] = next;
    return { ...old, actionMeans };
  });

  return <Panel title={item.name} tools={<BackToList tab="action" />}>
    {!readOnly && <div className={styles.controls}>
      <label className="field-stack"><span className="field-label">목표 평균</span>
        <input type="number" min={min} max={max} step="0.1" value={value} onChange={event => edit(Number(event.target.value))} />
      </label>
      {value !== item.targetMean && <button type="button" onClick={() => edit(item.targetMean)}>이 평균 되돌리기</button>}
    </div>}
    <Explanation item={item} />
    <dl className={styles.metrics}>
      <div><dt>연결 이벤트</dt><dd>
        {eventEdit === null ? `${event?.name ?? item.eventType} · 개선본에서 제외`
          : event ? <Link href={labHref('event', event.id)}>{eventEdit?.name ?? event.name}</Link> : item.eventType}
      </dd></div>
      <div><dt>가치 모델</dt><dd>{item.modelIds.join(' · ')}</dd></div>
      <div><dt>기준 목표 평균</dt><dd>{format(item.targetMean)}점</dd></div>
    </dl>
    {item.outcomeMeans && <div className={styles.tokenList} aria-label={readOnly ? '결과별 기준 목표 평균' : '결과별 후보 목표 평균'}>
      {Object.entries(item.outcomeMeans).map(([outcome, base]) => <span key={outcome}>
        {shotOutcomes[outcome] ?? outcome} {format(base + value - item.targetMean)}점
      </span>)}
    </div>}
    {comparisonControls}
    <section id="xfp-lab-distribution" className={styles.section} aria-label="액션 목표 분포와 실측">
      <div className={styles.controls}>
        <Select label="분포를 볼 액션" value={item.id} onChange={id => router.push(labHref('action', id), { scroll: false })}>
          {catalog.actions.map(action => <option value={action.id} key={action.id}>{action.id} · {action.name}</option>)}
        </Select>
        {item.outcomeMeans && <Select label="슛 결과" value={outcome} onChange={setOutcome}>
          <option value="">전체 결과</option>
          {shotOrder.filter(key => item.outcomeMeans?.[key] != null)
            .map(key => <option key={key} value={key}>{shotOutcomes[key] ?? key}</option>)}
        </Select>}
      </div>
      {showCalibration && <LabCalibration title={`${item.name}${outcome ? ` · ${shotOutcomes[outcome] ?? outcome}` : ''}`}
        histogram={hasCalibrationBins ? { ...selectedHistogram, bins: calibrationBins } : selectedHistogram}
        targetMean={visualTarget} edges={hasCalibrationBins ? calibrationEdges : edges}
        sigma={showCalibration.sigma} halfWidth={showCalibration.halfWidth}
        unit="효과" observedLabel={readOnly ? 'FPC 정본 실측' : 'FPC 개선본 실측'} />}
      {!showCalibration && !replay && <p className="field-help">경기 표본을 불러오면 점수 분포가 표시됩니다.</p>}
      {replay && <details className={styles.diagnostics} open={showCalibration ? undefined : true}>
        <summary>정본·개선본 밀도 비교</summary>
        <LabDistribution id={null} title={`${item.name} 점수 분포${outcome ? ` · ${shotOutcomes[outcome] ?? outcome}` : ''}`} unit="효과"
          before={before} after={after} edges={edges}
          densityScores={replay.candidate.distributions?.densityScores ?? replay.baseline.distributions?.densityScores}
          candidateTarget={candidateTarget} />
      </details>}
    </section>
    {replay && <>
      {!outcome && !!(axisOnlyBefore.length || axisOnlyAfter.length) && <dl className={styles.metrics}>
        <div><dt>{eventsLimited ? '상세 응답 내 ' : ''}축 전용 효과 평균 전 → 후</dt>
          <dd><PairValue before={mean(axisOnlyBefore)} after={mean(axisOnlyAfter)} /> <small className="field-help">{axisOnlyAfter.length}건</small></dd>
        </div>
      </dl>}
    </>}
  </Panel>;
}

function AxisComparison({ baseline, candidate, published, readiness, minPlayers }: {
  baseline?: LabProfile; candidate: LabProfile; published?: PublishedProfile;
  readiness?: LabVariant['benchmark']; minPlayers: number;
}) {
  const baselineById = new Map(baseline?.axes.map(axis => [axis.id, axis]) ?? []);
  const publishedById = new Map(candidate.axes.map(axis => [axis.id, publishedAxisFor(published, axis)]));
  const joinedPublished = new Set(publishedById.values());
  const unmatched = published?.radar.filter(axis => !joinedPublished.has(axis)) ?? [];
  const radarAverage = (profile?: LabProfile) => mean(profile?.axes.map(axis => axis.scoreBasis === 'RELATED' ? 50 : axis.displayScore ?? 50) ?? []);
  return <div className={styles.inset}>
    <div className={styles.heading}>
      <h3>선수 6축 비교</h3>
      <div className={styles.legend}><span>기준</span><span>후보</span></div>
    </div>
    <div className={styles.controls}>
      <strong>6축 평균</strong> <PairValue before={radarAverage(baseline)} after={radarAverage(candidate)} />
      <small className="field-help">직접 관측 기준 · 직접 근거가 없는 축은 평균에 50점으로 반영</small>
    </div>
    <div className={styles.bars}>
      {candidate.axes.map(axis => {
        const left = baselineById.get(axis.id)?.displayScore;
        const right = axis.displayScore;
        const calibrated = axis.preCalibrationDisplayScore != null;
        return <div className={styles.barRow} key={axis.id}>
          <strong>{axis.name}</strong>
          <div className={styles.tracks} aria-hidden="true">
            <div><i style={{ width: `${left ?? 0}%` }} /></div>
            <div><i style={{ width: `${right ?? 0}%` }} /></div>
          </div>
          <span><PairValue before={left} after={right} />
            {axis.scoreBasis === 'RELATED' ? <small className="field-help"> · 보조</small>
              : calibrated ? <small className="field-help"> · 잠정 보정</small> : null}
          </span>
        </div>;
      })}
    </div>
    <Table caption="요청 레이더와 Lab 6축 비교" headers={['축', 'FinePlay 신청 레이더', 'Lab 원점수 전 → 후', '직접 관측 전 → 후', '가중치 관측 범위 전 → 후', '후보 상태']}>
      {candidate.axes.map(axis => {
        const before = baselineById.get(axis.id);
        const official = publishedById.get(axis.id);
        return <tr key={axis.id}>
          <th scope="row">{axis.name}</th>
          <td>{official ? <>{format(official.score)}점 · {official.evidenceCount ?? '—'}건 · {status(official.status)}</> : '—'}</td>
          <td><PairValue before={before?.rawScore} after={axis.relatedScore ?? axis.rawScore} /></td>
          <td>{before?.evidenceCount ?? '—'} → {axis.evidenceCount}건</td>
          <td>{percent(before?.coverage)} → {percent(axis.coverage)}</td>
          <td>{axis.scoreBasis === 'RELATED' ? `보조 근거 ${axis.relatedEvidenceCount ?? 0}건 · 잠정` :
            axis.evidenceCount > 0 && axis.evidenceCount < 5 ? '잠정' : status(axis.status)}
            {readiness?.[axis.id] && <small className="field-help">
            {' · 기준표 표본 '}{readiness[axis.id].qualifiedPlayers}/{minPlayers}명
          </small>}</td>
        </tr>;
      })}
    </Table>
    <p className="field-help">기준표 표본은 관측 조건을 충족한 고유 선수 수입니다. 잠정 보정을 적용한 축은 막대에 표시점수를, 표에 원점수를 보여줍니다.</p>
    {!published?.radar.length && <p className="field-help">선택한 선수와 연결된 FinePlay 신청 레이더가 없습니다.</p>}
    {!!unmatched.length && <Table caption="별도로 표시한 FinePlay 신청 레이더" headers={['연결되지 않은 FinePlay 축', '점수', '관측', '상태']}>
      {unmatched.map((axis, index) => <tr key={`${axis.axisId ?? axis.axis}-${index}`}>
        <th scope="row">{axis.axis ?? axis.axisId ?? '—'}</th><td>{format(axis.score)}</td>
        <td>{axis.evidenceCount ?? '—'}</td><td>{status(axis.status)}</td>
      </tr>)}
    </Table>}
  </div>;
}

const axisPositionLabels: Record<LabAxisPosition, string> = { FW: '공격수', MF: '미드필더', DF: '수비수', GK: '골키퍼' };
type AxisCohort = 'observed' | 'withUnobservedAs50' | 'withRelated';

function AxisCohortControl({ cohort, setCohort, pilot }: { cohort: AxisCohort; setCohort: (cohort: AxisCohort) => void; pilot: boolean }) {
  return <Select label="분포에 포함할 표본" value={cohort} onChange={value =>
    setCohort(value === 'withUnobservedAs50' || value === 'withRelated' ? value : 'observed')}>
    {pilot && <option value="withRelated">직접 및 보조 근거가 있는 선수–경기</option>}
    <option value="observed">직접 관측 선수–경기</option>
    <option value="withUnobservedAs50">직접 미관측 선수–경기 포함 (50점)</option>
  </Select>;
}

function axisDistribution(variant: LabVariant, axisId: string, targetMean: number): AxisHistogram | null {
  const summary = variant.distributions?.axes[axisId];
  if (summary) return summary;
  if (variant.profileCount != null && variant.profileCount > variant.profiles.length) return null;
  const rows = variant.profiles.flatMap(profile => profile.axes.filter(item => item.id === axisId));
  const observed = rows.flatMap(item => item.displayScore == null ? [] : [item.displayScore]);
  const qualifiedCount = rows.filter(item => item.displayScore != null && item.status === 'OBSERVED').length;
  return {
    targetMean, observedCount: observed.length, unobservedCount: rows.length - observed.length,
    provisionalCount: observed.length - qualifiedCount, qualifiedCount,
    observed: histogram(observed), withUnobservedAs50: histogram(rows.map(item => item.displayScore ?? 50)),
    rawObserved: histogram(rows.flatMap(item => item.displayScore == null || item.rawScore == null ? [] : [item.rawScore])),
  };
}

function AxisOverview({ catalog, replay, comparisonControls, position, readOnly }: Pick<EditableProps, 'catalog' | 'replay' | 'comparisonControls' | 'readOnly'> & { position: LabAxisPosition }) {
  const router = useRouter();
  const pilot = !readOnly && replay?.candidate.axisCoveragePilot === true;
  const directCoverageAxisIds = position === 'MF' && !readOnly && replay?.candidate.midfieldOutcomeEvidence
    ? catalog.midfieldOutcomeAxes?.map(axis => axis.id) : undefined;
  const displayed = readOnly ? replay?.baseline : replay?.candidate;
  const rows = catalog.axes.filter(axis => axis.position === position).map(axis => ({ axis,
    before: replay ? axisDistribution(replay.baseline, axis.id, catalog.benchmark.mean) : null,
    after: replay ? axisDistribution(replay.candidate, axis.id, catalog.benchmark.mean) : null,
  }));
  const axesName = axisPositionLabels[position];
  const firstSummary = rows.map(row => readOnly ? row.before : row.after).find(Boolean);
  const profileCount = firstSummary ? firstSummary.observedCount + firstSummary.unobservedCount : null;
  const profiledPlayers = firstSummary?.playerCoverage?.profiledPlayers;
  const positionSummary = displayed?.distributions?.positions?.[position];
  const baseEvidence = replay?.baseline.evidenceCoverage?.byPosition[position]?.models;
  const candidateEvidence = replay?.candidate.evidenceCoverage?.byPosition[position]?.models;

  return <Panel title="포지션별 6축" tools={<Select label="포지션" value={position}
    onChange={value => router.push(axisOverviewHref(labAxisPosition(value)), { scroll: false })}>
    {LAB_AXIS_POSITIONS.map(option => <option key={option} value={option}>{axisPositionLabels[option]} ({option})</option>)}
  </Select>}>
    {comparisonControls}
    <section id="xfp-lab-distribution" className={`${styles.section} ${styles.axisOverviewSummary}`} aria-label={`${axesName} 6축 요약`}>
      <div className={styles.heading}>
        <div>
          <h3>{axesName} · {rows.length}축</h3>
          <p className={styles.description}>
            축 기준점 <strong>{format(catalog.benchmark.mean)}점</strong>
            {profiledPlayers != null && <> · 표본에서 포지션을 확인한 선수 <strong>{format(profiledPlayers, 0)}명</strong></>}
            {profileCount != null && <> · 선수–경기 {format(profileCount, 0)}건 · {pilot ? '직접 산출 → 보조 포함' : '정본 → 개선본'}</>}
          </p>
        </div>
      </div>
      {!replay && <p className="field-help">실경기 표본을 불러오면 축마다 점수를 받은 선수와 관측 평균을 볼 수 있습니다.</p>}
      {positionSummary && positionSummary.playerMatchCount > 0 && <dl className={styles.metrics}>
        <div><dt>6축 평균 · 미관측 50점 포함</dt><dd>{format(positionSummary.sixAxisMean, 2)}점</dd></div>
        {positionSummary.ovrMean != null && <div><dt>역할 OVR 평균 · {format(positionSummary.ovrCount, 0)}건</dt>
          <dd>{format(positionSummary.ovrMean, 2)}점</dd></div>}
      </dl>}
      <LabAxisOverviewCharts positionName={axesName} rows={rows} pilot={pilot}
        targetMean={catalog.benchmark.mean} readOnly={readOnly} directCoverageAxisIds={directCoverageAxisIds} />
      <details className={styles.diagnostics}>
      <summary>축별 집계 비교 표</summary>
      <Table caption={`${axesName} 6축 ${pilot ? '보조 근거 실험 결과' : '정본과 개선본 비교'}`} headers={[
        '축', '점수 산출 선수', ...(pilot ? ['보조만 산출', '산출 비율'] : []), '미관측 선수', '직접 관측 선수–경기', '관측 평균',
      ]}>
        {rows.map(({ axis, before, after }) => {
          const direct = pilot ? after : before;
          const directCoverage = direct?.playerCoverage;
          const candidateCoverage = after?.playerCoverage;
          const observedMean = pilot ? after?.withRelated?.mean : after?.observed.mean;
          const coverageRate = candidateCoverage?.profiledPlayers && candidateCoverage.scorablePlayers != null
            ? candidateCoverage.scorablePlayers / candidateCoverage.profiledPlayers : undefined;
          return <tr key={axis.id} className={`${styles.catalogRow} ${styles.axisOverviewRow}`}>
          <th scope="row"><DefinitionLink tab="axis" id={axis.id}>
            <strong>{axis.name}</strong> <code>{axis.id}</code> <span aria-hidden="true">›</span>
          </DefinitionLink></th>
          <td>{directCoverage && candidateCoverage ? <PairValue before={directCoverage.scoredPlayers}
            after={pilot ? candidateCoverage.scorablePlayers : candidateCoverage.scoredPlayers} /> : '—'}</td>
          {pilot && <><td>{format(candidateCoverage?.relatedOnlyPlayers, 0)}</td><td>{percent(coverageRate)}</td></>}
          <td>{directCoverage && candidateCoverage ? <PairValue before={directCoverage.unscoredPlayers}
            after={pilot ? candidateCoverage.remainingUnscoredPlayers : candidateCoverage.unscoredPlayers} /> : '—'}</td>
          <td>{pilot ? format(after?.observedCount, 0) : direct && after ? <PairValue before={direct.observedCount} after={after.observedCount} /> : '—'}</td>
          <td>{direct && after && (direct.observed.mean != null || observedMean != null)
            ? <PairValue before={direct.observed.mean} after={observedMean} /> : direct && after ? '미관측' : '—'}</td>
        </tr>;
        })}
      </Table>
      </details>
      {baseEvidence && candidateEvidence && <details className={styles.diagnostics}>
        <summary>포지션 채점 근거</summary>
        <dl className={styles.metrics}>
          <div><dt>PC 채점 이벤트</dt><dd><PairValue before={baseEvidence.PC.scoredEventCount} after={candidateEvidence.PC.scoredEventCount} /></dd></div>
          <div><dt>상대 EPV · 개입 위치 추정</dt><dd><PairValue before={baseEvidence.EPV.basisCounts.opponent_epv_at_stop ?? 0}
            after={candidateEvidence.EPV.basisCounts.opponent_epv_at_stop ?? 0} /></dd></div>
          <div><dt>상대 EPV · 전진 차단</dt><dd><PairValue before={baseEvidence.EPV.basisCounts.opponent_epv_gain_denied ?? 0}
            after={candidateEvidence.EPV.basisCounts.opponent_epv_gain_denied ?? 0} /></dd></div>
          <div><dt>상대 EPV · 전후 모델값 감소</dt><dd><PairValue before={baseEvidence.EPV.basisCounts.opponent_epv_drop ?? 0}
            after={candidateEvidence.EPV.basisCounts.opponent_epv_drop ?? 0} /></dd></div>
        </dl>
      </details>}
    </section>
    <LabCalibrationIndex title={`전체 ${catalog.axes.length}개 축의 목표 분포`}
      sigma={catalog.benchmark.sigma ?? 8}
      groups={LAB_AXIS_POSITIONS.map(id => ({ id, title: `${id} ${axisPositionLabels[id]}` }))}
      items={catalog.axes.map(axis => {
        const stats = displayed?.distributions?.axes[axis.id];
        const calibration = stats?.calibration;
        return { id: axis.id, title: `${axis.id} ${axis.name}`, group: axis.position, href: labHref('axis', axis.id),
          targets: [{ mean: calibration?.targetMean ?? stats?.targetMean ?? catalog.benchmark.mean,
            sigma: calibration?.targetSigma, observedMean: stats?.observed.mean }] };
      })} />
  </Panel>;
}

export function AxisPanel(props: EditableProps & { position: LabAxisPosition }) {
  const { catalog, detailId } = props;
  if (!detailId) return <AxisOverview {...props} />;
  const baselineAxis = catalog.axes.find(item => item.id === detailId);
  if (!baselineAxis) return <DefinitionNotFound tab="axis" />;
  const axis = props.readOnly ? baselineAxis : effectiveLabAxes(catalog, props.changes).find(item => item.id === detailId) ?? baselineAxis;
  return <AxisDetail key={axis.id} {...props} axis={axis} baselineAxis={baselineAxis} />;
}

const conditionOutcomeLabels: Record<AxisConditionOutcome, string> = {
  success: '성공', failure: '실패', goal: '득점', on_target: '유효 슛', off_target: '빗나간 슛', blocked: '차단된 슛',
};
const receiverEvidence = new Set(['RECEPTION_POSITION', 'MF_COMPLETE_PASS', 'MF4_ATTACK_ENTRY',
  'DF5_BUILDOUT_LINK', 'GK4_SHORT_LINK', 'GK5_LONG_LINK']);

function AxisConditionEditor({ action, actionId, title, ranges, rule, allowGateOverride, allowConcededFilter, onChange }: {
  action?: LabAction; actionId: string; title: string; ranges: NonNullable<LabCatalog['axisConditionRanges']>;
  rule: AxisCondition; allowGateOverride?: boolean; allowConcededFilter?: boolean;
  onChange: (rule?: AxisCondition) => void;
}) {
  const shot = action?.eventType === 'Shot' || actionId === 'SHOT_POSITION';
  const outcomes = AXIS_CONDITION_OUTCOMES.filter(outcome => rule.outcome === outcome ||
    (shot ? outcome !== 'success' && outcome !== 'failure' : outcome === 'success' || outcome === 'failure'));
  const receiver = action?.eventType === 'Pass' || action?.eventType === 'Cross' ||
    receiverEvidence.has(actionId) || rule.requireReceiver;
  const count = Object.keys(rule).filter(key => key !== 'enabled').length;
  const edit = <K extends keyof AxisCondition>(key: K, value: AxisCondition[K]) => {
    const next = { ...rule };
    if (value === undefined) delete next[key];
    else next[key] = value;
    onChange(Object.keys(next).length ? next : undefined);
  };
  const editBound = (field: AxisConditionRange, index: 0 | 1, value: string) => {
    const bounds: [number | null, number | null] = [...(rule[field] ?? [null, null])];
    bounds[index] = value === '' ? null : Number(value);
    edit(field, bounds.some(bound => bound !== null) ? bounds : undefined);
  };
  return <details className={styles.axisCondition}>
    <summary aria-label={`${title} 장면 조건`}>{rule.enabled === false ? '직접 반영 제외' : count ? `추가 조건 ${count}개` : '장면 조건 편집'}</summary>
    <label className={styles.axisConditionToggle}>
      <input type="checkbox" checked={rule.enabled !== false} aria-label={`${title} 직접 반영`}
        onChange={event => edit('enabled', event.target.checked ? undefined : false)} />
      직접 반영
    </label>
    <fieldset disabled={rule.enabled === false} className={styles.axisConditionFields}>
      {allowGateOverride && <label className={styles.axisConditionToggle}>
        <input type="checkbox" checked={rule.useDefaultGate !== false} aria-label={`${title} 기본 조건 적용`}
          onChange={event => edit('useDefaultGate', event.target.checked ? undefined : false)} />
        기본 조건 적용
      </label>}
      {allowConcededFilter && <label className={styles.axisConditionToggle}>
        <input type="checkbox" checked={rule.excludeGoalsConceded === true} aria-label={`${title} 실점 제외`}
          onChange={event => edit('excludeGoalsConceded', event.target.checked || undefined)} />
        실점 제외
      </label>}
      <Select label="이벤트 결과" ariaLabel={`${title} 결과`} value={rule.outcome ?? ''}
        onChange={value => edit('outcome', outcomes.find(outcome => outcome === value))}>
        <option value="">결과 제한 없음</option>
        {outcomes.map(outcome => <option key={outcome} value={outcome}>{conditionOutcomeLabels[outcome]}</option>)}
      </Select>
      {receiver && <label className={styles.axisConditionToggle}>
        <input type="checkbox" checked={rule.requireReceiver === true} aria-label={`${title} 확인된 수신자 필요`}
          onChange={event => edit('requireReceiver', event.target.checked || undefined)} />
        확인된 수신자 필요
      </label>}
      {(!shot || rule.requireRetention) && <label className={styles.axisConditionToggle}>
        <input type="checkbox" checked={rule.requireRetention === true} aria-label={`${title} 소유 유지 필요`}
          onChange={event => edit('requireRetention', event.target.checked || undefined)} />
        소유 유지 필요
      </label>}
      {AXIS_CONDITION_RANGES.map(key => {
        const field = ranges[key];
        if (!field) return null;
        return <div className={styles.axisConditionRange} key={key}>
          <span>{field.name}</span>
          {(['최소', '최대'] as const).map((label, index) => <label className="field-stack" key={label}>
            <span className="field-label">{label}</span>
            <input type="number" aria-label={`${title} ${field.name} ${label}`} min={field.min} max={field.max} step="any"
              value={rule[key]?.[index] ?? ''} placeholder={String(index === 0 ? field.min : field.max)}
              onChange={event => editBound(key, index === 0 ? 0 : 1, event.target.value)} />
          </label>)}
        </div>;
      })}
    </fieldset>
    {(count > 0 || rule.enabled === false) && <button type="button" aria-label={`${title} 장면 조건 되돌리기`}
      onClick={() => onChange()}>장면 조건 되돌리기</button>}
  </details>;
}

function AxisDetail({ catalog, replay, changes, setChanges, comparisonControls, readOnly, axis, baselineAxis }:
  EditableProps & { axis: LabAxis; baselineAxis: LabAxis }) {
  const router = useRouter();
  const [profileId, setProfileId] = useState('');
  const [actionToAdd, setActionToAdd] = useState('');
  const [cohortSelection, setCohort] = useState<AxisCohort | null>(null);
  const pilot = !readOnly && replay?.candidate.axisCoveragePilot === true;
  const showCoverageTarget = !readOnly && replay?.candidate.midfieldOutcomeEvidence &&
    catalog.midfieldOutcomeAxes?.some(item => item.id === axis.id);
  const cohort = cohortSelection === 'withRelated' && !pilot ? 'observed' : cohortSelection ?? (pilot ? 'withRelated' : 'observed');
  const weights = readOnly ? axis.weights : changes.axisWeights?.[axis.id] ?? axis.weights;
  const rules = changes.axisConditions?.[axis.id];
  const conditionRanges = !readOnly ? catalog.axisConditionRanges : undefined;
  const conditionOptions = catalog.axisConditionOptions;
  const gkDistance = axis.id === 'GK4' || axis.id === 'GK5' ? catalog.gkLongDistribution : undefined;
  const activeGkDistance = readOnly ? gkDistance?.defaultMeters
    : changes.gkLongDistributionMinMeters ?? gkDistance?.defaultMeters;
  const weightIds = [...new Set([...Object.keys(baselineAxis.weights), ...Object.keys(axis.weights), ...Object.keys(weights)])];
  const options = catalog.actions.filter(action => !(action.id in weights));
  const evidenceOptions = [...new Set([...Object.keys(axis.weights), ...Object.keys(axis.positionEvidence ?? {})])]
    .filter(id => !(id in weights) && !catalog.actions.some(action => action.id === id));
  const evidenceName = (id: string) => axis.positionEvidence?.[id] ?? baselineAxis.positionEvidence?.[id] ?? positionEvidenceNames[id] ?? id;
  const candidateProfiles = (replay?.candidate.profiles ?? []).filter(profile => profile.position === axis.position);
  const candidate = candidateProfiles.find(profile => profileKey(profile) === profileId) ?? candidateProfiles[0];
  const baseline = replay?.baseline.profiles.find(profile => candidate && profileKey(profile) === profileKey(candidate));
  const profilesLimited = replay?.candidate.profileCount != null && replay.candidate.profileCount > replay.candidate.profiles.length;
  const total = Object.values(weights).reduce((sum, weight) => sum + weight, 0);
  const position = labAxisPosition(axis.position);
  const before = replay ? axisDistribution(replay.baseline, axis.id, catalog.benchmark.mean) : null;
  const after = replay ? axisDistribution(replay.candidate, axis.id, catalog.benchmark.mean) : null;
  const shown = readOnly ? before : after;
  const shownHistogram = shown?.[cohort];
  const calibration = shown?.calibration?.state === 'PROVISIONAL_REFERENCE' ? shown.calibration : null;
  const plannedReference = !readOnly && !replay ? changes.axisCalibration?.references[axis.id] : undefined;
  const edges = replay?.candidate.distributions?.binEdges ?? replay?.baseline.distributions?.binEdges;
  const coverageRules = catalog.axisCoverageRules?.[axis.id];
  const hasTeammateCredit = axis.id === 'DF2' && changes.df2TeammateCredit != null;

  const edit = (values?: Record<string, number>) => setChanges(old => {
    const axisWeights = { ...old.axisWeights };
    const axisConditions = { ...old.axisConditions };
    if (values) axisWeights[axis.id] = values;
    else delete axisWeights[axis.id];
    const retained = Object.fromEntries(Object.entries(axisConditions[axis.id] ?? {}).filter(([id]) => (values?.[id] ?? 0) > 0));
    if (Object.keys(retained).length) axisConditions[axis.id] = retained;
    else delete axisConditions[axis.id];
    return { ...old, axisWeights, axisConditions, ...(!values && axis.id === 'DF2' ? { df2TeammateCredit: undefined } : {}) };
  });
  const editCondition = (action: string, rule?: AxisCondition) => setChanges(old => {
    const axisConditions = { ...old.axisConditions };
    const updated = { ...axisConditions[axis.id] };
    if (rule) updated[action] = rule;
    else delete updated[action];
    if (Object.keys(updated).length) axisConditions[axis.id] = updated;
    else delete axisConditions[axis.id];
    return { ...old, axisConditions };
  });
  const actionDescription = !readOnly && axis.id === 'GK3'
    && catalog.actions.every(action => weights[action.id] > 0 && rules?.[action.id]?.excludeGoalsConceded)
    ? '실점 기록을 제외한 골키퍼 액션으로 개입할 수 있는 위치를 잡은 기여를 평가합니다.'
    : !readOnly && axis.id === 'GK4' && rules?.['P-PASS']?.useDefaultGate === false
      && rules?.['S-PASS']?.useDefaultGate === false
      ? '출발 위치와 거리에 관계없이 패스로 동료를 연결하고, 후방에서 공을 운반해 전개하는 능력.'
      : axis.description;

  return <Panel title={`${axis.id} · ${axis.name}`} tools={<Link className="btn-secondary" href={axisOverviewHref(position)}>{axisPositionLabels[position]} 6축 요약</Link>}>
    <Explanation item={{ ...axis, description: actionDescription }} />
    {!readOnly && axis.id === 'DF4' && <p className="field-help">
      개선본은 같은 이벤트에서 수신자가 확인된 자기 진영 성공 패스도 소유 유지 근거로 반영합니다. 측정된 PC가 낮아 소유 유지와 충돌하는 경우는 제외합니다.
    </p>}
    {gkDistance && (readOnly
      ? <p className="field-help">정본의 긴 배급 기준은 {gkDistance.defaultMeters}m입니다.</p>
      : <div className={styles.controls}>
        <label className="field-stack">
          <span className="field-label">긴 배급 기준 거리 (m)</span>
          <input className={styles.weight} type="number" step="any" min={gkDistance.minMeters} max={gkDistance.maxMeters}
            value={changes.gkLongDistributionMinMeters ?? ''} placeholder={String(gkDistance.defaultMeters)}
            onChange={event => {
              const value = event.target.value;
              setChanges(old => ({ ...old, gkLongDistributionMinMeters: value === '' ? undefined : Number(value) }));
            }} />
        </label>
        <p className="field-help">짧은 배급과 긴 배급의 기본 기준입니다. 비워두면 {gkDistance.defaultMeters}m를 적용합니다.</p>
      </div>)}
    {!readOnly && !!coverageRules?.length && <details className={styles.diagnostics}>
      <summary>실험에 쓰는 보조 근거</summary>
      <p className={styles.description}>직접 점수가 없는 선수–경기에만 사용합니다. 각 보조 근거의 50점 초과분에 반영률을 곱하고, 같은 클립에서는 가장 강한 근거를 사용합니다. 잠정 점수는 최대 70점입니다.</p>
      <Table caption={`${axis.name}의 보조 근거`} headers={['같은 이벤트에서 확인할 근거', '반영률', '반영 근거']}>
        {coverageRules.map(rule => <tr key={rule.code ?? rule.label}>
          <th scope="row">{rule.label}</th><td>{percent(rule.weight)}</td><td>{rule.reason || '—'}</td>
        </tr>)}
      </Table>
    </details>}
    <div className={styles.inset}>
      <div className={styles.heading}><h3>직접 반영 가중치</h3>
        {!readOnly && <span className={Math.abs(total - 100) <= 1e-8 ? styles.good : styles.warning}>합계 {format(total, 2)}%</span>}
      </div>
      <p className={styles.description}>{readOnly ? '정본의 설정 가중치입니다.' :
        '정본과 현재 개선본의 설정 가중치입니다. 실제 개선본 점수는 해당 선수–경기에서 직접 관측한 항목의 가중치 합을 기준으로 계산합니다.'}</p>
      {conditionRanges && <p className={styles.description}>
        {conditionOptions?.useDefaultGate
          ? '기본 조건을 해제하면 편집한 장면 조건을 적용합니다.'
          : '장면 조건은 기존 반영 근거에 더해 적용됩니다.'}
        {' 지정한 값이 확인되지 않으면 반영에서 제외합니다. X 좌표는 아군 골라인 0m에서 상대 골라인 105m 방향으로 읽습니다.'}
      </p>}
      <Table caption="축 가중치" headers={readOnly
        ? ['액션 또는 위치 근거', '정본 (%)', '반영 근거와 조건']
        : ['액션 또는 위치 근거', '정본 (%)', '개선본 (%)', '반영 근거와 조건', '제거']}>
        {weightIds.map(id => {
          const action = catalog.actions.find(item => item.id === id);
          const actionName = action?.name ?? evidenceName(id);
          const rationale = axis.directWeightReasons?.[id] ?? baselineAxis.directWeightReasons?.[id];
          const gate = axis.gates?.[id];
          const gateOverridden = !readOnly && rules?.[id]?.useDefaultGate === false;
          const condition = gkDistance && (gate === 'gk_long_distribution' || gate === 'gk_short_buildup')
            ? rationale?.condition?.replace(`${gkDistance.defaultMeters}m`, `${activeGkDistance}m`)
            : rationale?.condition;
          const value = weights[id];
          const included = id in weights;
          return <tr key={id}>
            <th scope="row">{actionName} <code>{id}</code></th><td>{format(baselineAxis.weights[id] ?? 0)}%</td>
            {!readOnly && <td>{included ? <input className={styles.weight} type="number"
              aria-label={`${actionName} 개선본 가중치`} value={value} min="0" max="100" step="0.1"
              onChange={event => edit({ ...weights, [id]: Number(event.target.value) })} /> : '0% · 제외'}</td>}
            <td>{(gateOverridden ? action?.description : rationale?.reason)
              ?? (id in axis.weights ? '—' : '개선본에서 새로 연결한 항목입니다.')}
              {gateOverridden
                ? <div className={styles.description}>기본 조건 해제</div>
                : condition && <div className={styles.description}>{condition}</div>}
              {conditionRanges && (value ?? 0) > 0 && <AxisConditionEditor
                action={action} actionId={id} title={`${actionName} · ${id}`} ranges={conditionRanges} rule={rules?.[id] ?? {}}
                allowGateOverride={conditionOptions?.useDefaultGate && (!!axis.gates?.[id] || rules?.[id]?.useDefaultGate === false)}
                allowConcededFilter={conditionOptions?.excludeGoalsConceded && (axis.position === 'GK' || rules?.[id]?.excludeGoalsConceded)}
                onChange={rule => editCondition(id, rule)} />}
            </td>
            {!readOnly && <td>{included && <button type="button" aria-label={`${actionName} 제거`} onClick={() => {
              const next = { ...weights };
              delete next[id];
              edit(next);
            }}>제거</button>}</td>}
          </tr>;
        })}
      </Table>
      {!readOnly && <><div className={styles.controls}>
        <Select label="연결할 기존 액션" value={actionToAdd} onChange={setActionToAdd}>
          <option value="">액션 선택</option>
          {options.map(action => <option key={action.id} value={action.id}>{action.name} · {action.id}</option>)}
          {evidenceOptions.map(id => <option key={id} value={id}>{evidenceName(id)}</option>)}
        </Select>
        <button type="button" disabled={!options.some(action => action.id === actionToAdd) && !evidenceOptions.includes(actionToAdd)} onClick={() => {
          edit({ ...weights, [actionToAdd]: 0 });
          setActionToAdd('');
        }}>추가</button>
        {(changes.axisWeights?.[axis.id] || rules || hasTeammateCredit) && <button type="button" onClick={() => edit()}>이 축 되돌리기</button>}
      </div>
      <p className="field-help">가중치 합계가 100%일 때 재계산할 수 있습니다.</p></>}
    </div>
    {comparisonControls}
    <section id="xfp-lab-distribution" className={styles.section} aria-label="축 목표 분포와 실측">
      <div className={styles.controls}>
        <Select label="분포를 볼 축" value={axis.id} onChange={id => router.push(labHref('axis', id), { scroll: false })}>
          {LAB_AXIS_POSITIONS.map(group => <optgroup key={group} label={axisPositionLabels[group]}>
            {catalog.axes.filter(item => item.position === group).map(item =>
              <option key={item.id} value={item.id}>{item.id} · {item.name}</option>)}
          </optgroup>)}
        </Select>
        {shown && <AxisCohortControl cohort={cohort} setCohort={setCohort} pilot={pilot} />}
      </div>
      <LabCalibration title={`${axis.name} 목표 분포와 실측`} histogram={shownHistogram}
        targetMean={calibration?.targetMean ?? shown?.targetMean ?? catalog.benchmark.mean}
        sigma={calibration?.targetSigma ?? catalog.benchmark.sigma ?? 8}
        edges={edges} unit="선수–경기"
        observedLabel={cohort === 'withRelated' ? 'FPC 직접·보조 관측'
          : cohort === 'withUnobservedAs50' ? 'FPC 미관측 50점 포함' : 'FPC 직접 관측'} />
      {calibration && <p className="field-help">
        <strong>잠정 보정</strong> · 기준 표본 {format(calibration.referencePlayers, 0)}명
        {calibration.preserveSpread && <> · 평균만 보정</>}
        {' · 분포 폭 배율 '}{format(calibration.appliedMultiplier, 2)}배
        {shown?.rawObserved.mean != null && <> · 원점수 평균 → 표시점수 평균 <PairValue before={shown.rawObserved.mean}
          after={shown.observed.mean} />점</>}
      </p>}
      {plannedReference && <p className="field-help">잠정 보정 실험 설정 · 기준 표본 {format(plannedReference.players, 0)}명
        {plannedReference.preserveSpread && <> · 평균만 보정</>}
      </p>}
      {replay && before && after && <details className={styles.diagnostics}>
        <summary>{cohort === 'withRelated' ? '직접·보조 관측 밀도 비교' : '정본·개선본 밀도 비교'}</summary>
        <LabDistribution id={null} title={`${axis.name} 점수 분포`} unit="선수–경기"
          before={cohort === 'withRelated' ? after.observed : before[cohort]}
          after={cohort === 'withRelated' ? after.withRelated ?? after.observed : after[cohort]}
          beforeLabel={cohort === 'withRelated' ? '직접 관측' : '정본'}
          edges={edges} densityScores={replay.candidate.distributions?.densityScores ?? replay.baseline.distributions?.densityScores}
          candidateTarget={after.calibration?.targetMean ?? after.targetMean} referenceLabel="축 기준점" />
      </details>}
    </section>
    {replay && before && after && <>
      {before.playerCoverage && after.playerCoverage && <dl className={styles.metrics}>
        <div><dt>표본에서 포지션을 확인한 선수</dt><dd>{format(after.playerCoverage.profiledPlayers, 0)}명</dd></div>
        {showCoverageTarget && <div><dt>최종 직접 산출 목표</dt><dd>{LAB_ULTIMATE_COVERAGE_TARGET}%</dd></div>}
        <div><dt>{pilot ? '직접 산출 → 보조 포함' : '점수 산출 선수'}</dt><dd><PairValue
          before={pilot ? after.playerCoverage.scoredPlayers : before.playerCoverage.scoredPlayers}
          after={pilot ? after.playerCoverage.scorablePlayers : after.playerCoverage.scoredPlayers} /></dd></div>
        {pilot && <div><dt>보조 근거만으로 산출</dt><dd>{format(after.playerCoverage.relatedOnlyPlayers, 0)}명</dd></div>}
        <div><dt>미관측 선수</dt><dd><PairValue before={pilot ? after.playerCoverage.unscoredPlayers : before.playerCoverage.unscoredPlayers}
          after={pilot ? after.playerCoverage.remainingUnscoredPlayers : after.playerCoverage.unscoredPlayers} /></dd></div>
      </dl>}
      <dl className={styles.metrics}>
        <div><dt>직접 관측 선수–경기</dt><dd>{before.observedCount} → {after.observedCount}</dd></div>
        {pilot && <div><dt>잠정 산출 선수–경기</dt><dd>{format(after.relatedOnlyCount, 0)}</dd></div>}
        <div><dt>직접 미관측 선수–경기</dt><dd>{before.unobservedCount} → {after.unobservedCount}</dd></div>
        <div><dt>관측 조건 충족</dt><dd>{before.qualifiedCount} → {after.qualifiedCount}</dd></div>
        <div><dt>직접 관측 · 조건 미충족</dt><dd>{before.provisionalCount} → {after.provisionalCount}</dd></div>
      </dl>
    </>}
    {replay && !(before && after) && <div>
      <ConsoleEmpty title="이 축의 전체 분포를 확인할 수 없습니다." />
    </div>}
    {profilesLimited && <p className="field-help">아래 선수별 비교는 상세 응답에 포함된 일부 표본을 보여줍니다.</p>}
    {candidate && <div className={styles.controls}>
      <Select label="비교 선수" value={profileKey(candidate)} onChange={setProfileId}>
        {candidateProfiles.map(profile => <option key={profileKey(profile)} value={profileKey(profile)}>
          {profileLabel(profile)} · {location(profile.lineupPosition)}
        </option>)}
      </Select>
    </div>}
    {candidate ? <AxisComparison baseline={baseline} candidate={candidate} published={publishedProfileFor(replay, candidate)}
      readiness={replay?.candidate.benchmark} minPlayers={catalog.benchmark.minPlayers} />
      : <ConsoleEmpty title={replay
        ? profilesLimited ? '상세 응답에 이 포지션의 선수 표본이 없습니다.' : `${axis.position} 비교 선수의 포지션 근거가 없습니다.`
        : '표본을 불러오면 6축을 비교할 수 있습니다.'} />}
    {candidateProfiles.length > 0 && <RoleComparison profiles={candidateProfiles} baselineProfiles={replay?.baseline.profiles ?? []} />}
  </Panel>;
}

function lineupGroup(profile: LabProfile) {
  const value = profile.lineupPosition?.toUpperCase() ?? '';
  if (/CENT(RAL|ER|RE)/.test(value)) return '중앙';
  if (/WIDE/.test(value)) return '측면';
  return '기타 / 미확인';
}

export function RolePanel(props: EditableProps) {
  const { catalog, detailId, changes, readOnly } = props;
  if (!detailId) return <Panel title={`역할 정의 ${catalog.roles.length}종`}>
    <Table caption="역할 정의 목록" headers={['역할', '포지션', '라인업 위치', '설명']}>
      {catalog.roles.map(role => {
        const definition = readOnly ? role : changes.roleDefinitions?.[role.id] ?? role;
        return <tr key={role.id} className={styles.catalogRow}>
          <th scope="row"><DefinitionLink tab="role" id={role.id}>{definition.name}</DefinitionLink></th>
          <td>{role.position}</td><td>{role.lineupPositions.map(location).join(' · ') || '—'}</td>
          <td>{definition.description || '—'}</td>
        </tr>;
      })}
    </Table>
  </Panel>;
  const role = catalog.roles.find(item => item.id === detailId);
  return role ? <RoleDetail key={role.id} {...props} role={role} /> : <DefinitionNotFound tab="role" />;
}

function RoleDefinitionEditor({ definition, onSave, onCancel }: { definition: RoleDraft; onSave: (next: RoleDraft) => void; onCancel: () => void }) {
  const [name, setName] = useState(definition.name);
  const [description, setDescription] = useState(definition.description);
  const [error, setError] = useState<string | null>(null);
  return <form className={styles.inset} onSubmit={event => {
    event.preventDefault();
    const next = { name: name.trim(), description: description.trim() };
    const validation = roleDefinitionError(next);
    if (validation) setError(validation);
    else onSave(next);
  }}>
    <label className="field-stack"><span className="field-label">역할 이름</span>
      <input required value={name} onChange={event => setName(event.target.value)} />
    </label>
    <label className="field-stack"><span className="field-label">역할 설명</span>
      <textarea rows={3} value={description} onChange={event => setDescription(event.target.value)} />
    </label>
    {error && <p className={styles.warning} role="alert">{error}</p>}
    <div className={styles.controls}>
      <button type="submit" className="primary">개선본에 저장</button>
      <button type="button" onClick={onCancel}>취소</button>
    </div>
  </form>;
}

function RoleDetail({ catalog, role, replay, changes, setChanges, comparisonControls, readOnly }: EditableProps & { role: LabRole }) {
  const [editing, setEditing] = useState(false);
  const definition = readOnly ? role : { ...role, ...changes.roleDefinitions?.[role.id] };
  const weights = readOnly ? role.weights : changes.roleWeights?.[role.id] ?? role.weights;
  const total = Object.values(weights).reduce((sum, weight) => sum + weight, 0);
  const profiles = (replay?.candidate.profiles ?? []).filter(profile => profile.position === role.position);
  const profilesLimited = replay?.candidate.profileCount != null && replay.candidate.profileCount > replay.candidate.profiles.length;
  const edit = (next: Record<string, number> = role.weights) => setChanges(old => {
    const roleWeights = { ...old.roleWeights };
    if (Object.entries(role.weights).every(([axis, weight]) => next[axis] === weight)) delete roleWeights[role.id];
    else roleWeights[role.id] = next;
    return { ...old, roleWeights };
  });
  const editDefinition = (next?: RoleDraft) => {
    setChanges(old => {
      const roleDefinitions = { ...old.roleDefinitions };
      if (!next || next.name === role.name && next.description === role.description) delete roleDefinitions[role.id];
      else roleDefinitions[role.id] = next;
      return { ...old, roleDefinitions };
    });
    setEditing(false);
  };
  return <Panel title={definition.name} tools={<BackToList tab="role" />}>
    <Explanation item={definition} />
    {!readOnly && (editing
      ? <RoleDefinitionEditor definition={definition} onSave={editDefinition} onCancel={() => setEditing(false)} />
      : <div className={styles.controls}>
        <button type="button" onClick={() => setEditing(true)}>역할 정의 수정</button>
        {changes.roleDefinitions?.[role.id] && <button type="button" onClick={() => editDefinition()}>정본 정의로 되돌리기</button>}
      </div>)}
    <p className="field-help">포지션 {role.position}</p>
    {role.lineupPositions.length ? <p className="field-help">라인업 위치 {role.lineupPositions.map(location).join(' · ')}</p> : null}
    <div className={styles.inset}>
      <div className={styles.heading}><h3>연결 축 가중치</h3>
        {!readOnly && <span className={Math.abs(total - 100) <= 1e-8 ? styles.good : styles.warning}>합계 {format(total, 2)}%</span>}
      </div>
      <Table caption="역할의 축 가중치" headers={readOnly ? ['연결 축', '가중치'] : ['연결 축', '기준', '후보 (%)']}>
        {Object.entries(role.weights).map(([id, weight]) => {
          const name = catalog.axes.find(axis => axis.id === id)?.name ?? id;
          return <tr key={id}>
            <th scope="row"><Link href={labHref('axis', id)}><code>{id}</code> {name}</Link></th>
            <td>{format(weight)}%</td>
            {!readOnly && <td><input className={styles.weight} type="number" aria-label={`${name} 역할 가중치`}
              min="0" max="100" step="0.1" value={weights[id] ?? 0}
              onChange={event => edit({ ...weights, [id]: Number(event.target.value) })} /></td>}
          </tr>;
        })}
      </Table>
      {!readOnly && <p className="field-help">0%인 축은 이 역할 점수 계산에서 빠집니다. 합계가 100%일 때 재계산할 수 있습니다.</p>}
      {!readOnly && changes.roleWeights?.[role.id] && <div className={styles.controls}>
        <button type="button" onClick={() => edit()}>이 가중치 되돌리기</button>
      </div>}
    </div>
    {comparisonControls}
    {profilesLimited && <p className="field-help">역할과 OVR 비교는 상세 응답에 포함된 일부 선수–경기 표본을 사용합니다.</p>}
    {profiles.length > 0
      ? <RoleComparison profiles={profiles} baselineProfiles={replay?.baseline.profiles ?? []} role={role} />
      : <ConsoleEmpty title={replay
        ? profilesLimited ? '상세 응답에 이 포지션의 선수 표본이 없습니다.' : `${role.position} 비교 선수의 포지션 근거가 없습니다.`
        : '표본을 불러오면 역할과 OVR을 비교할 수 있습니다.'} />}
  </Panel>;
}

function RoleComparison({ profiles, baselineProfiles, role }: { profiles: LabProfile[]; baselineProfiles: LabProfile[]; role?: LabRole }) {
  const baseline = new Map(baselineProfiles.map(profile => [profileKey(profile), profile]));
  return <details className={styles.diagnostics} open={role ? true : undefined}>
    <summary>{role ? '같은 표본의 역할 점수와 선수 OVR' : '같은 표본의 선수 OVR'}</summary>
      <Table caption="라인업 위치별 OVR 비교" headers={['라인업 위치', '선수', '평균 OVR 전', '평균 OVR 후', '변화']}>
        {['중앙', '측면', '기타 / 미확인'].map(group => {
          const members = profiles.filter(profile => lineupGroup(profile) === group && profile.ovr != null && baseline.get(profileKey(profile))?.ovr != null);
          const from = mean(members.map(profile => baseline.get(profileKey(profile))?.ovr));
          const to = mean(members.map(profile => profile.ovr));
          return <tr key={group}><th scope="row">{group}</th><td>{members.length}</td><td>{format(from)}</td><td>{format(to)}</td><td>{diff(from, to)}</td></tr>;
        })}
      </Table>
      <Table caption="선수별 대표 역할 및 OVR" headers={['선수 · 신청', '라인업 위치',
        ...(role ? ['이 역할 점수 전 → 후', '이 역할 관측 범위 전 → 후'] : []),
        '대표 역할 전', '대표 역할 후', 'OVR 전 → 후', 'OVR 산출 역할', '변화']}>
        {profiles.map(profile => {
          const prior = baseline.get(profileKey(profile));
          const fromRole = role ? prior?.roleOptions?.find(option => option.id === role.id) : undefined;
          const toRole = role ? profile.roleOptions?.find(option => option.id === role.id) : undefined;
          return <tr key={profileKey(profile)}>
            <th scope="row">{profileLabel(profile)}</th><td>{location(profile.lineupPosition)}</td>
            {role && <><td><PairValue before={fromRole?.ovrScore} after={toRole?.ovrScore} /></td>
              <td>{percent(fromRole?.coverage)} → {percent(toRole?.coverage)}</td></>}
            <td>{prior?.role ?? '—'}</td><td>{profile.role ?? '—'}</td>
            <td><PairValue before={prior?.ovr} after={profile.ovr} /></td>
            <td>{profile.ovrRole?.name ?? '—'}{profile.ovrRole ? ` · ${percent(profile.ovrRole.coverage)}` : ''}</td>
            <td>{diff(prior?.ovr, profile.ovr)}</td>
          </tr>;
        })}
      </Table>
  </details>;
}

export function ValueModelPanel({ catalog }: Pick<PanelProps, 'catalog'>) {
  return <Panel title="가치 모델">
    <Table caption="가치 모델 정의" headers={['모델', '기대효과', '연결 액션']}>
      {catalog.valueModels.map(model => <tr key={model.id}>
        <th scope="row">{model.name}</th><td>{model.description}</td>
        <td>{catalog.actions.filter(action => action.modelIds.includes(model.id)).length}개</td>
      </tr>)}
    </Table>
  </Panel>;
}
