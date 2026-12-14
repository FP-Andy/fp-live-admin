"""MPFB human meshes for a laptop workbench, built by the server CPU.

Laptop (FHL) workbench: joints are fitted on the laptop (``KBL_MESH_STAGE=server``)
and the final ``fitted.json`` is sent through the FPC API to the Courtside
worker, which runs the existing Blender step and returns the same artifacts the
T4/laptop-agent path stores (``<job>`` row JSON and ``meshes.json``).
"""
import json,os,re,shutil,tempfile,threading,urllib.error,urllib.request,ssl,uuid
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
JOB=re.compile(r'^[a-f0-9]{24}$');CLIP=re.compile(r'^[a-z0-9-]{1,80}$')
# One Blender at a time on the small server (2 threads each).
BUILD_LOCK=threading.Semaphore(1)

def remote_enabled():
    return bool(os.environ.get('KBL_MESH_PROXY_URL'))

def build_on_server(payload):
    """Courtside worker side (internal endpoint). Returns {'row':…, 'meshes':…}."""
    if not isinstance(payload,dict) or set(payload)!={'jobId','clipId','fitted'}:raise ValueError('자세 자료를 확인하세요.')
    job,clip,fitted=payload['jobId'],payload['clipId'],payload['fitted']
    if not JOB.fullmatch(str(job)) or not CLIP.fullmatch(str(clip)) or not isinstance(fitted,dict):raise ValueError('자세 자료를 확인하세요.')
    frames=fitted.get('frames')
    if not isinstance(frames,list) or len(frames)!=1 or not isinstance(frames[0],dict) or frames[0].get('clipId')!=clip:
        raise ValueError('자세 자료의 장면이 다릅니다.')
    import pose_jobs
    if fitted.get('modelSha256')!=pose_jobs.MODEL_SHA:raise ValueError('자세 모델 버전이 다릅니다.')
    base=ROOT/'outputs/kbl-mesh-proxy';base.mkdir(parents=True,exist_ok=True)
    work=Path(tempfile.mkdtemp(prefix=f'{job}-',dir=base))
    try:
        (work/'fitted.json').write_text(json.dumps(fitted,ensure_ascii=False))
        if not BUILD_LOCK.acquire(timeout=240):raise RuntimeError('다른 인체 메시를 만드는 중입니다. 잠시 뒤 다시 시도하세요.')
        try:row=pose_jobs.build_meshes(job,work,clip)
        finally:BUILD_LOCK.release()
        return {'row':row,'meshes':json.loads((work/'meshes.json').read_text())}
    finally:shutil.rmtree(work,ignore_errors=True)

def build_remote(job,path,clip):
    """Laptop side: same contract as ``pose_jobs.build_meshes`` (writes meshes.json, returns the row)."""
    url=os.environ.get('KBL_MESH_PROXY_URL','');token=os.environ.get('KBL_MESH_PROXY_TOKEN','')
    if not url.startswith(('https://','http://127.0.0.1','http://localhost')) or not token:raise RuntimeError('인체 메시 대리 생성 설정을 확인하세요.')
    fitted=json.loads((Path(path)/'fitted.json').read_text())
    body=json.dumps({'jobId':job,'clipId':clip,'fitted':fitted},ensure_ascii=False).encode()
    request=urllib.request.Request(url,data=body,headers={'Content-Type':'application/json','Authorization':'Bearer '+token},method='POST')
    context=None
    if url.startswith('https://'):
        try:
            import certifi;context=ssl.create_default_context(cafile=certifi.where())
        except ImportError:context=ssl.create_default_context()
    try:
        with urllib.request.urlopen(request,context=context,timeout=300) as response:data=json.load(response)
    except urllib.error.HTTPError as exc:
        detail=''
        try:detail=json.load(exc).get('detail','')
        except Exception:pass
        raise RuntimeError(f'서버 인체 메시 생성 실패({exc.code}). '+(detail if isinstance(detail,str) else '')+' 저장된 이전 자세는 유지됩니다.') from None
    except Exception:
        raise RuntimeError('서버에 연결하지 못해 인체 메시를 만들지 못했습니다. 인터넷 연결을 확인한 뒤 다시 시도하세요.') from None
    if not isinstance(data,dict) or not isinstance(data.get('row'),dict) or not isinstance(data.get('meshes'),dict):
        raise RuntimeError('서버 인체 메시 응답을 확인할 수 없습니다.')
    tmp=Path(path)/f'.meshes.{uuid.uuid4().hex[:8]}.tmp'
    tmp.write_text(json.dumps(data['meshes'],ensure_ascii=False));tmp.replace(Path(path)/'meshes.json')
    return data['row']
