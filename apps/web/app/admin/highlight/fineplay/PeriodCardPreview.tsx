'use client';

import { useLayoutEffect, useRef, useState } from 'react';

/**
 * 구간 카드 미리보기 — Figma 파인플레이 하이라이트 대판 `1:30`(전반전) 그대로.
 *
 * 1920×1080 판에 Figma 값을 그대로 놓고 화면 폭에 맞춰 통째로 줄인다(앱 카드와 같은 그림):
 * - 배경: `1:330` 기본 카드 배경(로고모션) 이미지 한 장 — public/period-card/background.png
 * - 문구: Giants Bold 425px(Figma 326.964 의 1.3배 — 12-04 승준 결정, 앱과 같은 값), 흰색, 그림자 0 0 10px rgba(0,0,0,.1), 가운데(cx960 cy540)
 * - 로고: `1:129` 파인플레이 로고 57.22×60.3, 가운데, 위에서 848px — public/period-card/fineplay-logo.svg
 * 긴 직접 입력 문구(최대 12자)는 판 밖으로 나가지 않게 가로 1680px 안으로 줄인다(Figma 에 없는 규칙,
 * 앱도 같은 값).
 */
const BOARD_W = 1920;
const BOARD_H = 1080;
const TEXT_MAX_W = 1680;
/** 카드 문구 크기(1920판). Figma 1:30 원래 값 326.964 × 1.3 — 12-04 승준 "문구가 작다". 앱 PeriodCardView.textSize 와 같다. */
const TEXT_SIZE = 425;

export default function PeriodCardPreview({ label, width = 640 }: { label: string; width?: number | string }) {
  const outer = useRef<HTMLDivElement>(null);
  const text = useRef<HTMLParagraphElement>(null);
  const [scale, setScale] = useState(1 / 3);
  const [fit, setFit] = useState(1);

  useLayoutEffect(() => {
    const el = outer.current;
    if (!el) return undefined;
    const update = () => setScale(el.clientWidth / BOARD_W);
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useLayoutEffect(() => {
    const measure = () => {
      const w = text.current?.offsetWidth || 0;
      setFit(w > TEXT_MAX_W ? TEXT_MAX_W / w : 1);
    };
    measure();
    // 글꼴이 늦게 들어오면 폭이 바뀐다 — 다 받은 뒤 한 번 더 잰다.
    document.fonts?.ready.then(measure).catch(() => undefined);
  }, [label]);

  return (
    <div
      ref={outer}
      data-testid="period-card-preview"
      style={{ width, maxWidth: '100%', aspectRatio: '16 / 9', position: 'relative', overflow: 'hidden', borderRadius: 6, background: '#ff7400' }}
    >
      <div style={{
        position: 'absolute', left: 0, top: 0, width: BOARD_W, height: BOARD_H,
        transform: `scale(${scale})`, transformOrigin: '0 0',
      }}>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/period-card/background.png" alt="" width={BOARD_W} height={BOARD_H}
          style={{ position: 'absolute', inset: 0, width: BOARD_W, height: BOARD_H, display: 'block' }} />
        <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <p ref={text} style={{
            margin: 0,
            fontFamily: "'Giants', sans-serif",
            fontWeight: 700,
            fontSize: TEXT_SIZE,
            lineHeight: 'normal',
            color: '#ffffff',
            textShadow: '0px 0px 10px rgba(0,0,0,0.1)',
            whiteSpace: 'nowrap',
            transform: fit < 1 ? `scale(${fit})` : undefined,
          }}>
            {label}
          </p>
        </div>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src="/period-card/fineplay-logo.svg" alt="" width={57.22} height={60.3}
          style={{ position: 'absolute', left: '50%', top: 848, width: 57.22, height: 60.3, transform: 'translateX(-50%)', display: 'block' }} />
      </div>
    </div>
  );
}
