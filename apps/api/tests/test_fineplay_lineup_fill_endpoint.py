"""'팀원 N' 채우기 엔드포인트 — 잡 매니페스트에 저장되고, 두 번 불러도 한 번만 채운다.

Run: python -m unittest discover -s apps/api/tests -p test_fineplay_lineup_fill_endpoint.py -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('DATABASE_URL', 'sqlite:////tmp/fpc-lineup-fill-import.db')

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import main  # noqa: E402
from app.models import AuditLog, HighlightJob  # noqa: E402


@compiles(JSONB, 'sqlite')
def compile_jsonb(element, compiler, **kw):
    return 'JSON'


class FillEndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///' + self.tmp.name + '/fill.db')
        self.sessions = sessionmaker(bind=self.engine)
        HighlightJob.__table__.create(self.engine)
        AuditLog.__table__.create(self.engine)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.engine.dispose)

    def _job(self, manifest, **meta):
        with self.sessions() as db:
            db.add(HighlightJob(id='j1', mode='fineplay', job_metadata={'manifest': manifest, **meta}))
            db.commit()

    def test_fills_and_stores_in_manifest_once(self):
        lineup = [{'playerId': '1', 'name': '김', 'jerseyNumber': 1, 'positionSlot': 'gk'},
                  {'playerId': '2', 'name': '이', 'jerseyNumber': 10, 'positionSlot': 'player_1_0'}]
        self._job({'team': {'teamName': 'FC 테스트'}, 'formation': '4-3-3', 'lineup': lineup})
        with self.sessions() as db:
            res = main.fill_fineplay_lineup_members('j1', db=db, user=None)
        self.assertEqual(res['starters'], 2)
        self.assertEqual(len(res['added']), 9)
        self.assertEqual(res['added'][0], {'jerseyNumber': '101', 'name': '팀원 1'})
        self.assertEqual(len(res['members']), 9)
        with self.sessions() as db:
            stored = db.get(HighlightJob, 'j1').job_metadata['manifest']['lineup']
            self.assertEqual(len(stored), 11)
            # 명단 탭이 읽는 자리에 그대로 보인다
            sides = main._fineplay_lineup_sides(db.get(HighlightJob, 'j1'))
            self.assertEqual(len(sides['home']['players']), 11)
            self.assertIn('팀원 9', [p['name'] for p in sides['home']['players']])
            self.assertTrue(all(p.get('memberFill') for p in sides['home']['players'] if p['name'].startswith('팀원')))
            self.assertFalse(any(p.get('memberFill') for p in sides['home']['players'] if not p['name'].startswith('팀원')))
            self.assertEqual(db.query(AuditLog).count(), 1)
        with self.sessions() as db:
            again = main.fill_fineplay_lineup_members('j1', db=db, user=None)
        self.assertEqual(again['added'], [])
        self.assertEqual(len(again['members']), 9)  # 다시 열어도 번호 규칙을 보여 줄 수 있게
        with self.sessions() as db:
            self.assertEqual(len(db.get(HighlightJob, 'j1').job_metadata['manifest']['lineup']), 11)
            self.assertEqual(db.query(AuditLog).count(), 1)

    def test_our_side_away(self):
        self._job({'team': {'teamName': 'A'}, 'lineup': []}, fpa_link={'match_id': 'm', 'our_side': 'away'})
        with self.sessions() as db:
            res = main.fill_fineplay_lineup_members('j1', db=db, user=None)
            self.assertEqual(res['side'], 'away')
            self.assertEqual(len(res['added']), 11)
            sides = main._fineplay_lineup_sides(db.get(HighlightJob, 'j1'))
            self.assertEqual(len(sides['away']['players']), 11)

    def test_job_without_request_manifest_untouched(self):
        self._job({}, standalone=True)
        with self.sessions() as db:
            res = main.fill_fineplay_lineup_members('j1', db=db, user=None)
            self.assertEqual(res['added'], [])
            self.assertEqual(db.get(HighlightJob, 'j1').job_metadata, {'manifest': {}, 'standalone': True})

    def test_add_player_still_stores_where_tab_reads(self):
        """명단 탭 '선수 추가' — 저장 단계를 같이 쓰도록 바꾼 뒤에도 우리 사이드는 매니페스트, 반대편은 links."""
        import uuid
        mid = uuid.uuid4()
        self._job({'team': {'teamName': 'A'}, 'lineup': [{'playerId': '1', 'name': '김', 'jerseyNumber': 7}]},
                  fpa_link={'match_id': str(mid), 'our_side': 'home'})
        with self.sessions() as db:
            main.add_fpa_fineplay_lineup_player(mid, body={'side': 'home', 'jerseyNumber': '8', 'name': '박'}, db=db, user=None)
            main.add_fpa_fineplay_lineup_player(mid, body={'side': 'away', 'jerseyNumber': '9', 'name': '최'}, db=db, user=None)
        with self.sessions() as db:
            meta = db.get(HighlightJob, 'j1').job_metadata
            self.assertEqual([p['name'] for p in meta['manifest']['lineup']], ['김', '박'])
            self.assertEqual([p['name'] for p in meta['links']['away']['lineup']], ['최'])


if __name__ == '__main__':
    unittest.main()
