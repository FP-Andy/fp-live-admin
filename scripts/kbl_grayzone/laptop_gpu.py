"""GPU jobs inside a laptop workbench (FHL runs this workbench on the laptop).

``gpu.json`` ``transport: laptop`` (written by FHL; no T4 access fields). The
same immutable request, worker code tar and ``gpu_worker.py`` as the T4 and
the laptop agent run in a private workspace (``/workspace`` shape) next to the
store, so the result contract, code fingerprint and ``result.tar`` allow-list
stay identical. Mesh (Blender) and the court model stay on the server
(``KBL_MESH_STAGE=server``, ``KBL_COURT_PROXY_URL``) — set by FHL at launch.
"""
import json,os,shutil,subprocess,sys,tarfile,threading,time
from pathlib import Path
from job_store import atomic,now

ROOT=Path(__file__).resolve().parents[2]
WORK=ROOT/'runtime/kbl-cv/laptop-work'
# Store-relative model folders the worker reads (same paths as the T4 workspace).
MODEL_DIRS=('runtime/kbl-cv/models','runtime/kbl-pose','outputs/kbl-broadcast-20261025/role-learning')
WORKER_ENV=('KBL_GPU_DEVICE','KBL_POSE_DEVICE','KBL_MESH_STAGE','KBL_COURT_PROXY_URL','KBL_COURT_PROXY_TOKEN',
            'KBL_WORKER_THREADS','KBL_COREML_CACHE','KBL_AGENT_RUNTIME_SHA256','KBL_AGENT_HOST')

# One GPU job at a time on the laptop (like the T4 `flock` queue); one workspace.
LOCK=threading.Lock()

def enabled(config):return config.get('transport')=='laptop'

def place(source,dest):
    """Symlink → hard link → copy (Windows without symlink rights)."""
    dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists() or dest.is_symlink():dest.unlink()
    for attempt in (lambda:os.symlink(source,dest),lambda:os.link(source,dest),lambda:shutil.copyfile(source,dest)):
        try:attempt();return
        except OSError:continue
    raise RuntimeError(f'파일을 작업 공간에 둘 수 없습니다: {dest.name}')

def prepare(job,code,media,sha,request,cache=None,cache_job=None):
    """Fresh workspace per job: code tar, linked models and source, request."""
    if WORK.exists():shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    with tarfile.open(code,'r:gz') as tar:
        members=tar.getmembers()
        if not members or any(not m.isfile() or not m.name.startswith('scripts/kbl_grayzone/') or not m.name.endswith('.py') for m in members):
            raise RuntimeError('작업 코드 묶음을 확인하세요.')
        tar.extractall(WORK,filter='data')
    for rel in MODEL_DIRS:
        base=ROOT/rel
        for path in (base.rglob('*') if base.is_dir() else ()):
            if path.is_file() and not path.name.startswith('.'):place(path.resolve(),WORK/path.relative_to(ROOT))
    place(Path(media).resolve(),WORK/'media'/f'{sha}.mp4')
    if cache and cache_job:
        target=WORK/'outputs/kbl-pose-cache'/cache_job;target.mkdir(parents=True)
        with tarfile.open(cache,'r:gz') as tar:
            if any(not m.isfile() or m.name not in ('result.json','meshes.json','fitted.json') for m in tar.getmembers()):
                raise RuntimeError('재사용 자세 묶음을 확인하세요.')
            tar.extractall(target,filter='data')
    folder=WORK/'jobs'/job;folder.mkdir(parents=True)
    (folder/'request.json').write_text(json.dumps(request,ensure_ascii=False))
    return folder

def run(operation,payload,media,sha,output,ticket,ticket_path,stage,metrics):
    if not LOCK.acquire(blocking=False):
        stage('이 노트북이 앞 작업 처리 중 · 차례 기다리는 중')
        if not LOCK.acquire(timeout=1800):raise RuntimeError('노트북 GPU 앞 작업이 30분 넘게 끝나지 않았습니다.')
    try:return _run(operation,payload,media,sha,output,ticket,ticket_path,stage,metrics)
    except Exception as exc:
        if ticket.get('state')!='failed':
            ticket.update(state='interrupted',lastError=type(exc).__name__,interruptedAt=now());atomic(ticket_path,ticket)
        raise
    finally:LOCK.release()

def _run(operation,payload,media,sha,output,ticket,ticket_path,stage,metrics):
    import gpu_bridge,local_agent
    started=time.monotonic();job=ticket['jobId']
    if not ticket.get('workerCodeSha256'):
        code,code_sha=gpu_bridge.worker_bundle();ticket.update(workerCodeSha256=code_sha,codeFile=str(code))
    code=Path(ticket['codeFile']);code_sha=ticket['workerCodeSha256']
    if not code.is_file():code,code_sha=gpu_bridge.worker_bundle()
    if code_sha!=ticket['workerCodeSha256']:raise RuntimeError('작업 코드가 바뀌었습니다. 같은 작업을 새로 시작하세요.')
    request=dict(operation=operation,source='media/'+sha+'.mp4',sha256=sha,payload=payload,jobId=job,workerCodeSha256=code_sha)
    atomic(output/'gpu-request.json',request)
    ticket.update(executor='laptop',state='laptop-running',dispatchedAt=now());atomic(ticket_path,ticket)
    stage('이 노트북 GPU 준비')
    cache,cache_job=local_agent.reuse_cache(operation,payload,output)
    folder=prepare(job,code,media,sha,request,cache,cache_job)
    env={k:v for k,v in os.environ.items() if not k.startswith('KBL_') or k in WORKER_ENV}
    env.update(KBL_GPU_WORKER='1',PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
    env.setdefault('KBL_MESH_STAGE','server')
    log=(output/'laptop-worker.log').open('wb')
    proc=subprocess.Popen([sys.executable,'scripts/kbl_grayzone/gpu_worker.py',f'jobs/{job}/request.json'],cwd=WORK,env=env,
                          stdout=log,stderr=subprocess.STDOUT)
    deadline=time.monotonic()+1800
    try:
        while proc.poll() is None:
            if time.monotonic()>deadline:
                proc.kill();raise RuntimeError('노트북 GPU 계산이 30분 안에 끝나지 않았습니다.')
            try:progress=json.loads((folder/'progress.json').read_text())
            except (OSError,ValueError):progress={}
            if progress:
                ticket.update(progress=progress,lastSeenAt=now());atomic(ticket_path,ticket)
            detail=(f" · {progress['completed']}/{progress['total']}{progress.get('unit','개')}" if progress.get('total') else '')
            stage('이 노트북 · '+(progress.get('phase') or 'GPU 계산 실행 중')+detail)
            time.sleep(1.0)
    finally:
        if proc.poll() is None:proc.kill()
        log.close()
    archive=folder/'result.tar'
    if not archive.is_file():
        ticket.update(state='failed',completedAt=now());atomic(ticket_path,ticket)
        raise RuntimeError(f'노트북 GPU 계산이 결과 없이 끝났습니다(코드 {proc.returncode}). 작업 기록: laptop-worker.log')
    shutil.copyfile(archive,output/'gpu-result.tar')
    gpu_bridge.extract_result(output/'gpu-result.tar',output)
    result=json.loads((output/'gpu-result.json').read_text())
    gpu_bridge.validate_result(result,ticket,sha)
    result['transferAndWorkerSeconds']=round(time.monotonic()-started,3)
    result['executor']='laptop'
    metrics['laptopSeconds']=result['transferAndWorkerSeconds']
    atomic(output/'gpu-result.json',result)
    import hashlib
    if result.get('state')!='complete':
        ticket.update(state='failed',completedAt=now(),attemptTimings=metrics);atomic(ticket_path,ticket)
        raise RuntimeError(result.get('error','노트북 GPU 계산 실패'))
    ticket.update(state='complete',completedAt=now(),result=result,attemptTimings=metrics,
                  artifacts={'gpu-result.tar':hashlib.sha256((output/'gpu-result.tar').read_bytes()).hexdigest()})
    atomic(ticket_path,ticket)
    shutil.rmtree(WORK/'jobs',ignore_errors=True);shutil.rmtree(WORK/'media',ignore_errors=True)
    if cache:Path(cache).unlink(missing_ok=True)
    return result
