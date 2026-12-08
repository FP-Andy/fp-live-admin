'use client';

import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { apiJson, FpcError } from '../../../lib/api';
import { errorMessage } from '../../../lib/error-messages';
import ErrorNotice from '../../ErrorNotice';
import { LabRelease, updateLabCanonical } from './LabRelease';
import type { LabCanonical, LabChanges, LabSavedVersion, LabScope, LabVersionInfo } from './lab-model';
import styles from './lab.module.css';

const API = '/fpa/xfp-lab/versions';
const dateLabel = new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit',
});

type Page = { versions: LabVersionInfo[]; nextBefore: number | null };
type McpCredential = { token: string; expiresAt: string };
type Props = {
  scope: LabScope; requestIds: number[] | null; changes: LabChanges; canSave: boolean; comparing: boolean;
  canonical: LabCanonical | null; onCanonicalChange: (value: LabCanonical) => void;
  onCanonicalRefresh: () => Promise<LabCanonical | null>;
  onLoad: (version: LabSavedVersion) => void;
};

export function LabVersions({ scope, requestIds, changes, canSave, comparing, canonical, onCanonicalChange,
  onCanonicalRefresh, onLoad }: Props) {
  const [versions, setVersions] = useState<LabVersionInfo[]>([]);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [selected, setSelected] = useState('');
  const [name, setName] = useState('');
  const [busy, setBusy] = useState<'list' | 'save' | 'load' | 'canonical' | null>('list');
  const [listFailed, setListFailed] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [error, setError] = useState('');
  const [issuing, setIssuing] = useState(false);
  const [credential, setCredential] = useState<McpCredential | null>(null);
  const [mcpFeedback, setMcpFeedback] = useState('');
  const [mcpError, setMcpError] = useState('');
  const chosen = versions.find(version => String(version.id) === selected);
  const canRestore = !!canonical && canonical.revision > 0 && canonical.previousVersionId !== canonical.versionId;

  const list = useCallback(async (before: number | null, signal?: AbortSignal) => {
    setBusy('list');
    setError('');
    setListFailed(false);
    try {
      const page = await apiJson<Page>(before == null ? API : `${API}?before=${before}`, { signal });
      setVersions(current => before == null ? page.versions : [...current, ...page.versions]);
      setNextBefore(page.nextBefore);
    } catch (err) {
      if (signal?.aborted) return;
      setListFailed(true);
      setError(errorMessage(err, '저장한 개선본을 조회하지 못했습니다.'));
    } finally {
      if (!signal?.aborted) setBusy(null);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void list(null, controller.signal);
    return () => controller.abort();
  }, [list]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || comparing || !canSave || !name.trim() || scope === 'selected' && !requestIds?.length) return;
    setBusy('save');
    setError('');
    setFeedback('');
    try {
      const stored = await apiJson<LabVersionInfo>(API, {
        method: 'POST', body: JSON.stringify({ name: name.trim(), scope, requestIds: scope === 'all' ? [] : requestIds, changes }),
      });
      setVersions(current => [stored, ...current]);
      setSelected(String(stored.id));
      setName('');
      setFeedback(`‘${stored.name}’을(를) FPC에 저장했습니다.`);
    } catch (err) {
      setError(errorMessage(err, '개선본을 FPC에 저장하지 못했습니다.'));
    } finally {
      setBusy(null);
    }
  }

  async function load() {
    if (busy || comparing || !chosen) return;
    setBusy('load');
    setError('');
    setFeedback('');
    try {
      onLoad(await apiJson<LabSavedVersion>(`${API}/${chosen.id}`));
    } catch (err) {
      setError(errorMessage(err, '선택한 개선본을 불러오지 못했습니다.'));
    } finally {
      setBusy(null);
    }
  }

  async function changeCanonical(versionId: number | null, label: string, restore = false) {
    if (!canonical || busy || comparing || versionId === canonical.versionId) return;
    if (!window.confirm(`Lab 정본을 ${label}(으)로 ${restore ? '복원' : '변경'}할까요?\n이 설정은 이후 Lab 비교의 기준이 됩니다.`)) return;
    setBusy('canonical');
    setError('');
    setFeedback('');
    try {
      onCanonicalChange(await updateLabCanonical(canonical, versionId));
      setFeedback(`Lab 정본을 ${label}(으)로 ${restore ? '복원' : '변경'}했습니다.`);
    } catch (err) {
      if (err instanceof FpcError && err.status === 409) await onCanonicalRefresh();
      setError(errorMessage(err, 'Lab 정본을 변경하지 못했습니다.'));
    } finally {
      setBusy(null);
    }
  }

  async function issueCredential() {
    setIssuing(true);
    setMcpError('');
    setMcpFeedback('');
    try {
      setCredential(await apiJson<McpCredential>('/fpa/xfp-lab/mcp-token', { method: 'POST', body: '{}' }));
    } catch (err) {
      setMcpError(errorMessage(err, 'MCP 연결 키를 발급하지 못했습니다.'));
    } finally {
      setIssuing(false);
    }
  }

  async function copyCredential() {
    if (!credential) return;
    setMcpError('');
    try {
      await navigator.clipboard.writeText(credential.token);
      setCredential(null);
      setMcpFeedback('연결 키를 복사했습니다. 로컬 MCP 설정에 넣어 주세요.');
    } catch {
      setMcpError('자동으로 복사하지 못했습니다. 연결 키를 선택해 복사해 주세요.');
    }
  }

  return <section id="xfp-lab-saved-versions" className={`card card-panel ${styles.section}`} aria-labelledby="xfp-lab-versions-heading">
    <div>
      <h3 id="xfp-lab-versions-heading">FPC 저장본</h3>
      <p className={styles.description}>실험 설정과 경기 범위를 저장해 다른 브라우저에서도 불러올 수 있습니다. 점수는 경기를 불러올 때 다시 계산합니다.</p>
    </div>
    <form className={styles.controls} onSubmit={save}>
      <label className={`field-stack ${styles.requests}`}>
        <span className="field-label">새 버전 이름</span>
        <input value={name} maxLength={80} onChange={event => setName(event.target.value)} />
      </label>
      <button className="primary" type="submit" disabled={!!busy || comparing || !canSave || !name.trim() || scope === 'selected' && !requestIds?.length}>
        {busy === 'save' ? '저장 중…' : '새 버전 저장'}
      </button>
    </form>
    <div className={styles.controls}>
      <label className={`field-stack ${styles.requests}`}>
        <span className="field-label">저장한 개선본</span>
        <select value={selected} onChange={event => setSelected(event.target.value)} disabled={!versions.length || !!busy}>
          <option value="">{busy === 'list' ? '불러오는 중…' : versions.length ? '버전 선택' : '저장한 버전 없음'}</option>
          {versions.map(version => <option key={version.id} value={version.id}>
            #{version.id} · {version.name} · {version.authorName} · {dateLabel.format(new Date(version.createdAt))}
          </option>)}
        </select>
      </label>
      <button type="button" disabled={!chosen || !!busy || comparing} onClick={() => void load()}>
        {busy === 'load' ? '불러오는 중…' : '불러오기'}
      </button>
      {nextBefore != null && !listFailed && <button type="button" disabled={!!busy} onClick={() => void list(nextBefore)}>이전 버전 더 보기</button>}
      <button type="button" disabled={!!busy} onClick={() => void list(null)}>목록 새로고침</button>
    </div>
    {chosen && <p className={styles.description}>{chosen.scope === 'all' ? '전체 FPC 경기' : chosen.requestIds.map(id => `#${id}`).join(' · ')}</p>}
    {chosen && <LabRelease key={chosen.id} version={chosen} selectedRequests={scope === 'selected' ? requestIds : null}
      locked={!!busy || comparing} current={canonical}
      onPromote={() => void changeCanonical(chosen.id, `버전 #${chosen.id} ‘${chosen.name}’`)} />}
    {canonical && canRestore && <div className={styles.controls}>
      <button type="button" disabled={!!busy || comparing} onClick={() => void changeCanonical(canonical.previousVersionId,
        canonical.previousVersionId == null ? '기본 정본' : `버전 #${canonical.previousVersionId}`, true)}>
        이전 정본 복원 · {canonical.previousVersionId == null ? '기본 정본' : `#${canonical.previousVersionId}`}
      </button>
    </div>}
    {feedback && <p className="field-help" role="status">{feedback}</p>}
    <ErrorNotice message={error} />
    <div className={styles.heading}>
      <div>
        <h4>MCP 연결</h4>
        <p className={styles.description}>대화에서 실경기로 비교하고 FPC에 새 개선본을 저장합니다.</p>
      </div>
      {!credential && <button type="button" disabled={issuing} onClick={() => void issueCredential()}>
        {issuing ? '발급 중…' : 'MCP 연결 키 발급'}
      </button>}
    </div>
    {credential && <>
      <p className={styles.description}>이 키를 로컬 MCP 설정의 <code>FPC_XFP_LAB_MCP_TOKEN</code>에 넣어 주세요. {dateLabel.format(new Date(credential.expiresAt))}까지 또는 FPC 로그아웃 전까지 사용할 수 있습니다.</p>
      <div className={styles.controls}>
        <label className={`field-stack ${styles.requests}`}>
          <span className="field-label">MCP 연결 키</span>
          <input readOnly value={credential.token} spellCheck={false} autoComplete="off" onFocus={event => event.currentTarget.select()} />
        </label>
        <button type="button" onClick={() => void copyCredential()}>복사</button>
        <button type="button" onClick={() => setCredential(null)}>숨기기</button>
      </div>
    </>}
    {mcpFeedback && <p className="field-help" role="status">{mcpFeedback}</p>}
    <ErrorNotice message={mcpError} />
  </section>;
}
