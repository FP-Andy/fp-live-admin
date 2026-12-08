"""씬모션 편집 설정 이어 적용(2026-12-04) — 유효값 계산과 API 저장·복원.

Run: python -m unittest discover -s apps/api/tests -p test_scene_settings.py -v
"""
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('DATABASE_URL', 'sqlite:////tmp/fpc-scene-settings-import.db')

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import main  # noqa: E402
from app import scene_settings as ss  # noqa: E402
from app.models import AuditLog, HighlightClip, HighlightClipAction, HighlightJob  # noqa: E402


@compiles(JSONB, 'sqlite')
def compile_jsonb(element, compiler, **kw):
    return 'JSON'


ORDER = ['c1', 'c2', 'c3', 'c4', 'c5']
SUBBED = [{'jersey': '12', 'positionSlot': 'player_1_0', 'isSubstitute': False},
          {'jersey': '7', 'positionSlot': 'SUB', 'isSubstitute': True}]


class EffectiveTest(unittest.TestCase):
    def test_from_this_clip_on_not_before(self):
        pts = ss.upsert([], 'c3', {'homeDirection': 'left'})
        self.assertEqual(ss.effective(pts, ORDER, 'c2')['values'], {})
        self.assertEqual(ss.effective(pts, ORDER, 'c3')['values'], {'homeDirection': 'left'})
        self.assertEqual(ss.effective(pts, ORDER, 'c4')['values'], {'homeDirection': 'left'})
        self.assertEqual(ss.effective(pts, ORDER, 'c4')['sources'], {'homeDirection': 'c3'})

    def test_layers_per_field(self):
        pts = ss.upsert([], 'c2', {'half': '2H', 'homeDirection': 'left'})
        pts = ss.upsert(pts, 'c4', {'homeDirection': 'right'})
        eff = ss.effective(pts, ORDER, 'c5')
        self.assertEqual(eff['values'], {'half': '2H', 'homeDirection': 'right'})
        self.assertEqual(eff['sources'], {'half': 'c2', 'homeDirection': 'c4'})

    def test_same_clip_overwrites(self):
        pts = ss.upsert([], 'c3', {'homeDirection': 'left', 'half': '2H'})
        pts = ss.upsert(pts, 'c3', {'homeDirection': 'right'})
        self.assertEqual(len(pts), 1)
        self.assertEqual(ss.effective(pts, ORDER, 'c3')['values'], {'half': '2H', 'homeDirection': 'right'})

    def test_roster_per_side(self):
        pts = ss.upsert([], 'c3', {'roster': {'home': SUBBED}})
        pts = ss.upsert(pts, 'c4', {'roster': {'away': 'original'}})
        self.assertNotIn('roster', ss.effective(pts, ORDER, 'c2')['values'])
        eff = ss.effective(pts, ORDER, 'c4')
        self.assertEqual(eff['values']['roster'], {'home': SUBBED, 'away': 'original'})
        self.assertEqual(eff['sources']['roster'], {'home': 'c3', 'away': 'c4'})

    def test_remove_point_field_side(self):
        pts = ss.upsert([], 'c3', {'homeDirection': 'left', 'roster': {'home': SUBBED, 'away': 'original'}})
        self.assertEqual(ss.effective(ss.remove(pts, 'c3'), ORDER, 'c4')['values'], {})
        one = ss.remove(pts, 'c3', 'roster', 'home')
        self.assertEqual(ss.effective(one, ORDER, 'c4')['values'], {'homeDirection': 'left', 'roster': {'away': 'original'}})
        rest = ss.remove(ss.remove(one, 'c3', 'roster', 'away'), 'c3', 'homeDirection')
        self.assertEqual(rest, [], '비면 지점도 지운다')

    def test_follows_clip_order_and_drops_deleted(self):
        pts = ss.upsert([], 'c3', {'half': '2H'})
        self.assertEqual(ss.effective(pts, ['c3', 'c1', 'c2'], 'c1')['values'], {'half': '2H'}, '순서를 바꾸면 따라간다')
        self.assertEqual(ss.effective(pts, ['c1', 'c2'], 'c2')['values'], {}, '지운 클립의 지점은 무시')

    def test_clean_patch_rejects_bad_values(self):
        for bad in ({}, {'half': '3H'}, {'homeDirection': 'up'}, {'roster': {'mid': []}}, {'roster': {'home': [{'name': 'x'}]}}):
            with self.assertRaises(ss.SceneSettingsError):
                ss.clean_patch(bad)
        self.assertEqual(ss.clean_patch({'roster': {'home': 'original'}}), {'roster': {'home': 'original'}})

    def test_clean_patch_keeps_temp_from(self):
        # 임시 팀원 진짜 번호 지정(12-08) — 옛 임시 번호를 지점에 같이 남겨야 다음 클립에서도 103→14 대응이 산다.
        out = ss.clean_patch({'roster': {'home': [{'jersey': '14', 'name': '팀원 3', 'positionSlot': 'player_1_0', 'tempFrom': '103'}]}})
        self.assertEqual(out['roster']['home'][0]['tempFrom'], '103')
        self.assertEqual(out['roster']['home'][0]['jersey'], '14')

    def test_labels(self):
        self.assertEqual(ss.change_labels({'half': '2H', 'homeDirection': 'left', 'roster': {'home': SUBBED}}),
                         ['후반', '홈 공격 왼쪽', '홈 명단'])


class _U:
    def __init__(self, name):
        self.id = name
        self.name = name
        self.role = 'OPERATOR'


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///' + self.tmp.name + '/s.db')
        self.sessions = sessionmaker(bind=self.engine)
        for model in (HighlightJob, HighlightClip, HighlightClipAction, AuditLog):
            model.__table__.create(self.engine)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.engine.dispose)
        with self.sessions() as db:
            db.add(HighlightJob(id='j', mode='fineplay', job_metadata={}))
            for i, cid in enumerate(ORDER):
                db.add(HighlightClip(id=cid, job_id='j', order_index=i, team_side='home' if i % 2 == 0 else 'away',
                                     fpa_scenes=({'half': '1H', 'team': 'home', 'direction': 'right',
                                                  'scenes': [{'rows': []}]} if cid == 'c5' else None)))
            db.commit()

    def call(self, fn, *args, **kw):
        with self.sessions() as db:
            return fn(*args, db=db, **kw)

    def test_save_restore_and_other_user(self):
        a, b = _U('worker-a'), _U('worker-b')
        self.call(main.put_clip_scene_settings, 'c3', body={'homeDirection': 'left'}, user=a)
        self.call(main.put_clip_scene_settings, 'c3', body={'roster': {'home': SUBBED}}, user=a)
        c2 = self.call(main.get_clip_scene_settings, 'c2', user=b)
        c4 = self.call(main.get_clip_scene_settings, 'c4', user=b)
        c5 = self.call(main.get_clip_scene_settings, 'c5', user=b)
        self.assertEqual(c2['effective'], {})
        self.assertEqual(c4['effective']['homeDirection'], 'left')
        self.assertEqual(c4['effective']['roster']['home'][0]['jersey'], '12')
        self.assertEqual(c4['sources']['homeDirection'], 'c3')
        self.assertEqual(c4['points'][0]['clipNumber'], 3)
        self.assertEqual(c4['points'][0]['updatedBy'], 'worker-a')
        # 씬 있는 클립 — 유효값은 계산하되 화면은 기록값을 쓰라고 알린다
        self.assertTrue(c5['has_scenes'])
        self.assertEqual(c5['recorded']['direction'], 'right')
        self.assertFalse(c4['has_scenes'])
        with self.sessions() as db:
            self.assertEqual(db.query(AuditLog).count(), 2)

    def test_roster_memo_shared_per_match(self):
        # 선수 메모(12-08) — 경기 한 장, 어느 클립·분석관이 열어도 같다. 길이 제한·글자만.
        self.assertEqual(self.call(main.get_clip_roster_memo, 'c1', user=_U('a'))['text'], '')
        saved = self.call(main.put_clip_roster_memo, 'c2', body={'text': '103 = 빨간 양말'}, user=_U('worker-a'))
        self.assertEqual(saved['updatedBy'], 'worker-a')
        other = self.call(main.get_clip_roster_memo, 'c5', user=_U('worker-b'))
        self.assertEqual(other['text'], '103 = 빨간 양말')
        for bad in ({'text': 3}, {}, {'text': 'x' * (main.ROSTER_MEMO_MAX + 1)}):
            with self.assertRaises(main.HTTPException):
                self.call(main.put_clip_roster_memo, 'c2', body=bad, user=_U('a'))
        # 메모가 씬 설정 지점을 건드리지 않는다
        self.assertEqual(self.call(main.get_clip_scene_settings, 'c3', user=_U('a'))['points'], [])

    def test_delete_and_list_badge(self):
        self.call(main.put_clip_scene_settings, 'c3', body={'half': '2H', 'homeDirection': 'left'}, user=_U('a'))
        listed = self.call(main.clip_result_job_clips, 'j', user=_U('a'))['clips']
        self.assertEqual([c['settings_changes'] for c in listed][2], ['후반', '홈 공격 왼쪽'])
        self.assertEqual(listed[1]['settings_changes'], [])
        v = self.call(main.delete_clip_scene_settings, 'c3', field='half', user=_U('a'))
        self.assertEqual(self.call(main.get_clip_scene_settings, 'c4', user=_U('b'))['effective'], {'homeDirection': 'left'})
        v = self.call(main.delete_clip_scene_settings, 'c3', user=_U('a'))
        self.assertEqual(v['points'], [])

    def test_bad_body_400(self):
        with self.assertRaises(HTTPException) as cm:
            self.call(main.put_clip_scene_settings, 'c3', body={'half': 'x'}, user=_U('a'))
        self.assertEqual(cm.exception.status_code, 400)

    def test_import_roster_once_at_first_clip(self):
        r = self.call(main.import_clip_scene_roster, 'c4', body={'matchId': 'm1', 'roster': {'home': SUBBED}}, user=_U('a'))
        self.assertTrue(r['imported'])
        self.assertEqual(r['points'][0]['clipId'], 'c1')
        self.assertEqual(self.call(main.get_clip_scene_settings, 'c2', user=_U('b'))['effective']['roster']['home'][1]['jersey'], '7')
        # 지운 뒤 다시 옮기려 해도 되살아나지 않는다
        self.call(main.delete_clip_scene_settings, 'c1', user=_U('a'))
        again = self.call(main.import_clip_scene_roster, 'c4', body={'matchId': 'm1', 'roster': {'home': SUBBED}}, user=_U('a'))
        self.assertFalse(again['imported'])
        self.assertEqual(again['points'], [])


if __name__ == '__main__':
    unittest.main()
