"""FinePlay 태깅 임시저장(2026-12-15) — 저장·불러오기·덮어쓰기 막기·지우기.

Run: python -m unittest discover -s apps/api/tests -p test_fineplay_tag_draft.py -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('DATABASE_URL', 'sqlite:////tmp/fpc-tag-draft-import.db')

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import main  # noqa: E402
from app.models import HighlightJob, HighlightTagDraft  # noqa: E402


@compiles(JSONB, 'sqlite')
def compile_jsonb(element, compiler, **kw):
    return 'JSON'


A = SimpleNamespace(id='u-a', name='상준')
B = SimpleNamespace(id='u-b', name='용근')
DRAFT = {'version': 1, 'tags': [{'id': 't1', 't': 12.5, 'team': 'home', 'videoIdx': 0, 'videoId': 'v1'}]}


class TagDraftTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///' + self.tmp.name + '/draft.db')
        self.sessions = sessionmaker(bind=self.engine)
        HighlightJob.__table__.create(self.engine)
        HighlightTagDraft.__table__.create(self.engine)
        with self.sessions() as db:
            db.add(HighlightJob(id='j1', mode='fineplay', job_metadata={}))
            db.add(HighlightJob(id='m1', mode='manual', job_metadata={}))
            db.commit()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.engine.dispose)

    def put(self, body, user=A):
        with self.sessions() as db:
            return main.put_fineplay_tag_draft('j1', body=body, db=db, user=user)

    def get(self):
        with self.sessions() as db:
            return main.get_fineplay_tag_draft('j1', db=db, user=A)

    def test_empty_then_save_and_load(self):
        self.assertEqual(self.get(), {'draft': None, 'revision': 0})
        res = self.put({'draft': DRAFT, 'baseRevision': 0})
        self.assertEqual(res['revision'], 1)
        got = self.get()
        self.assertEqual(got['draft'], DRAFT)
        self.assertEqual(got['updatedBy'], {'id': 'u-a', 'name': '상준'})
        res = self.put({'draft': {**DRAFT, 'tags': []}, 'baseRevision': 1})
        self.assertEqual(res['revision'], 2)
        self.assertEqual(self.get()['draft']['tags'], [])

    def test_stale_revision_is_rejected_with_current(self):
        self.put({'draft': DRAFT, 'baseRevision': 0})
        with self.assertRaises(HTTPException) as ctx:
            self.put({'draft': {'tags': []}, 'baseRevision': 0}, user=B)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail['revision'], 1)
        self.assertEqual(ctx.exception.detail['draft'], DRAFT)
        # 지금 저장본은 그대로
        self.assertEqual(self.get()['draft'], DRAFT)

    def test_force_overwrites(self):
        self.put({'draft': DRAFT, 'baseRevision': 0})
        res = self.put({'draft': {'tags': []}, 'baseRevision': 0, 'force': True}, user=B)
        self.assertEqual(res['revision'], 2)
        self.assertEqual(self.get()['updatedBy']['name'], '용근')

    def test_delete(self):
        self.put({'draft': DRAFT, 'baseRevision': 0})
        with self.sessions() as db:
            main.delete_fineplay_tag_draft('j1', db=db, user=A)
        self.assertEqual(self.get(), {'draft': None, 'revision': 0})
        with self.sessions() as db:  # 없는 걸 지워도 괜찮다
            self.assertEqual(main.delete_fineplay_tag_draft('j1', db=db, user=A), {'ok': True})

    def test_bad_input(self):
        for body, code in (({'draft': []}, 400), ({'draft': {'x': 'a' * (600 * 1024)}}, 413),
                           ({'draft': {}, 'baseRevision': 'x'}, 400)):
            with self.assertRaises(HTTPException) as ctx:
                self.put(body)
            self.assertEqual(ctx.exception.status_code, code)

    def test_not_fineplay_job(self):
        with self.sessions() as db, self.assertRaises(HTTPException) as ctx:
            main.get_fineplay_tag_draft('m1', db=db, user=A)
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == '__main__':
    unittest.main()
