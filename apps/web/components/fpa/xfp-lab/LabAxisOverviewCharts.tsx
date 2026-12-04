import Link from 'next/link';
import type { AxisHistogram } from './LabDistribution';
import { LAB_ULTIMATE_COVERAGE_TARGET, labHref, type LabAxis } from './lab-model';
import styles from './lab-axis-charts.module.css';

type OverviewRow = {
  axis: Pick<LabAxis, 'id' | 'name'>;
  before: AxisHistogram | null;
  after: AxisHistogram | null;
};

const coverageTicks = [0, 20, 40, 60, 80, 100];
const number = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 1 });
const percent = (value: number) => `${number.format(value)}%`;
const points = (value: number) => `${number.format(value)}점`;
const count = (value: number) => number.format(value);
const scorePosition = (score: number) => `${Math.max(0, Math.min(100, (score - 50) * 2))}%`;

function AxisLink({ axis }: { axis: OverviewRow['axis'] }) {
  return <Link className={styles.axisLink} href={labHref('axis', axis.id)} scroll={false}>
    <code>{axis.id}</code> {axis.name}
  </Link>;
}

export function LabAxisOverviewCharts({ positionName, rows, pilot, targetMean, readOnly = false, firstPhaseTargets }: {
  positionName: string;
  rows: ReadonlyArray<OverviewRow>;
  pilot: boolean;
  targetMean: number;
  readOnly?: boolean;
  firstPhaseTargets?: Readonly<Partial<Record<string, number>>>;
}) {
  const showRelated = pilot && !readOnly;
  const charts = rows.map(({ axis, before, after }) => {
    const selected = readOnly ? before : after;
    const playerCoverage = selected?.playerCoverage;
    const totalPlayers = playerCoverage?.profiledPlayers ?? 0;
    const directPlayers = playerCoverage?.scoredPlayers ?? 0;
    const scorablePlayers = showRelated ? playerCoverage?.scorablePlayers ?? directPlayers : directPlayers;
    return {
      axis, selected, totalPlayers, directPlayers, scorablePlayers,
      firstPhaseTarget: firstPhaseTargets?.[axis.id],
      directRate: totalPlayers ? 100 * directPlayers / totalPlayers : null,
      coverageRate: totalPlayers ? 100 * scorablePlayers / totalPlayers : null,
    };
  });
  if (!charts.some(row => row.selected)) return null;

  return <div className={styles.charts}>
    <figure className={styles.chart} aria-label={`${positionName} 축 점수 산출률`}>
      <figcaption>
        <h4>{positionName} · 축 점수 산출률</h4>
        <p>포지션이 확인된 고유 선수 중 축 점수가 산출된 비율</p>
      </figcaption>
      <div className={styles.plot}>
        {charts.map(({ axis, directRate, coverageRate, firstPhaseTarget, totalPlayers, directPlayers, scorablePlayers }) => {
          const showDirectTarget = firstPhaseTarget != null;
          const shownRate = showDirectTarget ? directRate : coverageRate;
          const shownPlayers = showDirectTarget ? directPlayers : scorablePlayers;
          return <div className={styles.row} key={axis.id}>
            <AxisLink axis={axis} />
            <span className={styles.coverageTrack} aria-hidden="true">
              {coverageRate != null && coverageRate > 0 && <span className={styles.coverageBar}
                style={{ width: `${coverageRate}%` }}>
                {directRate != null && directRate > 0 && <span className={styles.directPortion}
                  style={{ width: `${100 * directRate / coverageRate}%` }} />}
              </span>}
              <span className={styles.guide} style={{ left: `${LAB_ULTIMATE_COVERAGE_TARGET}%` }} />
              {firstPhaseTarget != null && firstPhaseTarget !== LAB_ULTIMATE_COVERAGE_TARGET &&
                <span className={`${styles.guide} ${styles.firstPhaseGuide}`} style={{ left: `${firstPhaseTarget}%` }} />}
            </span>
            <span className={styles.value} title={coverageRate == null ? undefined :
              `직접 관측 ${count(directPlayers)}명 · 산출 ${count(scorablePlayers)}명 · 전체 ${count(totalPlayers)}명`}>
              {shownRate == null ? '—' : <>
                <strong>{percent(shownRate)}</strong>
                <small>{count(shownPlayers)}/{count(totalPlayers)}명</small>
              </>}
              {firstPhaseTarget != null && <small>1차 목표 {percent(firstPhaseTarget)}</small>}
              {showDirectTarget && showRelated && coverageRate != null && coverageRate !== directRate &&
                <small>보조 포함 {percent(coverageRate)}</small>}
            </span>
          </div>;
        })}
        <div className={styles.row} aria-hidden="true">
          <span />
          <span className={styles.coverageTicks}>
            {coverageTicks.map(tick => <span key={tick} style={{ left: `${tick}%` }}>{tick}%</span>)}
          </span>
        </div>
      </div>
      <div className={styles.legend}>
        <span><i className={styles.directKey} aria-hidden="true" />직접 관측</span>
        {showRelated && <span><i className={styles.relatedKey} aria-hidden="true" />보조 근거만 산출</span>}
        <span><i className={styles.guideKey} aria-hidden="true" />{firstPhaseTargets ? '최종 산출 목표' : '산출 목표'} {percent(LAB_ULTIMATE_COVERAGE_TARGET)}</span>
        {firstPhaseTargets && <span><i className={`${styles.guideKey} ${styles.firstPhaseGuide}`} aria-hidden="true" />1차 직접 산출 목표</span>}
      </div>
    </figure>
    <figure className={styles.chart} aria-label={`${positionName} 축별 직접 관측 범위`}>
      <figcaption>
        <h4>축별 직접 관측 범위</h4>
        <p>{readOnly ? '정본' : '개선본'} 직접 관측 선수–경기의 최저·최고 점수와 평균</p>
      </figcaption>
      <div className={styles.plot}>
        <div className={styles.row} aria-hidden="true">
          <span />
          <span className={styles.scoreTicks}>
            <span>50</span><span style={{ left: scorePosition(targetMean) }}>{targetMean}</span><span>100점</span>
          </span>
        </div>
        {charts.map(({ axis, selected, totalPlayers, directPlayers }) => {
          const observed = selected?.observed;
          const mean = observed?.mean;
          const min = observed?.min;
          const max = observed?.max;
          const observedRange = min != null && max != null ? `${points(min)}–${points(max)}` : null;
          return <div className={styles.row} key={axis.id}>
            <AxisLink axis={axis} />
            <span className={styles.rangeTrack} aria-hidden="true">
              <span className={styles.guide} style={{ left: scorePosition(targetMean) }} />
              {min != null && max != null && <span className={styles.rangeLine}
                style={{ left: scorePosition(min), right: `calc(100% - ${scorePosition(max)})` }} />}
              {mean != null && <span className={styles.rangeDot} style={{ left: scorePosition(mean) }} />}
            </span>
            <span className={styles.value} title={observed?.count ?
              `직접 관측 ${count(observed.count)}건${observedRange ? ` · 범위 ${observedRange}` : ''}` : undefined}>
              {mean == null ? '미관측' : <>
                <strong>{points(mean)}</strong>
                {totalPlayers > 0 && <small>{count(directPlayers)}/{count(totalPlayers)}명</small>}
                {observedRange && <span className={styles.visuallyHidden}> · 관측 범위 {observedRange}</span>}
              </>}
            </span>
          </div>;
        })}
      </div>
      <div className={styles.legend}>
        <span><i className={styles.rangeKey} aria-hidden="true" />관측 범위</span>
        <span><i className={styles.meanKey} aria-hidden="true" />관측 평균</span>
        <span><i className={styles.guideKey} aria-hidden="true" />축 기준점 {targetMean}점</span>
      </div>
    </figure>
  </div>;
}
