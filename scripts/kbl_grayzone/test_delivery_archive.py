import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import delivery_archive as archive


class Unseekable:
    def __init__(self):
        self.buffer = io.BytesIO()
    def write(self, data):
        return self.buffer.write(data)
    def tell(self):
        return self.buffer.tell()
    def flush(self):
        pass


class DeliveryArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.case = {'gameNumber':'66','home':'원주 DB 프로미','away':'수원 KT 소닉붐',
                     'events':[{'id':'review-1','number':1},{'id':'review-2','number':2}]}
        self.pdf = self.root/'report.pdf'; self.pdf.write_bytes(b'%PDF-synthetic')
        self.folders = {}
        for n in (1, 2):
            folder = self.root/str(n); folder.mkdir(); self.folders[f'review-{n}'] = folder
            job = str(n)*24
            (folder/(job+'.json')).write_text(json.dumps({'poseMode':'map','playerOrientation':'map'}))
            (folder/(job+'.mp4')).write_bytes(f'video-{n}'.encode())
        self.patches = [patch.object(archive.case_store,'load_case',return_value=self.case),
                        patch.object(archive.report_versions,'latest_file',return_value=self.pdf),
                        patch.object(archive.report_jobs,'ROOT',self.root/'jobs'),
                        patch.object(archive.review_videos,'folder',side_effect=lambda c,e:self.folders[e]),
                        patch.object(archive.review_videos,'inspect',side_effect=self.inspect),
                        patch.object(archive,'_JOBS',{})]
        for p in self.patches: p.start(); self.addCleanup(p.stop)

    def inspect(self, case, event, job, *, media_sha=None):
        video=self.folders[event]/(job+'.mp4')
        if media_sha:media_sha(video)
        return {'poseMode':'map'}, video

    def test_streamed_zip_contains_named_folder_pdf_and_all_scenes(self):
        result=archive.plan('game066-test'); stream=Unseekable();archive.write(result,stream)
        self.assertEqual(result['videoCount'],2)
        with zipfile.ZipFile(io.BytesIO(stream.buffer.getvalue())) as z:
            names=z.namelist();self.assertEqual(len(names),3)
            self.assertTrue(all(n.startswith('경기066-원주 DB 프로미 vs 수원 KT 소닉붐/') for n in names))
            self.assertTrue(any(n.endswith('경기 판독 리포트.pdf') and z.read(n)==b'%PDF-synthetic' for n in names))
            self.assertTrue(any(n.endswith('경기 판독 영상 01.mp4') and z.read(n)==b'video-1' for n in names))
            self.assertTrue(any(n.endswith('경기 판독 영상 02.mp4') and z.read(n)==b'video-2' for n in names))

    def test_missing_or_stale_video_does_not_create_a_partial_package(self):
        with patch.object(archive.review_videos,'inspect',side_effect=RuntimeError('stale')):
            with self.assertRaisesRegex(RuntimeError,'1, 2번'):archive.plan('game066-test')

    def test_comparison_video_is_not_silently_selected_as_standard(self):
        p=self.folders['review-2']/('2'*24+'.json');p.write_text(json.dumps({'poseMode':'refit'}))
        with self.assertRaisesRegex(RuntimeError,'2번'):archive.plan('game066-test')

    def test_missing_pdf_is_reported(self):
        with patch.object(archive.report_versions,'latest_file',side_effect=ValueError('missing')):
            with self.assertRaisesRegex(RuntimeError,'PDF'):archive.plan('game066-test')

    def test_stale_pdf_is_not_packaged_with_current_videos(self):
        folder=archive.report_jobs.ROOT/'job';folder.mkdir(parents=True)
        (folder/'status.json').write_text(json.dumps({'caseId':'game066-test','state':'complete','fingerprint':'old',
                                                      'result':{'reportId':self.pdf.stem}}))
        with patch.object(archive.report_jobs,'stamp',return_value='current'):
            with self.assertRaisesRegex(RuntimeError,'현재 코멘트 또는 장면'):archive.plan('game066-test')

    def endpoint(self):
        from http.server import ThreadingHTTPServer
        from serve import Handler
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}/api/cases/game066-test/delivery-package'

    def test_http_download_streams_zip_without_a_temporary_archive(self):
        from urllib.request import urlopen
        base=self.endpoint()
        with urlopen(base) as response:
            self.assertEqual(json.load(response)['videoCount'],2)
        with urlopen(base+'.zip') as response:
            self.assertEqual(response.headers.get_content_type(),'application/zip')
            self.assertIn("filename*=UTF-8''",response.headers['Content-Disposition'])
            self.assertIsNone(response.headers.get('Content-Length'))
            payload=response.read()
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            self.assertEqual(len(z.namelist()),3)
            self.assertIsNone(z.testzip())
        self.assertFalse(list(self.root.glob('*.zip')))

    def test_slow_validation_returns_immediately_and_zip_does_not_rehash(self):
        from urllib.request import urlopen
        base=self.endpoint()
        started=threading.Event();release=threading.Event()
        sha=archive.review_videos.sha
        def slow(path):
            started.set()
            if not release.wait(5):raise RuntimeError('blocked verification')
            return sha(path)
        with patch.object(archive.review_videos,'sha',side_effect=slow) as digest:
            try:
                with urlopen(base+'?prepare=1',timeout=2) as response:
                    self.assertEqual(response.status,202)
                    ticket=json.load(response)['ticket']
                self.assertTrue(started.wait(2))
                with urlopen(base+'?prepare=1',timeout=2) as response:
                    self.assertEqual(json.load(response)['ticket'],ticket)
                self.assertEqual(digest.call_count,1)
                with self.assertRaisesRegex(RuntimeError,'만료'):
                    archive.preparation('other-case',ticket)
                with self.assertRaisesRegex(RuntimeError,'확인하고'):
                    archive.preparation('game066-test',ticket).download()
            finally:
                release.set()
            for _ in range(50):
                with urlopen(base+'?ticket='+ticket,timeout=2) as response:
                    status=json.load(response)
                if status['ready']:break
                time.sleep(.02)
            self.assertTrue(status['ready'])
            with urlopen(base+'.zip?ticket='+ticket,timeout=2) as response:
                with zipfile.ZipFile(io.BytesIO(response.read())) as z:
                    self.assertEqual(len(z.namelist()),3)
                    self.assertIsNone(z.testzip())
            self.assertEqual(digest.call_count,2)
            with patch.object(archive,'_TTL',0),self.assertRaisesRegex(RuntimeError,'만료'):
                archive.preparation('game066-test',ticket)
        self.assertFalse(list(self.root.glob('*.zip')))

    def test_replaced_video_or_changed_review_is_rejected_after_preparation(self):
        job=archive._Preparation('game066-test')
        job.run()
        self.assertIsNone(job.error)
        with patch.object(archive.review_videos,'inspect',side_effect=RuntimeError('changed scene')):
            with self.assertRaisesRegex(RuntimeError,'1, 2번'):job.download()
        old=self.folders['review-1']/('1'*24+'.mp4')
        replacement=old.with_suffix('.new')
        replacement.write_bytes(b'changed')
        self.assertEqual(old.stat().st_size,replacement.stat().st_size)
        replacement.replace(old)
        with self.assertRaisesRegex(RuntimeError,'1번'):job.download()

    def test_failed_task_does_not_start_download(self):
        job=archive._Preparation('game066-test')
        with patch.object(archive.report_versions,'latest_file',side_effect=ValueError('missing')):
            job.run()
        self.assertIn('PDF',job.error)
        with self.assertRaisesRegex(RuntimeError,'PDF'):job.download()

    def test_change_between_download_and_stream_is_detected(self):
        job=archive._Preparation('game066-test')
        job.run()
        package=job.download()
        (self.folders['review-1']/('1'*24+'.mp4')).write_bytes(b'updated')
        stream=Unseekable()
        with self.assertRaisesRegex(OSError,'변경'):archive.write(package,stream)
        self.assertFalse(zipfile.is_zipfile(stream.buffer))


if __name__=='__main__':unittest.main()
