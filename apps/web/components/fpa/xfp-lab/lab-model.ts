import type { Histogram, LabDistributions } from './LabDistribution';

export type LabDefinition = { id: string; name: string; description: string };

export type LabEventDefinition = LabDefinition & {
  eventType: string; actionIds: string[]; documentedCode?: string | null; tags?: string[]; taggingCodes?: string[];
};
export type LabAction = LabDefinition & {
  eventId: string; eventType: string; modelIds: string[]; targetMean: number; targetMeanMin?: number; targetMeanMax?: number;
  outcomeMeans?: Record<string, number>;
};
export type LabAxis = LabDefinition & {
  position: string; weights: Record<string, number>; generalActions: string[];
  gates?: Record<string, unknown>; positionEvidence?: Record<string, string>;
  directWeightReasons?: Record<string, { reason: string; condition?: string }>;
};
export type LabRole = LabDefinition & { position: string; weights: Record<string, number>; lineupPositions: string[] };
export const AXIS_CONDITION_RANGES = ['startX', 'endX', 'interventionX', 'distanceM', 'pcDelta', 'epvDelta', 'xg'] as const;
export const AXIS_CONDITION_OUTCOMES = ['success', 'failure', 'goal', 'on_target', 'off_target', 'blocked'] as const;
export type AxisConditionRange = typeof AXIS_CONDITION_RANGES[number];
export type AxisConditionOutcome = typeof AXIS_CONDITION_OUTCOMES[number];
export type AxisCondition = Partial<Record<AxisConditionRange, [number | null, number | null]>> & {
  enabled?: boolean; outcome?: AxisConditionOutcome; requireReceiver?: boolean; requireRetention?: boolean;
  useDefaultGate?: boolean; excludeGoalsConceded?: boolean;
};
const DF2_TEAMMATE_CREDIT_FIELDS = ['radiusMeters', 'maxFactor', 'minFactor', 'maxTeammates'] as const;
type Df2TeammateCreditField = typeof DF2_TEAMMATE_CREDIT_FIELDS[number];
type Df2TeammateCredit = Record<Df2TeammateCreditField, number>;
const AXIS_CALIBRATION_FIELDS = ['targetMean', 'targetSigma', 'maxSpreadMultiplier'] as const;
const AXIS_CALIBRATION_REFERENCE_FIELDS = ['mean', 'stdev', 'players'] as const;
type AxisCalibrationSettings = Record<typeof AXIS_CALIBRATION_FIELDS[number], number>;
type AxisCalibrationReferenceField = typeof AXIS_CALIBRATION_REFERENCE_FIELDS[number];
type AxisCalibrationReference = Record<AxisCalibrationReferenceField, number> & { preserveSpread?: boolean };
type AxisCalibrationDraft = Partial<AxisCalibrationSettings> & { references: Record<string, AxisCalibrationReference> };
type NumberRange = { min: number; max?: number; exclusiveMin?: boolean };
export type LabCatalog = {
  version: string;
  actionVersion?: string;
  events: LabEventDefinition[];
  runtimeEvents?: LabEventDefinition[];
  actions: LabAction[];
  axes: LabAxis[];
  roles: LabRole[];
  valueModels: LabDefinition[];
  benchmark: { mean: number; sigma?: number; minEvents: number; minCoverage: number; minPlayers: number };
  actionDistribution?: { sigma: number; halfWidth: number };
  axisCoverageRules?: Record<string, { code?: string; label: string; weight: number; reason?: string }[]>;
  midfieldOutcomeAxes?: LabAxis[];
  verifiedCoverageAxes?: LabAxis[];
  axisConditionRanges?: Partial<Record<AxisConditionRange, { name: string; min: number; max: number }>>;
  axisConditionOptions?: { useDefaultGate?: boolean; excludeGoalsConceded?: boolean };
  gkLongDistribution?: { defaultMeters: number; minMeters: number; maxMeters: number };
  df2TeammateCredit?: { defaults: Df2TeammateCredit; ranges: Record<Df2TeammateCreditField, { min: number; max: number }> };
  axisCalibration?: {
    defaults: AxisCalibrationSettings;
    ranges: Record<keyof AxisCalibrationSettings, NumberRange>;
    referenceRanges: Record<AxisCalibrationReferenceField, NumberRange>;
    referenceStatus: 'provisional';
    supportsPreserveSpread?: boolean;
  };
};

export type EventDraft = {
  name: string; eventType: string; documentedCode: string; tags: string[]; description: string;
};
export type RoleDraft = Pick<LabRole, 'name' | 'description'>;

export type LabChanges = {
  axisCoveragePilot?: boolean;
  midfieldOutcomeEvidence?: boolean;
  verifiedCoverageEvidence?: boolean;
  eventDefinitions?: Record<string, EventDraft | null>;
  actionMeans?: Record<string, number>;
  axisWeights?: Record<string, Record<string, number>>;
  axisConditions?: Record<string, Record<string, AxisCondition>>;
  gkLongDistributionMinMeters?: number;
  df2TeammateCredit?: Partial<Df2TeammateCredit> | null;
  axisCalibration?: AxisCalibrationDraft | null;
  roleWeights?: Record<string, Record<string, number>>;
  roleDefinitions?: Record<string, RoleDraft>;
};

export type LabDraft = { requestIds: number[]; changes: LabChanges; scope?: LabScope };
export type LabVersionInfo = {
  id: number; name: string; authorName: string; createdAt: string; catalogVersion: string; actionVersion: string;
  scope: LabScope; requestIds: number[];
};
export type LabSavedVersion = LabVersionInfo & { changes: LabChanges };
export type LabCanonical = {
  versionId: number | null; revision: number; version: LabSavedVersion | null;
  catalog: LabCatalog | null; previousVersionId: number | null;
};
export type LabReleaseManifest = {
  versionId: number; policyHash: string;
  verification: {
    snapshotId: string; scope: LabScope; requestIds: number[]; summary: Record<string, unknown>;
    baselineRevision: number; baselineVersionId: number | null;
  };
};

export type Fixture = {
  requestId?: number | null;
  matchName?: string | null;
  jobId: string;
  side?: string | null;
  publishedActionCount?: number;
};
export type FixturePage = { matches: Fixture[]; nextCursor?: string | null };

export type LabScope = 'all' | 'selected';
export type LabSourceSummary = {
  fpcMatchCount?: number; fpcMatchesWithActions?: number; fpcScopeCount?: number; fpcScopesWithActions?: number;
  linkedRequestCount?: number; unlinkedScopeCount?: number;
  publishedRequestCount?: number; fpcActionCount?: number; matchedActionCount?: number; replayEventCount?: number;
  eventOnlyCount?: number; profileCount?: number; distinctPlayerCount?: number; requestsWithProfileEvents?: number;
  physicalMatchCountKnown?: number; radarRequestCount?: number;
};

export type LabSource = {
  snapshot_id: string;
  snapshot_signature: string;
  scope?: LabScope;
  summary?: LabSourceSummary;
  snapshot?: {
    requests?: unknown[];
    diagnostics?: Record<string, unknown>;
    [key: string]: unknown;
  };
};

export type LabPublished = {
  dataMode: 'live' | 'demo';
  capturedAt: string;
  summary: {
    publishedRequestsWithActions: number;
    scoredActionCount: number;
    publishedActionCount: number;
    backendInventoryStatus: 'AVAILABLE' | 'UNAVAILABLE' | 'FILTERED';
    scopeStatuses: Record<string, number>;
    score: Histogram & { outsideBinRange: number };
    binEdges: number[];
    densityScores: number[];
  };
};

export type LabEffect = {
  actionId: string;
  modelId: string | null;
  basis: string;
  raw: number | null;
  score: number;
  evidence: string | null;
  rank: number | null;
  rankSource: string | null;
  linkedEventId?: string | null;
  sourceEventId?: string | null;
};
export type LabReplayEvent = {
  requestId?: number | string;
  eventId: string;
  matchId: string;
  clipId: string | null;
  actorId?: string | null;
  eventType: string;
  outcome?: string | null;
  primary: string | null;
  secondary: string[];
  effects: LabEffect[];
  axisOnlyEffects: LabEffect[];
  score: number | null;
  baseScore?: number | null;
  bonus?: number | null;
  pcPreserved?: boolean;
  missingEvidence: { modelId: string; reason: string }[];
  published?: { xfpScore?: number | null; score?: number | null; actionCode?: string | null } | null;
  video?: { consoleUrl?: string | null; timeSource?: string | null } | null;
};
export type LabReplayAxis = {
  id: string;
  name: string;
  rawScore: number | null;
  displayScore: number | null;
  preCalibrationDisplayScore?: number;
  directScore?: number | null;
  evidenceCount: number;
  coverage: number;
  status: string;
  benchmarkReady: boolean;
  benchmarkEligible?: boolean;
  scoreBasis?: 'RELATED';
  relatedEvidenceCount?: number;
  relatedScore?: number;
};
export type LabProfile = {
  matchId: string;
  actorId: string;
  position: string;
  label?: string | null;
  requestId?: number | null;
  lineupPosition?: string | null;
  axes: LabReplayAxis[];
  role: string | null;
  roleOptions?: { id: string; ovrScore: number; coverage: number }[];
  ovrRole?: { name: string; coverage: number } | null;
  ovr: number | null;
};
export type PublishedAxis = {
  axisId?: string;
  axis?: string;
  score?: number;
  evidenceCount?: number;
  status?: string;
};
export type PublishedProfile = {
  match_id: string; actor_id: string; position: string; request_id?: number;
  bestRole?: string | null; bestRoleScore?: number | null; radar: PublishedAxis[];
};
export type LabBenchmarkReadiness = { qualifiedPlayers: number; readyToFit: boolean; referenceApplied: boolean };
export type LabModelCoverage = {
  scoredEventCount: number; primaryEventCount: number; preservedEventCount: number;
  basisCounts: Record<string, number>; unscoredReasons: Record<string, number>;
};
export type LabEvidenceGroup = {
  eventCount: number; scoredEventCount: number;
  models: Record<'PC' | 'EPV' | 'xG', LabModelCoverage>;
};
export type LabVariant = {
  events: LabReplayEvent[]; profiles: LabProfile[]; benchmark?: Record<string, LabBenchmarkReadiness>;
  eventCount?: number; profileCount?: number; distributions?: LabDistributions;
  axisAggregation?: 'fixed-total-weight' | 'observed-weight';
  axisEvidenceVersion?: 'legacy' | 'event-local-v1';
  axisCoveragePilot?: boolean;
  midfieldOutcomeEvidence?: boolean;
  verifiedCoverageEvidence?: boolean;
  evidenceCoverage?: {
    byPosition: Record<string, LabEvidenceGroup>;
    byEventType: Record<string, LabEvidenceGroup>;
  };
};
export type LabReplay = {
  snapshot_id: string;
  canonicalVersionId?: number | null;
  canonicalRevision?: number;
  version: string;
  requests: unknown[];
  diagnostics: Record<string, unknown>;
  published?: { profiles?: PublishedProfile[] };
  baseline: LabVariant;
  candidate: LabVariant;
};

export const MAX_LAB_REQUESTS = 25;

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function parseRequestIds(input: string): number[] | null {
  const parts = input.trim().split(/[\s,]+/).filter(Boolean);
  if (!parts.every(part => /^[1-9]\d{0,14}$/.test(part))) return null;
  const ids = [...new Set(parts.map(Number))].sort((a, b) => a - b);
  return ids.length <= MAX_LAB_REQUESTS ? ids : null;
}

function numbers(value: unknown): Record<string, number> {
  if (!isRecord(value)) return {};
  return Object.fromEntries(Object.entries(value).filter(
    (entry): entry is [string, number] => typeof entry[1] === 'number' && Number.isFinite(entry[1]),
  ));
}

function weightMaps(value: unknown): Record<string, Record<string, number>> {
  return isRecord(value) ? Object.fromEntries(
    Object.entries(value).filter(([, weights]) => isRecord(weights)).map(([id, weights]) => [id, numbers(weights)]),
  ) : {};
}

function axisCondition(value: unknown): AxisCondition {
  if (!isRecord(value)) return {};
  const rule: AxisCondition = {};
  if (value.enabled === false) rule.enabled = false;
  if (value.requireReceiver === true) rule.requireReceiver = true;
  if (value.requireRetention === true) rule.requireRetention = true;
  if (value.useDefaultGate === false) rule.useDefaultGate = false;
  if (value.excludeGoalsConceded === true) rule.excludeGoalsConceded = true;
  const outcome = AXIS_CONDITION_OUTCOMES.find(name => name === value.outcome);
  if (outcome) rule.outcome = outcome;
  for (const key of AXIS_CONDITION_RANGES) {
    const bounds = value[key];
    if (!Array.isArray(bounds) || bounds.length !== 2) continue;
    const [min, max] = bounds;
    if ((min === null || typeof min === 'number' && Number.isFinite(min)) &&
        (max === null || typeof max === 'number' && Number.isFinite(max)) && (min !== null || max !== null)) {
      rule[key] = [min, max];
    }
  }
  return rule;
}

function axisConditionMaps(value: unknown): NonNullable<LabChanges['axisConditions']> {
  const result: NonNullable<LabChanges['axisConditions']> = {};
  if (!isRecord(value)) return result;
  for (const [axis, map] of Object.entries(value)) {
    if (!/^(?:FW|MF|DF|GK)[1-6]$/.test(axis) || !isRecord(map)) continue;
    const rules = Object.fromEntries(Object.entries(map).flatMap(([action, values]) => {
      if (!/^[A-Z0-9][A-Z0-9_-]*$/.test(action)) return [];
      const rule = axisCondition(values);
      return Object.keys(rule).length ? [[action, rule]] : [];
    }));
    if (Object.keys(rules).length) result[axis] = rules;
  }
  return result;
}

function df2TeammateCreditDraft(value: unknown): Partial<Df2TeammateCredit> | undefined {
  if (!isRecord(value)) return undefined;
  const fields = Object.keys(value);
  const values = numbers(value);
  if (fields.length !== Object.keys(values).length || fields.some(key => !DF2_TEAMMATE_CREDIT_FIELDS.some(field => field === key))) {
    return undefined;
  }
  return values;
}

function axisCalibrationDraft(value: unknown): AxisCalibrationDraft | undefined {
  if (!isRecord(value) || !isRecord(value.references)) return undefined;
  const { references, ...params } = value;
  const values = numbers(params);
  if (Object.keys(params).some(key => !(key in values) || !AXIS_CALIBRATION_FIELDS.some(field => field === key))) {
    return undefined;
  }
  const parsed: Record<string, AxisCalibrationReference> = {};
  for (const [axis, entry] of Object.entries(references)) {
    if (!/^(?:FW|MF|DF|GK)[1-6]$/.test(axis) || !isRecord(entry) ||
      Object.keys(entry).some(key => key !== 'preserveSpread' && !AXIS_CALIBRATION_REFERENCE_FIELDS.some(field => field === key))) {
      return undefined;
    }
    const { mean, stdev, players, preserveSpread } = entry;
    if (typeof mean !== 'number' || !Number.isFinite(mean) || typeof stdev !== 'number' || !Number.isFinite(stdev) ||
      typeof players !== 'number' || !Number.isFinite(players) ||
      preserveSpread !== undefined && typeof preserveSpread !== 'boolean') return undefined;
    parsed[axis] = { mean, stdev, players, ...(preserveSpread === undefined ? {} : { preserveSpread }) };
  }
  return Object.keys(parsed).length ? { ...values, references: parsed } : undefined;
}

function eventDrafts(input: unknown): NonNullable<LabChanges['eventDefinitions']> {
  if (!isRecord(input)) return {};
  const result: NonNullable<LabChanges['eventDefinitions']> = {};
  for (const [id, value] of Object.entries(input)) {
    if (!/^(?:[1-9]\d*|draft-[a-z0-9-]{1,64})$/.test(id)) continue;
    if (value === null) result[id] = null;
    else if (isRecord(value) && typeof value.name === 'string' && typeof value.eventType === 'string' &&
      typeof value.documentedCode === 'string' && typeof value.description === 'string' &&
      Array.isArray(value.tags) && value.tags.every(tag => typeof tag === 'string')) {
      result[id] = { name: value.name, eventType: value.eventType, documentedCode: value.documentedCode,
        tags: value.tags, description: value.description };
    }
  }
  return result;
}

function roleDrafts(input: unknown): NonNullable<LabChanges['roleDefinitions']> {
  if (!isRecord(input)) return {};
  return Object.fromEntries(Object.entries(input).flatMap(([id, value]) =>
    isRecord(value) && typeof value.name === 'string' && typeof value.description === 'string'
      ? [[id, { name: value.name.trim(), description: value.description.trim() }]]
      : [],
  ));
}

export function roleDefinitionError(value: RoleDraft): string | null {
  const name = value.name.trim();
  if (!name || [...name].length > 120) return '역할 이름을 1~120자로 입력하세요.';
  if ([...value.description.trim()].length > 1200) return '역할 설명은 1200자 이하로 입력하세요.';
  return null;
}

export function readDraft(raw: string | null): LabDraft | null {
  if (!raw) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (!isRecord(value) || !Array.isArray(value.requestIds) || !isRecord(value.changes)) return null;
    const requestIds = parseRequestIds(value.requestIds.join(','));
    if (!requestIds) return null;
    const roleWeights = weightMaps(value.changes.roleWeights);
    const roleDefinitions = roleDrafts(value.changes.roleDefinitions);
    const eventDefinitions = eventDrafts(value.changes.eventDefinitions);
    const axisConditions = axisConditionMaps(value.changes.axisConditions);
    const gkDistance = value.changes.gkLongDistributionMinMeters;
    const df2TeammateCredit = df2TeammateCreditDraft(value.changes.df2TeammateCredit);
    const axisCalibration = axisCalibrationDraft(value.changes.axisCalibration);
    const scope = value.scope === 'all' || value.scope === 'selected' ? value.scope : undefined;
    return { requestIds, ...(scope ? { scope } : {}), changes: {
      ...(value.changes.axisCoveragePilot === true ? { axisCoveragePilot: true } : {}),
      ...(value.changes.midfieldOutcomeEvidence === true ? { midfieldOutcomeEvidence: true } : {}),
      ...(value.changes.verifiedCoverageEvidence === true ? { verifiedCoverageEvidence: true } : {}),
      actionMeans: numbers(value.changes.actionMeans),
      axisWeights: weightMaps(value.changes.axisWeights),
      ...(Object.keys(axisConditions).length ? { axisConditions } : {}),
      ...(typeof gkDistance === 'number' && Number.isFinite(gkDistance) ? { gkLongDistributionMinMeters: gkDistance } : {}),
      ...(df2TeammateCredit ? { df2TeammateCredit } : {}),
      ...(axisCalibration ? { axisCalibration } : {}),
      ...(Object.keys(roleWeights).length ? { roleWeights } : {}),
      ...(Object.keys(roleDefinitions).length ? { roleDefinitions } : {}),
      ...(Object.keys(eventDefinitions).length ? { eventDefinitions } : {}),
    } };
  } catch {
    return null;
  }
}

export function effectiveLabAxes(catalog: LabCatalog, changes: LabChanges): LabAxis[] {
  const enabled = [
    ...(changes.midfieldOutcomeEvidence ? catalog.midfieldOutcomeAxes ?? [] : []),
    ...(changes.verifiedCoverageEvidence ? catalog.verifiedCoverageAxes ?? [] : []),
  ];
  if (!enabled.length) return catalog.axes;
  const experimental = new Map(enabled.map(axis => [axis.id, axis]));
  return catalog.axes.map(axis => experimental.get(axis.id) ?? axis);
}

export function normalizeChanges(changes: LabChanges, catalog: LabCatalog): LabChanges {
  const actions = new Set(catalog.actions.map(({ id }) => id));
  const axes = new Map(effectiveLabAxes(catalog, changes).map(axis => [axis.id, axis]));
  const inactiveExperimentalAxes = [
    ...(changes.midfieldOutcomeEvidence ? [] : catalog.midfieldOutcomeAxes ?? []),
    ...(changes.verifiedCoverageEvidence ? [] : catalog.verifiedCoverageAxes ?? []),
  ];
  const inactivePositionCodes = new Map(inactiveExperimentalAxes.map(axis => [axis.id,
    new Set(Object.keys(axis.positionEvidence ?? {}).filter(code =>
      !Object.prototype.hasOwnProperty.call(axes.get(axis.id)?.positionEvidence ?? {}, code))),
  ]));
  const roles = new Map(catalog.roles.map(role => [role.id, role]));
  const knownEvents = new Set(catalog.events.map(event => event.id));
  const eventDefinitions = Object.fromEntries(Object.entries(eventDrafts(changes.eventDefinitions)).filter(
    ([id, edit]) => knownEvents.has(id) || id.startsWith('draft-') && edit !== null,
  ));
  const actionMeans = Object.fromEntries(Object.entries(changes.actionMeans ?? {}).filter(([id]) => actions.has(id)));
  const axisWeights = Object.fromEntries(Object.entries(changes.axisWeights ?? {}).filter(([id, weights]) =>
    axes.has(id) && !Object.keys(weights).some(code => inactivePositionCodes.get(id)?.has(code)),
  ).map(
    ([id, weights]) => [id, Object.fromEntries(Object.entries(weights).filter(
      ([action]) => actions.has(action) || Object.prototype.hasOwnProperty.call(axes.get(id)!.weights, action) ||
        Object.prototype.hasOwnProperty.call(axes.get(id)!.positionEvidence ?? {}, action),
    ))],
  ));
  const axisConditions: NonNullable<LabChanges['axisConditions']> = {};
  if (catalog.axisConditionRanges) {
    for (const [id, rules] of Object.entries(axisConditionMaps(changes.axisConditions))) {
      const weights = axisWeights[id] ?? axes.get(id)?.weights;
      if (!weights) continue;
      const active = Object.fromEntries(Object.entries(rules).flatMap(([action, rule]) => {
        if (!(weights[action] > 0)) return [];
        for (const key of AXIS_CONDITION_RANGES) if (!catalog.axisConditionRanges?.[key]) delete rule[key];
        if (!catalog.axisConditionOptions?.useDefaultGate) delete rule.useDefaultGate;
        if (!catalog.axisConditionOptions?.excludeGoalsConceded) delete rule.excludeGoalsConceded;
        return Object.keys(rule).length ? [[action, rule]] : [];
      }));
      if (Object.keys(active).length) axisConditions[id] = active;
    }
  }
  const roleWeights = Object.fromEntries(Object.entries(changes.roleWeights ?? {}).filter(([id]) => roles.has(id)).map(
    ([id, weights]) => [id, Object.fromEntries(Object.entries(weights).filter(
      ([axis]) => Object.prototype.hasOwnProperty.call(roles.get(id)!.weights, axis),
    ))],
  ));
  const roleDefinitions = Object.fromEntries(Object.entries(roleDrafts(changes.roleDefinitions)).filter(([id]) => roles.has(id)));
  const verifiedCoverage = changes.verifiedCoverageEvidence && !!catalog.verifiedCoverageAxes?.length;
  return {
    ...(changes.axisCoveragePilot && catalog.axisCoverageRules ? { axisCoveragePilot: true } : {}),
    ...(changes.midfieldOutcomeEvidence && catalog.midfieldOutcomeAxes?.length ? { midfieldOutcomeEvidence: true } : {}),
    ...(verifiedCoverage ? { verifiedCoverageEvidence: true } : {}),
    ...(Object.keys(actionMeans).length ? { actionMeans } : {}),
    ...(Object.keys(axisWeights).length ? { axisWeights } : {}),
    ...(Object.keys(axisConditions).length ? { axisConditions } : {}),
    ...(catalog.gkLongDistribution && changes.gkLongDistributionMinMeters !== undefined
      ? { gkLongDistributionMinMeters: changes.gkLongDistributionMinMeters } : {}),
    ...(verifiedCoverage && catalog.df2TeammateCredit && changes.df2TeammateCredit != null
      ? { df2TeammateCredit: changes.df2TeammateCredit } : {}),
    ...(catalog.axisCalibration && changes.axisCalibration != null ? { axisCalibration: changes.axisCalibration } : {}),
    ...(Object.keys(roleWeights).length ? { roleWeights } : {}),
    ...(Object.keys(roleDefinitions).length ? { roleDefinitions } : {}),
    ...(Object.keys(eventDefinitions).length ? { eventDefinitions } : {}),
  };
}

function hasValidWeightTotal(weights: Record<string, number>) {
  const values = Object.values(weights);
  const sum = values.reduce((total, value) => total + value, 0);
  return values.every(value => Number.isFinite(value) && value >= 0 && value <= 100) && Math.abs(sum - 100) <= 1e-8;
}

function withinRange(value: number, { min, max, exclusiveMin }: NumberRange) {
  return Number.isFinite(value) && (exclusiveMin ? value > min : value >= min) && (max === undefined || value <= max);
}

export function validateChanges(changes: LabChanges, catalog: LabCatalog): string | null {
  const gkDistance = changes.gkLongDistributionMinMeters;
  if (gkDistance !== undefined) {
    const range = catalog.gkLongDistribution;
    if (!range) return '이 카탈로그에서는 긴 배급 기준을 편집할 수 없습니다.';
    if (!Number.isFinite(gkDistance) || gkDistance < range.minMeters || gkDistance > range.maxMeters) {
      return `긴 배급 기준을 ${range.minMeters}~${range.maxMeters}m로 입력하세요.`;
    }
  }
  const teammateCredit = changes.df2TeammateCredit;
  if (teammateCredit != null) {
    const config = catalog.df2TeammateCredit;
    if (!config || !changes.verifiedCoverageEvidence) return '동료 거리 반영에는 확인된 경기 장면 반영이 필요합니다.';
    if (!df2TeammateCreditDraft(teammateCredit)) return '동료 거리 반영 설정에 유효한 숫자를 입력하세요.';
    const effective = { ...config.defaults, ...teammateCredit };
    for (const field of DF2_TEAMMATE_CREDIT_FIELDS) {
      const { min, max } = config.ranges[field];
      const value = effective[field];
      if (!Number.isFinite(value) || value < min || value > max) {
        return `동료 거리 반영의 ${field} 값은 ${min}~${max} 범위여야 합니다.`;
      }
    }
    if (!Number.isInteger(effective.maxTeammates)) return '동료 수는 정수여야 합니다.';
    if (effective.minFactor > effective.maxFactor) return '동료 반영 최소 비율은 최대 비율보다 클 수 없습니다.';
  }
  if (changes.axisCalibration != null) {
    const config = catalog.axisCalibration;
    if (!config) return '이 카탈로그에서는 축 보정 실험을 지원하지 않습니다.';
    const calibration = axisCalibrationDraft(changes.axisCalibration);
    if (!calibration) return '축 보정에 유효한 기준 표본을 하나 이상 입력하세요.';
    const settings = { ...config.defaults, ...calibration };
    if (AXIS_CALIBRATION_FIELDS.some(field => !withinRange(settings[field], config.ranges[field]))) {
      return '축 보정의 목표 평균, 표준편차 또는 최대 분포 폭 배율의 범위를 확인하세요.';
    }
    for (const [id, reference] of Object.entries(calibration.references)) {
      if (reference.preserveSpread !== undefined && !config.supportsPreserveSpread) {
        return `${id}의 평균만 보정 설정은 현재 카탈로그에서 지원하지 않습니다.`;
      }
      if (!catalog.axes.some(axis => axis.id === id) || !Number.isSafeInteger(reference.players) ||
        AXIS_CALIBRATION_REFERENCE_FIELDS.some(field => !withinRange(reference[field], config.referenceRanges[field]))) {
        return `${id}의 기준 평균, 표준편차 및 표본 수를 확인하세요.`;
      }
    }
  }
  for (const [id, value] of Object.entries(changes.actionMeans ?? {})) {
    const action = catalog.actions.find(action => action.id === id);
    const { min, max } = targetRange(action);
    if (!Number.isFinite(value) || value < min || value > max) {
      return `${action?.name ?? id}의 목표 평균을 ${min}~${max}점으로 입력하세요.`;
    }
  }
  const axes = new Map(effectiveLabAxes(catalog, changes).map(axis => [axis.id, axis]));
  for (const [id, weights] of Object.entries(changes.axisWeights ?? {})) {
    const axisName = axes.get(id)?.name ?? id;
    if (!hasValidWeightTotal(weights)) {
      return `${axisName}의 가중치는 각각 0~100이며 합계가 100%여야 합니다.`;
    }
    if (!catalog.actions.some(action => (weights[action.id] ?? 0) > 0)) {
      return `${axisName}에 양의 가중치를 가진 액션이 하나 이상 필요합니다.`;
    }
  }
  for (const [id, rules] of Object.entries(changes.axisConditions ?? {})) {
    const axis = axes.get(id);
    if (!axis || !catalog.axisConditionRanges) return '편집할 축의 장면 조건을 찾을 수 없습니다.';
    const weights = changes.axisWeights?.[id] ?? axis.weights;
    for (const [action, rule] of Object.entries(rules)) {
      if (!(weights[action] > 0)) return `${axis.name}에서 양의 가중치가 있는 액션에만 장면 조건을 설정하세요.`;
      if ((rule.useDefaultGate !== undefined && !catalog.axisConditionOptions?.useDefaultGate) ||
          (rule.excludeGoalsConceded !== undefined && !catalog.axisConditionOptions?.excludeGoalsConceded)) {
        return `${axis.name}에서 지원하지 않는 장면 조건이 있습니다.`;
      }
      for (const key of AXIS_CONDITION_RANGES) {
        const bounds = rule[key];
        if (!bounds) continue;
        const field = catalog.axisConditionRanges[key];
        const [low, high] = bounds;
        if (!field || low === null && high === null ||
            bounds.some(value => value !== null && (!Number.isFinite(value) || value < field.min || value > field.max)) ||
            low !== null && high !== null && low > high) {
          return `${axis.name} ${action}의 ${field?.name ?? key} 범위를 확인하세요.`;
        }
      }
    }
  }
  for (const [id, weights] of Object.entries(changes.roleWeights ?? {})) {
    const role = catalog.roles.find(item => item.id === id);
    if (!role) return '편집할 역할을 찾을 수 없습니다.';
    if (Object.keys(weights).some(axis => !Object.prototype.hasOwnProperty.call(role.weights, axis))) {
      return `${role.name}에 연결된 축만 편집할 수 있습니다.`;
    }
    if (!hasValidWeightTotal(weights)) {
      return `${role.name}의 가중치는 각각 0~100이며 합계가 100%여야 합니다.`;
    }
  }
  for (const [id, definition] of Object.entries(changes.roleDefinitions ?? {})) {
    if (!catalog.roles.some(role => role.id === id)) return '편집할 역할을 찾을 수 없습니다.';
    const error = roleDefinitionError(definition);
    if (error) return error;
  }
  return null;
}

export function targetRange(action?: LabAction) {
  return { min: action?.targetMeanMin ?? 60, max: action?.targetMeanMax ?? 90 };
}

export const profileKey = (profile: LabProfile) => JSON.stringify([profile.matchId, profile.actorId]);

export const LAB_AXIS_POSITIONS = ['FW', 'MF', 'DF', 'GK'] as const;
export const LAB_ULTIMATE_COVERAGE_TARGET = 50;
export type LabAxisPosition = typeof LAB_AXIS_POSITIONS[number];

export function labAxisPosition(value?: string | null): LabAxisPosition {
  return LAB_AXIS_POSITIONS.find(position => position === value) ?? 'FW';
}

export function labHref(tab: 'event' | 'action' | 'axis' | 'role' | 'model', id?: string) {
  const params = new URLSearchParams({ tab });
  if (id) params.set('id', id);
  return `/admin/fpa/xfp-lab?${params}`;
}

export function axisOverviewHref(position: LabAxisPosition) {
  return `${labHref('axis')}&position=${position}`;
}

export function labVersionHref(versionId: number) {
  return `/admin/fpa/xfp-lab?version=${versionId}`;
}

export function publishedProfileFor(replay: LabReplay | null, profile: LabProfile): PublishedProfile | undefined {
  const matches = replay?.published?.profiles?.filter(row => row.match_id === profile.matchId && row.actor_id === profile.actorId &&
    row.position === profile.position && (profile.requestId == null || row.request_id === profile.requestId));
  return matches?.length === 1 ? matches[0] : undefined;
}

export function publishedAxisFor(profile: PublishedProfile | undefined, axis: Pick<LabReplayAxis, 'id' | 'name'>): PublishedAxis | undefined {
  const byId = profile?.radar.filter(row => row.axisId === axis.id);
  if (byId?.length) return byId.length === 1 ? byId[0] : undefined;
  const byName = profile?.radar.filter(row => !row.axisId && row.axis === axis.name);
  return byName?.length === 1 ? byName[0] : undefined;
}

export function mean(values: Array<number | null | undefined>) {
  const valid = values.filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
  return valid.length ? valid.reduce((total, value) => total + value, 0) / valid.length : null;
}
