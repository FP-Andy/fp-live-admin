'use client';

import AccessManagement from '../../../components/AccessManagement';
import AgentTokenManagement from '../../../components/AgentTokenManagement';
import { ConsoleSectionNav } from '../../../components/ConsoleTools';
import { useEffect, useState } from 'react';
import { apiFetch, apiJson, displayRole, type SessionUser } from '../../../lib/api';
import ErrorNotice from '../../../components/ErrorNotice';
import { GpuCostPanel, GpuHourlyHint, type GpuCost } from '../../../components/GpuCost';
import { errorFromResponse, errorMessage } from '../../../lib/error-messages';

type SystemInfo = {
  ok: boolean;
  time: string;
  streams_enabled: boolean;
  gateway_base: string | null;
  public_hls_base: string | null;
  system_monitor?: {
    enabled: boolean;
    slack_configured: boolean;
    schedule_configured: boolean;
    prematch_minutes: number;
    postmatch_minutes: number;
    active_check_seconds: number;
    idle_check_seconds: number;
  };
  app_server: ServerStatus;
  media_server: ServerStatus;
  highlight_worker: ServerStatus & {
    active_jobs?: number;
  };
  gpu_auto_stop?: GpuAutoStop;
  gpu_cost?: GpuCost | null;
  media_auto_stop?: MediaAutoStop;
  health: {
    gateway_ok: boolean;
    running_streams: number;
    active_matches: number;
    live_matches: number;
    streaming_matches: number;
    manual_matches: number;
    active_highlight_jobs: number;
  };
  alerts: Array<{
    severity: 'HIGH' | 'MEDIUM' | 'INFO';
    title: string;
    message: string;
  }>;
  recent_audits: Array<{
    id: string;
    actor_id?: string | null;
    actor_name?: string | null;
    actor_role?: string | null;
    action: string;
    target_type: string;
    target_id?: string | null;
    match_id?: string | null;
    severity: string;
    created_at: string;
  }>;
};

type ServerMetrics = {
  available?: boolean;
  cpu_average_percent?: number | null;
  cpu_max_percent?: number | null;
  memory_percent?: number | null;
  memory_used_gib?: number | null;
  memory_total_gib?: number | null;
  disk_percent?: number | null;
  disk_used_gib?: number | null;
  disk_total_gib?: number | null;
  sample_time?: string | null;
  detail?: string | null;
};

type ServerStatus = {
  configured?: boolean;
  ok: boolean;
  state: string;
  detail?: string | null;
  instance_id?: string | null;
  instance_name?: string | null;
  instance_type?: string | null;
  public_ip?: string | null;
  private_ip?: string | null;
  provider?: string | null;
  metrics?: ServerMetrics;
};

type GpuAutoStop = {
  enabled: boolean;
  auto_start?: boolean;
  idle_minutes: number;
  grace_minutes?: number;
  next_check_at?: string | null;
  busy_reasons?: string | null;
  warned_at?: string | null;
  stop_in_seconds?: number | null;
  start_pending_reason?: string | null;
  last_start_requested_at?: string | null;
  last_manual_stop_at?: string | null;
  slack_configured: boolean;
  skip_today: boolean;
  skip_by?: string | null;
  hold_until?: string | null;
  hold_reason?: string | null;
  hold_by?: string | null;
  last_state?: string | null;
  last_checked_at?: string | null;
  last_activity_at?: string | null;
  idle_for_minutes?: number | null;
  last_stop_requested_at?: string | null;
  last_decision?: string | null;
  last_error?: string | null;
};

// 미디어 서버 자동 끄기(media_auto_stop) — 서버가 상태 한 줄(line)을 만들어 준다.
type MediaAutoStop = {
  enabled: boolean;
  auto_start?: boolean;
  grace_minutes: number;
  idle_cap_minutes?: number;
  schedule_start?: boolean;
  line: string;
  hold_until?: string | null;
  hold_reason?: string | null;
  hold_by?: string | null;
  last_checked_at?: string | null;
  last_stop_requested_at?: string | null;
  last_start_requested_at?: string | null;
  last_error?: string | null;
};

// 서버 판단 코드(gpu_auto_stop.run_tick)를 운영자가 읽을 말로 바꾼다.
const GPU_AUTO_STOP_DECISIONS: Record<string, string> = {
  busy: 'GPU 작업 진행 중',
  idle_waiting: '작업 없음 · 기다리는 중',
  warned: '끄기 예고 보냄',
  warning: '끄기 예고 중',
  warn_cancelled: '예고 취소 · 다시 셈',
  min_on_hold: '켠 직후라 유지',
  started: '자동으로 켬',
  start_pending: '켜기 요청 보냄',
  start_failed: '켜기 요청 실패 · 다음 확인 때 다시 시도',
  start_after_stop: '끄는 중 · 꺼지면 다시 켬',
  manual_hold: '손으로 끈 직후 · 자동 켜기 잠시 멈춤',
  skipped_today: '오늘은 자동 종료 안 함',
  held: '자동 종료 잠시 끔',
  not_running: 'GPU 꺼짐',
  stopped: '자동으로 끔',
  stop_pending: '종료 요청 보냄',
  stop_failed: '종료 요청 실패 · 다음 확인 때 다시 시도',
  status_failed: '상태 확인 실패 · 다음 확인 때 다시 시도',
  fpa_unknown: 'FPA 분석 서버 확인 안 됨 · 보류',
};

function formatKst(value?: string | null) {
  return value ? new Date(value).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' }) : '-';
}

// 오늘이면 "오후 6:21", 다른 날이면 "12. 3. 오전 9:00" — 잠시 끄기 끝나는 시각 표시용.
// 0시 정각은 "오전 12:00"이 낮 12시로 읽히므로 "오늘 밤 12시(자정)"처럼 앞날의 밤 12시로 쓴다.
// "HH:MM"(한국 시각) → 그 시각의 UTC ISO. 이미 지난 시각이면 다음 날 같은 시각.
function kstTimeToIso(value: string): string | null {
  const match = /^(\d{2}):(\d{2})$/.exec(value);
  if (!match) return null;
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date());
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value);
  let at = Date.UTC(get('year'), get('month') - 1, get('day'), Number(match[1]) - 9, Number(match[2]));
  if (at <= Date.now()) at += 24 * 60 * 60 * 1000;
  return new Date(at).toISOString();
}

function formatKstShort(value?: string | null) {
  if (!value) return '-';
  const date = new Date(value);
  const day = (d: Date) => d.toLocaleDateString('ko-KR', { timeZone: 'Asia/Seoul' });
  const hm = date.toLocaleTimeString('en-GB', { timeZone: 'Asia/Seoul', hour: '2-digit', minute: '2-digit' });
  if (hm === '00:00') {
    const eve = new Date(date.getTime() - 60_000);
    const label = day(eve) === day(new Date())
      ? '오늘'
      : eve.toLocaleDateString('ko-KR', { timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric' });
    return `${label} 밤 12시(자정)`;
  }
  const time = date.toLocaleTimeString('ko-KR', { timeZone: 'Asia/Seoul', hour: 'numeric', minute: '2-digit' });
  return day(date) === day(new Date()) ? time : `${date.toLocaleDateString('ko-KR', { timeZone: 'Asia/Seoul', month: 'numeric', day: 'numeric' })} ${time}`;
}

type ResourceCardProps = {
  title: string;
  subtitle: string;
  server?: ServerStatus | null;
  showMemory?: boolean;
  showDisk?: boolean;
};

function formatPercent(value?: number | null) {
  return typeof value === 'number' ? `${value.toFixed(1)}%` : '-';
}

function formatGib(used?: number | null, total?: number | null) {
  if (typeof used !== 'number' || typeof total !== 'number') return '-';
  return `${used.toFixed(1)} / ${total.toFixed(1)} GiB`;
}

function metricLevel(value?: number | null) {
  if (typeof value !== 'number') return 'muted';
  if (value >= 85) return 'danger';
  if (value >= 70) return 'warning';
  return 'ok';
}

function ResourceBar({ label, value }: { label: string; value?: number | null }) {
  const level = metricLevel(value);
  const width = typeof value === 'number' ? Math.max(0, Math.min(100, value)) : 0;
  return (
    <div className="resource-bar-row">
      <div className="resource-bar-label">
        <span>{label}</span>
        <strong>{formatPercent(value)}</strong>
      </div>
      <div className="resource-bar-track">
        <div className={`resource-bar-fill ${level}`} style={{ width: `${width}%` }} />
      </div>
    </div>
  );
}

function ResourceCard({ title, subtitle, server, showMemory = false, showDisk = false }: ResourceCardProps) {
  const metrics = server?.metrics || {};
  const isRunning = server?.state === 'running';
  const statusClass = isRunning ? 'running' : server?.state === 'stopped' ? 'stopped' : 'warning';
  return (
    <div className="resource-card">
      <div className="resource-card-head">
        <div>
          <div className="sidebar-eyebrow">{subtitle}</div>
          <h4>{title}</h4>
        </div>
        <span className={`status-pill ${statusClass}`}>{server?.state || 'unknown'}</span>
      </div>
      <div className="resource-meta">
        <span>{server?.instance_name || '-'}</span>
        <span>{server?.instance_type || server?.provider || '-'}</span>
        <span>{server?.private_ip || server?.public_ip || '-'}</span>
      </div>
      <ResourceBar label="CPU avg" value={metrics.cpu_average_percent} />
      {typeof metrics.cpu_max_percent === 'number' ? <ResourceBar label="CPU peak" value={metrics.cpu_max_percent} /> : null}
      {showMemory ? (
        <>
          <ResourceBar label="Memory" value={metrics.memory_percent} />
          <div className="resource-small">{formatGib(metrics.memory_used_gib, metrics.memory_total_gib)}</div>
        </>
      ) : null}
      {showDisk ? (
        <>
          <ResourceBar label="Disk" value={metrics.disk_percent} />
          <div className="resource-small">{formatGib(metrics.disk_used_gib, metrics.disk_total_gib)}</div>
        </>
      ) : null}
      {!metrics.available && server?.state === 'running' ? (
        <div className="resource-small warning-text">{metrics.detail || 'No recent metric data'}</div>
      ) : null}
      {metrics.sample_time ? (
        <div className="resource-small">
          sample {new Date(metrics.sample_time).toLocaleString('ko-KR', { hour12: false, timeZone: 'Asia/Seoul' })}
        </div>
      ) : null}
    </div>
  );
}

export default function SystemPage() {
  const [sessionUser, setSessionUser] = useState<SessionUser | null>(null);
  const [systemInfo, setSystemInfo] = useState<SystemInfo | null>(null);
  const [error, setError] = useState('');
  const [actionMessage, setActionMessage] = useState('');
  const [submittingAction, setSubmittingAction] = useState('');
  const [holdReason, setHoldReason] = useState('');
  const [holdTime, setHoldTime] = useState('');
  // GPU 카드 안에서만 보이는 결과·오류(페이지 전체 오류 화면으로 바꾸지 않는다).
  const [gpuNotice, setGpuNotice] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null);
  useEffect(() => {
    // 결과 문구는 잠깐만 — 시간이 지나 상태가 바뀐 뒤에도 옛 문구가 남지 않게.
    if (!gpuNotice) return undefined;
    const timer = window.setTimeout(() => setGpuNotice(null), 10_000);
    return () => window.clearTimeout(timer);
  }, [gpuNotice]);

  const load = async () => {
    const [user, info] = await Promise.all([
      apiJson<SessionUser>('/session/me'),
      apiJson<SystemInfo>('/admin/system'),
    ]);
    setSessionUser(user);
    setSystemInfo(info);
    setError('');
  };

  useEffect(() => {
    let active = true;

    const loadIfActive = () => load()
      .then(() => {
        if (!active) return;
      })
      .catch((loadError) => {
        if (!active) return;
        setError(errorMessage(loadError, 'System dashboard unavailable'));
      });

    loadIfActive();
    const timer = window.setInterval(loadIfActive, 15000);

    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  // 미디어 서버 "자동 끄기 잠시 끄기" — 정한 시각이 지나면 저절로 풀린다.
  const setMediaHold = async (choice: string | null) => {
    if (submittingAction) return;
    setSubmittingAction('media-hold');
    setActionMessage('');
    setError('');
    try {
      const body = choice === 'midnight' ? { untilMidnight: true } : choice ? { minutes: Number(choice) } : {};
      const response = await apiFetch('/admin/media-auto-stop/hold', { method: 'POST', body: JSON.stringify(body) });
      if (!response.ok) throw await errorFromResponse(response, '자동 끄기 설정을 바꾸지 못했습니다.');
      await load();
      setActionMessage(choice ? '정한 시각까지 미디어 서버를 자동으로 끄지 않습니다.' : '미디어 서버 자동 끄기를 다시 켰습니다.');
    } catch (actionError) {
      setError(errorMessage(actionError, '자동 끄기 설정을 바꾸지 못했습니다.'));
    } finally {
      setSubmittingAction('');
    }
  };

  const runMediaAction = async (action: 'start' | 'stop') => {
    if (submittingAction) return;

    const isStop = action === 'stop';
    if (isStop) {
      const ok = window.confirm('Media server를 중지할까요? STREAM 경기나 RUNNING 스트림이 남아 있으면 차단될 수 있습니다.');
      if (!ok) return;
    }

    setSubmittingAction(`media-${action}`);
    setActionMessage('');
    setError('');
    try {
      let response = await apiFetch(`/admin/ec2/media-${action}`, {
        method: 'POST',
      });

      if (response.status === 409 && isStop) {
        const detail = (await errorFromResponse(response, {})).message;
        const confirmLive = window.confirm(`${detail}\n\n그래도 중지할까요?`);
        if (!confirmLive) {
          setSubmittingAction('');
          return;
        }
        response = await apiFetch(`/admin/ec2/media-stop?confirm_live_action=true`, {
          method: 'POST',
        });
      }

      if (!response.ok) {
        throw await errorFromResponse(response, `Media ${action} failed`);
      }

      await load();
      setActionMessage(action === 'start' ? 'Media server start 요청을 보냈습니다.' : 'Media server stop 요청을 보냈습니다.');
    } catch (actionError) {
      setError(errorMessage(actionError, `Media ${action} failed`));
    } finally {
      setSubmittingAction('');
    }
  };

  const setGpuAutoStopSkip = async (skip: boolean) => {
    if (submittingAction) return;
    setSubmittingAction('gpu-auto-stop');
    setActionMessage('');
    setError('');
    try {
      const response = await apiFetch('/admin/gpu-auto-stop/skip-today', {
        method: 'POST',
        body: JSON.stringify({ skip }),
      });
      if (!response.ok) {
        throw await errorFromResponse(response, '자동 종료 설정을 바꾸지 못했습니다.');
      }
      await load();
      setActionMessage(skip ? '오늘은 GPU를 자동으로 끄지 않습니다. 내일 0시(KST)에 다시 켜집니다.' : 'GPU 자동 종료를 다시 켰습니다.');
    } catch (actionError) {
      setError(errorMessage(actionError, '자동 종료 설정을 바꾸지 못했습니다.'));
    } finally {
      setSubmittingAction('');
    }
  };

  // "자동 종료 잠시 끄기" — 정한 시간이 지나면 저절로 풀린다(끄고 잊어도 GPU 가 계속 켜져 있지 않게).
  const setGpuHold = async (choice: string | null) => {
    if (submittingAction) return;
    const reason = holdReason.trim();
    if (choice && !reason) {
      setGpuNotice({ kind: 'error', text: '어떤 작업 때문에 끄는지 사유를 적어 주세요.' });
      return;
    }
    setSubmittingAction('gpu-hold');
    setGpuNotice(null);
    try {
      let body: Record<string, unknown> = {};
      if (choice === 'midnight') body = { untilMidnight: true, reason };
      else if (choice === 'time') {
        const until = kstTimeToIso(holdTime);
        if (!until) {
          setGpuNotice({ kind: 'error', text: '끝낼 시각을 골라 주세요.' });
          return;
        }
        body = { until, reason };
      } else if (choice) body = { minutes: Number(choice), reason };
      const response = await apiFetch('/admin/gpu-auto-stop/hold', { method: 'POST', body: JSON.stringify(body) });
      if (!response.ok) {
        throw await errorFromResponse(response, '자동 종료 설정을 바꾸지 못했습니다.');
      }
      await load();
      if (choice) setHoldReason('');
      setGpuNotice({ kind: 'ok', text: choice ? '정한 시간 동안 GPU를 자동으로 끄지 않습니다. 시간이 지나면 저절로 풀립니다.' : 'GPU 자동 종료를 다시 켰습니다.' });
    } catch (actionError) {
      setGpuNotice({ kind: 'error', text: errorMessage(actionError, '자동 종료 설정을 바꾸지 못했습니다.') });
    } finally {
      setSubmittingAction('');
    }
  };

  const keepGpuOn = async () => {
    if (submittingAction) return;
    setSubmittingAction('gpu-keep');
    setGpuNotice(null);
    try {
      const response = await apiFetch('/gpu-notice/keep-using', { method: 'POST', body: '{}' });
      if (!response.ok) throw await errorFromResponse(response, '계속 사용 요청을 보내지 못했습니다.');
      await load();
      setGpuNotice({ kind: 'ok', text: '끄기 예고를 취소했습니다. 지금부터 다시 셉니다.' });
    } catch (actionError) {
      setGpuNotice({ kind: 'error', text: errorMessage(actionError, '계속 사용 요청을 보내지 못했습니다.') });
    } finally {
      setSubmittingAction('');
    }
  };

  const runHighlightWorkerAction = async (action: 'start' | 'stop') => {
    if (submittingAction) return;

    const isStop = action === 'stop';
    if (isStop) {
      const activeJobs = systemInfo?.highlight_worker?.active_jobs || 0;
      const ok = window.confirm(`FHL GPU worker를 중지할까요?${activeJobs ? ` 현재 대기/처리 중인 작업 ${activeJobs}개가 있습니다.` : ''}`);
      if (!ok) return;
    }

    setSubmittingAction(`highlight-${action}`);
    setActionMessage('');
    setError('');
    try {
      let response = await apiFetch(`/admin/ec2/highlight-worker-${action}`, {
        method: 'POST',
      });

      if (response.status === 409 && isStop) {
        const detail = (await errorFromResponse(response, {})).message;
        const confirmLive = window.confirm(`${detail}\n\n그래도 중지할까요?`);
        if (!confirmLive) {
          setSubmittingAction('');
          return;
        }
        response = await apiFetch(`/admin/ec2/highlight-worker-stop?confirm_live_action=true`, {
          method: 'POST',
        });
      }

      if (!response.ok) {
        throw await errorFromResponse(response, `FHL GPU worker ${action} failed`);
      }

      await load();
      setActionMessage(action === 'start' ? 'FHL GPU worker start 요청을 보냈습니다.' : 'FHL GPU worker stop 요청을 보냈습니다.');
    } catch (actionError) {
      setError(errorMessage(actionError, `FHL GPU worker ${action} failed`));
    } finally {
      setSubmittingAction('');
    }
  };

  if (error) {
    return (
      <main className="page-stack console-page system-page console-flat">
        <section className="card card-panel grid">
        <h2 style={{ margin: 0 }}>System</h2>
        <ErrorNotice message={error} className="form-error" /><button onClick={() => void load()} type="button">다시 불러오기</button>
      </section>
      <AccessManagement />
      </main>
    );
  }

  return (
    <main className="page-stack console-page system-page console-flat">
      <ConsoleSectionNav items={[{ id: "system-access", label: "계정 · 접근" }, { id: "system-agent-tokens", label: "에이전트 토큰" }, { id: "system-health", label: "알림" }, { id: "system-resources", label: "서버 상태" }, { id: "system-media", label: "미디어 제어" }, { id: "system-worker", label: "GPU 제어" }, { id: "system-audit", label: "작업 이력" }]} />
      <AccessManagement />
      <AgentTokenManagement />
      <section id="system-health" className="card card-utility grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Health</div>
            <h3 style={{ margin: 0 }}>시스템 알림</h3>
          </div>
        </div>
        {(systemInfo?.alerts || []).length === 0 ? (
          <div className="muted">{systemInfo ? '현재 즉시 조치가 필요한 위험 신호는 감지되지 않았습니다.' : '시스템 상태를 불러오는 중입니다.'}</div>
        ) : (
          (systemInfo?.alerts || []).map((alert) => (
            <div
              key={`${alert.severity}-${alert.title}`}
              className={alert.severity === 'HIGH' ? 'form-error' : 'muted'}
              style={alert.severity === 'MEDIUM' ? { color: 'var(--warning)' } : undefined}
            >
              [{alert.severity}] {alert.title}: {alert.message}
            </div>
          ))
        )}
      </section>

      <section className="card card-panel grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Admin</div>
            <h2 style={{ margin: 0 }}>System Control</h2>
          </div>
          <span className="status-pill running chip-tag">{displayRole(sessionUser?.role) || 'ROLE'}</span>
        </div>
        <div className="muted">
          서버 자원, 송출 상태와 최근 작업 이력을 확인하고 미디어 서버와 GPU 작업자를 제어합니다.
        </div>
        <div className="metric-strip">

          <div className="metric-tile success">
            <span className="muted">Running Streams</span>
            <strong>{systemInfo?.health.running_streams ?? 0}</strong>
          </div>
          <div className="metric-tile">
            <span className="muted">Live Matches</span>
            <strong>{systemInfo?.health.live_matches ?? 0}</strong>
          </div>
          <div className="metric-tile">
            <span className="muted">Streaming Matches</span>
            <strong>{systemInfo?.health.streaming_matches ?? 0}</strong>
          </div>
          <div className="metric-tile">
            <span className="muted">Manual Matches</span>
            <strong>{systemInfo?.health.manual_matches ?? 0}</strong>
          </div>

          <div className="metric-tile">
            <span className="muted">FHL Jobs</span>
            <strong>{systemInfo?.health.active_highlight_jobs ?? 0}</strong>
          </div>
        </div>
      </section>

      <details className="console-disclosure"><summary>연결 주소 · 서버 구성</summary><div className="system-connection-info">
          <div className="metric-tile">
        <span className="muted">Gateway Linked</span>
        <strong>{systemInfo?.streams_enabled ? 'Yes' : 'No'}</strong>
      </div>
          <div className="metric-tile tech">
          <span className="muted">Gateway Base</span>
          <strong>{systemInfo?.gateway_base || 'Not set'}</strong>
        </div>
          <div className="metric-tile tech">
          <span className="muted">Public HLS Base</span>
          <strong>{systemInfo?.public_hls_base || 'Not set'}</strong>
        </div>
          <div className="metric-tile tech">
          <span className="muted">Media EC2</span>
          <strong>{systemInfo?.media_server?.state || 'unknown'}</strong>
        </div>
          <div className="metric-tile tech">
          <span className="muted">FHL GPU</span>
          <strong>{systemInfo?.highlight_worker?.state || 'unknown'}</strong>
        </div>
        </div>
      </details>

      <section id="system-resources" className="card card-panel grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Live Resources</div>
            <h3 style={{ margin: 0 }}>서버 자원 현황</h3>
          </div>
          <span className="status-pill tech chip-tag">15s refresh</span>
        </div>
        <div className="resource-grid">
          <ResourceCard title="App / API / DB" subtitle="live-admin-app" server={systemInfo?.app_server} showMemory showDisk />
          <ResourceCard title="Stream Gateway" subtitle="live-admin-media" server={systemInfo?.media_server} />
          <ResourceCard title="FHL GPU Worker" subtitle="fhl-gpu-worker" server={systemInfo?.highlight_worker} />
        </div>
        <div className="muted">
          Match Control의 3초 데이터 반영 주기는 유지합니다. 이 대시보드만 별도로 15초마다 서버 상태를 갱신합니다.
        </div>
        <div className="resource-meta">
          <span className={`status-pill ${systemInfo?.system_monitor?.enabled ? 'running' : 'stopped'}`}>
            monitor {systemInfo?.system_monitor?.enabled ? 'on' : 'off'}
          </span>
          <span className={`status-pill ${systemInfo?.system_monitor?.slack_configured ? 'running' : 'warning'}`}>
            slack webhook {systemInfo?.system_monitor?.slack_configured ? 'ready' : 'not set'}
          </span>
          <span className="muted">
            경기 시작 {systemInfo?.system_monitor?.prematch_minutes ?? 30}분 전부터 감시 · 경기 후 {systemInfo?.system_monitor?.postmatch_minutes ?? 180}분까지 유지
          </span>
        </div>
      </section>

      <section id="system-media" className="card card-panel grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Infra</div>
            <h3 style={{ margin: 0 }}>Media Server Control</h3>
          </div>
          <span className={`status-pill ${systemInfo?.media_server?.ok ? 'running' : 'stopped'}`}>
            {systemInfo?.media_server?.configured ? (systemInfo?.media_server?.state || 'unknown') : 'not configured'}
          </span>
        </div>
        {!systemInfo?.media_server?.configured ? (
          <div className="muted">
            <code>MEDIA_CONTROL_URL</code> 환경변수가 설정되지 않아 웹에서 media EC2를 제어할 수 없습니다. Lambda 또는 외부 control endpoint를 연결하면 이 영역이 활성화됩니다.
          </div>
        ) : (
          <>
            <div className="muted">
              provider: {systemInfo?.media_server?.provider || 'aws'} · instance: {systemInfo?.media_server?.instance_name || '-'} · public IP:{' '}
              {systemInfo?.media_server?.public_ip || '-'} · private IP: {systemInfo?.media_server?.private_ip || '-'}
            </div>
            <div className="muted">
              안전 가드: RUNNING 스트림 또는 STREAM 경기 존재 시 stop 요청은 기본 차단되며, 슈퍼어드민 확인 후에만 강제 실행됩니다.
            </div>
            {systemInfo?.media_auto_stop ? (() => {
              const mediaAuto = systemInfo.media_auto_stop;
              return (
                <div className="grid" style={{ gap: 6 }}>
                  <div>
                    <strong>자동 끄기</strong>{' '}
                    {mediaAuto.enabled ? mediaAuto.line : '꺼짐 (서버 설정 MEDIA_AUTO_STOP_ENABLED)'}
                  </div>
                  {mediaAuto.enabled ? (
                    <>
                      <div className="muted">
                        FLA 목록의 경기를 모두 보관하고 들어오는 스트림이 없으면 {mediaAuto.grace_minutes}분 뒤 끕니다
                        {mediaAuto.idle_cap_minutes ? ` · 보관 안 된 경기가 있어도 스트림·녹화가 ${mediaAuto.idle_cap_minutes / 60}시간 없으면 끕니다` : ''}
                        {mediaAuto.auto_start ? ' · 경기를 만들면 다시 켭니다' : ''}
                        {mediaAuto.schedule_start ? ' · 일정 1시간 전에 꺼져 있으면 켭니다' : ''} · 마지막 확인 {formatKst(mediaAuto.last_checked_at)}
                      </div>
                      {mediaAuto.last_error ? <div className="muted">확인 필요: {mediaAuto.last_error}</div> : null}
                      {mediaAuto.hold_until ? (
                        <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                          <span className="muted">{formatKstShort(mediaAuto.hold_until)}까지 자동으로 끄지 않음{mediaAuto.hold_by ? ` · ${mediaAuto.hold_by}` : ''}</span>
                          <button type="button" className="btn-secondary" onClick={() => void setMediaHold(null)} disabled={Boolean(submittingAction)}>
                            {submittingAction === 'media-hold' ? '보내는 중…' : '지금 다시 켜기'}
                          </button>
                        </div>
                      ) : (
                        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                          <span>자동 끄기 잠시 끄기</span>
                          {[['60', '1시간'], ['180', '3시간'], ['midnight', '오늘은 끄지 않음']].map(([value, label]) => (
                            <button key={value} type="button" className="btn-secondary" onClick={() => void setMediaHold(value)} disabled={Boolean(submittingAction)}>
                              {label}
                            </button>
                          ))}
                        </div>
                      )}
                    </>
                  ) : null}
                </div>
              );
            })() : null}
            {actionMessage ? <div className="muted">{actionMessage}</div> : null}
            {systemInfo?.media_server?.detail ? <div className="muted">detail: {systemInfo.media_server.detail}</div> : null}
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
              <button type="button" className="btn-primary" onClick={() => runMediaAction('start')} disabled={Boolean(submittingAction)}>
                {submittingAction === 'media-start' ? 'Working...' : 'Start Media Server'}
              </button>
              <button type="button" className="btn-danger" onClick={() => runMediaAction('stop')} disabled={Boolean(submittingAction)}>
                {submittingAction === 'media-stop' ? 'Working...' : 'Stop Media Server'}
              </button>
            </div>
          </>
        )}
      </section>

      <section id="system-worker" className="card card-panel grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Infra</div>
            <h3 style={{ margin: 0 }}>FHL GPU Worker Control</h3>
          </div>
          <span className={`status-pill ${systemInfo?.highlight_worker?.ok ? 'running' : 'stopped'}`}>
            {systemInfo?.highlight_worker?.configured ? (systemInfo?.highlight_worker?.state || 'unknown') : 'not configured'}
          </span>
        </div>
        {!systemInfo?.highlight_worker?.configured ? (
          <div className="muted">
            <code>HIGHLIGHT_WORKER_CONTROL_URL</code> 환경변수가 설정되지 않아 웹에서 FHL GPU worker를 제어할 수 없습니다.
          </div>
        ) : (
          <>
            <GpuCostPanel cost={systemInfo?.gpu_cost} gpuState={systemInfo?.highlight_worker?.state} />
            {systemInfo?.gpu_auto_stop ? (() => {
              const autoStop = systemInfo.gpu_auto_stop;
              return (
                <div className="grid" style={{ gap: 6 }}>
                  <div
                    title={autoStop.enabled ? `${autoStop.idle_minutes}분 동안 GPU 작업이 없으면 예고 후 ${autoStop.grace_minutes ?? 0}분 뒤 끕니다${autoStop.auto_start ? ' · GPU 작업이 들어오면 켭니다' : ''}` : undefined}
                  >
                    <strong>자동 끄기</strong>{' '}
                    {autoStop.enabled && autoStop.hold_until
                      ? `잠시 꺼 둠 · ${formatKstShort(autoStop.hold_until)}까지`
                      : autoStop.enabled
                      ? `켜짐${autoStop.idle_for_minutes != null ? ` · 작업 없이 ${Math.floor(autoStop.idle_for_minutes)}분째` : ''}`
                      : '꺼짐'}
                  </div>
                  {autoStop.enabled ? (
                    <>
                      {autoStop.busy_reasons ? <div className="muted">사용 중: {autoStop.busy_reasons}</div> : null}
                      {autoStop.start_pending_reason ? <div className="muted">꺼지면 다시 켭니다 — 이유: {autoStop.start_pending_reason}</div> : null}
                      {autoStop.warned_at ? (
                        <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                          <strong>끄기 예고 · {Math.ceil((autoStop.stop_in_seconds ?? 0) / 60)}분 안에 끕니다</strong>
                          <button type="button" className="btn-primary" onClick={() => void keepGpuOn()} disabled={Boolean(submittingAction)}>
                            {submittingAction === 'gpu-keep' ? '보내는 중…' : '계속 사용'}
                          </button>
                        </div>
                      ) : null}
                      {autoStop.last_error ? <div className="muted">확인 필요: {autoStop.last_error}</div> : null}
                      {autoStop.hold_until ? (
                        <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
                          <span className="muted">사유: {autoStop.hold_reason || '사유 없음'}{autoStop.hold_by ? ` · ${autoStop.hold_by}` : ''}</span>
                          <button type="button" className="btn-secondary" onClick={() => void setGpuHold(null)} disabled={Boolean(submittingAction)}>
                            {submittingAction === 'gpu-hold' ? '보내는 중…' : '지금 다시 켜기'}
                          </button>
                        </div>
                      ) : (
                        <details>
                        <summary className="muted" style={{ cursor: 'pointer' }}>자동 종료 잠시 끄기</summary>
                        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 6 }}>
                          <input
                            type="text"
                            value={holdReason}
                            maxLength={200}
                            placeholder="사유 (예: KBL 080 자세 일괄 작업)"
                            onChange={(event) => setHoldReason(event.target.value)}
                            style={{ minWidth: 240 }}
                            aria-label="자동 종료를 끄는 사유"
                          />
                          {[['60', '1시간'], ['180', '3시간'], ['360', '6시간'], ['midnight', '오늘 밤 12시(자정)까지']].map(([value, label]) => (
                            <button key={value} type="button" className="btn-secondary" onClick={() => void setGpuHold(value)} disabled={Boolean(submittingAction)}>
                              {label}
                            </button>
                          ))}
                          <span className="muted">또는</span>
                          <input
                            type="time"
                            value={holdTime}
                            onChange={(event) => setHoldTime(event.target.value)}
                            aria-label="자동 종료를 끌 끝 시각(한국 시간)"
                          />
                          <button type="button" className="btn-secondary" onClick={() => void setGpuHold('time')} disabled={Boolean(submittingAction) || !holdTime}>
                            이 시각까지
                          </button>
                        </div>
                        </details>
                      )}
                      {gpuNotice ? (
                        <div role={gpuNotice.kind === 'error' ? 'alert' : 'status'} style={{ color: gpuNotice.kind === 'error' ? 'var(--danger, #e5484d)' : undefined }} className={gpuNotice.kind === 'ok' ? 'muted' : undefined}>
                          {gpuNotice.text}
                        </div>
                      ) : null}
                      {autoStop.skip_today ? (
                        <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                          <input
                            type="checkbox"
                            checked
                            disabled={Boolean(submittingAction)}
                            onChange={() => void setGpuAutoStopSkip(false)}
                          />
                          오늘 자동 종료 안 함{autoStop.skip_by ? ` (${autoStop.skip_by})` : ''} — 풀려면 체크 해제
                        </label>
                      ) : null}
                    </>
                  ) : null}
                </div>
              );
            })() : null}
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
              <button type="button" className="btn-primary" onClick={() => runHighlightWorkerAction('start')} disabled={Boolean(submittingAction)}>
                {submittingAction === 'highlight-start' ? 'Working...' : 'Start FHL GPU Worker'}
              </button>
              <GpuHourlyHint cost={systemInfo?.gpu_cost} gpuState={systemInfo?.highlight_worker?.state} />
              <button type="button" className="btn-danger" onClick={() => runHighlightWorkerAction('stop')} disabled={Boolean(submittingAction)}>
                {submittingAction === 'highlight-stop' ? 'Working...' : 'Stop FHL GPU Worker'}
              </button>
            </div>
            {/* 12-09 승준 "정보가 과하다" — 운영 세부는 접어 둔다(필요할 때만 펼쳐 봄). */}
            <details className="muted" style={{ fontSize: 13 }}>
              <summary style={{ cursor: 'pointer' }}>자세히</summary>
              <div className="grid" style={{ gap: 4, marginTop: 6 }}>
                <div>
                  provider: {systemInfo?.highlight_worker?.provider || 'aws'} · instance: {systemInfo?.highlight_worker?.instance_name || '-'} · public IP:{' '}
                  {systemInfo?.highlight_worker?.public_ip || '-'} · private IP: {systemInfo?.highlight_worker?.private_ip || '-'}
                </div>
                <div>대기/처리 중 FHL 작업: {systemInfo?.highlight_worker?.active_jobs || 0}개. 작업이 있으면 stop 요청은 기본 차단됩니다.</div>
                {systemInfo?.highlight_worker?.detail ? <div>detail: {systemInfo.highlight_worker.detail}</div> : null}
                {systemInfo?.gpu_auto_stop?.enabled ? (
                  <>
                    <div>
                      자동 끄기 상태: {GPU_AUTO_STOP_DECISIONS[systemInfo.gpu_auto_stop.last_decision || ''] || systemInfo.gpu_auto_stop.last_decision || '-'}
                      {' '}· 마지막 확인 {formatKst(systemInfo.gpu_auto_stop.last_checked_at)} · 다음 확인 {formatKst(systemInfo.gpu_auto_stop.next_check_at)}
                    </div>
                    <div>
                      마지막 사용 {formatKst(systemInfo.gpu_auto_stop.last_activity_at)} · 마지막 자동 종료 {formatKst(systemInfo.gpu_auto_stop.last_stop_requested_at)} · 마지막 켜기 {formatKst(systemInfo.gpu_auto_stop.last_start_requested_at)}
                    </div>
                  </>
                ) : null}
              </div>
            </details>
          </>
        )}
      </section>

      <details className="console-disclosure"><summary>시스템 운영 순서</summary><section className="card card-utility grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Guide</div>
            <h3 style={{ margin: 0 }}>How To Use System Control</h3>
          </div>
        </div>

        <div className="muted">1. 먼저 `Media` 탭에서 현재 RUNNING 스트림, HLS 200 OK 여부, 재-attach 필요 여부를 확인합니다.</div>
        <div className="muted">2. 경기 중이거나 운영자가 실제 입력 중이면 여기서 서버를 건드리지 않습니다. 이 탭은 경기 중 대응용보다 경기 전/후 정리용에 가깝습니다.</div>
        <div className="muted">3. `MANUAL` 경기만 남아 있고, 스트리밍 매치가 0개이며, Media에서 RUNNING 스트림도 0개일 때만 영상 서버 종료를 검토합니다.</div>
        <div className="muted">4. attach 문제는 먼저 `Media`에서 `Re-attach`나 `HLS probe` 확인으로 처리하고, 그 뒤에도 안 풀릴 때만 서버 레벨 조치를 고려합니다.</div>
      </section></details>

      <details className="console-disclosure"><summary>서버 제어 전 확인 사항</summary><section className="card card-danger grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Safety</div>
            <h3 style={{ margin: 0 }}>Before You Touch Servers</h3>
          </div>
        </div>

        <div className="muted">끄면 안 되는 상황: 경기 중 송출 중, 운영자가 매치 페이지에서 작업 중, HLS가 아직 보고되고 있는 상황</div>
        <div className="muted">꺼도 될 가능성이 높은 상황: 모든 스트림이 STOPPED, Media에서 HLS probe가 의미 없거나 비활성, 오늘 운영이 끝난 뒤, MANUAL 경기만 남아 있는 상황</div>
        <div className="muted">가장 안전한 순서: `Stop Stream` 또는 `Stop All Streams` → 상태 재확인 → 그 다음에만 서버 종료</div>
        <div className="muted">향후 실제 서버 버튼을 붙일 때도, 바로 실행하지 않고 확인 문구와 조건 검사를 먼저 넣는 방향으로 확장하는 것이 안전합니다.</div>
      </section></details>

      <section id="system-audit" className="card card-utility grid">
        <div className="section-heading">
          <div>
            <div className="sidebar-eyebrow">Audit</div>
            <h3 style={{ margin: 0 }}>최근 작업 이력</h3>
          </div>
        </div>

        {(systemInfo?.recent_audits || []).length === 0 ? (
          <div className="muted">아직 기록된 운영 이벤트가 없습니다.</div>
        ) : (
          (systemInfo?.recent_audits || []).map((item) => (
            <div key={item.id} className="log-row">
              <div className="grid" style={{ gap: 4 }}>
                <strong>{item.action}</strong>
                <div className="muted">
                  actor: {item.actor_name || item.actor_id || 'system'} {item.actor_role ? `· ${displayRole(item.actor_role)}` : ''}
                </div>
                <div className="muted">
                  target: {item.target_type} {item.target_id || item.match_id || '-'}
                </div>
              </div>
              <div className="muted">
                {new Date(item.created_at).toLocaleString('ko-KR', { hour12: false, timeZone: 'Asia/Seoul' })}
              </div>
            </div>
          ))
        )}
      </section>
    </main>
  );
}
