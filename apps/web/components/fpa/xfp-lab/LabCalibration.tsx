import type { Histogram } from './LabDistribution';
import styles from './lab-calibration.module.css';

const minScore = 50;
const maxScore = 100;
const scoreTicks = [50, 60, 70, 75, 80, 90, 100];
const defaultEdges = Array.from({ length: 11 }, (_, index) => minScore + index * 5);
const plotWidth = 500;
const plotHeight = 200;
const format = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 2 }).format;

const scorePercent = (score: number) => (score - minScore) / (maxScore - minScore) * 100;
const plotX = (score: number) => scorePercent(score) * plotWidth / 100;
const formatCount = (count: number, unit: string) => unit === '건' || unit === '명'
  ? `${format(count)}${unit}`
  : `${unit} ${format(count)}건`;

type DensityPoint = { score: number; density: number };

function targetDensity(mean: number, sigma: number, halfWidth?: number) {
  const lower = Math.max(minScore, halfWidth == null ? minScore : mean - halfWidth);
  const upper = Math.min(maxScore, halfWidth == null ? maxScore : mean + halfWidth);
  if (!Number.isFinite(mean) || !Number.isFinite(sigma) || sigma <= 0 || !(upper > lower)) {
    return { points: [], stdev: null };
  }
  const intervals = Math.ceil((upper - lower) * 4);
  const step = (upper - lower) / intervals;
  const curve = Array.from({ length: intervals + 1 }, (_, index) => {
    const score = lower + step * index;
    return { score, density: Math.exp(-0.5 * ((score - mean) / sigma) ** 2) };
  });
  // A truncated action reference still represents the full 100% of its target scores.
  const area = curve.reduce((sum, point, index) => sum + point.density * (index === 0 || index === intervals ? 0.5 : 1), 0) * step;
  const normalizer = halfWidth == null ? Math.sqrt(2 * Math.PI) * sigma : area;
  const points = curve.map(point => ({
    score: point.score, density: point.density * 100 / normalizer,
  }));
  if (halfWidth == null) return { points, stdev: sigma };

  const moment = curve.reduce((sum, point, index) =>
    sum + (point.score - mean) ** 2 * point.density * (index === 0 || index === intervals ? 0.5 : 1), 0);
  return { points, stdev: Math.sqrt(moment * step / area) };
}

function densityPath(points: DensityPoint[], scaleY: (density: number) => number) {
  return points.map((point, index) =>
    `${index === 0 ? 'M' : 'L'}${plotX(point.score).toFixed(2)},${scaleY(point.density).toFixed(2)}`).join(' ');
}

type CalibrationProps = {
  title?: string;
  histogram?: Histogram | null;
  edges?: number[];
  targetMean: number;
  sigma: number;
  halfWidth?: number;
  observedLabel?: string;
  targetLabel?: string;
  unit: string;
};

export function LabCalibration({
  title, histogram, edges = defaultEdges, targetMean, sigma, halfWidth,
  observedLabel = '관측 분포', targetLabel = '목표 밀도', unit,
}: CalibrationProps) {
  const observed = histogram?.count ? histogram : null;
  const { points, stdev } = targetDensity(targetMean, sigma, halfWidth);
  const bins = observed ? edges.slice(0, -1).flatMap((lower, index) => {
    const upper = edges[index + 1];
    const count = observed.bins[index];
    if (!count || upper <= lower) return [];
    return [{ lower, upper, count, density: 100 * count / (observed.count * (upper - lower)) }];
  }) : [];
  const maxDensity = Math.max(4, ...points.map(point => point.density), ...bins.map(bin => bin.density));
  const chartCap = Math.ceil(maxDensity / 4) * 4;
  const scaleY = (density: number) => plotHeight * (1 - density / chartCap);
  const mean = observed?.mean;
  const shownMean = mean != null && mean >= minScore && mean <= maxScore;

  return <figure className={styles.calibration} aria-label={title ?? '목표와 관측 점수 분포'}>
    <figcaption>
      {title && <h3>{title}</h3>}
      <p className={styles.summary}>
        <span>목표 <strong>{format(targetMean)}점</strong>
          {stdev != null && <> · 표준편차 {format(stdev)}점</>}
        </span>
        <span>{mean != null ? <>관측 평균 <strong>{format(mean)}점</strong></> : '관측 표본 없음'}</span>
      </p>
      {observed && <p className={styles.sample}>
        {observedLabel} · {formatCount(observed.count, unit)}
        {observed.matchCount != null && <> · {format(observed.matchCount)} 경기·작업</>}
        {observed.stdev != null && <> · 표준편차 {format(observed.stdev)}점</>}
        {observed.skew != null && <> · 왜도 {format(observed.skew)}</>}
        {observed.kurtosis != null && <> · 첨도 {format(observed.kurtosis)}</>}
      </p>}
    </figcaption>
    <div className={styles.chart} aria-hidden="true">
      <span className={styles.densityLabel}>밀도 (%/점)</span>
      <div className={styles.densityTicks}>
        <span>{format(chartCap)}</span><span>{format(chartCap / 2)}</span><span>0</span>
      </div>
      <div className={styles.plot}>
        <svg viewBox={`0 0 ${plotWidth} ${plotHeight}`} preserveAspectRatio="none">
          {[0, plotHeight / 2, plotHeight].map(y =>
            <line key={y} className={styles.gridline} x1="0" y1={y} x2={plotWidth} y2={y} />)}
          {bins.map(bin => <rect key={bin.lower} className={styles.bar}
            x={plotX(bin.lower) + 0.5} y={scaleY(bin.density)}
            width={Math.max(0, plotX(bin.upper) - plotX(bin.lower) - 1)} height={plotHeight - scaleY(bin.density)}>
            <title>{`${format(bin.lower)}–${format(bin.upper)}점 · ${formatCount(bin.count, unit)} · ${format(bin.density)}%/점`}</title>
          </rect>)}
          <line className={styles.targetGuide} x1={plotX(targetMean)} y1="0" x2={plotX(targetMean)} y2={plotHeight} />
          <path className={styles.targetCurve} d={densityPath(points, scaleY)} />
        </svg>
        {shownMean && <span className={styles.meanDot} style={{ left: `${scorePercent(mean)}%` }}
          title={`관측 평균 ${format(mean)}점`} />}
      </div>
      <div className={styles.scoreTicks}>
        {scoreTicks.map(score => <span key={score} data-near-center={score === 70 || score === 80 ? true : undefined}
          style={{ left: `${scorePercent(score)}%` }}>{score}</span>)}
      </div>
      <span className={styles.scoreLabel}>점수</span>
    </div>
    <ul className={styles.legend}>
      <li className={styles.legendTarget}>{targetLabel}</li>
      {bins.length > 0 && <li className={styles.legendObserved}>{observedLabel}</li>}
      {shownMean && <li className={styles.legendMean}>관측 평균</li>}
    </ul>
  </figure>;
}

export function CalibrationSparkline({ targets, sigma, halfWidth }: {
  targets: readonly { mean: number; sigma?: number; observedMean?: number | null }[]; sigma: number; halfWidth?: number;
}) {
  const curves = targets.map(target => targetDensity(target.mean, target.sigma ?? sigma, halfWidth).points);
  const maxDensity = Math.max(1, ...curves.flatMap(curve => curve.map(point => point.density)));
  const height = 34;
  const scaleY = (density: number) => height - 3 - density * (height - 7) / maxDensity;

  return <div className={styles.sparkline} aria-hidden="true">
    <svg viewBox={`0 0 ${plotWidth} ${height}`} preserveAspectRatio="none">
      <line className={styles.gridline} x1="0" y1={height - 3} x2={plotWidth} y2={height - 3} />
      <line className={styles.gridline} x1={plotX(75)} y1="2" x2={plotX(75)} y2={height - 3} />
      {curves.map((curve, index) => {
        if (!curve.length) return null;
        const path = densityPath(curve, scaleY);
        return <g key={index}>
          <path className={styles.sparkFill}
            d={`${path} L${plotX(curve[curve.length - 1].score)},${height - 3} L${plotX(curve[0].score)},${height - 3} Z`} />
          <path className={styles.targetCurve} d={path} />
        </g>;
      })}
    </svg>
    {targets.map(({ observedMean }, index) => observedMean != null && observedMean >= minScore && observedMean <= maxScore
      ? <span key={index} className={styles.meanDot} style={{ left: `${scorePercent(observedMean)}%` }} /> : null)}
  </div>;
}
