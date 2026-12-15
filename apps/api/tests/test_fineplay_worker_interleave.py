"""원본 오디오·비디오 간격 판별 — 떨어진 원본만 통째로 받는다 (2026-12-15 fp-575).

Run: PYTHONPATH=apps/api:apps/api/tests python -m unittest test_fineplay_worker_interleave -v
"""
import json
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import patch

from app import fineplay_worker as fw

MB = 1024 * 1024
GB = 1024 * MB


def _probe(v_pos, a_pos, size=2 * GB):
    pk = [{"stream_index": 0, "pos": str(p)} for p in v_pos]
    pk += [{"stream_index": 1, "pos": str(p)} for p in a_pos]
    return {
        "packets": pk,
        "streams": [{"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "audio"}],
        "format": {"size": str(size)},
    }


class GapTests(unittest.TestCase):
    def test_far_apart(self):  # fp-575: 비디오 520MB, 오디오 327MB
        gap, size = fw._interleave_gap_from_probe(_probe([520 * MB, 521 * MB], [327 * MB, 328 * MB]))
        self.assertEqual(gap, 520 * MB - 328 * MB)
        self.assertEqual(size, 2 * GB)

    def test_close(self):  # fp-569: 둘 다 868MB 근처
        gap, _ = fw._interleave_gap_from_probe(_probe([868 * MB, 869 * MB], [868 * MB + 5000]))
        self.assertEqual(gap, 0)

    def test_missing_audio_or_garbage(self):
        self.assertIsNone(fw._interleave_gap_from_probe(_probe([1, 2], []))[0])
        self.assertEqual(fw._interleave_gap_from_probe({}), (None, None))
        self.assertEqual(fw._interleave_gap_from_probe({"packets": [{"stream_index": "x", "pos": "N/A"}]}),
                         (None, None))


class DecideTests(unittest.TestCase):
    def test_far_with_disk(self):
        ok, why = fw._decide_download(192 * MB, 2 * GB, 50 * GB)
        self.assertTrue(ok)
        self.assertIn("192MB", why)

    def test_near_streams(self):
        self.assertFalse(fw._decide_download(1 * MB, 2 * GB, 50 * GB)[0])

    def test_far_no_disk_keeps_streaming(self):
        ok, why = fw._decide_download(192 * MB, 2 * GB, 3 * GB)
        self.assertFalse(ok)
        self.assertIn("디스크", why)

    def test_probe_failed_or_unknown_size(self):
        self.assertFalse(fw._decide_download(None, None, 50 * GB)[0])
        ok, why = fw._decide_download(fw.PROBE_TOO_SLOW, 1 * GB, 50 * GB)
        self.assertTrue(ok)
        self.assertIn("읽기가 느림", why)
        self.assertFalse(fw._decide_download(fw.PROBE_TOO_SLOW, None, 50 * GB)[0])
        self.assertFalse(fw._decide_download(fw.PROBE_TOO_SLOW, 2 * GB, 3 * GB)[0])
        self.assertFalse(fw._decide_download(192 * MB, None, 50 * GB)[0])


class ProbeTests(unittest.TestCase):
    def test_probe_timeout_and_error_return_none(self):
        # 시간 초과는 "느린 원본" — 크기를 따로 재서 돌려준다(12-15 fp-575 두 번째 원본).
        with patch.object(fw.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffprobe", 20)), \
                patch.object(fw, "_remote_size", return_value=1056055203):
            self.assertEqual(fw.probe_interleave("http://x", 100), (fw.PROBE_TOO_SLOW, 1056055203))
        with patch.object(fw.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "ffprobe")):
            self.assertEqual(fw.probe_interleave("http://x", 100), (None, None))
        with patch.object(fw.subprocess, "run", side_effect=FileNotFoundError()):
            self.assertEqual(fw.probe_interleave("http://x", 100), (None, None))

    def test_probe_parses_ffprobe_json(self):
        class R:
            stdout = json.dumps(_probe([400 * MB], [100 * MB]))
        with patch.object(fw.subprocess, "run", return_value=R()) as run:
            gap, size = fw.probe_interleave("http://x", 428.5)
        self.assertEqual(gap, 300 * MB)
        self.assertIn("428.500%+2", run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs["timeout"], fw.INTERLEAVE_PROBE_TIMEOUT)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg 없음")
    def test_real_interleaved_file_is_close(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30",
                 "-f", "lavfi", "-i", "sine=f=440", "-t", "20", "-c:v", "libx264", "-c:a", "aac", str(f)],
                check=True)
            gap, size = fw.probe_interleave(f, 10)
            self.assertIsNotNone(gap)
            self.assertLess(gap, fw.INTERLEAVE_GAP_LIMIT)
            self.assertEqual(size, f.stat().st_size)


class _Stop(Exception):
    pass


class FakeStorage:
    def __init__(self):
        self.downloaded = []

    def presigned_get(self, key, expires=0):
        return f"https://s3/{key}"

    def download(self, key, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")
        self.downloaded.append(key)
        return dest


class FlowTests(unittest.TestCase):
    """_process_in 앞부분: 판별 결과에 따라 입력 경로만 바뀐다."""

    def _run(self, gap, size=2 * GB, free=50 * GB):
        from app.fineplay_models import ClipSpec, parse_manifest  # noqa: F401
        manifest = unittest.mock.MagicMock()
        video = unittest.mock.MagicMock(s3_key="raw/a.mp4", is_youtube=False, video_id="v1")
        manifest.video_by_id.return_value = video
        spec = unittest.mock.MagicMock(source_video_id="v1", start=300.0, end=310.0, clip_id="c1")
        storage = FakeStorage()
        events = []
        with tempfile.TemporaryDirectory() as d, \
                patch.object(fw, "probe_interleave", return_value=(gap, size)) as pr, \
                patch.object(fw.shutil, "disk_usage", return_value=unittest.mock.MagicMock(free=free)), \
                patch.object(fw, "_probe_has_audio", return_value=True), \
                patch.object(fw, "_prepare_overlay", create=True), \
                patch.object(fw, "produce_clip", side_effect=_Stop("stop")):
            try:
                fw._process_in(Path(d), manifest, [spec], storage, "pv", None, None,
                               lambda done, total, note: events.append((done, total, note)))
            except _Stop:
                pass  # 렌더는 여기서 끊는다 — 입력 경로 결정만 본다
        return storage, events, pr

    def test_far_downloads_whole(self):
        storage, events, pr = self._run(300 * MB)
        self.assertEqual(storage.downloaded, ["raw/a.mp4"])
        self.assertEqual(pr.call_args.args[1], 300.0)  # 가장 늦은 클립 시작 시각 근처를 본다
        self.assertEqual(events[0][:2], (0, 1))
        self.assertIn("통째로 받음", events[0][2])

    def test_near_streams(self):
        storage, events, _ = self._run(1 * MB)
        self.assertEqual(storage.downloaded.count("raw/a.mp4"), 0)
        self.assertIn("스트리밍", events[0][2])

    def test_probe_failure_streams(self):
        storage, events, _ = self._run(None, size=None)
        self.assertEqual(storage.downloaded.count("raw/a.mp4"), 0)

    def test_no_disk_streams(self):
        storage, _, _ = self._run(300 * MB, free=1 * GB)
        self.assertEqual(storage.downloaded.count("raw/a.mp4"), 0)


if __name__ == "__main__":
    unittest.main()
