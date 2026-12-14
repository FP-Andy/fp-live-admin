"""Staff-laptop GPU agent transport (pull model) with T4 fallback.

The Courtside container has no network. It publishes an immutable job entry in
the shared store; the FPC API (same store) serves that entry to an authenticated
laptop agent (FHL), which claims it, heartbeats, downloads the inputs and uploads
``result.tar``. Every state change is an atomic rename between queue folders, so
a claim and a withdrawal can never both succeed:

    queued/ ──claim(API)──▶ claimed/ ──upload(API)──▶ done/
       │                        │
       └─withdraw(bridge)──▶ withdrawn/   claimed/ ──timeout(bridge)──▶ abandoned/

If no laptop is alive, a free laptop does not claim within ``claimSeconds`` or
the heartbeat stops for ``heartbeatSeconds``, the job goes to the existing T4
path (same job ID and request), so the 90-minute review deadline risk does not
grow. A laptop busy with an earlier job stays alive (heartbeats refresh it) and
later jobs wait their turn, like the T4's one-job-at-a-time ``flock`` queue.
The worker code, request and result contract are exactly the T4 ones.
"""
import json,os,shutil,tarfile,time
from pathlib import Path
from job_store import atomic,now

ROOT=Path(__file__).resolve().parents[2]
CONFIG=ROOT/'runtime/kbl-cv/local-agent.json'
QUEUE=ROOT/'runtime/kbl-cv/agent-queue'
STATES=('queued','claimed','done','withdrawn','abandoned')
AGENT_STATES=('awaiting-agent','agent-running','agent-receiving')
DEFAULTS={'enabled':False,'claimSeconds':20,'heartbeatSeconds':45,'aliveSeconds':60,'maxSeconds':1800,
          'operations':['tracking','pose','wide-assist']}

class AgentUnavailable(Exception):
    """Use the T4 path; the reason is recorded in the transport ticket."""

def settings():
    if os.environ.get('KBL_LOCAL_AGENT')=='0' or not CONFIG.is_file():return dict(DEFAULTS)
    try:value=json.loads(CONFIG.read_text())
    except (OSError,ValueError):return dict(DEFAULTS)
    return {**DEFAULTS,**{k:v for k,v in value.items() if k in DEFAULTS}}

def folder(state):
    if state not in STATES:raise ValueError(state)
    path=QUEUE/state;path.mkdir(parents=True,exist_ok=True);return path

def _age(stamp):
    from datetime import datetime,timezone
    try:return (datetime.now(timezone.utc)-datetime.fromisoformat(stamp)).total_seconds()
    except (TypeError,ValueError):return float('inf')

def alive_agents(cfg=None):
    """Agents that polled recently with "이 노트북에서 받기" on (written by the API)."""
    cfg=cfg or settings();rows=[]
    for path in (QUEUE/'agents').glob('*.json') if (QUEUE/'agents').is_dir() else []:
        try:row=json.loads(path.read_text())
        except (OSError,ValueError):continue
        if row.get('accepting') and _age(row.get('lastSeenAt'))<=cfg['aliveSeconds']:rows.append(row)
    return rows

def busy_agents(cfg=None):
    """Token ids of laptops working on a claimed job with a live heartbeat."""
    cfg=cfg or settings();ids=set()
    for path in folder('claimed').glob('*.json'):
        claim=meta(path.stem,'claim');beat=meta(path.stem,'beat')
        if _age(beat.get('heartbeatAt') or claim.get('claimedAt'))<=cfg['heartbeatSeconds']:
            token=(claim.get('agent') or {}).get('tokenId')
            if token:ids.add(token)
    return ids

def relative(path):
    """Store-relative path the API can serve; refuse anything outside the store."""
    path=Path(path)
    absolute=path if path.is_absolute() else ROOT/path
    try:rel=absolute.relative_to(ROOT)
    except ValueError:raise AgentUnavailable('원본이 작업 저장소 밖에 있습니다.') from None
    if '..' in rel.parts or not absolute.is_file():raise AgentUnavailable('작업 입력 파일을 확인할 수 없습니다.')
    return str(rel)

def locate(job):
    for state in STATES:
        path=QUEUE/state/f'{job}.json'
        if path.is_file():return state,path
    return None,None

def meta(job,kind):
    """Side files written by the API (claim/beat/result); the entry itself never changes."""
    try:value=json.loads((QUEUE/'meta'/f'{job}.{kind}.json').read_text())
    except (OSError,ValueError):return {}
    return value if isinstance(value,dict) else {}

def _entry(job,state):
    try:return json.loads((QUEUE/state/f'{job}.json').read_text())
    except (OSError,ValueError):return {}

def move(job,src,dest):
    """Atomic state transition; False if another party moved it first."""
    try:os.rename(folder(src)/f'{job}.json',folder(dest)/f'{job}.json');return True
    except FileNotFoundError:return False

def reuse_cache(operation,payload,output):
    """Same verified geometry carry-over as the T4 path, without SCP."""
    if operation!='pose':return None,None
    import pose_jobs
    from pose_delta import prior_artifacts
    previous=prior_artifacts(payload['frame'],pose_jobs.STORE,pose_jobs.MODEL_SHA,pose_jobs.PIPELINE_VERSION)
    if not previous:return None,None
    path,old,_=previous
    if not (path/'fitted.json').exists():return None,None
    archive=output/'reuse-cache.tar.gz'
    with tarfile.open(archive,'w:gz',compresslevel=1) as tar:
        for name in ('result.json','meshes.json','fitted.json'):tar.add(path/name,arcname=name)
    return archive,old['jobId']

def publish(operation,payload,media,sha,output,ticket,ticket_path,code,code_sha):
    import hashlib
    job=ticket['jobId']
    media_rel,code_rel=relative(media),relative(code)   # refuse before writing anything
    request=dict(operation=operation,source='media/'+sha+'.mp4',sha256=sha,payload=payload,jobId=job,workerCodeSha256=code_sha)
    atomic(output/'agent-request.json',request)
    cache,cache_job=reuse_cache(operation,payload,output)
    files={'request':relative(output/'agent-request.json'),'media':media_rel,'code':code_rel}
    if cache:files['reuseCache']=relative(cache)
    entry={'schema':'kbl-agent-job/v1','jobId':job,'operation':operation,'createdAt':now(),
           'inputSha256':sha,'workerCodeSha256':code_sha,'output':relative(output/'agent-request.json').rsplit('/',1)[0],
           'files':files,'sizes':{k:(ROOT/v).stat().st_size for k,v in files.items()},
           'requestSha256':hashlib.sha256((output/'agent-request.json').read_bytes()).hexdigest(),
           **({'cacheJob':cache_job} if cache_job else {})}
    tmp=folder('queued')/f'.{job}.tmp';tmp.write_text(json.dumps(entry,ensure_ascii=False));tmp.replace(folder('queued')/f'{job}.json')
    ticket.update(executor='local-agent',state='awaiting-agent',dispatchedAt=now(),workerCodeSha256=code_sha,codeFile=str(code))
    atomic(ticket_path,ticket)

def attempt(operation,payload,media,sha,output,ticket,ticket_path,stage,metrics):
    """Run on a laptop if possible. Returns the finished result or None (→ T4)."""
    import gpu_bridge
    cfg=settings()
    job=ticket['jobId'];state,_=locate(job)
    resuming=ticket.get('executor')=='local-agent' and state in ('queued','claimed','done')
    if not resuming:
        if ticket.get('executor')=='t4' or ticket.get('dispatchedAt'):return None   # never move a T4 job
        reason=None
        if not cfg['enabled']:reason='disabled'
        elif operation not in cfg['operations']:reason='operation'
        elif not alive_agents(cfg):reason='no-agent'
        if reason:
            ticket.update(localAgentSkipped=reason);atomic(ticket_path,ticket);return None
        code,code_sha=gpu_bridge.worker_bundle()
        try:publish(operation,payload,media,sha,output,ticket,ticket_path,code,code_sha)
        except AgentUnavailable as exc:
            ticket.update(localAgentSkipped=str(exc)[:120]);atomic(ticket_path,ticket);return None
    started=time.monotonic();created=time.monotonic();turn=float('-inf')
    stage('노트북 작업자 연결 대기')
    while True:
        state,_=locate(job)
        if state=='queued':
            waited=max(time.monotonic()-created,_age(_entry(job,'queued').get('createdAt')) if resuming else 0)
            # Same as the T4 (one GPU, `flock` queue): while every live laptop is busy
            # with an earlier job, this job waits its turn (up to maxSeconds). The claim
            # window restarts when a laptop frees up. A free laptop that does not claim,
            # or no live laptop, → T4.
            alive=alive_agents(cfg);busy=busy_agents(cfg)
            free=[a for a in alive if a.get('tokenId') not in busy]
            if alive and not free and waited<=cfg['maxSeconds']:
                turn=time.monotonic()
                stage('노트북이 앞 작업 처리 중 · 차례 기다리는 중')
            elif min(waited,time.monotonic()-turn)>cfg['claimSeconds'] or waited>cfg['maxSeconds']:
                if move(job,'queued','withdrawn'):
                    reason='queue-timeout' if waited>cfg['maxSeconds'] else 'unclaimed' if free else 'agent-gone'
                    return _fallback(ticket,ticket_path,reason,stage)
        elif state=='claimed':
            claim=meta(job,'claim');beat=meta(job,'beat')
            silent=_age(beat.get('heartbeatAt') or claim.get('claimedAt'))
            if silent>cfg['heartbeatSeconds'] or _age(claim.get('claimedAt'))>cfg['maxSeconds']:
                if move(job,'claimed','abandoned'):return _fallback(ticket,ticket_path,'heartbeat-lost',stage)
                continue
            progress=beat.get('progress') or {}
            ticket.update(state='agent-running',lastSeenAt=now(),agent=claim.get('agent'),progress=progress);atomic(ticket_path,ticket)
            detail=(f" · {progress['completed']}/{progress['total']}{progress.get('unit','개')}" if progress.get('total') else '')
            who=(claim.get('agent') or {}).get('person') or ''
            stage((who+' ' if who else '')+'노트북 · '+(progress.get('phase') or 'GPU 계산 실행 중')+detail)
        elif state=='done':break
        else:
            # withdrawn/abandoned/missing: the laptop gave up or was cut off → T4.
            return _fallback(ticket,ticket_path,state or 'missing',stage)
        time.sleep(1.5)
    metrics['agentSeconds']=round(time.monotonic()-started,3)
    stage('노트북 결과 받기·원본 검증')
    done=meta(job,'result');claim=meta(job,'claim')
    ticket.update(state='agent-receiving',lastSeenAt=now(),agent=claim.get('agent'));atomic(ticket_path,ticket)
    uploaded=ROOT/done['resultFile']
    if uploaded.resolve().parent!=Path(output).resolve():raise RuntimeError('노트북 결과 위치가 다릅니다.')
    archive=output/'gpu-result.tar';shutil.copyfile(uploaded,archive)
    gpu_bridge.extract_result(archive,output)
    result=json.loads((output/'gpu-result.json').read_text())
    gpu_bridge.validate_result(result,ticket,sha)
    result['transferAndWorkerSeconds']=round(time.monotonic()-started,3)
    result['executor']='local-agent';result['agent']=claim.get('agent')
    atomic(output/'gpu-result.json',result)
    import hashlib
    if result.get('state')!='complete':
        # A laptop-side failure (driver, memory, runtime) must not cost the
        # review deadline: the same request goes to the T4.
        ticket['localAgentError']=str(result.get('error',''))[:300]
        for path in (output/'gpu-result.tar',output/'gpu-result.json',uploaded):
            try:path.unlink()
            except OSError:pass
        return _fallback(ticket,ticket_path,'agent-failed',stage)
    ticket.update(state='complete',completedAt=now(),result=result,attemptTimings=metrics,
                  artifacts={'gpu-result.tar':hashlib.sha256(archive.read_bytes()).hexdigest()})
    atomic(ticket_path,ticket)
    try:uploaded.unlink()
    except OSError:pass
    return result

def _fallback(ticket,ticket_path,reason,stage):
    """Hand the same job ID to the T4 path (fresh dispatch there)."""
    stage('노트북 응답 없음 · T4 로 넘김')
    ticket.update(executor='t4',state='awaiting-t4',localAgentFallback=reason,fallbackAt=now(),lastSeenAt=now())
    for key in ('dispatchedAt','progress','agent'):ticket.pop(key,None)
    atomic(ticket_path,ticket)
    return None
