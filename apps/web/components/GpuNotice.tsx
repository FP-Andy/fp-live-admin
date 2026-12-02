'use client';

import { usePathname } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';

// GPU 자동 끄기 안내창 — 콘솔 전체에서 한 번만 띄운다(AdminShell). 동작은 코트사이드와 같은
// 모듈(public/kbl-grayzone/gpu-notice.mjs)을 쓰고, 그리기만 콘솔 기존 확인 창 모양으로 한다.
// GPU 를 쓰는 화면(서버 설정 screenPaths)에서만 띄운다 — 경기 입력 화면을 가리지 않게.

type NoticeView = {
  kind: 'warning' | 'stopping' | 'stopped' | 'starting';
  text: string;
  keep: (() => Promise<void>) | null;
  dismiss: (() => void) | null;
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

const DEFAULT_PATHS = ['/admin/highlight', '/admin/fpa/tracking', '/admin/futsal/fpa/tracking', '/admin/basketball/courtside', '/admin/system'];

function onGpuPage(path: string, prefixes: string[]) {
  return prefixes.some((prefix) => path === prefix || path.startsWith(`${prefix.replace(/\/$/, '')}/`));
}

export default function GpuNotice() {
  const pathname = usePathname() || '';
  const pathRef = useRef(pathname);
  pathRef.current = pathname;
  const [view, setView] = useState<NoticeView | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let instance: { refresh: () => void; stop: () => void } | null = null;
    let cancelled = false;
    const paths = DEFAULT_PATHS;
    // 런타임에 public 파일을 그대로 불러온다(번들에 넣지 않음 — 코트사이드와 같은 파일).
    import(/* webpackIgnore: true */ '/kbl-grayzone/gpu-notice.mjs?mode=manual' as string)
      .then((mod: NoticeModule) => {
        if (cancelled) return;
        instance = mod.startGpuNotice({
          surface: 'console',
          render: setView,
          shouldShow: () => onGpuPage(pathRef.current, paths),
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
  const keep = view.keep;
  const dismiss = view.dismiss;
  const card = (
    <div
      className="card card-panel fcm-modal confirm-dialog gpu-notice-dialog"
      role={view.kind === 'starting' ? 'status' : 'alertdialog'}
      aria-modal={view.kind === 'starting' ? undefined : true}
      aria-label={title}
      data-kind={view.kind}
    >
      <h3>{title}</h3>
      <div className="confirm-dialog-message"><p style={{ fontVariantNumeric: 'tabular-nums', wordBreak: 'keep-all' }}>{view.text}</p></div>
      {view.progress ? (
        <div style={{ marginTop: 12 }}>
          <div
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={view.progress.percent}
            aria-label={view.kind === 'starting' ? 'GPU 켜는 중' : 'GPU 끄는 중'}
            style={{ height: 8, borderRadius: 4, background: 'var(--border-ghost, #2c2c32)', overflow: 'hidden' }}
          >
            <div style={{ width: `${view.progress.percent}%`, height: '100%', background: 'var(--accent, #f34d0b)', transition: 'width 1s linear' }} />
          </div>
          <div className="muted" style={{ marginTop: 6, fontSize: 12, fontVariantNumeric: 'tabular-nums' }}>{view.progress.label}</div>
        </div>
      ) : null}
      {keep || dismiss ? (
        <div className="confirm-dialog-actions">
          {keep ? (
            <button
              className="btn-primary"
              type="button"
              disabled={busy}
              onClick={() => { setBusy(true); void keep().finally(() => setBusy(false)); }}
            >
              {busy ? '보내는 중…' : '계속 사용'}
            </button>
          ) : (
            <button className="btn-primary" type="button" onClick={() => dismiss?.()}>확인</button>
          )}
        </div>
      ) : null}
    </div>
  );
  // 켜는 중은 작업을 막지 않게 오른쪽 아래 작은 알림으로만 보인다(위쪽 헤더 칩을 가리지 않게).
  if (view.kind === 'starting') {
    // 누를 버튼이 없는 알림이라 클릭은 아래 화면으로 통과시킨다.
    return <div className="gpu-notice-corner" style={{ position: 'fixed', bottom: 16, right: 16, zIndex: 1000, maxWidth: 360, pointerEvents: 'none' }}>{card}</div>;
  }
  return <div className="fcm-modal-backdrop" role="presentation">{card}</div>;
}
