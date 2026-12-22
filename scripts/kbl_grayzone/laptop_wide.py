"""노트북 작업대의 광각 조각 받기 (FHL 코트사이드, 2026-12-22).

광각 녹화는 30초 조각으로 S3 에 있다(경기당 300개 안팎, 조각당 7MB). 노트북은 전부 받지 않고
- 자동: 경기를 열면 판독마다 기록 시각으로 계산한 자리 주변 7개와, 이미 저장한 광각 짝의 조각을 뒤에서 받는다.
- 직접: 목록에는 경기의 모든 조각이 나온다. 아직 안 받은 조각을 고르면 그 자리에서 받는다.
받은 파일은 웹 작업대와 같은 자리·같은 이름(kbl-fpc-relay/<경기>/<접수>/<녹화>/<조각>-<sha256>.mp4)에 두어
프레임 짝·분석·리포트 코드가 웹과 똑같이 쓴다. 서버 백업에는 넣지 않는다(필요하면 다시 받는다).

위치 계산: 장면 시각 = 기록 작성 시각 − 판독 소요 시간. 그 시각 뒤에 처음 저장된 조각을 기준으로 앞 5·뒤 1.
실측(2026-12-07·12-18 두 경기, 판독 15건) 실제 조각은 모두 기준보다 1~4개 앞이었다. 찾을 자리를 좁힐 뿐
같은 순간이라고 주장하지 않는다 — 프레임은 사람이 확인한다.
"""
import hashlib,json,os,re,tempfile,threading,time,urllib.error,urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import storage_policy
from wide_search import timestamp
from workbench_sync import Scope,_atomic_json,_json

PART=re.compile(r'^take-[0-9]{5,}-part-[0-9]{6,}\.mp4$')
SESSION=re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
STORED=re.compile(r'^(take-[0-9]{5,}-part-[0-9]{6,})-([a-f0-9]{64})\.mp4$')
BEFORE,AFTER=5,1        # 자동으로 받는 범위
LIKELY=range(-4,0)      # 실제로 나온 범위 — 화면이 처음 여는 후보
LIST_TTL=60             # 녹화 중에는 조각이 계속 늘어난다
ENDED_TTL=600           # 끝난 녹화는 자주 물어보지 않는다
ASKED_TTL=10            # 사람이 목록을 열거나 새로고침할 때
RETRY_SECONDS=20
OUTSIDE_SECONDS=600     # 녹화 앞뒤로 이만큼 벗어난 기록은 이 녹화의 장면이 아니다
MAX_PART_BYTES=2*1024**3
RESERVE=2*1024**3
WORKERS=3
CHANGED='저장해 둔 광각 원본과 지금 녹화가 다릅니다. 해당 판독의 광각을 다시 확인하세요.'


class WideError(Exception):
    def __init__(self,message,status=503):super().__init__(message);self.status=status


def base_index(event,parts):
    """장면 시각 뒤에 처음 저장된 조각의 자리. 이 녹화에 없는 시각이면 None."""
    recorded=timestamp(event.get('recordedAt'))
    if not recorded:return None
    try:scene=recorded.timestamp()-max(0.,float(event.get('reviewDurationSeconds') or 0))
    except (TypeError,ValueError):return None
    saved=[(n,t.timestamp()) for n,t in ((n,timestamp(p.get('saved_at'))) for n,p in enumerate(parts)) if t]
    if not saved or not saved[0][1]-OUTSIDE_SECONDS<=scene<=saved[-1][1]+OUTSIDE_SECONDS:return None
    return next((n for n,t in saved if t>=scene),saved[-1][0]+1)   # 아직 저장 전이면 다음 자리


def nearby(event,recordings):
    """[(녹화, 조각 이름, 기준에서 몇 개 앞뒤)] — 받을 순서대로(가능성 높은 자리 먼저)."""
    out=[]
    for row in recordings:
        parts=row['parts'];i=base_index(event,parts)
        if i is None:continue
        out+=[(row['id'],parts[n]['sourcePartName'],n-i) for n in range(max(0,i-BEFORE),min(len(parts),i+AFTER+1))]
    return sorted(out,key=lambda v:v[2] not in LIKELY)


class Wide:
    """서버 목록·주소는 fpc(laptop_front.Fpc) 로, 파일은 S3 에서 바로 받는다. 받기 주소는 기록·화면에 남기지 않는다."""
    def __init__(self,fpc,root):
        self.fpc=fpc;self.root=Path(root);self.store=self.root/'outputs/kbl-fpc-relay'
        self.lock=threading.RLock();self.lists={};self.locks={};self.jobs={};self.tried={};self.changed={}
        for left in self.store.glob('*/*/*/.*.part'):left.unlink(missing_ok=True)   # 받다가 꺼진 조각
    # ── 목록 ──
    def recordings(self,mid,asked=False):
        hit=self.lists.get(mid)
        if hit:
            ended=hit[1] and all(r.get('stopped_at') for r in hit[1])
            if time.monotonic()-hit[0]<(ASKED_TTL if asked else ENDED_TTL if ended else LIST_TTL):return hit[1]
        status,data=self.fpc.call(f'/api/courtside-agent/workbench/matches/{mid}/recording-parts')
        if status==404 and data.get('detail')=='Not Found':raise WideError('서버에 광각 받기 기능이 아직 없습니다.')
        if status!=200:raise WideError(data.get('detail') or '광각 녹화 목록을 받지 못했습니다.',status)
        rows=[]
        for row in data.get('recordings') or []:
            if not isinstance(row,dict) or not SESSION.fullmatch(str(row.get('id'))):continue
            parts=[p for p in row.get('parts') or [] if isinstance(p,dict) and PART.fullmatch(str(p.get('sourcePartName')))]
            rows.append({**row,'parts':parts})
        self.lists[mid]=(time.monotonic(),rows)
        # FHL 의 판독 위치 계산이 읽는 녹화 기록(파일 이름·시각만).
        _atomic_json(self.store/mid/'recordings.json',{'matchId':mid,'recordings':[{
            'session_id':r['id'],'created_at':r.get('created_at'),'stopped_at':r.get('stopped_at'),'interruptions':r.get('interruptions'),
            'parts':[{'saved_at':p.get('saved_at'),'duration':p.get('duration')} for p in r['parts']]} for r in rows]})
        return rows
    def part(self,mid,sid,number):
        row=next((r for r in self.recordings(mid) if r['id']==sid),None)
        return next((p['sourcePartName'] for p in row['parts'] if p.get('number')==number),None) if row else None
    # ── 파일 하나 ──
    def saved(self,mid,intake,sid,name,digest=None):
        """이미 받은 파일 (경로, sha256). 이름의 sha256 은 받을 때 확인한 값이다."""
        folder=self.store/mid/intake/sid
        for path in sorted(folder.glob(name[:-4]+'-*.mp4')) if folder.is_dir() else ():
            m=STORED.fullmatch(path.name)
            if m and m[1]==name[:-4] and digest in (None,m[2]) and path.is_file() and not path.is_symlink() and path.stat().st_size>0:return path,m[2]
        return None
    def link(self,mid,sid,name):
        status,data=self.fpc.call(f'/api/courtside-agent/workbench/matches/{mid}/recording-sessions/{sid}/parts/{name}/link',None,b'{}')
        if status!=200:raise WideError(data.get('detail') or '광각 조각을 받지 못했습니다.',status)
        url=str(data.get('url') or '');parsed=urlsplit(url);size=data.get('bytes')
        if not (parsed.scheme=='https' or parsed.scheme=='http' and parsed.hostname=='127.0.0.1') or type(size) is not int or not 0<size<=MAX_PART_BYTES:
            raise WideError('광각 조각의 받기 주소를 확인할 수 없습니다.')
        return url,size
    def fetch(self,mid,intake,sid,name,digest=None):
        if not SESSION.fullmatch(sid) or not PART.fullmatch(name):raise WideError('광각 조각을 확인하세요.',400)
        with self.lock:guard=self.locks.setdefault((mid,sid,name),threading.Lock())
        with guard:
            hit=self.saved(mid,intake,sid,name,digest)
            if hit:return hit
            folder=self.store/mid/intake/sid;folder.mkdir(parents=True,exist_ok=True)
            # 같은 경기의 다른 접수가 받아 둔 것이면 다시 받지 않는다.
            for other in (p.name for p in (self.store/mid).iterdir() if p.is_dir() and p.name!=intake):
                hit=self.saved(mid,other,sid,name,digest)
                if hit:
                    target=folder/hit[0].name
                    try:os.link(hit[0],target);return target,hit[1]
                    except OSError:break
            url,size=self.link(mid,sid,name)
            if storage_policy.free_bytes(self.store)<size+RESERVE:raise WideError('저장 공간이 부족해 광각 조각을 받지 못했습니다.',507)
            fd,tmp=tempfile.mkstemp(prefix='.'+name+'.',suffix='.part',dir=folder)
            try:
                h=hashlib.sha256();got=0
                try:
                    # 서버 토큰은 보내지 않는다 — 주소 자체가 짧은 허가다.
                    with os.fdopen(fd,'wb') as out,urllib.request.urlopen(url,timeout=60) as response:
                        while chunk:=response.read(1<<20):
                            got+=len(chunk)
                            if got>size:break
                            h.update(chunk);out.write(chunk)
                except (urllib.error.URLError,OSError,ValueError):raise WideError('광각 조각을 받는 중 연결이 끊겼습니다. 인터넷 연결을 확인하세요.') from None
                if got!=size:raise WideError('광각 조각이 다 받아지지 않았습니다. 다시 시도하세요.')
                target=folder/f'{name[:-4]}-{h.hexdigest()}.mp4';os.replace(tmp,target)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
            if digest and h.hexdigest()!=digest:
                self.changed[(mid,intake,sid,name,digest)]=True   # 다시 받아도 같다
                raise WideError(CHANGED,410)
            return target,h.hexdigest()
    # ── 자동 받기 ──
    def plan(self,mid):
        rows=self.recordings(mid);todo={}
        known={(r['id'],p['sourcePartName']) for r in rows for p in r['parts']}
        for intake in Scope(self.root,mid).intakes:
            data=_json(self.root/'outputs/kbl-intake'/intake/'intake.json') or {};near={}
            for event in data.get('events') or []:
                if not isinstance(event,dict):continue
                pair=(event.get('selection') or {}).get('widePair') or {};origin=pair.get('relayOrigin') or {}
                key=(origin.get('sessionId'),origin.get('partName'))
                if key in known:todo[(intake,*key,pair.get('sourceSha256'))]=0      # 저장한 짝이 먼저
                found=nearby(event,rows)
                if found:near[str(event.get('id'))]=[{'sessionId':s,'partName':n,'offset':o} for s,n,o in found if o in LIKELY]
                for s,n,o in found:todo.setdefault((intake,s,n,None),1 if o in LIKELY else 2)
            path=self.store/mid/intake/'nearby.json'
            if near and near!=_json(path):_atomic_json(path,near)
        paired={k[:3] for k in todo if k[3]}      # 저장한 짝은 sha256 까지 확인하는 쪽만
        return [k for k,_ in sorted(todo.items(),key=lambda v:v[1]) if k[3] or k[:3] not in paired]
    def start(self,mid):
        """경기를 열 때와 열어 둔 동안 자주 불린다. 이미 받는 중이거나 방금 확인했으면 아무것도 하지 않는다."""
        with self.lock:
            if self.jobs.get(mid,{}).get('state')=='running' or time.monotonic()-self.tried.get(mid,-RETRY_SECONDS)<RETRY_SECONDS:return False
            self.tried[mid]=time.monotonic();self.jobs[mid]={**self.jobs.get(mid,{'done':0,'total':0}),'state':'running'}
        threading.Thread(target=self._run,args=(mid,),daemon=True,name='laptop-wide').start();return True
    def _run(self,mid):
        error=None;done=total=0
        try:
            todo=self.plan(mid);total=len(todo)
            left=[k for k in todo if not self.saved(mid,*k)];done=total-len(left)
            if any((mid,*k) in self.changed for k in left):error=CHANGED
            left=[k for k in left if (mid,*k) not in self.changed]
            with self.lock:self.jobs[mid]={'state':'running','done':done,'total':total}
            stop=threading.Event()
            def one(key):
                nonlocal done
                if stop.is_set():return
                try:self.fetch(mid,*key)
                except WideError as exc:
                    # 원본이 바뀐 조각 하나 때문에 나머지를 멈추지 않는다. 연결·권한·공간 문제는 멈춘다.
                    if exc.status!=410:stop.set()
                    raise
                with self.lock:done+=1;self.jobs[mid].update(done=done)
            with ThreadPoolExecutor(max_workers=WORKERS,thread_name_prefix='laptop-wide-part') as pool:
                for future in [pool.submit(one,k) for k in left]:
                    try:future.result()
                    except WideError as exc:error=error or str(exc)
        except WideError as exc:error=str(exc)
        except Exception:error='광각 조각을 받지 못했습니다. 잠시 후 다시 시도합니다.'
        with self.lock:
            self.jobs[mid]={'state':'failed' if error else 'done' if total else 'none','done':done,'total':total,**({'error':error} if error else {})}
            self.tried[mid]=time.monotonic()
    def state(self,mid):
        with self.lock:return dict(self.jobs[mid]) if mid in self.jobs else None
