'use client';

import Link from 'next/link';
import { CalibrationSparkline } from './LabCalibration';
import styles from './lab-calibration-index.module.css';

const number = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 2 });
const score = (value: number) => number.format(value);

type Target = { mean: number; sigma?: number; observedMean?: number | null };
type Group = { id: string; title: string };
type Item = { id: string; title: string; group: string; href: string; targets: Target[] };

export function LabCalibrationIndex({ id, title, groups, items, sigma, halfWidth }: {
  id?: string; title: string; groups: Group[]; items: Item[]; sigma: number; halfWidth?: number;
}) {
  return <details id={id} className={styles.index}>
    <summary>{title}</summary>
    <p className={styles.help}>목표 평균 → 관측 평균 · 50–100점 눈금</p>
    <div className={styles.legend}><span>목표 분포</span><span>관측 평균</span></div>
    <div className={styles.groups}>
      {groups.map(group => {
        const rows = items.filter(item => item.group === group.id);
        if (!rows.length) return null;
        return <section key={group.id} className={styles.group}>
          <h4>{group.title}</h4>
          <ul>
            {rows.map(item => {
              const targets = item.targets.map(target => score(target.mean)).join(' · ');
              const observed = item.targets.map(target => target.observedMean == null ? '—' : score(target.observedMean));
              const hasObserved = observed.some(value => value !== '—');
              return <li key={item.id}>
                <Link href={item.href} scroll={false}
                  aria-label={`${item.title}, 목표 평균 ${targets}, ${hasObserved ? `관측 평균 ${observed.join(' · ')}` : '관측 없음'}`}>
                  <div className={styles.row}>
                    <span>{item.title}</span>
                    <div className={styles.numbers}>
                      <strong>{targets}</strong>
                      {hasObserved && <span className={styles.observed}> → {observed.join(' · ')}</span>}
                    </div>
                  </div>
                  <CalibrationSparkline targets={item.targets} sigma={sigma} halfWidth={halfWidth} />
                </Link>
              </li>;
            })}
          </ul>
        </section>;
      })}
    </div>
  </details>;
}
