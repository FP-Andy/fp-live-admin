'use client';

import { usePathname } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { isGpuNoticePage } from '../lib/gpuNoticePaths';

// GPU 자동 끄기 안내창 — 콘솔 전체에서 한 번만 띄운다(AdminShell). 동작은 코트사이드와 같은
// 모듈(public/kbl-grayzone/gpu-notice.mjs)을 쓰고, 오른쪽 위 상태 한 줄로 그린다(화면을 막지 않음, 12-07).
// GPU 를 실제로 쓰는 화면(lib/gpuNoticePaths)에서만 띄운다 — 태깅·경기 입력 화면을 가리지 않게(12-07).

type NoticeView = {
  kind: 'warning' | 'stopping' | 'stopped' | 'starting';
  text: string;
  /** 끄기 예고에서 남은 초(모듈이 1초마다 다시 계산해 넘긴다). */
  stopInSeconds?: number;
  keep: (() => Promise<void>) | null;
  dismiss: (() => void) | null;
  /** 오른쪽 위 X — 이번 끄기 주기 동안 창을 다시 안 띄운다(GPU 끄기는 그대로). 켜는 중에는 없다. */
  close?: (() => void) | null;
  /** 끄는 중·켜는 중 진행 막대(예상 시간 기준). */
  progress?: { percent: number; remainingSeconds: number; label: string } | null;
};

type NoticeModule = {
  startGpuNotice: (options: {
    surface: 'console';
    render: (view: NoticeView | null) => void;
    shouldShow: () => boolean;
    getPath: () => string;
  }) => { refresh: () => void; stop: () => void };
};


export default function GpuNotice() {
  const pathname = usePathname() || '';
  const pathRef = useRef(pathname);
  pathRef.current = pathname;
  const [view, setView] = useState<NoticeView | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let instance: { refresh: () => void; stop: () => void } | null = null;
    let cancelled = false;
    // 런타임에 public 파일을 그대로 불러온다(번들에 넣지 않음 — 코트사이드와 같은 파일).
    import(/* webpackIgnore: true */ '/kbl-grayzone/gpu-notice.mjs?mode=manual' as string)
      .then((mod: NoticeModule) => {
        if (cancelled) return;
        instance = mod.startGpuNotice({
          surface: 'console',
          render: setView,
          shouldShow: () => isGpuNoticePage(pathRef.current),
          getPath: () => pathRef.current,
        });
        (window as unknown as { __fpcGpuNotice?: unknown }).__fpcGpuNotice = instance;
      })
      .catch(() => { /* 안내창이 없어도 콘솔은 그대로 쓴다 */ });
    return () => {
      cancelled = true;
      instance?.stop();
      delete (window as unknown as { __fpcGpuNotice?: unknown }).__fpcGpuNotice;
    };
  }, []);

  useEffect(() => {
    // 화면을 옮기면 바로 다시 그린다(안내 대상 화면이 바뀜).
    (window as unknown as { __fpcGpuNotice?: { refresh: () => void } }).__fpcGpuNotice?.refresh();
  }, [pathname]);

  if (!view) return null;
  const title = { warning: 'GPU 끄기 예고', stopping: 'GPU 끄는 중', stopped: 'GPU 꺼짐', starting: 'GPU 켜는 중' }[view.kind] || 'GPU 안내';
  // 12-07 승준: 화면을 막는 창 대신 **오른쪽 위 빈 공간에 상태 한 줄**. 줄 안의 버튼만 눌리고
  // 바깥(아래 화면)은 그대로 쓴다 — 바깥 틀은 pointer-events:none, 줄만 auto.
  const short = {
    warning: `GPU ${formatLeft(view.stopInSeconds)} 뒤 꺼짐`,
    stopping: 'GPU 끄는 중',
    stopped: 'GPU 꺼짐 · 작업하면 다시 켜져요',
    starting: 'GPU 켜는 중',
  }[view.kind] || 'GPU 안내';
  const keep = view.keep;
  const dismiss = view.dismiss;
  const close = view.close;
  const tone = view.kind === 'warning' ? 'var(--accent, #f34d0b)' : 'var(--border-ghost, #3a3a42)';
  return (
    <div
      className="gpu-notice-corner"
      style={{ position: 'fixed', top: 104, right: 24, zIndex: 1000, pointerEvents: 'none', maxWidth: 'min(460px, calc(100vw - 40px))' }}
    >
      <div
        className="gpu-notice-pill"
        role="status"
        aria-live="polite"
        aria-label={title}
        data-kind={view.kind}
        title={view.text}
        style={{
          pointerEvents: 'auto', display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
          padding: '8px 10px 8px 14px', borderRadius: 999, border: `1px solid ${tone}`,
          background: 'var(--surface-card, #1d2129)', color: 'var(--text, #eef0f4)',
          boxShadow: '0 6px 20px rgba(0,0,0,.28)', fontSize: 13, fontWeight: 600,
          fontVariantNumeric: 'tabular-nums', wordBreak: 'keep-all',
        }}
      >
        <span>{short}{view.progress ? ` · ${view.progress.label}` : ''}</span>
        {view.progress ? (
          <span
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={view.progress.percent}
            aria-label={title}
            style={{ width: 64, height: 6, borderRadius: 3, background: 'var(--border-ghost, #2c2c32)', overflow: 'hidden' }}
          >
            <span style={{ display: 'block', width: `${view.progress.percent}%`, height: '100%', background: 'var(--accent, #f34d0b)', transition: 'width 1s linear' }} />
          </span>
        ) : null}
        {keep ? (
          <button
            className="btn-primary"
            type="button"
            disabled={busy}
            style={{ padding: '4px 12px', fontSize: 12, borderRadius: 999 }}
            onClick={() => { setBusy(true); void keep().finally(() => setBusy(false)); }}
          >
            {busy ? '보내는 중…' : '계속 사용'}
          </button>
        ) : null}
        {close || dismiss ? (
          <button
            type="button"
            aria-label="닫기"
            title={view.kind === 'warning' ? '닫기 — GPU 는 예정대로 꺼집니다' : '닫기'}
            onClick={() => (close ? close() : dismiss?.())}
            style={{ border: 0, background: 'none', color: 'inherit', opacity: 0.6, fontSize: 18, lineHeight: 1, padding: '2px 4px', cursor: 'pointer' }}
          >
            ×
          </button>
        ) : null}
      </div>
    </div>
  );
}

function formatLeft(seconds?: number) {
  const value = Math.max(0, Math.floor(seconds ?? 0));
  return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, '0')}`;
}
