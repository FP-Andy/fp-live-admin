'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { apiJson, FpcError } from '../../../lib/api';
import { errorMessage } from '../../../lib/error-messages';
import ErrorNotice from '../../ErrorNotice';
import { labVersionHref, type LabCanonical, type LabReleaseManifest, type LabVersionInfo } from './lab-model';
import styles from './lab.module.css';

const API = '/fpa/xfp-lab';
const versionName = (id: number | null) => id == null ? '기본 정본' : `버전 #${id}`;
const count = new Intl.NumberFormat('ko-KR');

type Verification = { status: 'loading' | 'missing' | 'error' } | { status: 'ready'; manifest: LabReleaseManifest };

export function LabRelease({ version, selectedRequests, locked, current, onPromote }: {
  version: LabVersionInfo; selectedRequests: number[] | null; locked: boolean; current: LabCanonical | null;
  onPromote: () => void;
}) {
  const [verification, setVerification] = useState<Verification>({ status: 'loading' });
  const [refresh, setRefresh] = useState(0);
  const [useSelected, setUseSelected] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const releasePath = `${API}/versions/${version.id}/release`;
  const versionHref = labVersionHref(version.id);
  const summary = verification.status === 'ready' ? verification.manifest.verification.summary : null;
  const sampleCounts = summary && [
    ['requestCount', '신청', '건'], ['replayEventCount', '이벤트', '건'], ['distinctPlayerCount', '선수', '명'],
  ].flatMap(([key, label, unit]) => {
    const value = summary[key];
    return typeof value === 'number' ? [`${label} ${count.format(value)}${unit}`] : [];
  });

  useEffect(() => {
    const controller = new AbortController();
    setVerification({ status: 'loading' });
    setError('');
    void apiJson<LabReleaseManifest>(releasePath, { cache: 'no-store', signal: controller.signal })
      .then(manifest => {
        if (!controller.signal.aborted) setVerification({ status: 'ready', manifest });
      })
      .catch(err => {
        if (controller.signal.aborted) return;
        if (err instanceof FpcError && err.status === 404) setVerification({ status: 'missing' });
        else {
          setVerification({ status: 'error' });
          setError(errorMessage(err, '저장본의 검증 기록을 불러오지 못했습니다.'));
        }
      });
    return () => controller.abort();
  }, [releasePath, refresh]);

  async function verify() {
    if (locked || verifying || verification.status !== 'missing') return;
    setVerifying(true);
    setError('');
    setFeedback('');
    try {
      const manifest = await apiJson<LabReleaseManifest>(releasePath, {
        method: 'POST', body: JSON.stringify(useSelected && selectedRequests?.length ? { requestIds: selectedRequests } : {}),
      });
      setVerification({ status: 'ready', manifest });
      setFeedback('같은 표본으로 재현할 수 있도록 검증 기록을 저장했습니다.');
    } catch (err) {
      setError(errorMessage(err, '저장본을 검증하지 못했습니다.'));
    } finally {
      setVerifying(false);
    }
  }

  async function copyLink() {
    setFeedback('');
    try {
      await navigator.clipboard.writeText(new URL(versionHref, window.location.origin).href);
      setFeedback(`버전 #${version.id} 링크를 복사했습니다.`);
    } catch {
      setFeedback('자동 복사가 되지 않았습니다. 버전 링크를 열어 주소를 복사해 주세요.');
    }
  }

  return <div className={styles.inset}>
    <div className={styles.heading}>
      <h4>저장본 #{version.id} · 재현 검증</h4>
      <div className={styles.controls}>
        <Link href={versionHref}>버전 링크 열기</Link>
        <button type="button" onClick={() => void copyLink()}>링크 복사</button>
      </div>
    </div>
    {verification.status === 'ready' ? <>
      <p className={styles.description}>
        <strong>검증 완료</strong> · {verification.manifest.verification.scope === 'all' ? '전체 FPC 경기'
          : verification.manifest.verification.requestIds.map(id => `#${id}`).join(' · ')}
        {' · 당시 정본 '}{versionName(verification.manifest.verification.baselineVersionId)}
      </p>
      {!!sampleCounts?.length && <p className="field-help">{sampleCounts.join(' · ')}</p>}
      <p className="field-help">
        표본 <code title={verification.manifest.verification.snapshotId}>{verification.manifest.verification.snapshotId.slice(0, 16)}</code>
        {' · 설정 해시 '}<code title={verification.manifest.policyHash}>{verification.manifest.policyHash.slice(0, 16)}</code>
      </p>
      <p className="field-help">MCP에서 <code>get_xfp_lab_release_manifest</code>에 <code>versionId: {version.id}</code>를 전달하면 검증 기록을 읽을 수 있습니다.</p>
      {current?.versionId === version.id ? <span className="status-pill tech">현재 Lab 정본</span>
        : <button className="primary" type="button" disabled={locked || !current} onClick={onPromote}>Lab 정본으로 지정</button>}
    </> : verification.status === 'missing' ? <>
      <p className={styles.description}>아직 검증 기록이 없습니다. 저장본의 경기 범위로 검증합니다.</p>
      {!!selectedRequests?.length && <label className={styles.replayOption}>
        <input type="checkbox" checked={useSelected} disabled={locked || verifying} onChange={event => setUseSelected(event.target.checked)} />
        <span>현재 선택한 신청 {selectedRequests.length}건으로 검증</span>
      </label>}
      <button type="button" disabled={locked || verifying} onClick={() => void verify()}>
        {verifying ? '실경기 검증 중…' : '저장본 검증'}
      </button>
    </> : verification.status === 'error'
      ? <button type="button" disabled={locked} onClick={() => setRefresh(value => value + 1)}>검증 상태 다시 확인</button>
      : <p className="field-help" role="status">검증 상태를 확인 중입니다.</p>}
    {feedback && <p className="field-help" role="status">{feedback}</p>}
    <ErrorNotice message={error} />
  </div>;
}

export async function updateLabCanonical(current: LabCanonical, versionId: number | null) {
  return apiJson<LabCanonical>(`${API}/canonical`, {
    method: 'PUT', body: JSON.stringify({ versionId, expectedRevision: current.revision }),
  });
}
