import styles from './lab.module.css';

const format = new Intl.NumberFormat('ko-KR');
const profileBinding = [
  ['current_rows', '확인한 FPC 태깅'],
  ['verified', '선수와 포지션 연결 확인'],
  ['no_request_link', '신청 링크 없음'],
  ['duplicate_request_link', '같은 신청에 여러 작업이 연결됨'],
  ['no_verified_team_side', '신청 팀을 확인할 수 없음'],
  ['event_team_side_missing', '태깅에 팀 정보 없음'],
  ['other_team', '신청과 다른 팀의 태깅'],
  ['team_press_without_jersey', '팀 압박 · 개인 등번호 없음'],
  ['no_jersey', '태깅에 등번호 없음'],
  ['jersey_needs_check', '태깅 등번호 확인 필요'],
  ['jersey_mapping_missing', '명단에서 등번호 매핑을 찾을 수 없음'],
  ['jersey_mapping_ambiguous', '등번호 매핑이 겹침'],
  ['jersey_mapping_needs_review', '등번호 매핑 승인 필요'],
  ['mapped_player_without_position', '매핑된 선수의 포지션 미확인'],
  ['event_not_replayable', '재계산에 필요한 원본 이벤트 미확인'],
] as const;
const teamPress = [
  ['attributed', '원본 프레임에서 압박 선수 확인'],
  ['unattributed', '압박 선수 확인 안 됨'],
  ['skipped_identity_uncertain', '선수 식별 재확인 필요'],
  ['skipped_duplicate_event', '동일 이벤트가 겹침'],
  ['skipped_raw_event_unavailable', 'FPC 원본 이벤트 없음'],
  ['skipped_missing_original', '귀속된 원본 장면 없음'],
  ['skipped_roster_unavailable', '신청 명단 연결 없음'],
  ['missing_frames', '전후 프레임 빠짐'],
  ['shared_frames', '프레임 재사용'],
  ['unchanged_frames', '전후 위치가 같은 프레임'],
  ['insufficient_tags', '전후 프레임의 팀별 태깅 인원 부족'],
  ['unverified_event_alignment', '프레임의 이벤트 귀속 미확인'],
  ['invalid_event_dual_state', '이벤트의 전후 프레임 정보 불완전'],
  ['conflicting_dual_frames', '이벤트와 원본 장면의 프레임이 서로 다름'],
  ['ball_path_unavailable', '상대 공 경로 미확인'],
  ['pressure_region_unavailable', '압박 구간의 PC 계산 위치 미확인'],
  ['geometry_conflict', '상대 공 경로와 개입 위치 불일치'],
  ['identity_unavailable', '전후 프레임에서 같은 선수 확인 불가'],
  ['no_closer', '공 쪽으로 접근한 선수 없음'],
  ['closer_not_on_roster', '접근 선수를 신청 명단에서 확인할 수 없음'],
  ['failed_or_conflicting_event', '실패 결과 또는 상충하는 원본'],
  ['unsupported_original', '분석 가능한 축구 원본 장면 없음'],
] as const;
const pressEscape = [
  ['considered', '확인한 미드필더 이벤트'],
  ['verified_escape', '낮은 PC에서 상승 확인'],
  ['failed_event', '실패한 이벤트'],
  ['missing_original', '귀속된 원본 이벤트 없음'],
  ['missing_frames', '전후 프레임 빠짐'],
  ['shared_frames', '프레임 재사용'],
  ['unchanged_frames', '전후 위치가 같은 프레임'],
  ['insufficient_tags', '전후 프레임의 팀별 태깅 인원 부족'],
  ['unverified_event_alignment', '프레임의 이벤트 귀속 미확인'],
  ['invalid_event_dual_state', '이벤트의 전후 프레임 정보 불완전'],
  ['conflicting_dual_frames', '이벤트와 원본 장면의 프레임이 서로 다름'],
  ['missing_model_coordinates', '평가 위치 미확인'],
  ['pc_unavailable', '전후 PC 값 확인 불가'],
  ['already_nonnegative', '이벤트 전 PC가 0 이상'],
  ['no_positive_pc_change', '이벤트 후 PC가 오르지 않음'],
] as const;
const midfieldPress = [
  ['verified_recovery_sequence', '같은 이벤트에서 압박과 차단·회수 확인'],
  ['team_press_player_attributions', '팀 압박에서 미드필더의 접근 확인'],
] as const;

function Counts({ diagnostics, prefix, labels }: {
  diagnostics: Record<string, unknown>; prefix: string; labels: ReadonlyArray<readonly [string, string]>;
}) {
  const metrics = labels.flatMap(([key, label]) => {
    const count = diagnostics[prefix + key];
    return typeof count === 'number' && Number.isFinite(count) ? [{ key, label, count }] : [];
  });
  return <dl className={styles.metrics}>
    {metrics.map(({ key, label, count }) => <div key={key}><dt>{label}</dt><dd>{format.format(count)}건</dd></div>)}
  </dl>;
}

export function LabEvidenceDiagnostics({ diagnostics }: { diagnostics: Record<string, unknown> }) {
  return <details className={styles.diagnostics}>
    <summary>데이터 근거와 누락</summary>
    {typeof diagnostics.profile_binding_current_rows === 'number' && <section className={styles.section}>
      <h3>선수·포지션에 연결된 이벤트</h3>
      <p className={styles.description}>FPC 태깅 행을 선수 연결 상태별로 집계했습니다.</p>
      <Counts diagnostics={diagnostics} prefix="profile_binding_" labels={profileBinding} />
    </section>}
    {teamPress.some(([key]) => typeof diagnostics['candidate_axis_team_press_' + key] === 'number') && <section className={styles.section}>
      <h3>팀 압박의 개인 귀속</h3>
      <Counts diagnostics={diagnostics} prefix="candidate_axis_team_press_" labels={teamPress} />
    </section>}
    {typeof diagnostics.candidate_axis_mf3_considered === 'number' && <section className={styles.section}>
      <h3>MF3 탈압박의 전후 PC</h3>
      <Counts diagnostics={diagnostics} prefix="candidate_axis_mf3_" labels={pressEscape} />
    </section>}
    {typeof diagnostics.candidate_axis_mf6_verified_recovery_sequence === 'number' && <section className={styles.section}>
      <h3>MF6 압박의 개인 근거</h3>
      <p className={styles.description}>점수는 확인된 압박 근거에 PC 또는 상대 위협 감소 효과가 잡힐 때 계산합니다.</p>
      <Counts diagnostics={diagnostics} prefix="candidate_axis_mf6_" labels={midfieldPress} />
    </section>}
    <details className={styles.diagnostics}>
      <summary>진단 원본</summary>
      <pre>{JSON.stringify(diagnostics, null, 2)}</pre>
    </details>
  </details>;
}
