'use client';

import BasketballRecording from '../../../components/basketball/BasketballRecording';
import ConfirmDialog from '../../../components/ConfirmDialog';
import { useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { API_BASE, apiFetch, apiJson, type SessionUser } from '../../../lib/api';
import { countStoredFlaInputs } from '../../../lib/fla-input-outbox';
import { responseError } from '../../../lib/response-error';
import { errorDetail, errorFromBody, errorFromResponse, errorMessage, responseMessage, warnRaw } from '../../../lib/error-messages';
import ErrorNotice from '../../../components/ErrorNotice';
import { useSportContext, type Sport } from '../../../components/SportContext';

type Match = {
  id: string;
  name: string;
  sport?: Sport;
  competition_class: string;
  round_number: number;
  first_half_minutes: number;
  second_half_minutes: number;
  archived: boolean;
  archived_at?: string | null;
  created_at: string;
  hls_url?: string;
  metadata?: {
    stream_mode?: 'STREAM' | 'MANUAL';
    ingest_protocol?: 'SRT' | 'RTMP';
    ingest_url?: string;
    rtmp?: {
      server_url?: string;
      stream_key?: string;
      push_url?: string;
      pull_url?: string;
    };
    sport_profile?: string;
    player_format?: 5 | 6 | 7;
  } | null;
  operator_id?: string | null;
};

type StreamStatus = {
  running_match_ids?: string[];
};

type DashboardMatchPage = {
  items: Match[];
  total: number;
  active_total: number;
  archived_total: number;
  assigned_total: number;
  rtmp_total: number;
  class_options: string[];
};

type DashboardBootstrap = {
  user: SessionUser;
  matches: DashboardMatchPage;
  competition_classes: CompetitionClass[];
  schedule_entries: ScheduleEntry[];
  stream_status: StreamStatus;
};

const DASHBOARD_STATIC_CACHE_KEY = 'fpc.dashboard-static.v1';
const DASHBOARD_STATIC_CACHE_MS = 5 * 60 * 1000;

function readDashboardStaticCache(): { competitionClasses: CompetitionClass[]; scheduleEntries: ScheduleEntry[] } | null {
  try {
    const raw = window.sessionStorage.getItem(DASHBOARD_STATIC_CACHE_KEY);
    const value = raw ? JSON.parse(raw) : null;
    if (!value || Date.now() - Number(value.savedAt) > DASHBOARD_STATIC_CACHE_MS) return null;
    if (!Array.isArray(value.competitionClasses) || !Array.isArray(value.scheduleEntries)) return null;
    return { competitionClasses: value.competitionClasses, scheduleEntries: value.scheduleEntries };
  } catch {
    return null;
  }
}

function writeDashboardStaticCache(competitionClasses: CompetitionClass[], scheduleEntries: ScheduleEntry[]) {
  try {
    window.sessionStorage.setItem(DASHBOARD_STATIC_CACHE_KEY, JSON.stringify({ savedAt: Date.now(), competitionClasses, scheduleEntries }));
  } catch {
    // Private browsing/storage limits must not block the dashboard.
  }
}

type CompetitionClass = {
  code: string;
  name: string;
  first_half_minutes: number;
  second_half_minutes: number;
  extra_first_half_minutes?: number;
  extra_second_half_minutes?: number;
  team_options?: string[];
  created_at: string;
};

// 일정표는 종목 구분 없이 한 테이블에 쌓인다(축구 리그 + KBL). 종목은 리그 이름으로 가른다.
function scheduleSportOf(league: string): Sport {
  const normalized = (league || '').trim().toUpperCase();
  if (normalized.startsWith('KBL') || normalized.startsWith('WKBL') || normalized.includes('농구')) return 'BASKETBALL';
  return 'FOOTBALL';
}

type ScheduleEntry = {
  id: string;
  league: string;
  round_label: string;
  match_date: string;
  kickoff_time: string;
  home_team: string;
  away_team: string;
  fla_staff: string;
  fpa_home_staff: string;
  fpa_away_staff: string;
  created_at: string;
  updated_at: string;
};

type ScheduleForm = Omit<ScheduleEntry, 'id' | 'created_at' | 'updated_at'>;

const TEAM_OPTIONS_BY_CLASS: Record<string, string[]> = {
  K3: [
    'FC강릉',
    'FC목포',
    '경주한수원FC',
    '당진시민축구단',
    '대전코레일FC',
    '부산교통공사축구단',
    '시흥시민축구단',
    '양평FC',
    '여주FC',
    '울산시민축구단',
    '전북현대모터스',
    '창원FC',
    '춘천시민축구단',
    '포천시민축구단',
  ],
  WK: [
    '강진SWANSWFC',
    '경주한수원WFC',
    '상무여자축구단',
    '서울시청',
    '세종스포츠토토여자축구단',
    '수원FC위민',
    '인천현대제철',
    '화천 KSPO 여자축구단',
  ],
  'SUFA-S': [
    '고려대 FC DREAM',
    '서울시립대 아마축구부',
    '숭실대 SSC',
    '연세대 FC연세',
    '연세대 WTF',
    '중앙대 청우회',
    '한양대 라이언',
    '한체대 태풍',
  ],
  'SUFA-A': [
    '고려대 아마추어축구부',
    '광운대 KWPE',
    '동국대 FC TOTO',
    '서울시립대 AZURE',
    '서강대 서강축구반',
    '중앙대 FC BASTARD',
    '한체대 FC LABAMBA',
    '한체대 FC 리히트',
  ],
  'SUFA-B': [
    '건국대 N:TROPY',
    '상명대 캐논',
    '서강대 KLASSIKER',
    '서울과기대 FC CTRL',
    '서울과기대 FC GAIA',
    '성균관대 성균축구단',
    '한국외대 야생마FC',
    '한양대 한백사',
  ],
  'SUFA-L': [
    '고려대 FC ELISE',
    '국민대 한마음 레이디스',
    '동국대 FC 엘레펜테',
    '서울대 SNUWFC',
    '서울시립대 WFC.BETA',
    '숙명여대 FC숙명',
    '연세대 W-KICKS',
    '이화여대 ESSA',
    '이화여대 FC콕',
    '한체대 FC천마',
  ],
};

function TeamCombobox({
  value,
  onSelect,
  options,
  disabledOption,
  placeholder,
}: {
  value: string;
  onSelect: (team: string) => void;
  options: string[];
  disabledOption?: string;
  placeholder: string;
}) {
  // query === null means "not searching": the input shows the selected value.
  const [query, setQuery] = useState<string | null>(null);
  const [isOpen, setIsOpen] = useState(false);
  const [highlight, setHighlight] = useState(0);

  const filtered = useMemo(() => {
    const q = (query ?? '').trim().toLowerCase();
    if (!q) return options;
    return options.filter((team) => team.toLowerCase().includes(q));
  }, [options, query]);

  const close = () => {
    setIsOpen(false);
    setQuery(null);
    setHighlight(0);
  };

  const commit = (team: string) => {
    if (team === disabledOption) return;
    onSelect(team);
    close();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setIsOpen(true);
      setHighlight((h) => Math.min(h + 1, filtered.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setHighlight((h) => Math.max(h - 1, 0));
    } else if (e.key === 'Enter') {
      if (!isOpen) return;
      e.preventDefault();
      const team = filtered[highlight];
      if (team) commit(team);
    } else if (e.key === 'Escape') {
      close();
    }
  };

  return (
    <div className="team-combobox">
      <input
        value={query ?? value}
        placeholder={placeholder}
        onFocus={() => setIsOpen(true)}
        onBlur={close}
        onKeyDown={handleKeyDown}
        onChange={(e) => {
          setQuery(e.target.value);
          setIsOpen(true);
          setHighlight(0);
        }}
      />
      {isOpen ? (
        <div className="team-combobox-list" onMouseDown={(e) => e.preventDefault()}>
          {filtered.length ? (
            filtered.map((team, index) => (
              <button
                key={team}
                type="button"
                disabled={team === disabledOption}
                className={`team-combobox-option${index === highlight ? ' highlighted' : ''}${team === value ? ' selected' : ''}`}
                onMouseEnter={() => setHighlight(index)}
                onClick={() => commit(team)}
              >
                {team}
              </button>
            ))
          ) : (
            <div className="team-combobox-empty">검색 결과 없음</div>
          )}
        </div>
      ) : null}
    </div>
  );
}

export default function Dashboard() {
  const PAGE_SIZE = 7;
  const { sport } = useSportContext();
  const [createOpen, setCreateOpen] = useState(false);
  const [creatingMatch, setCreatingMatch] = useState(false);
  const creatingMatchRef = useRef(false);
  const [createError, setCreateError] = useState('');
  const [createdMatch, setCreatedMatch] = useState<{ id?: string; name: string; sport: Sport } | null>(null);
  const [matches, setMatches] = useState<Match[]>([]);
  const [matchTotal, setMatchTotal] = useState(0);
  const [activeMatchTotal, setActiveMatchTotal] = useState(0);
  const [archivedMatchTotal, setArchivedMatchTotal] = useState(0);
  const [assignedMatchTotal, setAssignedMatchTotal] = useState(0);
  const [rtmpMatchTotal, setRtmpMatchTotal] = useState(0);
  const [matchClassOptions, setMatchClassOptions] = useState<string[]>([]);
  const [competitionClasses, setCompetitionClasses] = useState<CompetitionClass[]>([]);
  const [runningMatchIds, setRunningMatchIds] = useState<string[]>([]);
  const [homeTeam, setHomeTeam] = useState('');
  const [awayTeam, setAwayTeam] = useState('');
  const [competitionClass, setCompetitionClass] = useState('K3');
  const [roundNumber, setRoundNumber] = useState(1);
  const [streamMode, setStreamMode] = useState<'STREAM' | 'MANUAL'>('STREAM');
  const [basketballPeriodCount, setBasketballPeriodCount] = useState(4);
  const [basketballPeriodMinutes, setBasketballPeriodMinutes] = useState(10);
  const [futsalPlayerFormat, setFutsalPlayerFormat] = useState<5 | 6 | 7>(6);
  const [futsalPeriodMode, setFutsalPeriodMode] = useState<'HALVES' | 'SINGLE'>('HALVES');
  const [futsalFirstHalfMinutes, setFutsalFirstHalfMinutes] = useState(15);
  const [futsalSecondHalfMinutes, setFutsalSecondHalfMinutes] = useState(15);
  const [assignOperator, setAssignOperator] = useState(false);
  const [broadcastGraphicsEnabled, setBroadcastGraphicsEnabled] = useState(true);
  const [ingestProtocol, setIngestProtocol] = useState<'SRT' | 'RTMP'>('RTMP');
  const [error, setError] = useState('');
  const [listMode, setListMode] = useState<'active' | 'archived'>('active');
  const [classFilter, setClassFilter] = useState('ALL');
  // 경기 검색 — 서버에서 7개씩 받으므로 검색어도 서버로 보낸다. 입력을 멈추고 0.3초 뒤에 찾는다.
  const [searchText, setSearchText] = useState('');
  const [searchQuery, setSearchQuery] = useState('');
  useEffect(() => {
    const t = setTimeout(() => setSearchQuery(searchText.trim()), 300);
    return () => clearTimeout(t);
  }, [searchText]);
  const [activePage, setActivePage] = useState(1);
  const [archivedPage, setArchivedPage] = useState(1);
  const [isClassModalOpen, setIsClassModalOpen] = useState(false);
  const [classModalMode, setClassModalMode] = useState<'create' | 'edit'>('create');
  const [newClassCode, setNewClassCode] = useState('');
  const [newClassName, setNewClassName] = useState('');
  const [newClassFirstHalf, setNewClassFirstHalf] = useState(45);
  const [newClassSecondHalf, setNewClassSecondHalf] = useState(45);
  const [newClassExtraFirstHalf, setNewClassExtraFirstHalf] = useState(15);
  const [newClassExtraSecondHalf, setNewClassExtraSecondHalf] = useState(15);
  const [editingClassCode, setEditingClassCode] = useState('');
  const [editingClassName, setEditingClassName] = useState('');
  const [editingClassFirstHalf, setEditingClassFirstHalf] = useState(45);
  const [editingClassSecondHalf, setEditingClassSecondHalf] = useState(45);
  const [editingClassExtraFirstHalf, setEditingClassExtraFirstHalf] = useState(15);
  const [editingClassExtraSecondHalf, setEditingClassExtraSecondHalf] = useState(15);
  const [classModalError, setClassModalError] = useState('');
  const [classModalNotice, setClassModalNotice] = useState('');
  const [importingClassTeams, setImportingClassTeams] = useState('');
  const [sessionUser, setSessionUser] = useState<SessionUser | null>(null);
  const [calendarMonth, setCalendarMonth] = useState(() => {
    const now = new Date();
    return new Date(now.getFullYear(), now.getMonth(), 1);
  });
  const [selectedDate, setSelectedDate] = useState(() => {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, '0');
    const d = String(now.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  });
  const [scheduleEntries, setScheduleEntries] = useState<ScheduleEntry[]>([]);
  const [scheduleError, setScheduleError] = useState('');
  const [scheduleNotice, setScheduleNotice] = useState('');
  const [scheduleFile, setScheduleFile] = useState<File | null>(null);
  const [replaceSchedule, setReplaceSchedule] = useState(false);
  const [editingScheduleId, setEditingScheduleId] = useState<string | null>(null);
  const [isScheduleModalOpen, setIsScheduleModalOpen] = useState(false);
  const [isScheduleImportOpen, setIsScheduleImportOpen] = useState(false);
  const [scheduleForm, setScheduleForm] = useState<ScheduleForm>({
    league: 'K3',
    round_label: '',
    match_date: selectedDate,
    kickoff_time: '19:00',
    home_team: '',
    away_team: '',
    fla_staff: '',
    fpa_home_staff: '',
    fpa_away_staff: '',
  });
  const [bootstrapReady, setBootstrapReady] = useState(false);
  const loadedQueryRef = useRef('');

  const matchQuery = () => {
    const currentPage = listMode === 'active' ? activePage : archivedPage;
    const params = new URLSearchParams({
      sport,
      archived: String(listMode === 'archived'),
      limit: String(PAGE_SIZE),
      offset: String((currentPage - 1) * PAGE_SIZE),
    });
    if (classFilter !== 'ALL') params.set('competition_class', classFilter);
    if (searchQuery) params.set('q', searchQuery);
    return params;
  };

  const applyMatchPage = (matchesData: DashboardMatchPage) => {
    setMatches(Array.isArray(matchesData.items) ? matchesData.items : []);
    setMatchTotal(Number(matchesData.total) || 0);
    setActiveMatchTotal(Number(matchesData.active_total) || 0);
    setArchivedMatchTotal(Number(matchesData.archived_total) || 0);
    setAssignedMatchTotal(Number(matchesData.assigned_total) || 0);
    setRtmpMatchTotal(Number(matchesData.rtmp_total) || 0);
    setMatchClassOptions(Array.isArray(matchesData.class_options) ? matchesData.class_options : []);
  };

  const loadBootstrap = async () => {
    try {
      const params = matchQuery();
      const data = await apiJson<DashboardBootstrap>(`/dashboard/bootstrap?${params.toString()}`);
      applyMatchPage(data.matches);
      const classes = Array.isArray(data.competition_classes) ? data.competition_classes : [];
      const schedules = Array.isArray(data.schedule_entries) ? data.schedule_entries : [];
      setCompetitionClasses(classes);
      setScheduleEntries(schedules);
      writeDashboardStaticCache(classes, schedules);
      setSessionUser(data.user || null);
      setRunningMatchIds(Array.isArray(data.stream_status?.running_match_ids) ? data.stream_status.running_match_ids : []);
      loadedQueryRef.current = params.toString();
      setError('');
    } catch (loadError) {
      setMatches([]);
      setMatchTotal(0);
      setActiveMatchTotal(0);
      setArchivedMatchTotal(0);
      setAssignedMatchTotal(0);
      setRtmpMatchTotal(0);
      setRunningMatchIds([]);
      setError(errorMessage(loadError, '경기 목록을 불러오지 못했습니다. 잠시 후 새로고침해 주세요.', { fixed: true }));
    } finally {
      setBootstrapReady(true);
    }
  };

  useEffect(() => {
    setBootstrapReady(false);
    const cached = readDashboardStaticCache();
    if (cached) {
      setCompetitionClasses(cached.competitionClasses);
      setScheduleEntries(cached.scheduleEntries);
    }
    void loadBootstrap();
  // Sport context changes the entire data scope; bootstrap once for the new scope.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sport]);

  const refreshLive = async () => {
    try {
      const params = matchQuery();
      const [matchesData, streamStatusData] = await Promise.all([
        apiJson<DashboardMatchPage>(`/dashboard/matches?${params.toString()}`),
        apiJson<StreamStatus>('/admin/streams/status').catch(() => ({ running_match_ids: [] })),
      ]);
      applyMatchPage(matchesData);
      setRunningMatchIds(Array.isArray(streamStatusData.running_match_ids) ? streamStatusData.running_match_ids : []);
      loadedQueryRef.current = params.toString();
      setError('');
    } catch (loadError) {
      setError(errorMessage(loadError, '경기 목록을 불러오지 못했습니다. 잠시 후 새로고침해 주세요.', { fixed: true }));
    }
  };

  useEffect(() => {
    if (!bootstrapReady) return;
    const params = matchQuery();
    if (loadedQueryRef.current !== params.toString()) void refreshLive();
    // The recurring call refreshes only dynamic match/stream state. Competition
    // classes and schedules stay in the five-minute session cache.
    const timer = setInterval(() => void refreshLive(), 15000);
    return () => clearInterval(timer);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bootstrapReady, listMode, classFilter, searchQuery, activePage, archivedPage]);

  const load = async () => {
    await loadBootstrap();
  };

  const isSuperuser = sessionUser?.role === 'SUPERADMIN';

  useEffect(() => {
    if (!editingScheduleId) {
      setScheduleForm((current) => ({ ...current, match_date: selectedDate }));
    }
  }, [selectedDate, editingScheduleId]);

  const generatedMatchName = useMemo(() => {
    const home = homeTeam.trim();
    const away = awayTeam.trim();
    if (!home || !away) return '';
    if (sport === 'BASKETBALL') return `[BASKETBALL | ${roundNumber}R] ${home} vs ${away}`;
    if (sport === 'FUTSAL') return `[FUTSAL-QUEENCUP | ${roundNumber}R] ${home} vs ${away}`;
    return `[${competitionClass} | ${roundNumber}R] ${home} vs ${away}`;
  }, [sport, competitionClass, roundNumber, homeTeam, awayTeam]);

  const createMatch = async () => {
    if (creatingMatchRef.current) return;
    setCreatedMatch(null);
    if (!homeTeam.trim() || !awayTeam.trim()) {
      setCreateError('홈팀과 어웨이팀을 모두 선택하거나 입력하세요.');
      return;
    }
    if (homeTeam.trim() === awayTeam.trim()) {
      setCreateError('홈팀과 어웨이팀은 서로 달라야 합니다.');
      return;
    }
    setCreateError('');
    creatingMatchRef.current = true;
    setCreatingMatch(true);
    try {
      const response = await apiFetch('/matches', {
        method: 'POST',
        body: JSON.stringify({
          name: generatedMatchName,
          sport,
          competition_class: sport === 'BASKETBALL' ? 'BASKETBALL' : sport === 'FUTSAL' ? 'FUTSAL-QUEENCUP' : competitionClass,
          round_number: roundNumber,
          stream_mode: sport !== 'FUTSAL' ? streamMode : 'MANUAL',
          assign_operator: assignOperator,
          ingest_protocol: sport !== 'FUTSAL' && streamMode === 'STREAM' ? (sport === 'BASKETBALL' ? 'RTMP' : ingestProtocol) : null,
          first_half_minutes: sport === 'FUTSAL' ? futsalFirstHalfMinutes : undefined,
          second_half_minutes: sport === 'FUTSAL' ? futsalSecondHalfMinutes : undefined,
          metadata: sport === 'BASKETBALL'
            ? {
                recording_enabled: streamMode === 'STREAM',
                period_count: basketballPeriodCount,
                period_minutes: basketballPeriodMinutes,
                shot_clock_seconds: 24,
              }
            : sport === 'FUTSAL'
              ? {
                  sport_profile: 'FUTSAL_QUEENCUP',
                  period_mode: futsalPeriodMode,
                  match_minutes: futsalFirstHalfMinutes,
                  player_format: futsalPlayerFormat,
                  pitch_length_m: 40,
                  pitch_width_m: 20,
                  media_enabled: false,
                  live_coder_enabled: false,
                }
            : {
                broadcast_enabled: broadcastGraphicsEnabled,
              },
        }),
      });

      if (!response.ok) {
        setCreateError(await responseError(response, '경기를 생성하지 못했습니다. 입력 내용을 확인해 주세요.'));
        return;
      }

      // A successful POST remains successful even if the following list refresh fails.
      const created: Partial<Match> | null = await response.json().catch(() => null);
      setCreatedMatch({ id: typeof created?.id === 'string' ? created.id : undefined, name: generatedMatchName, sport });
      if (sport === 'BASKETBALL' && streamMode === 'STREAM' && typeof created?.id === 'string') {
        try {
          const recording = await apiFetch(`/recordings/matches/${created.id}/start`, { method: 'POST' });
          if (!recording.ok) setCreateError('경기는 생성됐지만 녹화 준비를 완료하지 못했습니다. 아래 경기 영상 영역에서 다시 준비해 주세요.');
        } catch { setCreateError('경기는 생성됐습니다. 아래 경기 영상 영역에서 녹화 준비를 다시 시도해 주세요.'); }
      }
      setListMode('active');
      setClassFilter('ALL');
      setActivePage(1);
      setHomeTeam('');
      setAwayTeam('');
      setCompetitionClass('K3');
      setRoundNumber(1);
      setStreamMode('STREAM');
      setBasketballPeriodCount(4);
      setBasketballPeriodMinutes(10);
      setFutsalPlayerFormat(6);
      setFutsalFirstHalfMinutes(15);
      setFutsalSecondHalfMinutes(15);
      setAssignOperator(false);
      setBroadcastGraphicsEnabled(true);
      setIngestProtocol('RTMP');
      await load();
    } catch {
      setCreateError('서버 연결이 끊겼습니다. 경기 목록에서 생성 여부를 확인한 뒤 다시 시도해 주세요.');
    } finally {
      creatingMatchRef.current = false;
      setCreatingMatch(false);
    }
  };

  const handleCompetitionClassChange = (nextClass: string) => {
    setCompetitionClass(nextClass);
    setHomeTeam('');
    setAwayTeam('');
  };

  const openCompetitionClassModal = () => {
    setClassModalMode('create');
    setClassModalError('');
    setClassModalNotice('');
    setIsClassModalOpen(true);
  };

  const createCompetitionClass = async () => {
    const code = newClassCode.trim().toUpperCase();
    const name = newClassName.trim() || code;
    if (!code) {
      setClassModalError('대회 코드를 입력하세요.');
      return;
    }
    if (!/^[A-Z0-9가-힣-]+$/.test(code)) {
      setClassModalError("대회 코드는 한글, 영문 대문자, 숫자, '-'만 사용할 수 있습니다. 괄호는 표시 이름에서 사용하세요.");
      return;
    }
    setClassModalError('');

    const response = await apiFetch('/competition-classes', {
      method: 'POST',
      body: JSON.stringify({
        code,
        name,
        first_half_minutes: newClassFirstHalf,
        second_half_minutes: newClassSecondHalf,
        extra_first_half_minutes: newClassExtraFirstHalf,
        extra_second_half_minutes: newClassExtraSecondHalf,
      }),
    });

    if (!response.ok) {
      setClassModalError(await responseMessage(response, { action: '대회를 만들지 못했습니다' }));
      return;
    }

    setCompetitionClass(code);
    setNewClassCode('');
    setNewClassName('');
    setNewClassFirstHalf(45);
    setNewClassSecondHalf(45);
    setNewClassExtraFirstHalf(15);
    setNewClassExtraSecondHalf(15);
    setIsClassModalOpen(false);
    await load();
  };

  const startEditCompetitionClass = (item: CompetitionClass) => {
    setClassModalError('');
    setClassModalNotice('');
    setClassModalMode('edit');
    setEditingClassCode(item.code);
    setEditingClassName(item.name);
    setEditingClassFirstHalf(item.first_half_minutes);
    setEditingClassSecondHalf(item.second_half_minutes);
    setEditingClassExtraFirstHalf(item.extra_first_half_minutes ?? 15);
    setEditingClassExtraSecondHalf(item.extra_second_half_minutes ?? 15);
  };

  const cancelEditCompetitionClass = () => {
    setEditingClassCode('');
    setEditingClassName('');
    setEditingClassFirstHalf(45);
    setEditingClassSecondHalf(45);
    setEditingClassExtraFirstHalf(15);
    setEditingClassExtraSecondHalf(15);
    setClassModalError('');
    setClassModalNotice('');
  };

  const switchCompetitionClassMode = (mode: 'create' | 'edit') => {
    setClassModalMode(mode);
    setClassModalError('');
    setClassModalNotice('');
    if (mode === 'create') cancelEditCompetitionClass();
  };

  const updateCompetitionClass = async () => {
    if (!editingClassCode) return;
    const name = editingClassName.trim() || editingClassCode;
    setClassModalError('');

    const response = await apiFetch(`/competition-classes/${encodeURIComponent(editingClassCode)}`, {
      method: 'PUT',
      body: JSON.stringify({
        name,
        first_half_minutes: editingClassFirstHalf,
        second_half_minutes: editingClassSecondHalf,
        extra_first_half_minutes: editingClassExtraFirstHalf,
        extra_second_half_minutes: editingClassExtraSecondHalf,
      }),
    });

    if (!response.ok) {
      setClassModalError(await responseMessage(response, { action: '대회 정보를 저장하지 못했습니다' }));
      return;
    }

    const updatedCode = editingClassCode;
    cancelEditCompetitionClass();
    setClassModalNotice(`${updatedCode} 대회 정보를 수정했습니다.`);
    await load();
  };

  const deleteCompetitionClass = async (item: CompetitionClass) => {
    if (!window.confirm(`${item.code} 대회를 삭제할까요? 되돌릴 수 없습니다.`)) return;
    setClassModalError('');
    setClassModalNotice('');

    const response = await apiFetch(`/competition-classes/${encodeURIComponent(item.code)}`, {
      method: 'DELETE',
    });

    if (!response.ok) {
      if (response.status === 409) {
        window.alert(`${item.code} 대회로 만든 경기가 있어 삭제할 수 없습니다.\n해당 대회의 경기가 하나도 없어야 삭제할 수 있습니다.`);
        return;
      }
      setClassModalError(await responseMessage(response, { action: '대회를 삭제하지 못했습니다' }));
      return;
    }

    if (editingClassCode === item.code) cancelEditCompetitionClass();
    if (competitionClass === item.code) handleCompetitionClassChange('K3');
    setClassModalNotice(`${item.code} 대회를 삭제했습니다.`);
    await load();
  };

  const downloadCompetitionTeams = async (item: CompetitionClass) => {
    setClassModalError('');
    setClassModalNotice('');
    const response = await fetch(`${API_BASE}/competition-classes/${encodeURIComponent(item.code)}/teams.csv`, {
      credentials: 'include',
    });
    if (!response.ok) {
      setClassModalError(await responseMessage(response, { action: '팀 목록을 다운로드하지 못했습니다' }));
      return;
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${item.code}_teams.csv`;
    link.click();
    URL.revokeObjectURL(url);
    setClassModalNotice(`${item.code} 팀 목록을 다운로드했습니다.`);
  };

  const importCompetitionTeams = async (item: CompetitionClass, file: File | null) => {
    if (!file) return;
    setClassModalError('');
    setClassModalNotice('');
    setImportingClassTeams(item.code);
    const formData = new FormData();
    formData.append('file', file);
    try {
      const response = await fetch(`${API_BASE}/competition-classes/${encodeURIComponent(item.code)}/teams/import-csv`, {
        method: 'POST',
        credentials: 'include',
        body: formData,
      });
      const text = await response.text();
      if (!response.ok) {
        setClassModalError(errorFromBody(response.status, text, { action: '팀 목록을 올리지 못했습니다', url: response.url }).message);
        return;
      }
      const result = text ? JSON.parse(text) : { team_count: 0 };
      setClassModalNotice(`${item.code} 팀 목록 ${result.team_count || 0}개를 등록했습니다.`);
      if (competitionClass === item.code) {
        setHomeTeam('');
        setAwayTeam('');
      }
      await load();
    } catch (loadError) {
      setClassModalError(errorMessage(loadError, '팀 목록을 올리지 못했습니다.'));
    } finally {
      setImportingClassTeams('');
    }
  };

  const resetScheduleForm = (date = selectedDate) => {
    setEditingScheduleId(null);
    setScheduleForm({
      league: sport === 'BASKETBALL' ? 'KBL' : competitionClass || 'K3',
      round_label: String(roundNumber || ''),
      match_date: date,
      kickoff_time: '19:00',
      home_team: '',
      away_team: '',
      fla_staff: '',
      fpa_home_staff: '',
      fpa_away_staff: '',
    });
  };

  const updateScheduleField = (key: keyof ScheduleForm, value: string) => {
    setScheduleForm((current) => ({ ...current, [key]: value }));
  };

  const openCreateSchedule = () => {
    resetScheduleForm(selectedDate);
    setScheduleError('');
    setScheduleNotice('');
    setIsScheduleModalOpen(true);
  };

  const closeScheduleModal = () => {
    setIsScheduleModalOpen(false);
    setScheduleError('');
    resetScheduleForm();
  };

  const startEditSchedule = (entry: ScheduleEntry) => {
    setEditingScheduleId(entry.id);
    setScheduleError('');
    setScheduleNotice('');
    setScheduleForm({
      league: entry.league,
      round_label: entry.round_label,
      match_date: entry.match_date,
      kickoff_time: entry.kickoff_time,
      home_team: entry.home_team,
      away_team: entry.away_team,
      fla_staff: entry.fla_staff,
      fpa_home_staff: entry.fpa_home_staff,
      fpa_away_staff: entry.fpa_away_staff,
    });
    setIsScheduleModalOpen(true);
  };

  const openScheduleImport = () => {
    setScheduleError('');
    setScheduleNotice('');
    setIsScheduleImportOpen(true);
  };

  const closeScheduleImport = () => {
    setIsScheduleImportOpen(false);
    setScheduleFile(null);
    setReplaceSchedule(false);
    setScheduleError('');
  };

  const saveScheduleEntry = async () => {
    if (!scheduleForm.match_date || !scheduleForm.kickoff_time || !scheduleForm.home_team.trim() || !scheduleForm.away_team.trim()) {
      setScheduleError('날짜, 시간, 홈팀, 어웨이팀은 필수입니다.');
      return;
    }
    setScheduleError('');
    setScheduleNotice('');

    const response = await apiFetch(editingScheduleId ? `/schedule-entries/${editingScheduleId}` : '/schedule-entries', {
      method: editingScheduleId ? 'PUT' : 'POST',
      body: JSON.stringify(scheduleForm),
    });
    if (!response.ok) {
      setScheduleError(await responseMessage(response, { action: '일정을 저장하지 못했습니다' }));
      return;
    }
    setScheduleNotice(editingScheduleId ? '일정을 수정했습니다.' : '일정을 추가했습니다.');
    setSelectedDate(scheduleForm.match_date);
    setCalendarMonth(new Date(`${scheduleForm.match_date}T00:00:00`));
    setIsScheduleModalOpen(false);
    resetScheduleForm(scheduleForm.match_date);
    await load();
  };

  const deleteScheduleEntry = async (entry: ScheduleEntry) => {
    const ok = window.confirm(`${entry.kickoff_time} ${entry.home_team} vs ${entry.away_team} 일정을 삭제할까요?`);
    if (!ok) return;
    setScheduleError('');
    setScheduleNotice('');
    const response = await apiFetch(`/schedule-entries/${entry.id}`, { method: 'DELETE' });
    if (!response.ok) {
      setScheduleError(await responseMessage(response, { action: '일정을 삭제하지 못했습니다' }));
      return;
    }
    setScheduleNotice('일정을 삭제했습니다.');
    if (editingScheduleId === entry.id) resetScheduleForm();
    await load();
  };

  const importScheduleCsv = async () => {
    if (!scheduleFile) {
      setScheduleError('업로드할 CSV 파일을 선택하세요.');
      return;
    }
    setScheduleError('');
    setScheduleNotice('');
    const formData = new FormData();
    formData.append('file', scheduleFile);
    const response = await fetch(`${API_BASE}/schedule-entries/import-csv?replace_existing=${replaceSchedule ? 'true' : 'false'}`, {
      method: 'POST',
      credentials: 'include',
      body: formData,
    });
    const text = await response.text();
    if (!response.ok) {
      setScheduleError(errorFromBody(response.status, text, { action: 'CSV를 올리지 못했습니다', url: response.url }).message);
      return;
    }
    const result = text ? JSON.parse(text) : { imported: 0, created: 0, updated: 0 };
    setScheduleNotice(`CSV 반영 완료: ${result.imported}행 · 신규 ${result.created} · 수정 ${result.updated}`);
    closeScheduleImport();
    await load();
  };

  const downloadScheduleTemplate = () => {
    const csv = `리그,라운드,날짜,시간,홈팀,어웨이팀,FLA담당자,FPA(홈),FPA(어웨이)\nK3,1,2026-07-04,19:00,홈팀명,어웨이팀명,FLA담당자,FPA홈담당자,FPA어웨이담당자\n`;
    const blob = new Blob([`\ufeff${csv}`], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'fpc_schedule_template.csv';
    link.click();
    URL.revokeObjectURL(url);
  };

  // 삭제 확인 창 — 한 번 묻고 "삭제"를 누르면 지운다. 시계가 돌고 있는 경기면 서버가 409 로
  // 막으므로, 같은 창 문구를 그 경고로 바꿔 한 번 더 누르게 한다(그때만 confirm_live_action).
  // 매치 컨트롤 "경기 종료" 후 넘어오면, 송출 중지·HLS 정리 중 실패한 단계가 있었는지 알려 준다.
  // 오류 칸(error)은 15초 새로고침마다 비워지므로 따로 두고, 닫을 때까지 남긴다.
  const [endMatchNotice, setEndMatchNotice] = useState('');
  useEffect(() => {
    try {
      const note = window.sessionStorage.getItem('fla-end-match-notice');
      if (note) { window.sessionStorage.removeItem('fla-end-match-notice'); setEndMatchNotice(note); }
    } catch { /* 저장소를 못 쓰면 안내만 생략 */ }
  }, []);
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; name: string; live: boolean } | null>(null);
  const [deletingMatch, setDeletingMatch] = useState(false);

  const confirmDeleteMatch = async () => {
    if (!deleteTarget) return;
    setDeletingMatch(true);
    setError('');
    try {
      const response = await apiFetch(
        `/matches/${deleteTarget.id}?stop_stream=true${deleteTarget.live ? '&confirm_live_action=true' : ''}`,
        { method: 'DELETE' },
      );
      if (response.status === 409 && !deleteTarget.live) {
        setDeleteTarget({ ...deleteTarget, live: true });
        return;
      }
      setDeleteTarget(null);
      if (!response.ok) {
        setError(await responseMessage(response, { action: '경기를 삭제하지 못했습니다' }));
        return;
      }
      await load();
    } finally {
      setDeletingMatch(false);
    }
  };

  const setArchived = async (matchId: string, archived: boolean) => {
    // 매치 컨트롤은 입력을 이 기기에 먼저 남기고 뒤에서 보낸다. 다 보내기 전에 보관하면 서버가
    // 보관 경기 쓰기를 막아 남은 입력이 저장되지 못한다 — 보관 전에 그 사실을 알린다.
    const unsent = archived ? countStoredFlaInputs(matchId) : 0;
    const prompt = archived
      ? `${unsent ? `이 기기에 아직 서버에 못 보낸 경기 입력이 ${unsent}건 있습니다. 보관하면 저장되지 않습니다.\n\n` : ''}이 경기를 보관할까요? 보관 후에는 상세 페이지가 read-only가 됩니다.`
      : '이 경기를 다시 운영 목록으로 복원할까요?';
    if (!window.confirm(prompt)) return;

    setError('');
    let response = await apiFetch(`/matches/${matchId}/archive`, {
      method: 'POST',
      body: JSON.stringify({
        archived,
        stop_stream: archived,
      }),
    });

    if (response.status === 409) {
      // 409 = 시계가 도는 경기. 확인 창엔 한국어만, 서버 원문은 콘솔로(판정은 서버 detail 원문으로).
      const conflict = await errorFromResponse(response, {});
      warnRaw('경기 보관 409 — 한 번 더 확인', conflict);
      const confirmLive = window.confirm(/blocked while match clock is running/.test(errorDetail(conflict))
        ? '경기 시계가 돌고 있습니다. 그래도 보관하면 송출이 멈춥니다. 계속할까요?'
        : `${conflict.message}\n\n계속 진행할까요?`);
      if (!confirmLive) return;
      response = await apiFetch(`/matches/${matchId}/archive?confirm_live_action=true`, {
        method: 'POST',
        body: JSON.stringify({
          archived,
          stop_stream: archived,
        }),
      });
    }

    if (!response.ok) {
      setError(await responseMessage(response, { action: archived ? '경기를 보관하지 못했습니다' : '경기를 복원하지 못했습니다' }));
      return;
    }

    await load();
  };

  const monthLabel = `${calendarMonth.getFullYear()}-${String(calendarMonth.getMonth() + 1).padStart(2, '0')}`;
  const firstDay = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth(), 1);
  const lastDay = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + 1, 0);
  const startWeekday = firstDay.getDay();
  const dayCount = lastDay.getDate();

  const visibleScheduleItems = scheduleEntries.filter((item) => scheduleSportOf(item.league) === sport);

  const countByDate = visibleScheduleItems.reduce<Record<string, number>>((acc, item) => {
    if (!item.match_date) return acc;
    acc[item.match_date] = (acc[item.match_date] || 0) + 1;
    return acc;
  }, {});

  const selectedMatches = visibleScheduleItems
    .filter((item) => item.match_date === selectedDate)
    .sort((a, b) => a.kickoff_time.localeCompare(b.kickoff_time));

  const dayCells: Array<number | null> = [];
  for (let i = 0; i < startWeekday; i += 1) dayCells.push(null);
  for (let day = 1; day <= dayCount; day += 1) dayCells.push(day);
  while (dayCells.length % 7 !== 0) dayCells.push(null);

  const liveCount = runningMatchIds.length;
  const selectedCompetition = useMemo(
    () => competitionClasses.find((item) => item.code === competitionClass),
    [competitionClasses, competitionClass]
  );
  const competitionOptions = useMemo(() => {
    if (competitionClasses.length > 0) return competitionClasses;
    return [
      { code: 'K3', name: 'K3', first_half_minutes: 45, second_half_minutes: 45, created_at: '' },
      { code: 'WK', name: 'WK', first_half_minutes: 45, second_half_minutes: 45, created_at: '' },
      { code: 'CUSTOM', name: 'CUSTOM', first_half_minutes: 45, second_half_minutes: 45, created_at: '' },
      { code: 'SUFA-S', name: 'SUFA-S', first_half_minutes: 20, second_half_minutes: 20, created_at: '' },
      { code: 'SUFA-A', name: 'SUFA-A', first_half_minutes: 20, second_half_minutes: 20, created_at: '' },
      { code: 'SUFA-B', name: 'SUFA-B', first_half_minutes: 20, second_half_minutes: 20, created_at: '' },
      { code: 'SUFA-L', name: 'SUFA-L', first_half_minutes: 20, second_half_minutes: 20, created_at: '' },
    ];
  }, [competitionClasses]);
  // Sorted copy so the dropdown stays alphabetized no matter what order the
  // imported CSV/Excel sheet listed the teams in; re-sorts whenever the
  // competition's team list reloads after an upload.
  const selectedTeamOptions = useMemo(() => {
    const teams = selectedCompetition?.team_options?.length
      ? selectedCompetition.team_options
      : TEAM_OPTIONS_BY_CLASS[competitionClass] || [];
    return [...teams].sort((a, b) => a.localeCompare(b, 'ko'));
  }, [selectedCompetition, competitionClass]);
  const usesTeamDropdown = selectedTeamOptions.length > 0;
  const availableClasses = useMemo(() => {
    const classes = new Set([
      ...competitionOptions.map((item) => item.code),
      ...matchClassOptions.map((item) => item.toUpperCase()),
    ]);
    return ['ALL', ...Array.from(classes).sort()];
  }, [competitionOptions, matchClassOptions]);
  const activePageCount = listMode === 'active'
    ? Math.max(1, Math.ceil(matchTotal / PAGE_SIZE))
    : Math.max(1, Math.ceil(activeMatchTotal / PAGE_SIZE));
  const archivedPageCount = listMode === 'archived'
    ? Math.max(1, Math.ceil(matchTotal / PAGE_SIZE))
    : Math.max(1, Math.ceil(archivedMatchTotal / PAGE_SIZE));

  useEffect(() => {
    setActivePage(1);
    setArchivedPage(1);
  }, [classFilter, searchQuery, listMode, sport]);

  useEffect(() => {
    if (activePage > activePageCount) setActivePage(activePageCount);
  }, [activePage, activePageCount]);

  useEffect(() => {
    if (archivedPage > archivedPageCount) setArchivedPage(archivedPageCount);
  }, [archivedPage, archivedPageCount]);

  const visibleMatches = matches;
  const currentPage = listMode === 'active' ? activePage : archivedPage;
  const currentPageCount = listMode === 'active' ? activePageCount : archivedPageCount;
  // Keep long archive histories navigable without rendering every page number.
  // Pages move in compact groups of five: 6–10, 11–15, and so on.
  const paginationGroupStart = Math.floor((currentPage - 1) / 5) * 5 + 1;
  const visiblePageNumbers = Array.from(
    { length: Math.min(5, currentPageCount - paginationGroupStart + 1) },
    (_, index) => paginationGroupStart + index,
  );
  const setCurrentPage = (nextPage: number) => {
    if (listMode === 'active') {
      setActivePage(nextPage);
      return;
    }
    setArchivedPage(nextPage);
  };

  return (
    <>
      {deleteTarget ? (
        <ConfirmDialog
          title={deleteTarget.live ? '진행 중인 경기입니다' : '경기를 삭제할까요?'}
          message={deleteTarget.live ? (
            <p>
              <b>{deleteTarget.name}</b> 경기의 시계가 돌고 있습니다. 그래도 삭제하면 송출이 멈추고
              기록·점유·분석 데이터가 모두 지워집니다. 되돌릴 수 없습니다.
            </p>
          ) : (
            <p>
              <b>{deleteTarget.name}</b> 경기의 기록·점유·분석 데이터가 모두 지워집니다. 되돌릴 수 없습니다.
            </p>
          )}
          busy={deletingMatch}
          onConfirm={() => void confirmDeleteMatch()}
          onCancel={() => setDeleteTarget(null)}
        />
      ) : null}
      <main className="page-stack console-dashboard">
        <section className="page-hero">
          <div className="hero-grid">
            <div className="card card-hero grid hero-card-compact">
              <div className="section-heading">
                <div>
                  <div className="sidebar-eyebrow">Overview</div>
                  <h2>{sport === 'BASKETBALL' ? '농구 운영 현황' : sport === 'FUTSAL' ? '퀸컵 풋살 운영 현황' : '운영 현황'}</h2>
                </div>
                <div className="row"><span className={`status-pill ${liveCount > 0 ? 'running' : 'stopped'}`}><span className="live-indicator" /> LIVE {liveCount}</span><a className="button-link btn-primary" href="#create-match" onClick={() => setCreateOpen(true)}>＋ 새 경기 등록</a></div>
              </div>
              <div className="metric-strip metric-strip-overview">
                <div className="metric-tile success">
                  <span className="muted">전체 경기 <span className="metric-index">01</span></span>
                  <strong>{activeMatchTotal + archivedMatchTotal}</strong>
                </div>
                <div className="metric-tile tech">
                  <span className="muted">보관된 경기 <span className="metric-index">02</span></span>
                  <strong>{archivedMatchTotal}</strong>
                </div>
                <div className="metric-tile">
                  <span className="muted">배정된 경기 <span className="metric-index">03</span></span>
                  <strong>{assignedMatchTotal}</strong>
                </div>
                <div className="metric-tile">
                  <span className="muted">{sport === 'BASKETBALL' ? '영상 수신 방식' : 'RTMP 파이프라인'} <span className="metric-index">04</span></span>
                  <strong>{sport === 'BASKETBALL' ? 'RTMP' : sport === 'FOOTBALL' ? rtmpMatchTotal : 0}</strong>
                </div>
              </div>
            </div>

            <details className="card card-panel create-match-disclosure" id="create-match" open={createOpen} onToggle={(event) => setCreateOpen(event.currentTarget.open)}><summary><span><span className="create-plus">＋</span> 새 경기 등록 <span className="muted">대회와 팀을 선택해 운영을 시작하세요</span></span><span className="disclosure-chevron">⌄</span></summary><div className="grid hero-card-wide">
              <div className="section-heading">
                <div>
                  <div className="sidebar-eyebrow">Create Match</div>
                  <h3>{sport === 'BASKETBALL' ? '농구 경기 등록' : sport === 'FUTSAL' ? '퀸컵 풋살 경기 등록' : '새 경기 등록'}</h3>
                </div>
                {sport === 'FOOTBALL' ? <button className="button-compact btn-secondary" disabled={creatingMatch} onClick={openCompetitionClassModal}>
                  대회 관리
                </button> : null}
              </div>
              <fieldset disabled={creatingMatch} aria-label="경기 생성 정보" className={`match-create-fields hero-form-grid compact ${sport === 'BASKETBALL' ? 'basketball-create-form' : ''}`}>
                {sport === 'FOOTBALL' ? <div className="field-stack field-stack-short">
                  <div className="field-label">대회</div>
                  <select value={competitionClass} onChange={(e) => handleCompetitionClassChange(e.target.value)}>
                    {competitionOptions.map((item) => (
                      <option key={item.code} value={item.code}>
                        {item.code}
                      </option>
                    ))}
                  </select>
                </div> : null}

                <div className="field-stack field-stack-round">
                  <div className="field-label">라운드</div>
                  <input
                    min={1}
                    step={1}
                    type="number"
                    value={roundNumber}
                    onChange={(e) => setRoundNumber(Math.max(1, Number(e.target.value) || 1))}
                  />
                </div>

                <div className="field-stack field-stack-wide">
                  <div className="field-label">홈</div>
                  {sport === 'FOOTBALL' && usesTeamDropdown ? (
                    <TeamCombobox
                      value={homeTeam}
                      onSelect={setHomeTeam}
                      options={selectedTeamOptions}
                      disabledOption={awayTeam || undefined}
                      placeholder="홈팀 선택 · 검색"
                    />
                  ) : (
                    <input value={homeTeam} onChange={(e) => setHomeTeam(e.target.value)} placeholder={sport === 'BASKETBALL' ? '예: Home Hoops' : '예: 당진'} />
                  )}
                </div>

                <div className="field-stack field-stack-wide">
                  <div className="field-label">어웨이</div>
                  {sport === 'FOOTBALL' && usesTeamDropdown ? (
                    <TeamCombobox
                      value={awayTeam}
                      onSelect={setAwayTeam}
                      options={selectedTeamOptions}
                      disabledOption={homeTeam || undefined}
                      placeholder="어웨이팀 선택 · 검색"
                    />
                  ) : (
                    <input value={awayTeam} onChange={(e) => setAwayTeam(e.target.value)} placeholder={sport === 'BASKETBALL' ? '예: Away Five' : '예: 경주'} />
                  )}
                </div>

                {sport !== 'FUTSAL' ? <div className="field-stack field-stack-short">
                  <div className="field-label">운영모드</div>
                  <select value={streamMode} onChange={(e) => setStreamMode(e.target.value as 'STREAM' | 'MANUAL')}>
                    <option value="STREAM">{sport === 'BASKETBALL' ? '스트리밍 녹화 + 경기 기록' : 'STREAM'}</option>
                    <option value="MANUAL">{sport === 'BASKETBALL' ? '경기 기록만' : 'MANUAL'}</option>
                  </select>
                </div> : null}

                {sport === 'FOOTBALL' ? <div className="field-stack field-stack-short">
                  <div className="field-label">프로토콜</div>
                  <select value={ingestProtocol} onChange={(e) => setIngestProtocol(e.target.value as 'SRT' | 'RTMP')} disabled={streamMode !== 'STREAM'}>
                    <option value="RTMP">RTMP</option>
                    <option value="SRT">SRT</option>
                  </select>
                </div> : null}

                {sport === 'BASKETBALL' ? (
                  <>
                    <div className="field-stack field-stack-short">
                      <div className="field-label">쿼터 수</div>
                      <input
                        min={1}
                        max={8}
                        step={1}
                        type="number"
                        value={basketballPeriodCount}
                        onChange={(e) => setBasketballPeriodCount(Math.max(1, Math.min(8, Number(e.target.value) || 4)))}
                      />
                    </div>
                    <div className="field-stack field-stack-short">
                      <div className="field-label">쿼터 시간</div>
                      <input
                        min={1}
                        max={15}
                        step={1}
                        type="number"
                        value={basketballPeriodMinutes}
                        onChange={(e) => setBasketballPeriodMinutes(Math.max(1, Math.min(15, Number(e.target.value) || 10)))}
                      />
                    </div>
                  </>
                ) : null}

                {sport === 'FUTSAL' ? (
                  <>
                    <div className="field-stack field-stack-short">
                      <div className="field-label">경기 포맷</div>
                      <select value={futsalPlayerFormat} onChange={(e) => setFutsalPlayerFormat(Number(e.target.value) as 5 | 6 | 7)}>
                        <option value={5}>5 vs 5</option>
                        <option value={6}>6 vs 6</option>
                        <option value={7}>7 vs 7</option>
                      </select>
                    </div>
                    <div className="field-stack field-stack-short">
                      <label className="field-label" htmlFor="futsal-period-mode">진행 방식</label>
                      <select id="futsal-period-mode" value={futsalPeriodMode} onChange={(e) => setFutsalPeriodMode(e.target.value as 'HALVES' | 'SINGLE')}>
                        <option value="HALVES">전반 / 후반</option>
                        <option value="SINGLE">단일 경기 · 전후반 없음</option>
                      </select>
                    </div>
                    <div className="field-stack field-stack-short">
                      <div className="field-label">{futsalPeriodMode === 'SINGLE' ? '전체 경기 시간(분)' : '전반 시간'}</div>
                      <input min={1} max={60} step={1} type="number" value={futsalFirstHalfMinutes} onChange={(e) => setFutsalFirstHalfMinutes(Math.max(1, Math.min(60, Number(e.target.value) || 15)))} />
                    </div>
                    {futsalPeriodMode === 'HALVES' ? <div className="field-stack field-stack-short">
                      <div className="field-label">후반 시간</div>
                      <input min={1} max={60} step={1} type="number" value={futsalSecondHalfMinutes} onChange={(e) => setFutsalSecondHalfMinutes(Math.max(1, Math.min(60, Number(e.target.value) || 15)))} />
                    </div> : null}
                  </>
                ) : null}

                <div className="field-stack field-stack-operator">
                  <div className="field-label">operator 상속</div>
                  <div className="operator-toggle-group">
                    <label className="row operator-toggle-inline">
                      <input
                        type="checkbox"
                        checked={assignOperator}
                        onChange={(e) => setAssignOperator(e.target.checked)}
                        style={{ minHeight: 'auto', width: 18, height: 18 }}
                      />
                      <span>현재 계정 사용</span>
                    </label>
                    {sport === 'FOOTBALL' ? <label className="row operator-toggle-inline broadcast-toggle-inline">
                      <input
                        type="checkbox"
                        checked={broadcastGraphicsEnabled}
                        onChange={(e) => setBroadcastGraphicsEnabled(e.target.checked)}
                        style={{ minHeight: 'auto', width: 18, height: 18 }}
                      />
                      <span>Broadcast 그래픽 생성</span>
                    </label> : null}
                  </div>
                </div>

                <div className="field-stack field-stack-generated">
                  <div className="field-label">생성이름</div>
                  <div className="kbd dashboard-generated-name">
                    {generatedMatchName || (sport === 'BASKETBALL' ? `[BASKETBALL | ${roundNumber}R] 홈팀 vs 어웨이팀` : sport === 'FUTSAL' ? `[FUTSAL-QUEENCUP | ${roundNumber}R] 홈팀 vs 어웨이팀` : `[${competitionClass} | ${roundNumber}R] 홈팀 vs 어웨이팀`)}
                  </div>
                </div>
              </fieldset>
              {sport === 'FOOTBALL' ? <div className="muted dashboard-class-time">
                경기 시간: 전반 {selectedCompetition?.first_half_minutes || 45}분 / 후반 {selectedCompetition?.second_half_minutes || 45}분
              </div> : sport === 'FUTSAL' ? (
                <div className="muted dashboard-class-time">
                  퀸컵 풋살 · {futsalPlayerFormat} vs {futsalPlayerFormat} · {futsalPeriodMode === 'SINGLE' ? `단일 경기 ${futsalFirstHalfMinutes}분` : `전반 ${futsalFirstHalfMinutes}분 / 후반 ${futsalSecondHalfMinutes}분`} · 수동 FLA/FPA
                </div>
              ) : (
                <div className="muted dashboard-class-time">
                  경기 시간: {basketballPeriodCount}Q × {basketballPeriodMinutes}분 · {streamMode === 'STREAM' ? 'RTMP 수신 · 원본 영상 자동 저장' : '수동 경기 기록'}
                </div>
              )}
              <div className="row hero-actions-compact">
                <button className="btn-primary match-create-button" disabled={creatingMatch} aria-busy={creatingMatch} onClick={createMatch}>{creatingMatch ? <><span className="match-create-spinner" aria-hidden="true" /> 경기 생성 중…</> : '경기 생성'}</button>
                <span className="muted" role="status">{creatingMatch ? '경기를 등록하고 있습니다. 잠시 기다려주세요.' : ''}</span>
              </div>
              {createError ? <ErrorNotice className="form-error" style={{ margin: 0 }} message={createError} /> : null}
              {createdMatch ? <div className="match-create-success" role="status">
                <div><strong>경기가 생성되었습니다.</strong><p>{createdMatch.name}</p></div>
                {createdMatch.id ? <Link className="button-link btn-primary" href={createdMatch.sport === 'BASKETBALL' ? `/admin/basketball/match/${createdMatch.id}` : `/admin/match/${createdMatch.id}`}>매치 컨트롤 열기 →</Link> : <a className="button-link btn-secondary" href="#dashboard-match-list">경기 목록 보기 ↓</a>}
              </div> : null}
              {createdMatch?.sport === 'BASKETBALL' && createdMatch.id ? <BasketballRecording matchId={createdMatch.id} /> : null}
            </div></details>
          </div>
        </section>

        {endMatchNotice ? <div className="fla-feedback" role="status"><span>{endMatchNotice}</span><button aria-label="안내 닫기" onClick={() => setEndMatchNotice('')}>×</button></div> : null}
        {error ? <ErrorNotice className="form-error" style={{ margin: '14px 0' }} message={error} /> : null}
        <section className="dashboard-grid" id="dashboard-match-list">
          <div className="card card-panel">
            <div className="section-heading">
              <div>
                <div className="sidebar-eyebrow">Match List</div>
                <h3>{listMode === 'active' ? '운영 중인 매치' : '보관 매치'}</h3>
              </div>
            </div>

            <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', marginBottom: 16 }}>
              <div className="row console-seg" style={{ gap: 8, flexWrap: 'wrap' }}>
                <button className={listMode === 'active' ? 'btn-active' : ''} onClick={() => setListMode('active')} aria-pressed={listMode === 'active'}>진행 경기</button>
                <button className={listMode === 'archived' ? 'btn-active' : ''} onClick={() => setListMode('archived')} aria-pressed={listMode === 'archived'}>보관 경기</button>
              </div>
              <div className="field-stack dashboard-filter-search">
                <span className="field-label">경기 검색</span>
                <input
                  type="search"
                  value={searchText}
                  onChange={(event) => setSearchText(event.target.value)}
                  placeholder="팀 이름·라운드 (예: 강릉, 29R)"
                  aria-label="경기 검색"
                />
              </div>
              <div className="field-stack dashboard-filter-select">
                <span className="field-label">{sport === 'BASKETBALL' ? '종목 필터' : '대회 필터'}</span>
                <select value={classFilter} onChange={(event) => setClassFilter(event.target.value)}>
                  {availableClasses.map((itemClass) => (
                    <option key={itemClass} value={itemClass}>
                      {itemClass === 'ALL' ? '전체' : itemClass}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="match-list dashboard-match-list">
              {visibleMatches.map((match) => {
                const isRunning = runningMatchIds.includes(match.id);
                return (
                  <div key={match.id} className="match-item">
                    <div className="grid match-item-main" style={{ gap: 8 }}>
                      <div className="row" style={{ flexWrap: 'wrap' }}>
                        <strong style={{ fontSize: 18 }}>{match.name}</strong>
                        <span className={`status-pill ${match.archived ? 'archived' : isRunning ? 'running' : 'stopped'}`}>
                          {match.archived ? 'ARCHIVED' : match.sport === 'BASKETBALL' ? '농구 · 녹화 화면에서 수신 확인' : isRunning ? 'RUNNING' : 'STOPPED'}
                        </span>
                      </div>
                      <div className="muted">
                        created: {new Date(match.created_at).toLocaleString('ko-KR', { hour12: false, timeZone: 'Asia/Seoul' })}
                        {match.archived_at
                          ? ` / archived: ${new Date(match.archived_at).toLocaleString('ko-KR', { hour12: false, timeZone: 'Asia/Seoul' })}`
                          : ''}
                      </div>
                    </div>
                    <div className="match-actions">
                      {match.sport === 'BASKETBALL' && <Link className="button-link button-compact btn-secondary" href={`/admin/basketball/match/${match.id}#stream-recording`}>서버·스트림키 / 녹화</Link>}
                      <Link className="button-link button-compact btn-primary" href={match.sport === 'BASKETBALL' ? `/admin/basketball/match/${match.id}` : `/admin/match/${match.id}`}>
                        {match.archived ? '기록 보기' : '경기 제어'}
                      </Link>
                      {match.archived ? (
                        <Link className="button-link button-compact btn-secondary" href={`/admin/match/${match.id}/edit`}>
                          Edit Events
                        </Link>
                      ) : null}
                      {match.archived ? (
                        <button className="button-compact btn-secondary" onClick={() => setArchived(match.id, false)}>Restore</button>
                      ) : (
                        <>
                          <button className="button-compact btn-secondary" onClick={() => setArchived(match.id, true)}>Archive</button>
                          {/* 「경기 제어」 바로 옆 빨간 버튼이라 잘못 누르기 쉬웠다 — 구분선 뒤 작은 글씨로 뺀다. */}
                          <button className="btn-link-danger match-delete" onClick={() => setDeleteTarget({ id: match.id, name: match.name, live: false })}>삭제</button>
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
              {matchTotal === 0 ? (
                <div className="dashboard-empty"><div className="empty-pitch" aria-hidden="true"><span /></div><strong>{searchQuery ? `"${searchQuery}"에 맞는 경기가 없습니다` : listMode === 'active' ? '진행 중인 경기가 없습니다' : '보관된 경기가 없습니다'}</strong><p>{listMode === 'active' ? '새 경기를 등록하거나 대회 필터를 변경해 보세요.' : '종료 후 보관한 경기를 이곳에서 확인할 수 있습니다.'}</p></div>
              ) : null}
            </div>

            {currentPageCount > 1 ? (
              <nav className="pagination-bar dashboard-pagination" aria-label="경기 목록 페이지 이동">
                <button
                  className="dashboard-pagination-nav"
                  onClick={() => setCurrentPage(Math.max(1, currentPage - 1))}
                  disabled={currentPage === 1}
                >
                  <span aria-hidden="true">←</span><span className="dashboard-pagination-label">이전</span>
                </button>
                <div className="pagination-pages dashboard-pagination-pages">
                  {visiblePageNumbers.map((page) => (
                    <button
                      key={page}
                      className={page === currentPage ? 'btn-active' : ''}
                      aria-current={page === currentPage ? 'page' : undefined}
                      onClick={() => setCurrentPage(page)}
                    >
                      {page}
                    </button>
                  ))}
                </div>
                <button
                  className="dashboard-pagination-nav"
                  onClick={() => setCurrentPage(Math.min(currentPageCount, currentPage + 1))}
                  disabled={currentPage === currentPageCount}
                >
                  <span className="dashboard-pagination-label">다음</span><span aria-hidden="true">→</span>
                </button>
              </nav>
            ) : null}
          </div>

          <div className="card card-utility">
              <div className="section-heading">
                <div>
                  <div className="sidebar-eyebrow">Schedule</div>
                  <h3>경기 일정</h3>
                </div>
                <div className="row">
                  <button aria-label="이전 달" onClick={() => setCalendarMonth(new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() - 1, 1))}>
                    ‹
                  </button>
                  <strong style={{ minWidth: 90, textAlign: 'center' }}>{monthLabel}</strong>
                  <button aria-label="다음 달" onClick={() => setCalendarMonth(new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + 1, 1))}>
                    ›
                  </button>
                </div>
              </div>

              <div className="calendar-grid">
                {['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map((weekday) => (
                  <div key={weekday} className="muted" style={{ textAlign: 'center', fontWeight: 700 }}>{weekday}</div>
                ))}

                {dayCells.map((day, index) => {
                  if (!day) return <div key={`empty-${index}`} />;

                  const dateKey = `${calendarMonth.getFullYear()}-${String(calendarMonth.getMonth() + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
                  const count = countByDate[dateKey] || 0;
                  const isSelected = selectedDate === dateKey;

                  return (
                    <button
                      key={dateKey}
                      className={`day-cell ${isSelected ? 'selected' : ''}`}
                      aria-pressed={isSelected}
                      aria-label={`${dateKey}, ${count}개 경기`}
                      onClick={() => setSelectedDate(dateKey)}
                    >
                      <div style={{ fontWeight: 700 }}>{day}</div>
                      <div className="muted" style={{ color: count > 0 ? 'var(--accent)' : undefined }}>
                        {count > 0 ? `${count} 경기` : ''}
                      </div>
                    </button>
                  );
                })}
              </div>

              <div className="schedule-details">
                <div className="section-heading schedule-details-heading">
                  <div>
                    <div style={{ fontWeight: 700 }}>{selectedDate} 일정</div>
                    <div className="muted">{selectedMatches.length}개 경기</div>
                  </div>
                  <div className="schedule-toolbar">
                    <button className="button-compact btn-secondary" onClick={downloadScheduleTemplate}>CSV 템플릿</button>
                    <button className="button-compact btn-secondary" onClick={openScheduleImport}>CSV 업로드</button>
                    <button className="button-compact btn-primary" onClick={openCreateSchedule}>일정 추가</button>
                  </div>
                </div>

                {scheduleError ? <ErrorNotice className="form-error" style={{ margin: '14px 0' }} message={scheduleError} /> : null}
                {scheduleNotice ? <p className="muted">{scheduleNotice}</p> : null}

                {selectedMatches.length === 0 ? (
                  <div className="schedule-empty">선택한 날짜에 등록된 일정이 없습니다.</div>
                ) : (
                  <div className="schedule-list">
                    {selectedMatches.map((item) => (
                      <article key={item.id} className="schedule-fixture">
                        <div className="section-heading schedule-item-heading">
                          <div>
                            <div style={{ fontWeight: 700 }}>{item.home_team} vs {item.away_team}</div>
                            <div className="muted">
                              {item.kickoff_time} | {item.league}{item.round_label ? ` ${item.round_label}R` : ''}
                            </div>
                          </div>
                          <div className="row">
                            <button className="button-compact btn-secondary" onClick={() => startEditSchedule(item)}>수정</button>
                            <button className="button-compact btn-danger" onClick={() => deleteScheduleEntry(item)}>삭제</button>
                          </div>
                        </div>
                        <div className="schedule-staff"><div className="muted">FLA: {item.fla_staff || '-'}</div>
                        <div className="muted">FPA 홈: {item.fpa_home_staff || '-'}</div>
                        <div className="muted">FPA 어웨이: {item.fpa_away_staff || '-'}</div></div>
                      </article>
                    ))}
                  </div>
                )}
              </div>
          </div>
        </section>
      </main>
      {isClassModalOpen ? (
        <div className="fcm-modal-backdrop" role="dialog" aria-modal="true" aria-label="대회 관리">
          <div className="card card-panel fcm-modal competition-modal">
            <div className="section-heading">
              <div>
                <div className="sidebar-eyebrow">Competition</div>
                <h3>대회 관리</h3>
              </div>
              <button className="button-compact btn-secondary" onClick={() => setIsClassModalOpen(false)}>닫기</button>
            </div>

            <div className="fpa-segmented competition-modal-tabs">
              <button
                className={classModalMode === 'create' ? 'active' : ''}
                onClick={() => switchCompetitionClassMode('create')}
              >
                생성
              </button>
              <button
                className={classModalMode === 'edit' ? 'active' : ''}
                onClick={() => switchCompetitionClassMode('edit')}
              >
                편집
              </button>
            </div>

            <div className="competition-modal-body">
              {classModalMode === 'create' ? (
                <div className="competition-modal-section">
                  <div className="competition-modal-grid">
                    <div className="field-stack">
                      <div className="field-label">대회 코드</div>
                      <input
                        value={newClassCode}
                        onChange={(e) => setNewClassCode(e.target.value.toUpperCase())}
                        maxLength={20}
                        placeholder="예: K3-4 또는 대학리그"
                      />
                      <small>한글·영문·숫자·하이픈(-)만 사용할 수 있습니다.</small>
                    </div>
                    <div className="field-stack">
                      <div className="field-label">표시 이름</div>
                      <input
                        value={newClassName}
                        onChange={(e) => setNewClassName(e.target.value)}
                        maxLength={60}
                        placeholder="예: K3리그 (챌린저)"
                      />
                      <small>한글과 괄호를 포함해 자유롭게 입력할 수 있습니다.</small>
                    </div>
                    <div className="field-stack">
                      <div className="field-label">전반 시간(분)</div>
                      <input
                        min={1}
                        max={120}
                        step={1}
                        type="number"
                        value={newClassFirstHalf}
                        onChange={(e) => setNewClassFirstHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                      />
                    </div>
                    <div className="field-stack">
                      <div className="field-label">후반 시간(분)</div>
                      <input
                        min={1}
                        max={120}
                        step={1}
                        type="number"
                        value={newClassSecondHalf}
                        onChange={(e) => setNewClassSecondHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                      />
                    </div>
                    <div className="field-stack">
                      <div className="field-label">연장 전반(분)</div>
                      <input
                        min={1}
                        max={120}
                        step={1}
                        type="number"
                        value={newClassExtraFirstHalf}
                        onChange={(e) => setNewClassExtraFirstHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                      />
                    </div>
                    <div className="field-stack">
                      <div className="field-label">연장 후반(분)</div>
                      <input
                        min={1}
                        max={120}
                        step={1}
                        type="number"
                        value={newClassExtraSecondHalf}
                        onChange={(e) => setNewClassExtraSecondHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                      />
                    </div>
                  </div>

                  {classModalError ? <ErrorNotice className="form-error" style={{ margin: 0 }} message={classModalError} /> : null}
                  <div className="row hero-actions-compact">
                    <button className="btn-primary" onClick={createCompetitionClass}>Create Competition</button>
                  </div>
                </div>
              ) : (
                <div className="competition-modal-section">
                  <div className="fcm-guide-table-wrap competition-class-table-wrap">
                    <table className="fcm-guide-table competition-class-table">
                      <thead>
                        <tr>
                          <th>코드</th>
                          <th>이름</th>
                          <th>시간</th>
                          <th>팀</th>
                          <th>관리</th>
                        </tr>
                      </thead>
                      <tbody>
                        {competitionOptions.map((item) => (
                          <tr key={item.code}>
                            <td>{item.code}</td>
                            <td>{item.name}</td>
                            <td>{item.first_half_minutes} / {item.second_half_minutes}분</td>
                            <td>{item.team_options?.length || 0}팀</td>
                            <td>
                              <div className="competition-actions">
                                <button className="button-compact btn-secondary" onClick={() => startEditCompetitionClass(item)}>
                                  수정
                                </button>
                                <button className="button-compact btn-secondary" onClick={() => void downloadCompetitionTeams(item)}>
                                  다운로드
                                </button>
                                <label className={`button-compact btn-secondary competition-file-label ${importingClassTeams === item.code ? 'disabled' : ''}`}>
                                  {importingClassTeams === item.code ? '업로드 중' : '업로드'}
                                  <input
                                    accept=".csv,text/csv"
                                    disabled={Boolean(importingClassTeams)}
                                    type="file"
                                    onChange={(event) => {
                                      const input = event.currentTarget;
                                      const file = input.files?.[0] || null;
                                      void importCompetitionTeams(item, file).finally(() => {
                                        input.value = '';
                                      });
                                    }}
                                  />
                                </label>
                                {isSuperuser ? (
                                  <button className="button-compact btn-danger" onClick={() => void deleteCompetitionClass(item)}>
                                    삭제
                                  </button>
                                ) : null}
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>

                  {editingClassCode ? (
                    <div className="competition-edit-panel">
                      <div className="section-heading">
                        <div>
                          <div className="sidebar-eyebrow">{editingClassCode}</div>
                          <h3>대회 정보 수정</h3>
                        </div>
                        <button className="button-compact btn-secondary" onClick={cancelEditCompetitionClass}>취소</button>
                      </div>
                      <div className="competition-modal-grid">
                        <div className="field-stack">
                          <div className="field-label">표시 이름</div>
                          <input
                            value={editingClassName}
                            onChange={(e) => setEditingClassName(e.target.value)}
                            maxLength={60}
                          />
                          <small>한글과 괄호를 포함해 자유롭게 입력할 수 있습니다.</small>
                        </div>
                        <div className="field-stack">
                          <div className="field-label">전반 시간(분)</div>
                          <input
                            min={1}
                            max={120}
                            step={1}
                            type="number"
                            value={editingClassFirstHalf}
                            onChange={(e) => setEditingClassFirstHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                          />
                        </div>
                        <div className="field-stack">
                          <div className="field-label">후반 시간(분)</div>
                          <input
                            min={1}
                            max={120}
                            step={1}
                            type="number"
                            value={editingClassSecondHalf}
                            onChange={(e) => setEditingClassSecondHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                          />
                        </div>
                        <div className="field-stack">
                          <div className="field-label">연장 전반(분)</div>
                          <input
                            min={1}
                            max={120}
                            step={1}
                            type="number"
                            value={editingClassExtraFirstHalf}
                            onChange={(e) => setEditingClassExtraFirstHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                          />
                        </div>
                        <div className="field-stack">
                          <div className="field-label">연장 후반(분)</div>
                          <input
                            min={1}
                            max={120}
                            step={1}
                            type="number"
                            value={editingClassExtraSecondHalf}
                            onChange={(e) => setEditingClassExtraSecondHalf(Math.max(1, Math.min(120, Number(e.target.value) || 1)))}
                          />
                        </div>
                        <div className="field-stack" style={{ justifyContent: 'end' }}>
                          <button className="btn-primary" onClick={updateCompetitionClass}>Save Changes</button>
                        </div>
                      </div>
                    </div>
                  ) : null}

                  {classModalError ? <ErrorNotice className="form-error" style={{ margin: 0 }} message={classModalError} /> : null}
                  {classModalNotice ? <p className="muted" style={{ margin: 0 }}>{classModalNotice}</p> : null}
                </div>
              )}
            </div>
          </div>
        </div>
      ) : null}
      {isScheduleImportOpen ? (
        <div className="fcm-modal-backdrop" role="dialog" aria-modal="true" aria-label="CSV 일정 업로드">
          <div className="card card-panel fcm-modal schedule-modal schedule-import-modal">
            <div className="section-heading">
              <div>
                <div className="sidebar-eyebrow">Schedule</div>
                <h3>CSV 업로드</h3>
              </div>
              <button className="button-compact btn-secondary" onClick={closeScheduleImport}>닫기</button>
            </div>

            <div className="schedule-modal-body">
              <div className="schedule-import-panel">
                <input
                  type="file"
                  accept=".csv,text/csv"
                  onChange={(event) => setScheduleFile(event.target.files?.[0] || null)}
                />
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={replaceSchedule}
                    onChange={(event) => setReplaceSchedule(event.target.checked)}
                  />
                  CSV에 있는 리그의 기존 일정 교체
                </label>
              </div>

              {scheduleError ? <ErrorNotice className="form-error" style={{ margin: 0 }} message={scheduleError} /> : null}

              <div className="row hero-actions-compact schedule-dialog-actions">
                <button className="button-compact btn-secondary" onClick={downloadScheduleTemplate}>CSV 템플릿</button>
                <button className="btn-primary" onClick={importScheduleCsv}>업로드</button>
              </div>
            </div>
          </div>
        </div>
      ) : null}
      {isScheduleModalOpen ? (
        <div className="fcm-modal-backdrop" role="dialog" aria-modal="true" aria-label={editingScheduleId ? '일정 수정' : '일정 추가'}>
          <div className="card card-panel fcm-modal schedule-modal">
            <div className="section-heading">
              <div>
                <div className="sidebar-eyebrow">Schedule</div>
                <h3>{editingScheduleId ? '일정 수정' : '일정 추가'}</h3>
              </div>
              <button className="button-compact btn-secondary" onClick={closeScheduleModal}>닫기</button>
            </div>

            <div className="schedule-modal-body">
              <div className="schedule-entry-form">
                <div className="field-stack">
                  <div className="field-label">리그</div>
                  <input value={scheduleForm.league} onChange={(event) => updateScheduleField('league', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">라운드</div>
                  <input value={scheduleForm.round_label} onChange={(event) => updateScheduleField('round_label', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">날짜</div>
                  <input type="date" value={scheduleForm.match_date} onChange={(event) => updateScheduleField('match_date', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">시간</div>
                  <input type="time" value={scheduleForm.kickoff_time} onChange={(event) => updateScheduleField('kickoff_time', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">홈팀</div>
                  <input value={scheduleForm.home_team} onChange={(event) => updateScheduleField('home_team', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">어웨이팀</div>
                  <input value={scheduleForm.away_team} onChange={(event) => updateScheduleField('away_team', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">FLA담당자</div>
                  <input value={scheduleForm.fla_staff} onChange={(event) => updateScheduleField('fla_staff', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">FPA(홈)</div>
                  <input value={scheduleForm.fpa_home_staff} onChange={(event) => updateScheduleField('fpa_home_staff', event.target.value)} />
                </div>
                <div className="field-stack">
                  <div className="field-label">FPA(어웨이)</div>
                  <input value={scheduleForm.fpa_away_staff} onChange={(event) => updateScheduleField('fpa_away_staff', event.target.value)} />
                </div>
              </div>

              {scheduleError ? <ErrorNotice className="form-error" style={{ margin: 0 }} message={scheduleError} /> : null}

              <div className="row hero-actions-compact schedule-dialog-actions">
                <button className="button-compact btn-secondary" onClick={closeScheduleModal}>취소</button>
                <button className="btn-primary" onClick={saveScheduleEntry}>{editingScheduleId ? '수정 저장' : '일정 추가'}</button>
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
