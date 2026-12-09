'use client';

// System 화면 GPU 카드의 비용 표시 (2026-12-09). 켜 둘 때마다 돈이 나간다는 걸 바로 보이게 한다.
// 숫자는 서버(gpu_cost.summary)가 준 켜진 시간 × 단가. 켜져 있으면 받은 뒤 지난 시간만큼 화면에서 더한다.

import { useEffect, useState, type ReactNode } from 'react';

export type GpuCost = {
  usd_per_hour: number;
  krw_per_usd: number;
  month: string; // "2026-12" (한국 날짜 기준)
  month_start: string;
  month_hours: number;
  month_usd: number;
  running: { since: string; hours: number; usd: number } | null;
  server_now: string;
};

// 한 번 받은 값에 화면에서 더해 주는 최대 시간 — 새로 받지 못하면 그 뒤로는 늘리지 않는다.
const MAX_LOCAL_EXTRA_HOURS = 20 / 60;

export function formatUsd(usd: number) {
  return `$${usd.toFixed(2)}`;
}

export function formatKrw(usd: number, rate: number) {
  const krw = usd * rate;
  if (krw >= 10_000) return `약 ${(krw / 10_000).toFixed(1).replace(/\.0$/, '')}만 원`;
  if (krw >= 1_000) return `약 ${(Math.round(krw / 10) * 10).toLocaleString('ko-KR')}원`;
  return `약 ${Math.round(krw).toLocaleString('ko-KR')}원`;
}

export function formatDuration(hours: number) {
  const minutes = Math.floor(hours * 60);
  if (minutes < 1) return '1분 미만';
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  if (!h) return `${m}분`;
  return m ? `${h}시간 ${m}분` : `${h}시간`;
}

function monthLabel(month: string) {
  const value = Number(month.slice(5, 7));
  return value ? `${value}월` : month;
}

function useReceivedAt(cost: GpuCost | null | undefined) {
  // 서버 값을 받은 시각(이 브라우저 시계). 1분마다 다시 그려 숫자가 늘어나는 게 보이게 한다.
  const [receivedAt, setReceivedAt] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    setReceivedAt(Date.now());
    setNow(Date.now());
  }, [cost?.server_now]);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  return Math.min(MAX_LOCAL_EXTRA_HOURS, Math.max(0, (now - receivedAt) / 3_600_000));
}

export function GpuCostPanel({ cost, gpuState }: { cost?: GpuCost | null; gpuState?: string | null }) {
  const extra = useReceivedAt(cost);
  if (!cost) return null;
  const rate = cost.krw_per_usd;
  const running = cost.running;
  const addHours = running ? extra : 0;
  const monthHours = cost.month_hours + addHours;
  const monthUsd = monthHours * cost.usd_per_hour;
  const hourlyText = `시간당 $${cost.usd_per_hour} (${formatKrw(cost.usd_per_hour, rate)})`;
  const state = (gpuState || '').toLowerCase();

  let now: ReactNode;
  if (running) {
    const hours = running.hours + extra;
    const usd = hours * cost.usd_per_hour;
    now = (
      <>
        <strong style={{ color: 'var(--warning)' }}>지금 켜진 지 {formatDuration(hours)} · {formatUsd(usd)} ({formatKrw(usd, rate)})</strong>
        <span className="muted"> · {hourlyText}</span>
      </>
    );
  } else if (state === 'running' || state === 'pending') {
    now = <span>{state === 'pending' ? '켜는 중' : '켜져 있음'} — {hourlyText}</span>;
  } else if (state === 'stopping' || state === 'shutting-down') {
    now = <span>끄는 중 — 이제 비용 안 나감</span>;
  } else {
    now = <span style={{ color: 'var(--success)' }}>꺼져 있음 — 비용 안 나감</span>;
  }

  return (
    <div
      className="grid"
      style={{ gap: 4, padding: '10px 12px', borderRadius: 10, border: '1px solid var(--border-emphasis)', background: 'var(--accent-soft)' }}
      data-testid="gpu-cost"
    >
      <div style={{ fontSize: 16 }}>
        <strong>{monthLabel(cost.month)} GPU 비용 {formatUsd(monthUsd)} ({formatKrw(monthUsd, rate)})</strong>
        <span className="muted"> · 켜진 시간 {monthHours.toFixed(1)}시간</span>
      </div>
      <div>{now}</div>
      <div className="muted" style={{ fontSize: 12 }}>
        환율 {rate.toLocaleString('ko-KR')}원 기준 · 온디맨드 단가 추정, 실제 청구와 조금 다를 수 있음 · 디스크 보관비는 따로
      </div>
    </div>
  );
}

export function GpuHourlyHint({ cost, gpuState }: { cost?: GpuCost | null; gpuState?: string | null }) {
  // [켜기] 옆 — 켜기 전에 시간당 값을 보게 한다. 켜져 있으면 위 비용 줄에 이미 보이므로 숨긴다.
  if (!cost || cost.running || (gpuState || '').toLowerCase() === 'running') return null;
  return <span className="muted">켜면 시간당 {formatKrw(cost.usd_per_hour, cost.krw_per_usd)} (${cost.usd_per_hour})</span>;
}
