"""Stream one game's verified deliverables without storing a duplicate ZIP."""
import json
import os
import shutil
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import case_store
import report_delivery
import report_jobs
import report_versions
import review_videos
import video_delivery


def plan(case_id, *, media_sha=None, progress=None):
    case = case_store.load_case(case_id)
    events = case.get('events') or []
    if not events:
        raise ValueError('판독 장면이 없습니다.')
    try:
        pdf = report_versions.latest_file(case_id)
    except (ValueError, OSError, RuntimeError) as exc:
        raise RuntimeError('저장된 PDF를 확인해 주세요.') from exc
    # A batch may continue rendering after comments change. Do not silently
    # bundle its older PDF with videos from the current inputs. Older reports
    # without a recorded report job retain their existing download behaviour.
    fingerprints = set()
    for status in report_jobs.ROOT.glob('*/status.json'):
        try:
            job = json.loads(status.read_text())
            if job.get('caseId') == case_id and job.get('state') == 'complete' and job.get('result', {}).get('reportId') == pdf.stem and job.get('fingerprint'):
                fingerprints.add(job['fingerprint'])
        except (OSError, ValueError, TypeError):
            continue
    if fingerprints and report_jobs.stamp(case_id) not in fingerprints:
        raise RuntimeError('저장된 PDF가 현재 코멘트 또는 장면과 다릅니다. 최신 PDF를 생성한 뒤 ZIP을 내려받으세요.')
    group, _ = video_delivery.names(case, events[0])
    files = [(report_delivery.filename(case), pdf)]
    missing = []
    if progress:
        progress(0, len(events))
    for event in events:
        eid = event['id']
        folder = review_videos.folder(case_id, eid)
        candidates = []
        if folder.is_dir():
            for meta in folder.glob('*.json'):
                if not review_videos.ID.fullmatch(meta.stem) or meta.is_symlink():
                    continue
                try:
                    data = json.loads(meta.read_text())
                    if data.get('poseMode', 'map') == 'refit' or data.get('playerOrientation', 'map') != 'map':
                        continue
                    candidates.append((meta.stat().st_mtime_ns, meta.stem))
                except (OSError, ValueError, TypeError):
                    continue
        selected = None
        for _, job in sorted(candidates, reverse=True):
            try:
                meta, video = review_videos.inspect(case_id, eid, job, media_sha=media_sha)
                selected = (video_delivery.video_filename(case, event, meta), video)
                break
            except (OSError, ValueError, KeyError, RuntimeError, StopIteration):
                continue
        if selected is None:
            missing.append(str(event.get('number', eid)))
        else:
            files.append(selected)
        if progress:
            progress(len(files)-1, len(events))
    if missing:
        raise RuntimeError('현재 장면과 일치하는 영상이 없습니다: ' + ', '.join(missing) + '번')
    if len({name for name, _ in files}) != len(files):
        raise ValueError('판독 장면 번호가 중복되어 파일명을 구분할 수 없습니다.')
    return {'folder': group, 'files': files, 'videoCount': len(events)}


def _identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class _Preparation:
    """One short-lived, case-bound proof. No archived bytes or mutable scenes."""
    def __init__(self, case_id):
        self.case_id = case_id
        self.ticket = uuid.uuid4().hex
        self.media = {}
        self.progress = (0, 0)
        self.finished = None
        self.error = None
        self.package = None

    def _hash(self, path):
        before = _identity(path.lstat())
        if path in self.media and self.media[path][0] == before:
            return self.media[path][1]
        digest = review_videos.sha(path)
        if _identity(path.lstat()) != before:
            raise RuntimeError('검증 중 영상이 변경됐습니다.')
        self.media[path] = (before, digest)
        return digest

    def _progress(self, done, total):
        self.progress = done, total

    def run(self):
        try:
            self.package = plan(self.case_id, media_sha=self._hash, progress=self._progress)
        except (RuntimeError, ValueError) as exc:
            self.error = str(exc)
        except Exception:
            self.error = '전달 자료 검증에 실패했습니다. 파일 상태를 확인한 뒤 다시 시도하세요.'
        finally:
            self.finished = time.monotonic()

    def download(self):
        if self.finished is None or self.error:
            raise RuntimeError(self.error or '전달 자료를 확인하고 있습니다.')
        # Re-run all current review checks. A changed or new media file must
        # never trigger a multi-GB rehash inside the HTTP download request.
        changed = False
        def checked(path):
            nonlocal changed
            identity, digest = self.media.get(path, (None, None))
            if _identity(path.lstat()) != identity:
                changed = True
                raise RuntimeError('영상이 변경됐습니다.')
            return digest
        fresh = plan(self.case_id, media_sha=checked)
        if changed or fresh != self.package:
            raise RuntimeError('검증한 전달 자료가 변경됐습니다. ZIP을 다시 요청하세요.')
        checked_files = {path: self.media[path][0] for _, path in fresh['files'][1:]}
        pdf = fresh['files'][0][1]
        checked_files[pdf] = _identity(pdf.lstat())
        return {**fresh, 'checkedFiles': checked_files}


# The private HTTP worker is a single process. Bound the queue and avoid
# multiplying sequential reads if two browser tabs request the same case.
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='delivery-verify')
_LOCK = threading.Lock()
_JOBS = {}
_TTL = 300


def preparation(case_id, ticket=None):
    with _LOCK:
        now = time.monotonic()
        for key, job in list(_JOBS.items()):
            if job.finished is not None and now - job.finished >= _TTL:
                del _JOBS[key]
        if ticket is not None:
            job = _JOBS.get(ticket)
            if job is None or job.case_id != case_id:
                raise RuntimeError('ZIP 검증 정보가 만료됐습니다. 다시 요청하세요.')
            return job
        for job in _JOBS.values():
            if job.case_id == case_id and job.finished is None:
                return job
        if sum(job.finished is None for job in _JOBS.values()) >= 8:
            raise RuntimeError('전달 자료 검증 대기열이 가득 찼습니다. 잠시 후 다시 시도하세요.')
        if len(_JOBS) >= 64:
            oldest = min((j for j in _JOBS.values() if j.finished is not None), key=lambda j:j.finished)
            del _JOBS[oldest.ticket]
        job = _Preparation(case_id)
        _POOL.submit(job.run)
        _JOBS[job.ticket] = job
        return job


class _ZipStream:
    """Never publish a valid ZIP directory for an interrupted set of files."""
    def __init__(self, stream):
        self.stream = stream

    def write(self, data):
        return self.stream.write(data) if self.stream is not None else len(data)

    def flush(self):
        if self.stream is not None:
            self.stream.flush()


def write(plan, stream):
    # PDF and MP4 are already compressed. ZIP_STORED keeps CPU and memory use low.
    # The unseekable HTTP stream uses ZIP data descriptors and supports ZIP64.
    sink = _ZipStream(stream)
    with zipfile.ZipFile(sink, 'w', compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        try:
            for name, source in plan['files']:
                with Path(source).open('rb') as src:
                    expected = plan.get('checkedFiles', {}).get(source)
                    if expected and _identity(os.fstat(src.fileno())) != expected:
                        raise OSError('다운로드 중 전달 자료가 변경됐습니다.')
                    with archive.open(plan['folder'] + '/' + name, 'w', force_zip64=True) as dst:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
                    if expected and _identity(os.fstat(src.fileno())) != expected:
                        raise OSError('다운로드 중 전달 자료가 변경됐습니다.')
        except BaseException:
            # ZipFile closes even on read errors and would finalize a partial archive.
            sink.stream = None
            raise
