"""노트북(FHL) 작업대 앞단 — 운영 FPC 와 같은 주소 구조를 노트북 한 곳에서 (2026-12-14).

운영에서 작업대 화면은 FPC 웹에 있고, 같은 주소의 FPC API 가 두 가지를 섞어 준다.
  · 경기 목록·경기 정보·권한·최근 활동 — FPC DB
  · 판독 작업(접수·장면·검출·자세·편집·리포트) — 코트사이드 작업자(serve.py)로 중계(courtside_bridge)
노트북에서는 이 앞단이 FHL 탭이 여는 주소 하나를 맡는다.
  · FPC DB 에 있는 것은 노트북 토큰으로 서버의 읽기 전용 주소(/api/courtside-agent/fpc/**)에서 받는다.
  · 판독 작업은 이 노트북의 serve.py(같은 프로세스, 내부 포트)로 보낸다. 중계 경로·주소 바꿔 쓰기는
    courtside_bridge 와 같다 → 화면 코드는 한 줄도 다르지 않다.
쓰기(접수·작업 저장)는 서버가 준 canEdit 로만 허용한다. 서버 토큰은 이 프로세스 밖으로 나가지 않는다.
광각 녹화는 laptop_wide — 판독 주변 조각은 경기를 열면 뒤에서 받고, 나머지는 목록에서 고를 때 받는다.
단계별 서버 백업·이어받기·경기 잠금은 workbench_sync — 경기를 열 때 서버 판이 더 새로우면 먼저 받아 오고,
쓰기는 서버 잠금을 가진 노트북만(비어 있으면 처음 쓸 때 맡는다). FHL 은 /api/laptop/* 로 상태와 버튼을 쓴다.
"""
import argparse,hashlib,http.client,json,os,re,threading,time,urllib.error,urllib.request
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path,PurePosixPath
from urllib.parse import parse_qsl,unquote,urlencode,urlsplit

import laptop_wide
import serve
import workbench_sync
ROOT=serve.ROOT
UUID=re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
ID=re.compile(r'^[a-z0-9-]+$');JOB=re.compile(r'^[a-f0-9]{24}$')
# courtside_bridge.URL_PREFIXES 와 같아야 한다(test_laptop_front 가 대조).
URL_PREFIXES=('api/','case-assets/','case-reconstruction/','case-object-frame/','case-wide-assist/','case-overlays/','case-maps/','case-report/','case-review-package/','case-review-video/','case-pose-variant/','intake-assets/','pose-assets/','wide-source/','workflow.html','pose-review.html','reconstruction.html','report-review.html','match.html')
DATA_DIRS=tuple(p.rstrip('/') for p in URL_PREFIXES if p.endswith('/') and p!='api/')
PAGE_KEYS=('archived','q','limit','offset','compact')
MATCH_TTL=30
MATCH_OFFLINE_TTL=600
RESTORING='서버에 저장된 작업을 받아오는 중입니다. 끝나면 화면이 다시 열립니다.'


class Fpc:
    """서버 FPC 읽기 — 노트북 토큰. 401 은 화면이 로그인 페이지로 가지 않게 503 으로 바꾼다."""
    parallel=4   # 저장본을 받을 때 동시에 받는 파일 수
    def __init__(self,server,token):
        parsed=urlsplit(server or '')
        if not token or not (parsed.scheme=='https' or (parsed.scheme=='http' and parsed.hostname in ('127.0.0.1','localhost'))):
            raise ValueError('서버 주소와 노트북 토큰을 확인하세요.')
        self.base=server.rstrip('/');self.token=token;self.cache={};self.lock=threading.Lock()
    def call(self,path,params=None,body=None,retry=True):
        url=self.base+path+('?'+urlencode(params) if params else '')
        headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'}
        if body is not None:headers['Content-Type']='application/json'
        request=urllib.request.Request(url,data=body,headers=headers,method='POST' if body is not None else 'GET')
        try:
            with urllib.request.urlopen(request,timeout=20) as response:return response.status,json.loads(response.read())
        except urllib.error.HTTPError as e:
            return self._error(e)
        except (urllib.error.URLError,OSError,ValueError):
            if body is None and retry:
                time.sleep(.5);return self.call(path,params,retry=False)
            return 503,{'detail':'서버에 연결할 수 없습니다. 인터넷 연결을 확인하세요.','offline':True}
    @staticmethod
    def _error(e):
        try:detail=json.loads(e.read()).get('detail')
        except (ValueError,AttributeError):detail=None
        if e.code==401:return 503,{'detail':'FPC 연결이 끊겼습니다. FHL 코트사이드 설정에서 다시 로그인하세요.'}
        if isinstance(detail,dict):  # 잠금·백업 거절은 {message, sync}
            out={'detail':detail.get('message') if isinstance(detail.get('message'),str) else '서버 요청을 처리하지 못했습니다.'}
            if isinstance(detail.get('sync'),dict):out['sync']=detail['sync']
            return e.code,out
        return e.code,{'detail':detail if isinstance(detail,str) else '서버 요청을 처리하지 못했습니다.'}
    def put_file(self,path,file):
        """서버 백업에 파일 하나를 흘려 올린다."""
        size=os.path.getsize(file)
        with open(file,'rb') as body:
            request=urllib.request.Request(self.base+path,data=body,method='PUT',headers={
                'Authorization':'Bearer '+self.token,'Content-Type':'application/octet-stream','Content-Length':str(size)})
            try:
                with urllib.request.urlopen(request,timeout=600) as response:return response.status,json.loads(response.read())
            except urllib.error.HTTPError as e:return self._error(e)
            except (urllib.error.URLError,OSError,ValueError):return 503,{'detail':'서버에 연결할 수 없습니다. 인터넷 연결을 확인하세요.'}
    def get_file(self,path,dest,digest):
        """서버 백업에서 파일 하나를 받아 sha256 을 확인한다."""
        request=urllib.request.Request(self.base+path,headers={'Authorization':'Bearer '+self.token})
        try:
            with urllib.request.urlopen(request,timeout=600) as response,open(dest,'wb') as out:
                h=hashlib.sha256()
                for chunk in iter(lambda:response.read(1<<20),b''):h.update(chunk);out.write(chunk)
            if h.hexdigest()!=digest:return 502,{'detail':'받은 파일이 손상되었습니다. 다시 시도하세요.'}
            return 200,{}
        except urllib.error.HTTPError as e:return self._error(e)
        except (urllib.error.URLError,OSError,ValueError):return 503,{'detail':'서버에 연결할 수 없습니다. 인터넷 연결을 확인하세요.'}
    def match(self,mid,fresh=False):
        with self.lock:
            hit=self.cache.get(mid)
            if hit and not fresh and time.monotonic()-hit[0]<MATCH_TTL:return hit[1],hit[2]
        status,data=self.call(f'/api/courtside-agent/fpc/matches/{mid}')
        if status==200:
            with self.lock:self.cache[mid]=(time.monotonic(),status,data)
        elif not fresh and isinstance(data,dict) and data.get('offline') and hit and time.monotonic()-hit[0]<MATCH_OFFLINE_TTL:
            return hit[1],hit[2]   # 인터넷이 잠깐 끊겨도 보던 경기 화면은 이어서 쓴다.
        return status,data


def rewrite_url(value,prefix):
    return prefix+value if isinstance(value,str) and value.startswith('/') and value[1:].startswith(URL_PREFIXES) else value
def rewrite_json(value,prefix):
    if isinstance(value,dict):
        url_keys={'url','src','href','pdf','json','media','poster','download','image','map','fileUrl'}
        return {k:rewrite_url(v,prefix) if isinstance(v,str) and (k in url_keys or k.endswith('Url')) else rewrite_json(v,prefix) for k,v in value.items()}
    if isinstance(value,list):return [rewrite_json(v,prefix) for v in value]
    return value
def rewrite_text(text,prefix):
    choices='|'.join(re.escape(x) for x in URL_PREFIXES)
    return re.sub(r'([\"\'`])/(?=(?:'+choices+r'))',lambda m:m.group(1)+prefix+'/',text)


def read(relative):
    root=ROOT.resolve();target=(root/relative).resolve()
    if not target.is_relative_to(root):raise LookupError(relative)
    try:return json.loads(target.read_text())
    except (OSError,ValueError):raise LookupError(relative) from None

def library(mid):
    try:data=read('outputs/kbl-library/matches.json')
    except LookupError:return []
    out=[]
    for row in data.get('matches',[]) if isinstance(data,dict) else []:
        if not isinstance(row,dict) or row.get('fpcMatchId')!=mid or not ID.fullmatch(str(row.get('id',''))):continue
        ids=row.get('caseIds',[])
        if not isinstance(ids,list) or any(not isinstance(x,str) or not ID.fullmatch(x) for x in ids):continue
        for case in dict.fromkeys([*ids,row.get('caseId')]):
            if isinstance(case,str) and ID.fullmatch(case):out.append({**row,'caseId':case})
    return out

def case_scope(mid,case):
    rows=[r for r in library(mid) if r['caseId']==case] if ID.fullmatch(case) else []
    if len(rows)!=1:raise LookupError(case)
    data=read(f'outputs/kbl-cases/{case}/case.json');intake=data.get('intakeId')
    if data.get('id')!=case or data.get('fpcMatchId') not in (None,mid) or not isinstance(intake,str) or not JOB.fullmatch(intake):raise LookupError(case)
    record=read(f'outputs/kbl-intake/{intake}/intake.json')
    if record.get('linkedCaseId')!=case or record.get('libraryMatchId')!=rows[0]['id']:raise LookupError(case)
    return {'case':case,'intake':intake,'library':rows[0]['id'],'match':mid}

def intake_scope(mid,intake):
    if not JOB.fullmatch(intake):raise LookupError(intake)
    data=read(f'outputs/kbl-intake/{intake}/intake.json');lib=data.get('libraryMatchId')
    try:catalogue=read('outputs/kbl-library/matches.json').get('matches',[])
    except (LookupError,AttributeError):catalogue=[]
    if data.get('id')!=intake or not isinstance(lib,str) or len([r for r in catalogue if isinstance(r,dict) and r.get('id')==lib and r.get('fpcMatchId')==mid])!=1:raise LookupError(intake)
    case=data.get('linkedCaseId')
    if case:
        record=read(f'outputs/kbl-cases/{case}/case.json') if isinstance(case,str) and ID.fullmatch(case) else {}
        if record.get('id')!=case or record.get('intakeId')!=intake or record.get('fpcMatchId')!=mid:raise LookupError(intake)
    return {'case':case,'intake':intake,'library':lib,'match':mid}

def in_scope(scope,path,method,role):
    """courtside_bridge.in_scope 와 같은 규칙(기본 거부). 노트북 저장소만 본다."""
    if not path or '%' in path or '\\' in path or any(part in ('.','..','') for part in path.split('/')):return False
    if any(ord(ch)<32 for ch in path):return False
    parts=path.split('/');get=method in ('GET','HEAD')
    if get and (re.fullmatch(r'[a-zA-Z0-9_.-]+\.(html|mjs|css|js|svg)',path) or path=='assets/humans/mpfb-court-v1.json' or (parts[0] in ('assets','fonts','vendor') and PurePosixPath(path).suffix.lower() in ('.js','.mjs','.css','.svg','.png','.jpg','.woff','.woff2','.ttf','.otf'))):return True
    if path=='api/referees':return get
    if path=='api/gpu/status':return get and role=='SUPERADMIN'
    if path=='api/gpu/start':return False
    if parts[:2]==['api','cases'] and len(parts)>=3:return parts[2]==scope['case']
    if parts[:2]==['api','intake'] and len(parts)>=3:return parts[2]==scope['intake']
    if parts[:3]==['api','library','matches'] and len(parts)>=4:return parts[3]==scope['library'] and not (not get and 'fpc' in parts[4:])
    if parts[:2]==['api','matches'] and len(parts)>=4:return parts[2]==scope['library'] and parts[3]=='referees'
    if parts[0]=='case-report' and len(parts)==2:return get and parts[1] in (scope['case']+'.pdf',scope['case']+'.json')
    if parts[0] in DATA_DIRS and parts[0] not in ('intake-assets','pose-assets','wide-source') and len(parts)>=2:return get and parts[1]==scope['case']
    if parts[0]=='intake-assets' and len(parts)>=2:return get and parts[1]==scope['intake']
    if parts[0]=='wide-source' and len(parts)>=2:return get and parts[1]==scope['match']
    try:
        if parts[:2]==['api','report-jobs'] and len(parts)==3 and JOB.fullmatch(parts[2]):
            return get and read(f'outputs/kbl-report-jobs/{parts[2]}/status.json').get('caseId')==scope['case']
        if (parts[:2]==['api','pose-jobs'] and len(parts)==3 or parts[0]=='pose-assets' and len(parts)==3) and JOB.fullmatch(parts[-1] if parts[0]=='api' else parts[1]):
            job=parts[-1] if parts[0]=='api' else parts[1]
            return get and str(read(f'outputs/kbl-pose-frames/{job}/status.json').get('clipId','')).startswith(str(scope['case'])+'-review-')
    except (LookupError,AttributeError):return False
    return False


class Front(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    fpc:Fpc=None;inner:tuple=None;sync:workbench_sync.Sync=None;wide:laptop_wide.Wide=None
    def log_message(self,fmt,*args):
        if args and str(args[1])[:1] not in ('2','3'):super().log_message(fmt,*args)
    def reply(self,code,data,head=False):
        body=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
        self.send_response(code);self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','private, no-store')
        if self.command=='POST' and not self.consumed:
            # 읽지 않은 요청 본문이 다음 요청으로 섞이지 않게 연결을 닫는다.
            self.send_header('Connection','close');self.close_connection=True
        self.end_headers()
        if not head:self.wfile.write(body)
    def local_only(self):
        if self.headers.get('Host','').split(':')[0] not in ('127.0.0.1','localhost'):self.send_error(403);return False
        if self.command=='POST' and self.headers.get('Origin')!=f'http://{self.headers.get("Host")}':self.send_error(403);return False
        return True
    def do_HEAD(self):self.route(head=True)
    def do_GET(self):self.route()
    def do_POST(self):self.route()
    consumed=False
    def handle(self):
        # 브라우저가 쉬던 연결을 끊는 것은 정상 — 기록에 오류로 남기지 않는다.
        try:super().handle()
        except (ConnectionResetError,BrokenPipeError):pass
    def send_error(self,code,message=None,explain=None):
        if self.command=='POST' and not self.consumed:self.close_connection=True
        super().send_error(code,message,explain)
    def route(self,head=False):
        self.consumed=False
        try:
            if not self.local_only():return
            split=urlsplit(self.path);path=unquote(split.path);post=self.command=='POST'
            if path=='/':
                self.send_response(302);self.send_header('Location','/fpc-library.html');self.send_header('Content-Length','0');self.end_headers();return
            if path.startswith('/api/laptop/'):return self.laptop(path[len('/api/laptop/'):],split.query,head)
            if path=='/api/matches/page' and not post:
                params={k:v for k,v in parse_qsl(split.query) if k in PAGE_KEYS}
                return self.reply(*self.fpc.call('/api/courtside-agent/fpc/matches/page',params),head)
            m=re.fullmatch(r'/api/matches/([0-9a-f-]{36})',path)
            if m and UUID.fullmatch(m[1]) and not post:return self.reply(*self.fpc.match(m[1]),head)
            m=re.fullmatch(r'/api/courtside/matches/([0-9a-f-]{36})/(.+)',path)
            if m and UUID.fullmatch(m[1]):return self.courtside(m[1],m[2],split.query,head)
            m=re.fullmatch(r'/api/recordings/matches/([0-9a-f-]{36})/([0-9a-f-]{36})/files/(\d{1,6})',path)
            if m and UUID.fullmatch(m[1]) and UUID.fullmatch(m[2]) and not post:return self.preview(m[1],m[2],int(m[3])+1,head)
            if path.startswith('/api/'):return self.reply(404,{'detail':'노트북 작업대에는 없는 기능입니다.'},head)
            # 화면 파일 — 판독 자료(case-*·intake-assets 등)는 중계 경로로만.
            if post or path[1:].startswith(URL_PREFIXES):return self.send_error(404)
            return self.proxy(path+('?'+split.query if split.query else ''),None,head)
        except (BrokenPipeError,ConnectionResetError):return
    def access(self,mid):
        status,data=self.fpc.match(mid)
        if status!=200:return None,(status,data)
        info=dict(data.get('courtside') or {})
        # 경기 목록은 보이는 경기마다 상태를 묻는다 — 그때는 서버 저장본도 광각도 받지 않는다.
        listing=urlsplit(self.headers.get('Referer','')).path in ('/','/fpc-library.html')
        opened=self.sync.peek(mid) if listing else self.sync.open(mid)
        if opened.get('restoring'):
            return None,(503,{'detail':'서버에 저장된 작업을 받지 못했습니다: '+opened['error'] if opened.get('error') else RESTORING})
        info['canEdit']=bool(info.get('canEdit')) and bool(opened.get('writable'))
        if info['canEdit'] and not listing:self.wide.start(mid)  # 판독 주변 광각 조각(뒤에서, 이미 있으면 바로 끝)
        return info,None
    def preview(self,mid,sid,number,head):
        """아직 안 받은 조각 미리보기 — 웹처럼 짧은 S3 주소로 보낸다."""
        info,error=self.access(mid)
        if error:return self.reply(*error,head)
        if not info.get('canEdit'):return self.reply(403,{'detail':'이 경기를 지금 이 노트북에서 고칠 수 없습니다. 위쪽 안내를 확인하세요.'},head)
        try:
            name=self.wide.part(mid,sid,number)
            if not name:return self.reply(404,{'detail':'광각 조각을 찾을 수 없습니다.'},head)
            url,_=self.wide.link(mid,sid,name)
        except laptop_wide.WideError as exc:return self.reply(exc.status,{'detail':str(exc)},head)
        self.send_response(307);self.send_header('Location',url);self.send_header('Cache-Control','private, no-store')
        self.send_header('Content-Length','0');self.end_headers()
    def recording_parts(self,mid,head):
        info,error=self.access(mid)
        if error:return self.reply(*error,head)
        try:rows=self.wide.recordings(mid,asked=True)
        except laptop_wide.WideError as exc:return self.reply(exc.status,{'detail':str(exc)},head)
        return self.reply(200,{'recordings':rows},head)
    def prepare_part(self,mid,intake,sid,name):
        """화면에서 고른 조각 하나 받기 — 웹의 prepare 와 같은 답."""
        info,error=self.access(mid)
        if error:return self.reply(*error)
        if not info.get('canEdit'):return self.reply(403,{'detail':'이 경기를 지금 이 노트북에서 고칠 수 없습니다. 위쪽 안내를 확인하세요.'})
        try:
            intake_scope(mid,intake);path,digest=self.wide.fetch(mid,intake,sid,name)
        except (LookupError,AttributeError):return self.reply(404,{'detail':'자료를 찾을 수 없습니다.'})
        except laptop_wide.WideError as exc:return self.reply(exc.status,{'detail':str(exc)})
        return self.reply(200,{'status':'stored-unpaired','matchId':mid,'intakeId':intake,'sessionId':sid,'partName':name,'bytes':path.stat().st_size,'sha256':digest})
    def claim(self,mid):
        """쓰기 직전 경기 잠금. 남이 잡고 있으면 (409, 이유)."""
        reason=self.sync.claim(mid)
        return (409,{'detail':reason}) if reason else None
    def laptop(self,rest,query,head):
        """FHL 코트사이드 탭이 iframe 위에 보이는 한 줄(누가·언제부터·서버 저장)과 버튼."""
        post=self.command=='POST'
        # matchId 를 주면 그 경기 것만 본다. 안 주면 예전처럼 마지막에 연 경기.
        asked=dict(parse_qsl(query)).get('matchId')
        if asked is not None and not UUID.fullmatch(asked):return self.reply(400,{'detail':'경기 ID를 확인하세요.'},head)
        if rest=='state' and not post:
            state=self.sync.state(asked);mid=state.get('matchId')
            if mid and self.wide.state(mid):
                # 열어 둔 동안 새 판독·새로 저장된 조각(경기 중)과 끊겼던 받기를 이어서 한다. 열 때 권한을 확인한 경기만.
                if not (state.get('lock') and not state.get('mine')) and not state.get('offline') and not state.get('busy'):self.wide.start(mid)
                state['wide']=self.wide.state(mid)
            return self.reply(200,state,head)
        if rest in ('takeover','handover') and post:
            mid=asked or self.sync.current
            if not mid:return self.reply(409,{'detail':'먼저 경기를 여세요.'})
            status,data=self.fpc.match(mid)
            if status!=200 or not (data.get('courtside') or {}).get('canEdit'):return self.reply(403,{'detail':'이 경기의 작업 권한이 없습니다.'})
            return self.reply(*(self.sync.takeover(mid) if rest=='takeover' else self.sync.handover(mid)))
        return self.reply(404,{'detail':'자료를 찾을 수 없습니다.'},head)
    def courtside(self,mid,rest,query,head):
        post=self.command=='POST'
        if rest=='access' and not post:
            info,error=self.access(mid)
            if error:return self.reply(*error,head)
            return self.reply(200,{'matchId':mid,'canRead':True,'canEdit':bool(info.get('canEdit')),'canManageEditors':False,'workbenchReady':True},head)
        if rest=='presence' and not post:return self.reply(*self.fpc.call(f'/api/courtside-agent/fpc/matches/{mid}/presence'),head)
        if rest=='cases' and not post:
            info,error=self.access(mid)
            if error:return self.reply(*error,head)
            out=[]
            for row in library(mid):
                try:case_scope(mid,row['caseId'])
                except (LookupError,AttributeError):continue
                out.append({'id':row['caseId'],'home':row.get('home',''),'away':row.get('away',''),'date':row.get('date','')})
            return self.reply(200,{'cases':out},head)
        if rest=='intakes':return self.create_intake(mid) if post else self.list_intakes(mid,head)
        if rest=='recording-parts' and not post:return self.recording_parts(mid,head)
        m=re.fullmatch(r'intakes/([a-f0-9]{24})/recording-sessions/([0-9a-f-]{36})/parts/([a-z0-9.-]{1,80})/prepare',rest)
        if m and post:return self.prepare_part(mid,m[1],m[2],m[3])
        m=re.fullmatch(r'(cases|intakes)/([a-z0-9-]+)/bridge/(.*)',rest)
        if m:return self.bridge(mid,m[1],m[2],m[3],query,head)
        return self.reply(404,{'detail':'자료를 찾을 수 없습니다.'},head)
    def list_intakes(self,mid,head):
        info,error=self.access(mid)
        if error:return self.reply(*error,head)
        out=[]
        for path in (ROOT/'outputs/kbl-intake').glob('*/intake.json'):
            try:
                intake_scope(mid,path.parent.name);data=read(f'outputs/kbl-intake/{path.parent.name}/intake.json')
            except (LookupError,AttributeError):continue
            out.append({'id':path.parent.name,'status':data.get('status','unknown'),'receivedAt':data.get('receivedAt'),'caseId':data.get('linkedCaseId')})
        return self.reply(200,{'intakes':out},head)
    def create_intake(self,mid):
        info,error=self.access(mid)
        if error:return self.reply(*error)
        if not info.get('canEdit'):return self.reply(403,{'detail':'이 경기의 작업 권한이 없습니다.'})
        busy=self.claim(mid)
        if busy:return self.reply(*busy)
        if not info.get('home') or not info.get('away'):return self.reply(409,{'detail':'FPC 경기의 홈팀과 원정팀을 확인하세요.'})
        if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.reply(415,{'detail':'JSON 요청을 확인하세요.'})
        size=int(self.headers.get('Content-Length') or 0)
        if not 0<size<=512000:return self.reply(413,{'detail':'접수 요청이 너무 큽니다.'})
        raw=self.rfile.read(size);self.consumed=True
        try:data=json.loads(raw)
        except (ValueError,UnicodeDecodeError):return self.reply(400,{'detail':'접수 요청을 확인하세요.'})
        if not isinstance(data,dict) or set(data)-{'csvText','media','candidateMode','referees','confirmUnverifiedDate'}:return self.reply(400,{'detail':'접수 요청을 확인하세요.'})
        if info.get('date') is None and data.get('confirmUnverifiedDate') is not True:
            return self.reply(409,{'detail':'FPC 경기일을 확인할 수 없습니다. CSV 경기일을 직접 확인해 주세요.'})
        body={k:v for k,v in data.items() if k!='confirmUnverifiedDate'}
        body.update(fpcMatchId=mid,home=info['home'],away=info['away'],expectedDate=info.get('date'))
        status,result=self.inner_json('POST','/api/internal/fpc-intakes',body)
        if status!=200:return self.reply(status,{'detail':result.get('error','접수 자료를 확인하세요.') if isinstance(result,dict) else '접수 자료를 확인하세요.'})
        intake=result.get('id') if isinstance(result,dict) else None
        if not isinstance(intake,str) or not JOB.fullmatch(intake):return self.reply(502,{'detail':'접수 결과를 확인할 수 없습니다.'})
        return self.reply(200,{'id':intake,'url':f'/api/courtside/matches/{mid}/intakes/{intake}/bridge/workflow.html?intake={intake}'})
    def inner_json(self,method,path,body):
        host=f'127.0.0.1:{self.inner[1]}';conn=http.client.HTTPConnection('127.0.0.1',self.inner[1],timeout=120)
        try:
            raw=json.dumps(body).encode()
            conn.request(method,path,body=raw,headers={'Host':host,'Origin':'http://'+host,'Content-Type':'application/json','Content-Length':str(len(raw))})
            response=conn.getresponse();data=response.read()
            try:return response.status,json.loads(data)
            except ValueError:return 502,{'error':'작업 서버 응답을 확인할 수 없습니다.'}
        finally:conn.close()
    def bridge(self,mid,kind,ident,path,query,head):
        post=self.command=='POST'
        info,error=self.access(mid)
        if error:return self.reply(*error,head)
        try:scope=case_scope(mid,ident) if kind=='cases' else intake_scope(mid,ident)
        except (LookupError,AttributeError):return self.reply(404,{'detail':'자료를 찾을 수 없습니다.'},head)
        if not in_scope(scope,path,self.command,info.get('role')):return self.reply(404,{'detail':'자료를 찾을 수 없습니다.'},head)
        prefix=f'/api/courtside/matches/{mid}/{kind}/{ident}/bridge'
        activity=post and scope.get('case') and path==f"api/cases/{scope['case']}/work-sessions"
        if post and activity and not info.get('canEdit'):
            return self.reply(200,{'ok':True,'recorded':False})  # 보기만 하는 노트북의 활동 신호는 남기지 않는다
        if post and not info.get('canEdit'):return self.reply(403,{'detail':'이 경기를 지금 이 노트북에서 고칠 수 없습니다. 위쪽 안내를 확인하세요.'})
        if post and not activity:
            busy=self.claim(mid)
            if busy:return self.reply(*busy)
        return self.proxy('/'+path+('?'+query if query else ''),prefix,head,activity=mid if activity else None)
    def proxy(self,target,prefix,head,activity=None):
        """내부 serve.py 로. 본문은 흘려 보내고, 화면·JSON 만 중계 경로로 바꿔 쓴다(courtside_bridge 와 같음)."""
        host=f'127.0.0.1:{self.inner[1]}';post=self.command=='POST'
        headers={'Host':host}
        for key in ('Range','Content-Type','Content-Length'):
            if self.headers.get(key):headers[key]=self.headers[key]
        if post:headers['Origin']='http://'+host
        size=int(self.headers.get('Content-Length') or 0) if post else 0
        body=self.rfile.read(size) if activity and 0<size<=64000 else None
        if body is not None:self.consumed=True
        conn=http.client.HTTPConnection('127.0.0.1',self.inner[1],timeout=600)
        try:
            conn.putrequest(self.command,target,skip_host=True,skip_accept_encoding=True)
            for k,v in headers.items():conn.putheader(k,v)
            conn.endheaders()
            if post and body is not None:conn.send(body)
            elif post:
                left=size
                while left>0:
                    chunk=self.rfile.read(min(1<<20,left))
                    if not chunk:break
                    conn.send(chunk);left-=len(chunk)
                self.consumed=left==0
            response=conn.getresponse()
        except OSError:
            conn.close();return self.reply(503,{'detail':'노트북 작업대가 응답하지 않습니다. FHL 에서 작업대를 다시 켜 주세요.'},head)
        try:
            if activity and response.status==200:
                threading.Thread(target=self.fpc.call,args=(f'/api/courtside-agent/fpc/matches/{activity}/presence',None,body),daemon=True).start()
            ctype=response.getheader('Content-Type','')
            copy={k:v for k,v in response.getheaders() if k.lower() in ('content-range','accept-ranges','content-disposition','content-length','last-modified','etag')}
            if prefix and not head and ('json' in ctype or any(t in ctype for t in ('text/html','text/javascript','application/javascript','text/css'))):
                raw=response.read()
                try:raw=json.dumps(rewrite_json(json.loads(raw),prefix),ensure_ascii=False,separators=(',',':')).encode() if 'json' in ctype else rewrite_text(raw.decode('utf-8'),prefix).encode()
                except (ValueError,UnicodeDecodeError):return self.reply(502,{'detail':'작업 서버 응답을 확인할 수 없습니다.'})
                copy={k:v for k,v in copy.items() if k.lower()!='content-length'};copy['Content-Length']=str(len(raw))
                stream=None
            else:raw=None;stream=response
            self.send_response(response.status)
            if ctype:self.send_header('Content-Type',ctype)
            for k,v in copy.items():self.send_header(k,v)
            self.send_header('Cache-Control','private, no-store');self.send_header('X-Content-Type-Options','nosniff')
            if raw is None and not copy.get('Content-Length') and not any(k.lower()=='content-length' for k in copy):
                self.send_header('Connection','close');self.close_connection=True
            self.end_headers()
            if head:return
            if raw is not None:self.wfile.write(raw);return
            while True:
                chunk=stream.read(1<<16)
                if not chunk:break
                self.wfile.write(chunk)
        finally:conn.close()


def start_inner():
    server=ThreadingHTTPServer(('127.0.0.1',0),serve.Handler);server.daemon_threads=True
    threading.Thread(target=server.serve_forever,daemon=True,name='courtside-inner').start()
    return server

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--port',type=int,required=True);args=parser.parse_args()
    import cv2
    cv2.setNumThreads(1)
    import match_library
    match_library.initialize()
    Front.fpc=Fpc(os.environ.get('KBL_FPC_SERVER'),os.environ.get('KBL_FPC_TOKEN'))
    Front.sync=workbench_sync.Sync(Front.fpc,ROOT);Front.wide=laptop_wide.Wide(Front.fpc,ROOT)
    threading.Thread(target=Front.sync.loop,daemon=True,name='workbench-sync').start()
    inner=start_inner();Front.inner=inner.server_address
    os.environ['KBL_LOCAL_PORT']=str(inner.server_address[1])  # 자동 자세 보정 브라우저가 붙는 곳
    front=ThreadingHTTPServer(('127.0.0.1',args.port),Front);front.daemon_threads=True
    print(f'KBL laptop workbench: http://127.0.0.1:{args.port}',flush=True)
    front.serve_forever()

if __name__=='__main__':main()
