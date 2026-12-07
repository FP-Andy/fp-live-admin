'use client';

/**
 * FinePlay 예약 전송 — 클립 검수·전송 화면의 '⬆ FinePlay로 전송' 옆에 붙는다.
 *
 * 시각(KST)을 정해 두면 그때 서버가 전송 버튼과 같은 길로 보낸다. 보낼 내용은 그 시각에
 * 다시 만들어지므로, 예약 뒤에 고친 것도 함께 나간다. 시각 전에는 바꾸거나 취소할 수 있다.
 * 서버: /api/highlight/clip-results/matches/{matchId}/scheduled-send (POST·PATCH·DELETE)
 */
import { useState, type CSSProperties } from 'react';
import { apiJson } from '../../../lib/api';
import { errorMessage } from '../../../lib/error-messages';

export type ScheduledSend = {
  id: number;
  status: 'scheduled' | 'sending' | 'sent' | 'failed';
  /** KST ISO('2026-12-08T09:00:00+09:00'). */
  send_at: string;
  include_scene_motion_mp4?: boolean;
  created_by?: string | null;
  finished_at?: string | null;
  late_minutes?: number | null;
  result?: string | null;
};

const KST_MS = 9 * 60 * 60 * 1000;

/** 지금(KST)을 datetime-local 입력값 모양('YYYY-MM-DDTHH:MM')으로. 브라우저 시간대와 무관하다. */
function kstInputNow(addMinutes = 0): string {
  return new Date(Date.now() + KST_MS + addMinutes * 60_000).toISOString().slice(0, 16);
}

/** '2026-12-08T09:00…' → '12/8 09:00'. 서버가 KST 로 주므로 글자만 자른다. */
export function scheduleLabel(iso: string): string {
  const m = /^\d{4}-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso || '');
  return m ? `${Number(m[1])}/${Number(m[2])} ${m[3]}:${m[4]}` : iso;
}

function inputLabel(value: string): string {
  return scheduleLabel(value.length === 16 ? `${value}:00` : value);
}

/** 기본값 — 한 시간 뒤 정각. */
function defaultInput(): string {
  return `${kstInputNow(60).slice(0, 13)}:00`;
}

/** 목록 줄에 붙는 짧은 표시. 걸린 예약·마지막 결과. */
export function ScheduledSendTag({ schedule }: { schedule?: ScheduledSend | null }) {
  if (!schedule) return null;
  const when = scheduleLabel(schedule.send_at);
  const [text, color] = schedule.status === 'scheduled' ? [`예약 ${when}`, '#93c5fd']
    : schedule.status === 'sending' ? ['예약 전송 중', '#93c5fd']
      : schedule.status === 'sent' ? [`예약 전송됨 ${when}`, '#22c55e']
        : [`예약 전송 실패 ${when}`, '#f87171'];
  return (
    <span style={{ fontSize: 12, color, whiteSpace: 'nowrap' }} title={schedule.result || undefined}>
      {text}
    </span>
  );
}

type Props = {
  matchId: string;
  schedule: ScheduledSend | null | undefined;
  /** 예약할 때 같이 저장한다 — 화면의 '씬모션 mp4 포함' 값. */
  includeSceneMotionMp4: boolean;
  disabled?: boolean;
  /** 버튼 설명(자체전은 'A팀·B팀 둘 다' 등). */
  hint?: string;
  buttonStyle: CSSProperties;
  onChange: (next: ScheduledSend | null, message: string) => void;
};

export default function ScheduledSendControl({
  matchId, schedule, includeSceneMotionMp4, disabled, hint, buttonStyle, onChange,
}: Props) {
  // 'new' 새 예약 / 'change' 시간 바꾸기 / null 닫힘
  const [editing, setEditing] = useState<'new' | 'change' | null>(null);
  const [value, setValue] = useState('');
  const [saving, setSaving] = useState(false);
  const url = `/highlight/clip-results/matches/${matchId}/scheduled-send`;
  const waiting = schedule?.status === 'scheduled';
  const off = disabled || saving;

  const open = (mode: 'new' | 'change') => {
    setValue(mode === 'change' && schedule ? schedule.send_at.slice(0, 16) : defaultInput());
    setEditing(mode);
  };

  const save = async () => {
    if (!value) { onChange(schedule ?? null, '보낼 날짜와 시각을 고르세요.'); return; }
    if (value <= kstInputNow()) { onChange(schedule ?? null, '지난 시각으로는 예약할 수 없습니다.'); return; }
    const when = inputLabel(value);
    const question = editing === 'change'
      ? `예약을 ${when}로 바꿀까요?`
      : `${when}에 FinePlay로 보냅니다. 예약할까요?`;
    if (!window.confirm(question)) return;
    setSaving(true);
    try {
      const res = await apiJson<{ scheduled_send: ScheduledSend }>(url, {
        method: editing === 'change' ? 'PATCH' : 'POST',
        body: JSON.stringify(editing === 'change' ? { sendAt: value } : { sendAt: value, includeSceneMotionMp4 }),
      });
      setEditing(null);
      onChange(res.scheduled_send, editing === 'change' ? `예약 시간을 ${when}로 바꿨습니다.` : `${when}에 보내도록 예약했습니다.`);
    } catch (err) {
      onChange(schedule ?? null, errorMessage(err, '예약하지 못했습니다. 다시 시도해 주세요.'));
    } finally {
      setSaving(false);
    }
  };

  const cancel = async () => {
    if (!schedule) return;
    if (!window.confirm(`${scheduleLabel(schedule.send_at)} 예약을 취소할까요?`)) return;
    setSaving(true);
    try {
      await apiJson(url, { method: 'DELETE' });
      setEditing(null);
      onChange(null, '예약을 취소했습니다.');
    } catch (err) {
      onChange(schedule, errorMessage(err, '예약을 취소하지 못했습니다. 다시 시도해 주세요.'));
    } finally {
      setSaving(false);
    }
  };

  if (editing) {
    return (
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}>
        <input
          type="datetime-local"
          value={value}
          min={kstInputNow()}
          step={60}
          onChange={(e) => setValue(e.target.value)}
          disabled={off}
          style={{
            padding: '4px 6px', borderRadius: 6, fontSize: 12, colorScheme: 'dark',
            border: '1px solid var(--border-ghost, #3a3a42)',
            background: 'var(--surface-input, #1b1b1f)', color: 'var(--text, #eee)',
          }}
        />
        <span style={{ fontSize: 11, color: 'var(--muted, #999)' }}>한국 시간</span>
        <button style={buttonStyle} onClick={() => void save()} disabled={off}>
          {editing === 'change' ? '바꾸기' : '예약하기'}
        </button>
        <button style={buttonStyle} onClick={() => setEditing(null)} disabled={saving}>닫기</button>
      </span>
    );
  }

  if (waiting && schedule) {
    return (
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}>
        <span style={{ fontSize: 13, color: '#93c5fd' }} title={hint}>
          예약: {scheduleLabel(schedule.send_at)} 전송
        </span>
        <button style={buttonStyle} onClick={() => open('change')} disabled={off}>시간 바꾸기</button>
        <button style={buttonStyle} onClick={() => void cancel()} disabled={off}>예약 취소</button>
      </span>
    );
  }

  if (schedule?.status === 'sending') {
    return <span style={{ fontSize: 13, color: '#93c5fd', whiteSpace: 'nowrap' }}>예약 전송 중…</span>;
  }

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}>
      <button
        style={buttonStyle}
        onClick={() => open('new')}
        disabled={off}
        title={hint || '정한 시각에 FinePlay로 보냅니다. 그때까지 고친 내용도 함께 나갑니다.'}
      >
        예약 전송
      </button>
      {schedule?.status === 'sent' ? (
        <span style={{ fontSize: 12, color: '#22c55e' }} title={schedule.result || undefined}>
          {scheduleLabel(schedule.send_at)} 예약 전송됨{schedule.late_minutes ? ` (${schedule.late_minutes}분 늦음)` : ''}
        </span>
      ) : schedule?.status === 'failed' ? (
        <span
          style={{ fontSize: 12, color: '#f87171', maxWidth: 320, overflow: 'hidden', textOverflow: 'ellipsis' }}
          title={schedule.result || undefined}
        >
          {scheduleLabel(schedule.send_at)} 예약 전송 실패{schedule.result ? ` — ${schedule.result}` : ''}
        </span>
      ) : null}
    </span>
  );
}
