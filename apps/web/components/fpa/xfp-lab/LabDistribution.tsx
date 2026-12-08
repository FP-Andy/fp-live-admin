'use client';

import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import styles from './lab.module.css';

export type Histogram = {
  count: number; mean: number | null; median: number | null; stdev?: number | null;
  min?: number | null; max?: number | null; matchCount?: number;
  skew?: number | null; kurtosis?: number | null; bins: number[]; density?: number[];
};
type ActionCalibrationHistogram = Histogram & { targetMean: number; calibrationBins?: number[] };
type ActionHistogram = ActionCalibrationHistogram & { byOutcome?: Record<string, ActionCalibrationHistogram> };
type ProvisionalAxisCalibration = {
  state: 'PROVISIONAL_REFERENCE'; referencePlayers: number; targetMean: number; targetSigma: number; appliedMultiplier: number;
  preserveSpread?: boolean;
};
export type AxisHistogram = {
  targetMean: number; observedCount: number; unobservedCount: number;
  provisionalCount: number; qualifiedCount: number;
  scorableCount?: number; relatedOnlyCount?: number;
  playerCoverage?: {
    profiledPlayers: number; scoredPlayers: number; unscoredPlayers: number;
    relatedOnlyPlayers?: number; scorablePlayers?: number; remainingUnscoredPlayers?: number;
  };
  observed: Histogram; withUnobservedAs50: Histogram; rawObserved: Histogram;
  withRelated?: Histogram; relatedOnly?: Histogram;
  calibration?: ProvisionalAxisCalibration;
};
export type LabDistributions = {
  binEdges: number[];
  actionCalibrationBinEdges?: number[];
  densityScores?: number[];
  actions: Record<string, ActionHistogram>;
  axes: Record<string, AxisHistogram>;
  positions?: Record<string, {
    playerMatchCount: number; matchCount: number; sixAxisMean: number | null; ovrMean: number | null; ovrCount: number;
  }>;
};

const standardEdges = Array.from({ length: 11 }, (_, index) => 50 + index * 5);
const standardDensityScores = Array.from({ length: 101 }, (_, index) => 50 + index / 2);
const number = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 2 });
const formatted = (value?: number | null) => value == null ? '—' : number.format(value);

function reflectedDensity(observations: Array<[score: number, weight: number]>, scores: number[]) {
  if (!observations.length) return [];
  const lower = scores[0];
  const upper = scores[scores.length - 1];
  const kernel = (delta: number) => Math.exp(-0.5 * (delta / 2) ** 2);
  const values = scores.map(score => observations.reduce((sum, [point, weight]) => sum + weight * (
    kernel(score - point) + kernel(score - (2 * lower - point)) + kernel(score - (2 * upper - point))
  ), 0));
  const area = scores.slice(1).reduce((sum, score, index) =>
    sum + (score - scores[index]) * (values[index] + values[index + 1]) / 2, 0);
  return values.map(value => area > 0 ? value / area : 0);
}

function hasDensity(hist: Histogram, scores: number[]) {
  return hist.density?.length === scores.length && hist.density.every(value => Number.isFinite(value) && value >= 0);
}

function densityFor(hist: Histogram | null | undefined, edges: number[], scores: number[]) {
  if (!hist?.count) return [];
  if (hasDensity(hist, scores)) return hist.density!;
  // Older replay responses contain only counts. Use the midpoint of each occupied bin as a weighted observation.
  const weightedCenters = edges.slice(0, -1).flatMap<[number, number]>((lower, index) => {
    const weight = hist.bins[index] ?? 0;
    return weight > 0 ? [[(lower + edges[index + 1]) / 2, weight]] : [];
  });
  return reflectedDensity(weightedCenters, scores);
}

export function histogram(values: number[]): Histogram {
  const sorted = [...values].sort((a, b) => a - b);
  const count = sorted.length;
  const mean = count ? sorted.reduce((sum, value) => sum + value, 0) / count : null;
  const median = count ? (sorted[Math.floor((count - 1) / 2)] + sorted[Math.floor(count / 2)]) / 2 : null;
  const stdev = mean === null ? null : Math.sqrt(sorted.reduce((sum, value) => sum + (value - mean) ** 2, 0) / count);
  const bins = standardEdges.slice(0, -1).map((low, index) => sorted.filter(value =>
    value >= low && (value < standardEdges[index + 1] || index === 9 && value === 100)).length);
  return { count, mean, median, stdev, min: sorted[0] ?? null, max: sorted[count - 1] ?? null, skew: null, kurtosis: null, bins,
    density: reflectedDensity(sorted.map(score => [score, 1]), standardDensityScores) };
}

type DistributionProps = {
  title: string; before: Histogram; after?: Histogram; edges?: number[];
  candidateTarget?: number; unit: string;
  id?: string | null; compact?: boolean; densityScores?: number[];
  referenceLabel?: string; beforeLabel?: string;
};

export function LabDistribution({ title, before, after, edges = standardEdges, candidateTarget, unit,
  id = 'xfp-lab-distribution', compact, densityScores = standardDensityScores,
  referenceLabel = '목표', beforeLabel = '정본' }: DistributionProps) {
  const className = compact ? `${styles.distribution} ${styles.compactDistribution}` : styles.distribution;
  const heading = <h3>{title}</h3>;
  if (!(before.count || after?.count)) return <section id={id ?? undefined} className={className}>
    {heading}
    <p className={styles.description}>분포에 표시할 점수가 없습니다.</p>
  </section>;

  const bins = edges.slice(0, -1).map((lower, index) => {
    const upper = edges[index + 1];
    return {
      score: (lower + upper) / 2,
      range: index === edges.length - 2 ? `${lower}–${upper}점` : `${lower}점 이상 ${upper}점 미만`,
      before: before.bins[index] ?? 0, after: after?.bins[index] ?? 0,
    };
  });
  const beforeDensity = densityFor(before, edges, densityScores);
  const afterDensity = densityFor(after, edges, densityScores);
  const data = densityScores.map((score, index) => ({ score,
    before: beforeDensity[index] == null ? null : beforeDensity[index] * 100,
    after: afterDensity[index] == null ? null : afterDensity[index] * 100,
  }));
  const approximate = (before.count > 0 && !hasDensity(before, densityScores)) || (after != null && after.count > 0 && !hasDensity(after, densityScores));
  const metrics = [
    { key: 'count', name: '표본 수' }, { key: 'mean', name: '평균' }, { key: 'median', name: '중앙값' },
    { key: 'stdev', name: '표준편차' }, { key: 'skew', name: '왜도' }, { key: 'kurtosis', name: '첨도' },
  ] as const;

  return <section id={id ?? undefined} className={className} aria-label={title}>
    <div className={styles.heading}>
      <div>
        {heading}
        {!compact && <p className={styles.description}>가로축 점수 · 세로축 확률밀도 (%/점)</p>}
        {approximate && <p className="field-help">점수 구간 중심으로 추정한 밀도</p>}
      </div>
      <div className={styles.chartLegend}>
        <span className={after ? styles.chartBaseline : styles.chartPublished}>{beforeLabel}</span>
        {after && <span className={styles.chartCandidate}>개선본</span>}
        {candidateTarget != null && <span className={styles.chartTarget}>{referenceLabel} {formatted(candidateTarget)}점</span>}
      </div>
    </div>
    <div className={styles.chart} aria-hidden="true">
      <ResponsiveContainer width="100%" height={compact ? 152 : 268} minWidth={0}>
        <LineChart data={data} margin={{ top: 14, right: 12, left: 0, bottom: 4 }}>
          <CartesianGrid vertical={false} stroke="var(--border-soft)" strokeDasharray="3 4" />
          <XAxis dataKey="score" type="number" domain={[edges[0], edges[edges.length - 1]]} allowDataOverflow
            ticks={edges.filter((_, index) => index % 2 === 0)} tick={{ fill: 'var(--muted)', fontSize: 12 }}
            axisLine={{ stroke: 'var(--border-soft)' }} tickLine={false} />
          <YAxis domain={[0, 'auto']}
            tickFormatter={value => `${formatted(value)}%`} width={compact ? 47 : 56}
            tickMargin={6} tick={{ fill: 'var(--muted)', fontSize: 12 }}
            axisLine={false} tickLine={false} />
          <Tooltip cursor={{ stroke: 'var(--border-soft)' }} wrapperStyle={{ outline: 'none' }} contentStyle={{
            background: 'var(--surface-workspace)', borderColor: 'var(--border-soft)', borderRadius: 7,
          }} labelFormatter={(score: number) => `${formatted(score)}점`}
            formatter={(value: number, name: string) => [`${formatted(value)}%/점`, name]} />
          {after && <Line name="개선본" dataKey="after" type="monotoneX" stroke="var(--lab-chart-candidate)" strokeWidth={2.5} dot={false} isAnimationActive={false} />}
          <Line name={beforeLabel} dataKey="before" type="monotoneX" stroke="var(--lab-chart-baseline)" strokeWidth={2.5} strokeDasharray={after ? '5 4' : undefined} dot={false} isAnimationActive={false} />
          {candidateTarget != null && <ReferenceLine x={candidateTarget} stroke="var(--lab-chart-target)" strokeDasharray="4 4" strokeWidth={1.5} />}
        </LineChart>
      </ResponsiveContainer>
    </div>
    <dl className={styles.chartMetrics}>
      {metrics.slice(0, compact ? 3 : undefined).map(({ key, name }) => <div key={key}>
        <dt>{name}</dt><dd>{formatted(before[key])}{after && <> <span>→</span> <strong>{formatted(after[key])}</strong></>}</dd>
      </div>)}
    </dl>
    <details className={styles.diagnostics}>
      <summary>점수 구간별 표본 수</summary>
      <table className={`console-reference-table ${styles.table}`}>
        <thead><tr><th scope="col">점수 구간</th><th scope="col">{beforeLabel} ({unit})</th>{after && <th scope="col">개선본 ({unit})</th>}</tr></thead>
        <tbody>{bins.map(row => <tr key={row.score}><th scope="row">{row.range}</th><td>{row.before}</td>{after && <td>{row.after}</td>}</tr>)}</tbody>
      </table>
    </details>
  </section>;
}
