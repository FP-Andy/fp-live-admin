'use client';

import Link from 'next/link';
import { useCallback, useEffect, useRef, useState } from 'react';
import { apiFetch, apiJson } from '../lib/api';
import { errorFromResponse, errorMessage } from '../lib/error-messages';

// 앱 서버 사양(평소 2코어 ↔ 다경기 4코어). 실제 끄기·켜기는 서버 밖 함수가 하고,
// 이 화면은 버튼·확인 창·재연결 안내·대시보드 배너만 맡는다.

type Mode = 'normal' | 'matchday' | 'other' | 'unknown';
type Action = 'scale_up' | 'scale_down';

type ResizeInfo = {
  configured: boolean;
  ok: boolean;
  state: string;
  instance_type?: string | null;
  mode: Mode;
  types?: { normal?: string; matchday?: string };
  mode_since?: string | null;
  resize?: {
    state?: string;
    in_progress?: boolean;
    target_type?: string | null;
    from_type?: string | null;
    started_at?: string | null;
    finished_at?: string | null;
    message?: string | null;
  };
  detail?: string | null;
};

type SafetyCheck = {
  key: string;
  label: string;
  blocked: boolean;
  detail: string;
  unknown: boolean;
  overridable: boolean;
  items: string[];
};

type HistoryRow = {
  id: string;
  actor_name?: string | null;
  created_at?: string | null;
  request?: Action | null;
  from_type?: string | null;
  target_type?: string | null;
  forced: boolean;
  reason?: string | null;
};

type ResizePayload = {
  ok: boolean;
  app_resize: ResizeInfo;
  next_action: Action;
  checks: SafetyCheck[];
  history: HistoryRow[];
};

const MODE_LABEL: Record<Mode, string> = {
  normal: '평소 모드 · 2코어',
  matchday: '다경기 모드 · 4코어',
  other: '기타 사양',
  unknown: '확인 안 됨',
};

const ACTION_LABEL: Record<Action, string> = {
  scale_up: '다경기 모드로 올리기',
  scale_down: '평소로 돌리기',
};

// 함수가 태그에 남긴 진행 상태 → 운영자가 읽을 말
const RESIZE_STATE_LABEL: Record<string, string> = {
  requested: '요청 받음',
  stopping: '끄는 중',
  modifying: '사양 바꾸는 중',
  starting: '켜는 중',
  rolling_back: '되돌리는 중',
  done: '바꾸기 끝남',
  rolled_back: '실패해서 원래대로 되돌림',
  failed: '실패',
  failed_off: '꺼진 채 멈춤',
};

function formatKst(value?: string | null) {
  if (!value) return '-';
  const date = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`);
  return date.toLocaleString('ko-KR', { timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
}

export function hoursSince(value?: string | null, now = Date.now()) {
  if (!value) return null;
  const at = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`).getTime();
  if (!Number.isFinite(at)) return null;
  return Math.max(0, (now - at) / 3_600_000);
}

function modeOfType(info: ResizeInfo | undefined, type?: string | null) {
  if (!type) return '-';
  if (type === info?.types?.normal) return '평소';
  if (type === info?.types?.matchday) return '다경기';
  return type;
}

// ---------------------------------------------------------------- 재연결 화면

type ReconnectPhase = 'waiting_down' | 'restarting' | 'reconnected' | 'slow';

function ReconnectOverlay({ action, startedAt }: { action: Action; startedAt: number }) {
  const [phase, setPhase] = useState<ReconnectPhase>('waiting_down');
  const [elapsed, setElapsed] = useState(0);
  const sawDown = useRef(false);

  useEffect(() => {
    let active = true;
    const tick = async () => {
      if (!active) return;
      const seconds = Math.floor((Date.now() - startedAt) / 1000);
      setElapsed(seconds);
      let up = false;
      try {
        const response = await fetch('/health', { cache: 'no-store', signal: AbortSignal.timeout(4000) });
        up = response.ok;
      } catch {
        up = false;
      }
      if (!active) return;
      if (!up) {
        sawDown.current = true;
        setPhase(seconds > 360 ? 'slow' : 'restarting');
        return;
      }
      if (sawDown.current) {
        setPhase('reconnected');
        active = false;
        window.setTimeout(() => window.location.reload(), 1200);
        return;
      }
      // 아직 꺼지기 전이다. 함수가 끄지도 못하고 끝냈으면(되돌림·실패) 기다릴 이유가 없다.
      if (seconds >= 20) {
        try {
          const data = await apiJson<ResizePayload>('/admin/app-resize?checks=false');
          const state = data.app_resize.resize?.state || '';
          if (['done', 'rolled_back', 'failed', 'failed_off'].includes(state)) {
            active = false;
            window.location.reload();
            return;
          }
        } catch {
          sawDown.current = true;
        }
      }
      if (seconds > 360) setPhase('slow');
    };
    void tick();
    const timer = window.setInterval(() => void tick(), 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [startedAt]);

  const minutes = Math.floor(elapsed / 60);
  const seconds = elapsed % 60;
  return (
    <div className="app-resize-overlay" role="alertdialog" aria-modal="true" aria-label="앱 서버 사양 바꾸는 중">
      <div className="app-resize-overlay-card card card-panel">
        <div className="sidebar-eyebrow">앱 서버</div>
        <h2>{action === 'scale_up' ? '다경기 모드로 올리는 중' : '평소 모드로 돌리는 중'}</h2>
        {phase === 'reconnected' ? (
          <p className="app-resize-overlay-lead">다시 연결됐습니다. 화면을 새로 불러옵니다.</p>
        ) : phase === 'slow' ? (
          <>
            <p className="app-resize-overlay-lead">예상보다 오래 걸립니다.</p>
            <p className="muted">서버가 켜지면 자동으로 이어집니다. 10분이 지나도 그대로면 대표님께 알려 주세요.</p>
            <button type="button" className="btn-secondary" onClick={() => window.location.reload()}>지금 새로고침</button>
          </>
        ) : (
          <>
            <p className="app-resize-overlay-lead">약 2분 뒤 다시 연결합니다.</p>
            <p className="muted">
              {phase === 'waiting_down' ? '서버를 끄기 시작했습니다.' : '서버를 다시 켜는 중입니다.'} 이 창은 닫지 말고 기다려 주세요.
            </p>
          </>
        )}
        <div className="app-resize-overlay-steps" aria-hidden="true">
          <span className={phase === 'waiting_down' ? 'active' : 'done'}>끄기</span>
          <span className={phase === 'restarting' || phase === 'slow' ? 'active' : phase === 'reconnected' ? 'done' : ''}>다시 켜기</span>
          <span className={phase === 'reconnected' ? 'active' : ''}>연결</span>
        </div>
        <div className="muted app-resize-overlay-time">{minutes}분 {String(seconds).padStart(2, '0')}초 지남</div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- 확인 창

function ResizeConfirmDialog({
  action,
  info,
  checks,
  busy,
  error,
  onConfirm,
  onCancel,
}: {
  action: Action;
  info: ResizeInfo;
  checks: SafetyCheck[];
  busy: boolean;
  error: string;
  onConfirm: (reason: string) => void;
  onCancel: () => void;
}) {
  const [reason, setReason] = useState('');
  const cancelRef = useRef<HTMLButtonElement>(null);
  const blocked = checks.filter((item) => item.blocked);
  const hard = blocked.filter((item) => !item.overridable);
  const needsReason = blocked.length > 0 && hard.length === 0;
  const canConfirm = hard.length === 0 && (!needsReason || reason.trim().length >= 4) && !busy;
  const target = action === 'scale_up' ? info.types?.matchday : info.types?.normal;

  useEffect(() => {
    cancelRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      event.stopPropagation();
      if (event.key === 'Escape' && !busy) onCancel();
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [busy, onCancel]);

  return (
    <div className="fcm-modal-backdrop" role="presentation" onClick={() => { if (!busy) onCancel(); }}>
      <div className="card card-panel fcm-modal confirm-dialog app-resize-dialog" role="alertdialog" aria-modal="true"
        aria-label={ACTION_LABEL[action]} onClick={(event) => event.stopPropagation()}>
        <h3>{action === 'scale_up' ? '다경기 모드로 올릴까요?' : '평소 모드로 돌릴까요?'}</h3>
        <div className="confirm-dialog-message">
          <p className="app-resize-warning">콘솔·FLA·쇼룸·앱 결과가 1~2분 끊깁니다.</p>
          <p>{action === 'scale_up' ? '4코어로 올립니다. 축구 여러 경기를 동시에 중계할 때만 쓰세요.' : '2코어로 돌립니다. 경기가 모두 끝났을 때 누르세요.'}</p>
          {target ? (
            <details className="app-resize-detail">
              <summary>자세히</summary>
              <span className="muted">서버 사양 {info.instance_type || '-'} → {target}</span>
            </details>
          ) : null}
        </div>
        {blocked.length ? (
          <div className="app-resize-blockers">
            <strong>{hard.length ? '지금은 바꿀 수 없습니다' : '지금 바꾸면 안 되는 이유'}</strong>
            <ul>
              {blocked.map((item) => (
                <li key={item.key}>
                  <span className="app-resize-check-label">{item.label}</span> {item.detail}
                  {item.items.length ? <span className="muted"> — {item.items.slice(0, 4).join(', ')}{item.items.length > 4 ? ' 외' : ''}</span> : null}
                </li>
              ))}
            </ul>
            {needsReason ? (
              <label className="app-resize-reason">
                <span>그래도 진행하는 이유 (기록에 남습니다)</span>
                <textarea value={reason} maxLength={500} rows={2} disabled={busy}
                  placeholder="예: 경기 시작 전 증설, 운영자에게 확인함"
                  onChange={(event) => setReason(event.target.value)} />
              </label>
            ) : null}
          </div>
        ) : null}
        {error ? <div className="form-error">{error}</div> : null}
        <div className="confirm-dialog-actions">
          <button ref={cancelRef} className="btn-secondary" disabled={busy} onClick={onCancel} type="button">취소</button>
          <button className="btn-danger" disabled={!canConfirm} onClick={() => onConfirm(reason.trim())} type="button">
            {busy ? '요청 중…' : needsReason ? '그래도 진행' : action === 'scale_up' ? '올리기' : '돌리기'}
          </button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- System 카드

export function AppResizeCard() {
  const [data, setData] = useState<ResizePayload | null>(null);
  const [loadError, setLoadError] = useState('');
  const [dialog, setDialog] = useState<{ action: Action; checks: SafetyCheck[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [dialogError, setDialogError] = useState('');
  const [reconnect, setReconnect] = useState<{ action: Action; startedAt: number } | null>(null);

  const load = useCallback(async () => {
    try {
      const next = await apiJson<ResizePayload>('/admin/app-resize');
      setData(next);
      setLoadError('');
      return next;
    } catch (error) {
      setLoadError(errorMessage(error, '앱 서버 사양을 불러오지 못했습니다.'));
      return null;
    }
  }, []);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => { if (!reconnect) void load(); }, 30000);
    return () => window.clearInterval(timer);
  }, [load, reconnect]);

  const open = async (action: Action) => {
    setDialogError('');
    const fresh = (await load()) || data;
    const checks = fresh && fresh.next_action === action ? fresh.checks : [];
    setDialog({ action, checks });
  };

  const submit = async (reason: string) => {
    if (!dialog) return;
    setBusy(true);
    setDialogError('');
    const force = dialog.checks.some((item) => item.blocked);
    try {
      const response = await apiFetch('/admin/app-resize', {
        method: 'POST',
        body: JSON.stringify({ action: dialog.action, force, reason: reason || null }),
      });
      if (response.status === 202) {
        setDialog(null);
        setReconnect({ action: dialog.action, startedAt: Date.now() });
        return;
      }
      if (response.status === 409) {
        const body = await response.json().catch(() => ({}));
        if (Array.isArray(body.checks)) setDialog({ action: dialog.action, checks: body.checks });
        if (!body.can_force) setDialogError(typeof body.detail === 'string' ? body.detail : '지금은 바꿀 수 없습니다.');
        return;
      }
      throw await errorFromResponse(response, '요청하지 못했습니다.');
    } catch (error) {
      setDialogError(errorMessage(error, '요청하지 못했습니다.'));
    } finally {
      setBusy(false);
    }
  };

  const info = data?.app_resize;
  const configured = Boolean(info?.configured);
  const inProgress = Boolean(info?.resize?.in_progress);
  const mode: Mode = info?.mode || 'unknown';
  const since = mode === 'matchday' ? hoursSince(info?.mode_since) : null;
  const resizeState = info?.resize?.state || '';
  const pillClass = !configured ? 'stopped' : mode === 'matchday' ? 'warning' : mode === 'normal' ? 'running' : 'stopped';
  const previewBlocked = (data?.checks || []).filter((item) => item.blocked && item.overridable);

  return (
    <section id="system-app-resize" className="card card-panel grid app-resize-card">
      <div className="section-heading">
        <div>
          <div className="sidebar-eyebrow">Infra</div>
          <h3 style={{ margin: 0 }}>앱 서버 사양</h3>
        </div>
        <span className={`status-pill ${pillClass}`}>{configured ? MODE_LABEL[mode] : '설정 안 됨'}</span>
      </div>
      {loadError ? <div className="form-error">{loadError}</div> : null}
      {!data && !loadError ? <div className="muted">불러오는 중…</div> : null}
      {data && !configured ? (
        <div className="muted" title="APP_RESIZE_CONTROL_URL · APP_RESIZE_CONTROL_TOKEN">
          아직 연결 전입니다. 설치가 끝나면 여기서 사양을 바꿀 수 있습니다.
        </div>
      ) : null}
      {data && configured ? (
        <>
          <div className="app-resize-now">
            <div>
              <span className="muted">지금</span>
              <strong>{MODE_LABEL[mode]}</strong>
              {since != null ? <span className="muted"> · 켠 지 {since < 1 ? '1시간 안 됨' : `${Math.floor(since)}시간`}</span> : null}
            </div>
            <span className="muted" title={info?.instance_type || ''}>{info?.state === 'running' ? '켜져 있음' : info?.state || '-'}</span>
          </div>
          <div className="muted">평소에는 2코어, 축구 여러 경기를 동시에 중계하는 날만 4코어로 올립니다. 바꿀 때마다 1~2분 끊깁니다.</div>
          {inProgress ? <div className="app-resize-note">지금 바꾸는 중입니다 · {RESIZE_STATE_LABEL[resizeState] || resizeState}</div> : null}
          {resizeState === 'rolled_back' ? (
            <div className="app-resize-note warn" title={info?.resize?.message || ''}>지난번 바꾸기가 실패해서 원래 사양으로 다시 켰습니다. ({formatKst(info?.resize?.finished_at)})</div>
          ) : null}
          {resizeState === 'failed' || resizeState === 'failed_off' ? (
            <div className="app-resize-note danger" title={info?.resize?.message || ''}>지난번 바꾸기가 실패했습니다. ({formatKst(info?.resize?.finished_at)})</div>
          ) : null}
          {!info?.ok ? <div className="app-resize-note warn" title={info?.detail || ''}>사양을 확인하지 못했습니다. 잠시 뒤 다시 시도하세요.</div> : null}
          {previewBlocked.length ? (
            <div className="app-resize-precheck">
              <span className="muted">지금 누르면 확인이 필요합니다:</span>{' '}
              {previewBlocked.map((item) => item.label).join(' · ')}
            </div>
          ) : null}
          <div className="app-resize-actions">
            <button type="button" className="btn-primary" disabled={!info?.ok || inProgress || mode === 'matchday' || busy}
              onClick={() => void open('scale_up')}>{ACTION_LABEL.scale_up}</button>
            <button type="button" className="btn-secondary" disabled={!info?.ok || inProgress || mode === 'normal' || busy}
              onClick={() => void open('scale_down')}>{ACTION_LABEL.scale_down}</button>
          </div>
        </>
      ) : null}
      {data?.history?.length ? (
        <details className="app-resize-history" open>
          <summary>마지막 변경 기록</summary>
          <ul>
            {data.history.map((row) => (
              <li key={row.id}>
                <span className="muted">{formatKst(row.created_at)}</span>{' '}
                {row.actor_name || '-'} · {modeOfType(info, row.from_type)} → {modeOfType(info, row.target_type)}
                {row.forced ? <span className="app-resize-forced" title={row.reason || ''}> · 그래도 진행: {row.reason}</span> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {dialog && info ? (
        <ResizeConfirmDialog action={dialog.action} info={info} checks={dialog.checks} busy={busy} error={dialogError}
          onConfirm={(reason) => void submit(reason)} onCancel={() => { if (!busy) setDialog(null); }} />
      ) : null}
      {reconnect ? <ReconnectOverlay action={reconnect.action} startedAt={reconnect.startedAt} /> : null}
    </section>
  );
}

// ---------------------------------------------------------------- 대시보드 배너

export function AppResizeBanner({ enabled }: { enabled: boolean }) {
  const [info, setInfo] = useState<ResizeInfo | null>(null);
  const [, setNow] = useState(0);

  useEffect(() => {
    if (!enabled) return;
    let active = true;
    const load = () => apiJson<ResizePayload>('/admin/app-resize?checks=false')
      .then((data) => { if (active) setInfo(data.app_resize); })
      .catch(() => { if (active) setInfo(null); });
    void load();
    const timer = window.setInterval(() => { void load(); setNow(Date.now()); }, 5 * 60 * 1000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [enabled]);

  if (!enabled || !info?.configured || info.mode !== 'matchday') return null;
  const since = hoursSince(info.mode_since);
  return (
    <div className="app-resize-banner" role="status">
      <strong>다경기 모드</strong>
      <span>경기가 끝나면 평소로 돌리세요{since != null ? ` (켠 지 ${since < 1 ? '1시간 안 됨' : `${Math.floor(since)}시간`})` : ''}</span>
      <Link className="app-resize-banner-link" href="/admin/system#system-app-resize">돌리러 가기</Link>
    </div>
  );
}
