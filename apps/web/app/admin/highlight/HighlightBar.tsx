'use client';

/**
 * 하이라이트 바 — 영상 바로 아래 가로 막대. 클릭하면 그 자리로 옮기고, 태그 자리·잘릴 구간·
 * 재생 머리를 한눈에 보여준다. 수동 태깅과 신청·태깅이 같이 쓴다.
 *
 * 모양은 FHL 데스크톱 앱 0.20.0 `src/pages/Manual.tsx` 의 타임라인을 그대로 옮겼다
 * (같은 조상 코드라 두 벌이 된다 — 볼트 연결성 C-06). 화면마다 태그 자료형이 달라서
 * 막대는 그릴 것만 받는다: 각 화면이 자기 태그를 `HighlightBarMark` 로 바꿔 넘긴다.
 */

export type HighlightBarMark = {
  id: string;
  /** 태깅 시점(이 막대 좌표, 초). */
  t: number;
  /** 종류 색 — 그 화면의 태깅 버튼 색과 같게. */
  color: string;
  /** 툴팁에 쓰는 종류 이름(예: '홈 골'). */
  label: string;
  /** 골이면 굵은 눈금 + 머리 동그라미. */
  goal: boolean;
  /** 실제로 잘릴 구간 [시작, 끝]. 클립이 안 되는 태그(점수만·구간)는 null. */
  clip: [number, number] | null;
};

export type HighlightBarBoundary = { at: number; title: string };

export type HighlightBarLegendItem = { color: string; label: string };

/** 골 표시용 공 아이콘. 축구공(흰 바탕·검은 오각형) / 농구공(주황·검은 선). 테두리는 팀 색. */
function BallIcon({ sport, ring, size = 14, faded = false }: { sport: 'FOOTBALL' | 'BASKETBALL'; ring?: string; size?: number; faded?: boolean }) {
  const stroke = ring ?? '#9aa0aa';
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true" style={{ display: 'block', opacity: faded ? 0.5 : 1 }}>
      {sport === 'BASKETBALL' ? (
        <>
          {/* 공이 주황이라 홈(주황) 테두리가 묻히지 않게: 팀 색 바깥 고리 + 흰 틈 + 공. */}
          <circle cx="10" cy="10" r="9" fill="#ffffff" stroke={stroke} strokeWidth="2" />
          <circle cx="10" cy="10" r="6.4" fill="#C2571A" />
          <path d="M10 3.6v12.8M3.6 10h12.8M5.6 5.6c2.2 2 2.2 6.8 0 8.8M14.4 5.6c-2.2 2-2.2 6.8 0 8.8" fill="none" stroke="#1b1b1f" strokeWidth="0.9" />
        </>
      ) : (
        <>
          <circle cx="10" cy="10" r="8.6" fill="#ffffff" stroke={stroke} strokeWidth="2.2" />
          <path d="M10 6.3l3.5 2.5-1.3 4.1H7.8L6.5 8.8z" fill="#1b1b1f" />
          <path d="M10 6.3V2.4M13.5 8.8l3.6-1.2M12.2 12.9l2.2 3.1M7.8 12.9l-2.2 3.1M6.5 8.8L2.9 7.6" fill="none" stroke="#1b1b1f" strokeWidth="1.1" />
        </>
      )}
    </svg>
  );
}

function fmt(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '0:00';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

export default function HighlightBar({
  duration,
  current,
  marks,
  onSeek,
  viewingId,
  boundaries = [],
  legend,
  sport = 'FOOTBALL',
}: {
  duration: number;
  current: number;
  marks: HighlightBarMark[];
  onSeek: (t: number) => void;
  /** 태그 목록에서 지금 그 클립을 보고 있는 태그. */
  viewingId?: string | null;
  /** 원본 경계(여러 원본을 이어붙인 막대일 때). */
  boundaries?: HighlightBarBoundary[];
  /** 범례의 색 칸(홈·원정·구간 …). 골 두 가지는 뒤에 늘 붙는다. */
  legend: HighlightBarLegendItem[];
  /** 골 아이콘 모양(축구공·농구공). */
  sport?: 'FOOTBALL' | 'BASKETBALL';
}) {
  const pct = (t: number) => `${(t / duration) * 100}%`;
  return (
    <>
      {/* 타임라인 — 찍은 지점을 한눈에 보고 클릭해서 이동 */}
      <div
        style={{
          position: 'relative',
          height: 26,
          // 골 표시(동그라미)가 막대 위로 조금 튀어나온다 — 잘리지 않게 자리를 둔다.
          marginTop: 16,
          background: 'var(--border-ghost, #2c2c32)',
          borderRadius: 4,
          cursor: 'pointer',
        }}
        onClick={(e) => {
          if (!duration) return;
          const rect = e.currentTarget.getBoundingClientRect();
          onSeek(((e.clientX - rect.left) / rect.width) * duration);
        }}
      >
        {/* 원본 경계 — 어디서 다음 영상으로 넘어가는지 눈에 보이게 */}
        {duration
          ? boundaries.map((b, i) => (
              <div
                key={`boundary-${i}`}
                title={b.title}
                style={{
                  position: 'absolute', left: pct(b.at), top: 0, bottom: 0, width: 1,
                  background: 'var(--muted, #999)',
                }}
              />
            ))
          : null}

        {/* 태그 — 종류를 색으로 가른다. 색은 태그 단추·목록 뱃지가 쓰는 그 색 그대로다.
            클립이 되는 태그는 **실제로 잘릴 구간**을 옅은 띠로 함께 깐다 — 점 하나만
            찍혀 있으면 얼마나 담기는지, 앞뒤 클립과 겹치는지 보이지 않는다. */}
        {duration
          ? marks.map((m) => {
              const viewing = !!viewingId && m.id === viewingId;
              const [s0, e0] = m.clip ?? [m.t, m.t];
              return (
                <div key={m.id}>
                  {m.clip ? (
                    <div
                      style={{
                        position: 'absolute',
                        left: pct(s0),
                        width: `${Math.max(0.2, ((e0 - s0) / duration) * 100)}%`,
                        top: viewing ? 1 : 4,
                        bottom: viewing ? 1 : 4,
                        background: m.color,
                        opacity: viewing ? 0.55 : 0.22,
                        borderRadius: 2,
                        pointerEvents: 'none',
                      }}
                    />
                  ) : null}
                  <div
                    title={`${m.label} ${fmt(m.t)}${m.clip ? ` · 클립 ${fmt(s0)}~${fmt(e0)}` : ''}`}
                    style={{
                      position: 'absolute',
                      left: pct(m.t),
                      // 골은 더 굵고 길게 — 장면보다 먼저 눈에 들어와야 한다.
                      top: m.goal ? 0 : 3,
                      bottom: m.goal ? 0 : 3,
                      width: m.goal ? 4 : 3,
                      marginLeft: m.goal ? -2 : -1,
                      background: m.color,
                      borderRadius: 2,
                      boxShadow: viewing ? '0 0 0 1.5px var(--text, #eee)' : undefined,
                    }}
                  />
                  {/* 골은 공 아이콘으로도 가른다 — 막대가 26px 뿐이라 색·굵기만으로는 촘촘한 구간에서 묻힌다.
                      점수만 올리는 골(장면 없음)은 흐린 공. */}
                  {m.goal ? (
                    <div
                      title={`${m.label} ${fmt(m.t)}`}
                      style={{
                        position: 'absolute',
                        left: pct(m.t),
                        top: -8,
                        width: 14,
                        height: 14,
                        marginLeft: -7,
                        pointerEvents: 'none',
                      }}
                    >
                      {/* 점수만 올리는 골(장면 없음)은 흐리게. */}
                      <BallIcon sport={sport} ring={m.color} faded={!m.clip} />
                    </div>
                  ) : null}
                </div>
              );
            })
          : null}
        {/* 재생 머리 — 눈금·공 위에 그린다(아래에 깔리면 득점 눈금 위에서 사라진다). */}
        {duration ? (
          <div
            style={{
              position: 'absolute', left: pct(Math.min(current, duration)), top: -2, bottom: -2, width: 2, marginLeft: -1,
              background: 'var(--text, #eee)', boxShadow: '0 0 0 1px rgba(0, 0, 0, 0.75)', zIndex: 2, pointerEvents: 'none',
            }}
          />
        ) : null}
      </div>
      {/* 색 범례 — 색만으로는 처음 보는 사람이 뭐가 뭔지 모른다. 태그가 있을 때만 띄운다. */}
      {marks.length ? (
        <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 6, fontSize: 11, color: 'var(--muted, #999)' }}>
          {legend.map(({ color, label }) => (
            <span key={label} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ width: 9, height: 9, borderRadius: 2, background: color, display: 'inline-block' }} />
              {label}
            </span>
          ))}
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <BallIcon sport={sport} size={12} />
            {sport === 'BASKETBALL' ? '득점' : '골'}
          </span>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <BallIcon sport={sport} size={12} faded />
            {sport === 'BASKETBALL' ? '득점(점수만)' : '골(점수만)'}
          </span>
          <span style={{ marginLeft: 'auto' }}>옅은 띠 = 잘릴 구간</span>
        </div>
      ) : null}
    </>
  );
}
