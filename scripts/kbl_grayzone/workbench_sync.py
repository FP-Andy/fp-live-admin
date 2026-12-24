"""노트북 작업대 ↔ 서버: 단계별 백업·이어받기·경기 잠금 (FHL 코트사이드 탭, 2026-12-14).

작업은 이 노트북에서 하고, 그 경기의 판독 자료가 바뀌면(단계 확인·코멘트 저장 등) 10초 조용해진 뒤 서버에 저장한다
(바뀐 파일만 올림, 검출처럼 계속 쓰는 동안에는 기다림).
다른 노트북은 경기를 열 때 서버 판이 더 새로우면 먼저 받아 와서 마지막 단계부터 이어서 한다.
한 경기는 한 노트북만 쓴다(서버 잠금). 잠금이 없으면 처음 쓰는 순간 이 노트북이 맡고, 남이 잡고 있으면 보기만 한다.

경기 하나의 범위 = 경기 목록 행 + 그 판독들의 kbl-cases·PDF 개정 + 접수(kbl-intake) + 끝난 자세 작업 + 광각 준비.
저장 파일 몇 개에 노트북 절대경로가 들어 있어서(recovery.json 등) 받을 때 보낸 노트북의 FHL 폴더 경로를
이 노트북 경로로 바꿔 쓴다.
"""
import hashlib,json,os,re,shutil,tempfile,threading,time
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
STATE_REL='runtime/kbl-workbench-sync'
SKIP_SUFFIX=('.lock','.part','.tmp','.log')
CASE=re.compile(r'^[a-z0-9-]{1,80}$');JOB=re.compile(r'^[a-f0-9]{24}$')
CHECK_SECONDS=10
HEARTBEAT_SECONDS=60
SERVER_TTL=5
RETRY_SECONDS=30
BACKUP_TRIES=5
LINK_BYTES=5*1024**2


def _json(path):
    try:value=json.loads(Path(path).read_text())
    except (OSError,ValueError):return None
    return value


def _atomic_json(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:json.dump(value,f,ensure_ascii=False,separators=(',',':'))
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)


class Scope:
    """이 노트북에 있는 한 경기의 판독 자료 폴더들."""
    def __init__(self,root,mid):
        self.root=Path(root);self.mid=mid
        catalogue=_json(self.root/'outputs/kbl-library/matches.json') or {}
        self.rows=[r for r in catalogue.get('matches',[]) if isinstance(r,dict) and r.get('fpcMatchId')==mid]
        ids=[]
        for r in self.rows:
            for c in [*(r.get('caseIds') or []),r.get('caseId')]:
                if isinstance(c,str) and CASE.fullmatch(c):ids.append(c)
        self.cases=list(dict.fromkeys(ids))
        libs={r.get('id') for r in self.rows}
        self.intakes=sorted(p.parent.name for p in (self.root/'outputs/kbl-intake').glob('*/intake.json')
                            if JOB.fullmatch(p.parent.name) and (_json(p) or {}).get('libraryMatchId') in libs)
        self.poses=sorted(p.parent.name for p in (self.root/'outputs/kbl-pose-frames').glob('*/request.json')
                          if JOB.fullmatch(p.parent.name) and self._pose_done(p.parent))
    def _pose_done(self,folder):
        clip=str((_json(folder/'request.json') or {}).get('clipId',''))
        return any(clip.startswith(c+'-') for c in self.cases) and (_json(folder/'status.json') or {}).get('state')=='complete'
    def dirs(self):
        out=[f'outputs/kbl-cases/{c}' for c in self.cases]+[f'output/pdf/versions/{c}' for c in self.cases]
        out+=[f'outputs/kbl-intake/{i}' for i in self.intakes]+[f'outputs/kbl-pose-frames/{j}' for j in self.poses]
        return out+[f'outputs/kbl-wide-preparation/{self.mid}']
    def files(self):
        out=[]
        for rel in self.dirs():
            base=self.root/rel
            if not base.is_dir() or base.is_symlink():continue
            for folder,subdirs,names in os.walk(base):
                subdirs[:]=[d for d in subdirs if not d.startswith('.') and not os.path.islink(os.path.join(folder,d))]
                for name in names:
                    path=Path(folder)/name
                    if name.startswith('.') or name.endswith(SKIP_SUFFIX) or path.is_symlink() or not path.is_file():continue
                    out.append(path.relative_to(self.root).as_posix())
        return sorted(out)
    def marker(self):
        """바뀌었는지 보는 표식: 이 경기 파일 전부의 크기·수정 시각 + 경기 행(코멘트 저장도 잡힌다)."""
        stamp=[json.dumps(self.rows,sort_keys=True,ensure_ascii=False)]
        for rel in self.files():
            try:info=(self.root/rel).stat();stamp.append([rel,info.st_size,info.st_mtime_ns])
            except OSError:pass
        return hashlib.sha256(json.dumps(stamp,ensure_ascii=False).encode()).hexdigest()


def rewrite_paths(value,old,new):
    """보낸 노트북의 FHL 폴더 경로를 이 노트북 것으로(문자열 앞부분만)."""
    if isinstance(value,str):
        return new+value[len(old):] if old and (value==old or value.startswith(old+'/')) else value
    if isinstance(value,dict):return {k:rewrite_paths(v,old,new) for k,v in value.items()}
    if isinstance(value,list):return [rewrite_paths(v,old,new) for v in value]
    return value


def merge_row(old,new):
    """받은 경기 행으로 바꾸되, 이쪽에만 있던 판독 연결(caseIds)은 남긴다(웹에서 따로 등록한 판독 등)."""
    ids=[c for c in [*(old.get('caseIds') or []),*(new.get('caseIds') or [])] if isinstance(c,str) and CASE.fullmatch(c)]
    return {**old,**new,'caseIds':list(dict.fromkeys(ids))}


class DiskStore:
    """서버 쪽: 노트북 저장본(runtime/kbl-workbench-sync)을 같은 디스크에서 직접 읽고 쓴다(laptop_front.Fpc 대신)."""
    parallel=8
    def __init__(self,root=ROOT):
        self.sync=Path(root)/'runtime/kbl-workbench-sync'
    def blob(self,sha):return self.sync/'blobs'/sha[:2]/sha
    def call(self,path,params=None,body=None):
        m=re.fullmatch(r'/api/courtside-agent/workbench/matches/([0-9a-f-]{36})/backup',path)
        if not m or body is not None:return 404,{'detail':'자료를 찾을 수 없습니다.'}
        manifest=_json(self.sync/'matches'/f'{m[1]}.manifest.json')
        return (200,manifest) if isinstance(manifest,dict) else (404,{'detail':'서버에 저장된 작업이 없습니다.'})
    def get_file(self,path,dest,digest):
        source=self.blob(digest)
        if not re.fullmatch(r'[a-f0-9]{64}',digest) or not source.is_file():return 404,{'detail':'서버 저장본 파일이 없습니다.'}
        h=hashlib.sha256()
        with open(source,'rb') as src,open(dest,'wb') as out:
            for chunk in iter(lambda:src.read(1<<20),b''):h.update(chunk);out.write(chunk)
        os.chmod(dest,0o664)
        return (200,{}) if h.hexdigest()==digest else (502,{'detail':'서버 저장본 파일이 손상되었습니다.'})
    def link(self,digest,size,dest):
        """영상은 베끼지 않고 같은 파일을 가리키게 한다(영상은 고쳐 쓰지 않고 통째로 갈아 끼워진다). 안 되면 False."""
        source=self.blob(digest)
        try:
            if source.is_symlink() or source.stat().st_size!=size:return False
            os.unlink(dest);os.link(source,dest);return True
        except OSError:return False
    def put(self,source,digest):
        target=self.blob(digest)
        if target.is_file():return False
        target.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(prefix=digest+'.',suffix='.part',dir=self.sync/'incoming' if (self.sync/'incoming').is_dir() else target.parent);os.close(fd)
        try:
            h=hashlib.sha256()
            with open(source,'rb') as src,open(tmp,'wb') as out:
                for chunk in iter(lambda:src.read(1<<20),b''):h.update(chunk);out.write(chunk)
            if h.hexdigest()!=digest:raise RuntimeError('저장 중에 파일이 바뀌었습니다. 잠시 후 다시 시도하세요.')
            os.chmod(tmp,0o664);os.replace(tmp,target);return True
        finally:
            if os.path.exists(tmp):os.unlink(tmp)


def server_sync(root=ROOT,**hooks):
    sync=Sync(DiskStore(root),root,state_dir=Path(root)/'runtime/kbl-workbench-sync/server',**hooks)
    sync.progress_file=True   # FPC API 가 읽어 웹 화면에 진행률을 보여 준다
    return sync


def server_restore(mid,root=ROOT,**hooks):
    """웹(서버 작업대)이 이어받기: 마지막 저장본을 서버 판독 자료로 풀어 놓는다(FPC API 가 잠금을 잡은 뒤 부름)."""
    sync=server_sync(root,**hooks);local=sync.local(mid)
    # 넘기며 만든 저장본이 확정됐고(server.seq 가 올라감) 그 뒤 바뀐 게 없으면 이미 저장된 작업 — 사본을 또 만들지 않는다.
    if local.get('snap') and local['snap']==Scope(sync.root,mid).marker() and _server_seq(sync,mid)>local.get('snapSeq',0):
        sync._save_local(mid,marker=local['snap'])
    sync.restore(mid)
    return {'seq':sync.local(mid).get('seq',0)}


def _server_seq(sync,mid):
    return ((_json(sync.fpc.sync/'matches'/f'{mid}.json') or {}).get('server') or {}).get('seq',0)


def server_snapshot(mid,root=ROOT):
    """웹에서 한 작업을 저장본으로: 이 경기 파일 목록을 만들고 없는 내용은 저장소에 넣는다. manifest 확정은 FPC API."""
    sync=server_sync(root);scope=Scope(sync.root,mid)
    if not scope.rows:raise RuntimeError('서버에 이 경기의 판독 작업이 없습니다.')
    snap=scope.marker();files=sync._hashes(mid,scope.files());store=sync.fpc
    for rel,(digest,_) in files.items():store.put(sync.root/rel,digest)
    sync._save_local(mid,snap=snap,snapSeq=_server_seq(sync,mid))
    return {'files':files,'library':scope.rows,'base':sync.base}


class Sync:
    """서버 API 는 fpc(laptop_front.Fpc) 로 부른다. 화면 상태(state)는 FHL 이 읽는다."""
    progress_file=False;reported=0.
    def __init__(self,fpc,root=ROOT,merge_library=None,register=None,state_dir=None):
        # base = 작업대 폴더 자체. 받는 쪽은 이 앞부분(과 그 부모 — FHL 모델 캐시 등)을 자기 경로로 바꿔 쓴다.
        self.fpc=fpc;self.root=Path(root).resolve();self.base=str(self.root)
        self.dir=Path(state_dir) if state_dir else self.root/STATE_REL;self.dir.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock();self.busy={};self.server={};self.errors={};self.beats={};self.failed={};self.seen={};self.current=None
        self.merge_library=merge_library or self._merge_library
        self.register=register or self._register
    # ── 로컬 기록 ──
    def local(self,mid):return _json(self.dir/f'{mid}.json') or {'seq':0}
    def _save_local(self,mid,**values):
        with self.lock:_atomic_json(self.dir/f'{mid}.json',{**self.local(mid),**values})
    def _hashes(self,mid,rels):
        cache=_json(self.dir/f'{mid}.hashes.json') or {};out={};fresh={}
        for rel in rels:
            path=self.root/rel
            try:info=path.stat()
            except OSError:continue
            hit=cache.get(rel)
            if isinstance(hit,list) and len(hit)==3 and hit[0]==info.st_size and hit[1]==info.st_mtime_ns:digest=hit[2]
            else:
                h=hashlib.sha256()
                with open(path,'rb') as f:
                    for chunk in iter(lambda:f.read(1<<20),b''):h.update(chunk)
                digest=h.hexdigest()
            fresh[rel]=[info.st_size,info.st_mtime_ns,digest];out[rel]=[digest,info.st_size]
        _atomic_json(self.dir/f'{mid}.hashes.json',fresh)
        return out
    # ── 서버 상태 ──
    def refresh(self,mid,force=False):
        hit=self.server.get(mid)
        if hit and not force and time.monotonic()-hit[0]<SERVER_TTL:return hit[1]
        status,data=self.fpc.call(f'/api/courtside-agent/workbench/matches/{mid}/sync')
        if status!=200:return None
        self.server[mid]=(time.monotonic(),data);return data
    def _remember(self,mid,data):
        if isinstance(data,dict) and 'mine' in data:self.server[mid]=(time.monotonic(),data)
        elif isinstance(data,dict) and isinstance(data.get('sync'),dict):self.server[mid]=(time.monotonic(),data['sync'])
    def lock_action(self,mid,action):
        status,data=self.fpc.call(f'/api/courtside-agent/workbench/matches/{mid}/lock',None,json.dumps({'action':action}).encode())
        self._remember(mid,data);return status,data
    # ── 열 때: 서버 판이 더 새로우면 받아 온다 ──
    def open(self,mid):
        """작업 가능 여부(writable)와 받아 오는 중인지. 서버에 못 닿으면 이 노트북 판 그대로 보기만."""
        self.current=mid
        view=self.refresh(mid)
        if view is None:return {'writable':False,'restoring':False,'offline':True}
        if self.busy.get(mid,{}).get('state')=='restoring':return {'writable':False,'restoring':True}
        if (view.get('backup') or {}).get('seq',0)>self.local(mid).get('seq',0):
            # 서버 판이 더 새롭다(다른 노트북이 저장함) → 받아 온 뒤에 연다. 실패하면 30초 뒤 다시.
            if self.errors.get(mid) and time.monotonic()-self.failed.get(mid,0)<RETRY_SECONDS:
                return {'writable':False,'restoring':True,'error':self.errors[mid]}
            self.start(mid,'restoring',self.restore);return {'writable':False,'restoring':True}
        return {'writable':not view.get('lock') or view.get('mine'),'restoring':False}
    def peek(self,mid):
        """경기 목록의 작은 정보용 — 연 것으로 치지 않는다(받아 오기·화면 상태 그대로)."""
        view=self.refresh(mid)
        if view is None:return {'writable':False,'restoring':False,'offline':True}
        if (view.get('backup') or {}).get('seq',0)>self.local(mid).get('seq',0):return {'writable':False,'restoring':True}
        return {'writable':not view.get('lock') or view.get('mine'),'restoring':False}
    def claim(self,mid):
        """쓰기 직전. 비어 있으면 맡고, 남의 것이면 이유를 돌려준다."""
        view=self.refresh(mid)
        if view and view.get('mine'):return None
        if self.busy.get(mid,{}).get('state')=='restoring':return '서버에 저장된 작업을 받아오는 중입니다. 잠시 후 다시 시도하세요.'
        status,data=self.lock_action(mid,'acquire')
        if status==200:return None
        holder=((data.get('sync') or {}).get('lock') or {}) if isinstance(data,dict) else {}
        if holder:return f"{holder.get('person')}({holder.get('label')}) 님이 이 경기를 작업 중입니다. 위쪽 [넘겨받기]로 이어받을 수 있습니다."
        return (data or {}).get('detail') or '작업 잠금을 받지 못했습니다.'
    # ── 백업·받기 ──
    def start(self,mid,state,fn,*args):
        with self.lock:
            if self.busy.get(mid,{}).get('state') in ('restoring','saving'):return False
            self.busy[mid]={'state':state,'done':0,'total':0}
        def run():
            try:fn(mid,*args);self.errors.pop(mid,None)
            except Exception as exc:self.errors[mid]=str(exc)[:200] or '서버 저장에 실패했습니다.';self.failed[mid]=time.monotonic()
            finally:
                with self.lock:self.busy.pop(mid,None)
        threading.Thread(target=run,daemon=True,name=f'workbench-sync-{state}').start();return True
    def _progress(self,mid,done,total):
        with self.lock:
            if mid in self.busy:self.busy[mid].update(done=done,total=total)
        if self.progress_file and (done in (0,total) or time.monotonic()-self.reported>=1):
            self.reported=time.monotonic()
            try:_atomic_json(self.dir/f'{mid}.progress.json',{'done':done,'total':total})
            except OSError:pass
    def backup(self,mid,release=False):
        scope=Scope(self.root,mid)
        if not scope.rows:raise RuntimeError('이 노트북에 이 경기의 작업이 없습니다.')
        # 올리는 사이에 같은 파일이 다시 저장되면 지문이 달라 서버가 받지 않는다. 바뀐 내용을 다시 읽어 이어서 올린다.
        for _ in range(BACKUP_TRIES):
            marker=scope.marker();files=self._hashes(mid,scope.files())
            status,data=self.fpc.call(f'/api/courtside-agent/workbench/matches/{mid}/blobs/missing',None,
                                      json.dumps({'shas':[v[0] for v in files.values()]}).encode())
            if status!=200:raise RuntimeError(data.get('detail') or '서버 저장에 실패했습니다.')
            missing=set(data.get('missing') or []);todo=[(rel,v) for rel,v in files.items() if v[0] in missing]
            todo=list({v[0]:(rel,v) for rel,v in todo}.values())
            total=sum(v[1] for _,v in todo);done=0;changed=False
            for rel,(digest,size) in todo:
                try:
                    status,data=self.fpc.put_file(f'/api/courtside-agent/workbench/matches/{mid}/blobs/{digest}',self.root/rel)
                    if status!=200 and hashlib.sha256((self.root/rel).read_bytes()).hexdigest()!=digest:changed=True
                except FileNotFoundError:changed=True
                if changed:break
                if status!=200:
                    raise RuntimeError(data.get('detail') or '파일을 올리지 못했습니다.')
                done+=size;self._progress(mid,done,total)
            if not changed:break
            scope=Scope(self.root,mid)
        else:raise RuntimeError('저장하는 동안 작업이 계속 바뀌었습니다. 잠시 뒤 다시 하세요.')
        body={'baseSeq':self.local(mid).get('seq',0),'base':self.base,'files':files,'library':scope.rows}
        status,data=self.fpc.call(f'/api/courtside-agent/workbench/matches/{mid}/backup',None,json.dumps(body,ensure_ascii=False).encode())
        self._remember(mid,data)
        if status!=200:raise RuntimeError(data.get('detail') or '서버 저장에 실패했습니다.')
        self._save_local(mid,seq=data['backup']['seq'],marker=marker,savedAt=data['backup']['at'],kept=None)
        if release:
            status,data=self.lock_action(mid,'release')
            if status!=200:raise RuntimeError(data.get('detail') or '넘기지 못했습니다.')
    def restore(self,mid):
        status,manifest=self.fpc.call(f'/api/courtside-agent/workbench/matches/{mid}/backup')
        if status!=200:raise RuntimeError(manifest.get('detail') or '서버에 저장된 작업을 받지 못했습니다.')
        files=manifest.get('files') or {};old=manifest.get('base') or ''
        current=self._hashes(mid,[rel for rel in files if (self.root/rel).is_file()])
        todo={rel:v for rel,v in files.items() if current.get(rel,[None])[0]!=v[0]}
        self._keep_unsaved(mid,manifest.get('seq',0))
        total=sum(v[1] for v in todo.values());done=[0];known={};guard=threading.Lock();self._progress(mid,0,total)
        def fetch(rel,digest,size):
            target=(self.root/rel).resolve()
            if not target.is_relative_to(self.root) or not any(rel.startswith(d+'/') for d in (
                    'outputs/kbl-cases','outputs/kbl-intake','outputs/kbl-pose-frames','output/pdf/versions','outputs/kbl-wide-preparation')):
                raise RuntimeError('받을 수 없는 경로가 있습니다.')
            target.parent.mkdir(parents=True,exist_ok=True)
            fd,tmp=tempfile.mkstemp(prefix=target.name+'.',suffix='.part',dir=target.parent);os.close(fd)
            try:
                linked=size>LINK_BYTES and rel.endswith('.mp4') and hasattr(self.fpc,'link') and self.fpc.link(digest,size,tmp)
                if not linked:
                    status,data=self.fpc.get_file(f'/api/courtside-agent/workbench/matches/{mid}/blobs/{digest}',tmp,digest)
                    if status!=200:raise RuntimeError(data.get('detail') or '파일을 받지 못했습니다.')
                if rel.endswith('.json') and old and old!=self.base:
                    value=_json(tmp);changed=None
                    if value is not None:
                        changed=rewrite_paths(value,old,self.base)
                        changed=rewrite_paths(changed,str(Path(old).parent),str(self.root.parent))
                    if value is not None and changed!=value:
                        raw=json.dumps(changed,ensure_ascii=False,separators=(',',':')).encode()
                        with open(tmp,'wb') as f:f.write(raw)
                        digest=hashlib.sha256(raw).hexdigest()
                os.replace(tmp,target);info=target.stat()
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
            with guard:
                known[rel]=[info.st_size,info.st_mtime_ns,digest];done[0]+=size;self._progress(mid,done[0],total)
        with ThreadPoolExecutor(max_workers=getattr(self.fpc,'parallel',1),thread_name_prefix='workbench-restore') as pool:
            jobs=[pool.submit(fetch,rel,digest,size) for rel,(digest,size) in todo.items()]
            try:
                for job in as_completed(jobs):job.result()
            except BaseException:
                for job in jobs:job.cancel()
                raise
        # 방금 받으며 확인한 지문은 다시 읽지 않는다(읽으면 받는 시간이 두 배가 된다).
        _atomic_json(self.dir/f'{mid}.hashes.json',{**(_json(self.dir/f'{mid}.hashes.json') or {}),**known})
        # 서버 판에 없는 이 경기 파일(옛 작업)은 지운다 — 같은 폴더 안에서만.
        tops={'/'.join(rel.split('/')[:3]) if not rel.startswith('output/pdf') else '/'.join(rel.split('/')[:4]) for rel in files}
        for top in tops:
            base=self.root/top
            for folder,_,names in os.walk(base):
                for name in names:
                    rel=(Path(folder)/name).relative_to(self.root).as_posix()
                    if rel not in files and not name.endswith(SKIP_SUFFIX) and not name.startswith('.'):
                        (Path(folder)/name).unlink(missing_ok=True)
        self.merge_library(manifest.get('library') or [])
        self.register(Scope(self.root,mid).cases)
        self._hashes(mid,list(files))
        # restores: FHL 이 받아 오기가 끝난 것을 알고 화면을 다시 여는 표시(빨리 끝나도 놓치지 않게).
        self._save_local(mid,seq=manifest.get('seq',0),marker=Scope(self.root,mid).marker(),savedAt=manifest.get('at'),
                         restores=self.local(mid).get('restores',0)+1)
    def _keep_unsaved(self,mid,seq):
        """받아 오면 이 폴더의 작업이 서버 판으로 바뀐다. 아직 저장하지 않은 작업이 있으면 먼저 사본으로 남긴다(최근 5개)."""
        scope=Scope(self.root,mid);local=self.local(mid)
        if not scope.rows or scope.marker()==local.get('marker'):return
        if (local.get('kept') or {}).get('seq')==seq:return      # 받다가 끊겨 다시 시도 — 첫 사본이 진짜다
        rels=[rel for rel in scope.files() if (self.root/rel).is_file()]
        if not rels:return
        home=self.dir/'unsaved'/mid;dest=home/time.strftime('%Y%m%d-%H%M%S')
        for rel in rels:
            source=self.root/rel;copy=dest/rel;copy.parent.mkdir(parents=True,exist_ok=True)
            if source.stat().st_size>5*1024**2 and not copy.exists():
                try:os.link(source,copy);continue      # 영상은 바뀌지 않고 통째로 갈아 끼워진다
                except OSError:pass
            shutil.copy2(source,copy)
        _atomic_json(dest/'library.json',{'matches':scope.rows})
        for old in sorted(p for p in home.iterdir() if p.is_dir())[:-5]:shutil.rmtree(old,ignore_errors=True)
        self._save_local(mid,kept={'seq':seq,'at':dest.name,'files':len(rels),'folder':str(dest)})
    def _register(self,cases):
        """작업대는 판독 목록을 시작할 때 읽어 둔다 — 받아 온 판독을 바로 쓸 수 있게 알려 준다."""
        import case_store
        for case in cases:
            folder=self.root/'outputs/kbl-cases'/case
            if (folder/'case.json').is_file():case_store.CASES[case]=folder
    def _merge_library(self,rows):
        import match_library
        from job_store import lease
        with match_library.LOCK,lease(match_library.STORE.with_suffix('.lock')) as acquired:
            if not acquired:raise RuntimeError('경기 목록을 저장 중입니다. 잠시 후 다시 시도하세요.')
            data=match_library.read();by={r.get('id'):i for i,r in enumerate(data['matches'])}
            for row in rows:
                if not isinstance(row,dict) or not isinstance(row.get('id'),str):continue
                if row['id'] in by:data['matches'][by[row['id']]]=merge_row(data['matches'][by[row['id']]],row)
                else:data['matches'].append(row)
            match_library.write(data)
    # ── 뒤에서: 내 잠금 경기는 단계가 바뀌면 저장, 1분마다 살아 있음 ──
    def tick(self):
        for mid,(_,view) in list(self.server.items()):
            if not view.get('mine') or mid in self.busy:continue
            if time.monotonic()-self.beats.get(mid,0)>=HEARTBEAT_SECONDS:
                self.beats[mid]=time.monotonic();self.lock_action(mid,'heartbeat')
                if not (self.server.get(mid) or (0,{}))[1].get('mine'):continue
            scope=Scope(self.root,mid)
            if not scope.rows:continue
            marker=scope.marker()
            # 바뀐 뒤 한 번(10초) 조용하면 저장 — 검출처럼 계속 쓰는 동안에는 기다린다.
            if marker!=self.local(mid).get('marker') and marker==self.seen.get(mid):self.start(mid,'saving',self.backup)
            self.seen[mid]=marker
    def loop(self):
        while True:
            time.sleep(CHECK_SECONDS)
            try:self.tick()
            except Exception:pass
    # ── FHL 이 보는 상태·버튼 ──
    def state(self,mid=None):
        """mid 를 주면 그 경기의 상태(두 경기를 같이 돌릴 때 서로 섞이지 않게), 없으면 마지막에 연 경기."""
        mid=mid or self.current
        if not mid:return {'matchId':None}
        view=self.refresh(mid) or {}
        busy=dict(self.busy.get(mid) or {})
        return {'matchId':mid,'lock':view.get('lock'),'mine':bool(view.get('mine')),'backup':view.get('backup'),
                'local':self.local(mid),'busy':busy or None,'error':self.errors.get(mid),'offline':not view,
                'pending':bool(Scope(self.root,mid).rows) and Scope(self.root,mid).marker()!=self.local(mid).get('marker')}
    def takeover(self,mid):
        status,data=self.lock_action(mid,'takeover')
        if status!=200:return status,data
        view=self.refresh(mid,force=True) or {}
        if (view.get('backup') or {}).get('seq',0)>self.local(mid).get('seq',0):self.start(mid,'restoring',self.restore)
        return 200,self.state(mid)
    def handover(self,mid):
        view=self.refresh(mid,force=True) or {}
        if not view.get('mine'):return 409,{'detail':'이 노트북이 맡은 경기가 아닙니다.'}
        if not self.start(mid,'saving',self.backup,True):return 409,{'detail':'서버 저장 중입니다. 끝난 뒤 다시 누르세요.'}
        return 200,self.state(mid)
