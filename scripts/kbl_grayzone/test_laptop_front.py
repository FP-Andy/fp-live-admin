"""노트북 작업대 앞단(laptop_front) — 서버 읽기·노트북 중계·권한."""
import hashlib,http.client,json,os,re,tempfile,threading,time,unittest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import laptop_front
import laptop_wide
import workbench_sync
from test_workbench_sync import SERVER as SYNC

MID='11111111-2222-4333-8444-555555555555'
CASE='g067-test';INTAKE='a'*24;SID='33333333-2222-4333-8444-555555555555'
REPO=Path(__file__).resolve().parents[2]


def serve(handler):
    server=ThreadingHTTPServer(('127.0.0.1',0),handler);server.daemon_threads=True
    threading.Thread(target=server.serve_forever,daemon=True).start();return server


def part(n):return f'take-00001-part-{n:06}.mp4'
def video(n):return b'video-%d'%n*100


class FakeS3(BaseHTTPRequestHandler):
    """받기 주소가 가리키는 곳 — 서버 토큰이 오면 안 된다."""
    got=[];cut=False
    def log_message(self,*a):pass
    def do_GET(self):
        n=int(re.search(r'part-(\d+)',self.path)[1]);raw=video(n);FakeS3.got.append((n,self.headers.get('Authorization')))
        self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers()
        self.wfile.write(raw[:10] if FakeS3.cut else raw)


class FakeFpc(BaseHTTPRequestHandler):
    calls=[];can_edit=True;unauthorized=False;parts=20;s3=None;old=False
    def log_message(self,*a):pass
    def do_GET(self):self.answer()
    def do_POST(self):self.answer()
    def do_PUT(self):self.answer()
    def answer(self):
        body=self.rfile.read(int(self.headers.get('Content-Length') or 0))
        FakeFpc.calls.append((self.command,self.path,self.headers.get('Authorization'),body))
        synced=None if self.path.endswith(('/recording-parts','/link')) else SYNC.answer(self.command,self.path,(self.headers.get('Authorization') or '').removeprefix('Bearer '),body)
        if FakeFpc.unauthorized:code,data=401,{'detail':'x'}
        elif synced:code,data=synced
        elif self.path.startswith('/api/courtside-agent/fpc/matches/page'):code,data=200,{'items':[{'id':MID}],'total':1}
        elif self.path==f'/api/courtside-agent/fpc/matches/{MID}':
            code,data=200,{'id':MID,'name':'시험홈 vs 시험원정','courtside':{'canEdit':FakeFpc.can_edit,'role':'STAFF','home':'시험홈','away':'시험원정','date':'2026-11-20'}}
        elif self.path==f'/api/courtside-agent/fpc/matches/{MID}/presence':code,data=200,{'people':[]}
        elif self.path.endswith('/recording-parts'):
            code,data=(404,{'detail':'Not Found'}) if FakeFpc.old else (200,{'recordings':[{'id':SID,'created_at':'2026-11-20T10:00:00+00:00','stopped_at':'2026-11-20T10:10:00+00:00','status':'saved','interruptions':0,'parts':[
                {'number':n+1,'duration':30.,'sourcePartName':part(n),'first_frame_received_at':None,'saved_at':f'2026-11-20T10:{(n+1)//2:02}:{(n+1)%2*30:02}+00:00','bytes':len(video(n))} for n in range(FakeFpc.parts)]}]})
        elif self.path.endswith('/link'):
            n=int(re.search(r'part-(\d+)',self.path)[1])
            code,data=(409,{'detail':{'message':'다른 노트북이 작업 중','sync':SYNC.view('x')}}) if SYNC.lock not in (None,'fpccsg_test') else (200,{'sessionId':SID,'partName':part(n),'bytes':len(video(n)),'url':FakeFpc.s3+'/'+part(n)+'?sig=SECRET','expiresInSeconds':600})
        else:code,data=404,{'detail':'없음'}
        raw=data if isinstance(data,bytes) else json.dumps(data).encode();self.send_response(code);self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)


class FakeInner(BaseHTTPRequestHandler):
    calls=[]
    def log_message(self,*a):pass
    def do_GET(self):self.answer()
    def do_POST(self):self.answer()
    def answer(self):
        body=self.rfile.read(int(self.headers.get('Content-Length') or 0))
        FakeInner.calls.append((self.command,self.path,self.headers.get('Host'),self.headers.get('Origin'),body))
        if self.path=='/api/internal/fpc-intakes':ctype,raw='application/json',json.dumps({'id':INTAKE}).encode()
        elif self.path.endswith('.html'):ctype,raw='text/html',b'<a href="/case-assets/x/a.jpg">x</a><script src="./x.mjs"></script>'
        else:ctype,raw='application/json',json.dumps({'ok':True,'url':f'/case-assets/{CASE}/a.jpg','other':'/elsewhere'}).encode()
        self.send_response(200);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)


class LaptopFrontTest(unittest.TestCase):
    def setUp(self):
        FakeFpc.calls.clear();FakeInner.calls.clear();FakeFpc.can_edit=True;FakeFpc.unauthorized=False;FakeFpc.old=False;FakeFpc.parts=20;FakeS3.got.clear();FakeS3.cut=False;SYNC.reset()
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        def put(rel,data):
            p=root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(data))
        put('outputs/kbl-library/matches.json',{'matches':[{'id':'lib-1','fpcMatchId':MID,'caseIds':[CASE],'home':'시험홈','away':'시험원정','date':'2026-11-20'}]})
        put(f'outputs/kbl-cases/{CASE}/case.json',{'id':CASE,'intakeId':INTAKE,'fpcMatchId':MID})
        put(f'outputs/kbl-intake/{INTAKE}/intake.json',{'id':INTAKE,'linkedCaseId':CASE,'libraryMatchId':'lib-1','status':'selected'})
        self.root=root;self.put=put;s3=serve(FakeS3);self.addCleanup(s3.shutdown);FakeFpc.s3=f'http://127.0.0.1:{s3.server_address[1]}'
        patch=mock.patch.object(laptop_front,'ROOT',root);patch.start();self.addCleanup(patch.stop)
        fpc=serve(FakeFpc);inner=serve(FakeInner);self.addCleanup(fpc.shutdown);self.addCleanup(inner.shutdown)
        laptop_front.Front.fpc=laptop_front.Fpc(f'http://127.0.0.1:{fpc.server_address[1]}','fpccsg_test')
        laptop_front.Front.inner=inner.server_address
        laptop_front.Front.sync=workbench_sync.Sync(laptop_front.Front.fpc,root,merge_library=lambda rows:None,register=lambda cases:None)
        self.wide=laptop_front.Front.wide=laptop_wide.Wide(laptop_front.Front.fpc,root)
        front=serve(laptop_front.Front);self.addCleanup(front.shutdown);self.port=front.server_address[1]

    def request(self,method,path,body=None,origin=True,ctype='application/json',page=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=10)
        headers={'Referer':f'http://127.0.0.1:{self.port}/{page}'} if page else {}
        if body is not None:headers['Content-Type']=ctype
        if origin and method=='POST':headers['Origin']=f'http://127.0.0.1:{self.port}'
        conn.request(method,path,body=body,headers=headers);r=conn.getresponse();raw=r.read();conn.close()
        try:return r.status,json.loads(raw)
        except ValueError:return r.status,raw

    def test_url_prefixes_match_fpc_bridge(self):
        source=(REPO/'apps/api/app/courtside_bridge.py').read_text()
        expected=eval(re.search(r'^URL_PREFIXES=(\(.*?\))$',source,re.M)[1])
        self.assertEqual(laptop_front.URL_PREFIXES,expected)

    def test_match_list_and_detail_come_from_server_with_token(self):
        status,data=self.request('GET','/api/matches/page?sport=FOOTBALL&limit=10&offset=0&compact=true')
        self.assertEqual((status,data['total']),(200,1))
        method,path,auth,_=FakeFpc.calls[-1]
        self.assertEqual(auth,'Bearer fpccsg_test');self.assertNotIn('sport',path);self.assertIn('limit=10',path)
        status,access=self.request('GET',f'/api/courtside/matches/{MID}/access')
        self.assertEqual((status,access['canEdit'],access['canManageEditors']),(200,True,False))
        self.assertEqual(self.request('GET',f'/api/matches/{MID}')[1]['name'],'시험홈 vs 시험원정')

    def test_short_disconnect_keeps_the_open_match_usable(self):
        """12-24 112경기: 인터넷이 순간 끊긴 세 번 모두 화면이 503 으로 멈췄다."""
        fpc=laptop_front.Front.fpc;self.assertEqual(fpc.match(MID)[0],200);base=fpc.base
        fpc.base='http://127.0.0.1:9'
        with mock.patch.object(laptop_front,'MATCH_TTL',0),mock.patch.object(laptop_front.time,'sleep') as wait:
            self.assertEqual(fpc.match(MID)[0],200);wait.assert_called_once()
            self.assertEqual(fpc.match(MID,fresh=True)[0],503)
            with mock.patch.object(laptop_front,'MATCH_OFFLINE_TTL',0):self.assertEqual(fpc.match(MID)[0],503)
            fpc.base=base;FakeFpc.unauthorized=True;self.assertEqual(fpc.match(MID)[0],503)   # 로그인이 풀린 것은 그대로 알린다
    def test_server_logout_never_sends_page_to_login(self):
        FakeFpc.unauthorized=True
        status,data=self.request('GET','/api/matches/page')
        self.assertEqual(status,503);self.assertIn('다시 로그인',data['detail'])

    def test_cases_and_intakes_are_read_from_this_laptop(self):
        self.assertEqual(self.request('GET',f'/api/courtside/matches/{MID}/cases')[1]['cases'][0]['id'],CASE)
        self.assertEqual(self.request('GET',f'/api/courtside/matches/{MID}/intakes')[1]['intakes'][0]['caseId'],CASE)

    def test_bridge_rewrites_like_fpc_and_denies_out_of_scope(self):
        base=f'/api/courtside/matches/{MID}/cases/{CASE}/bridge'
        status,data=self.request('GET',base+f'/api/cases/{CASE}/review-flow')
        self.assertEqual(status,200);self.assertEqual(data['url'],base+f'/case-assets/{CASE}/a.jpg');self.assertEqual(data['other'],'/elsewhere')
        self.assertEqual(FakeInner.calls[-1][1],f'/api/cases/{CASE}/review-flow')
        status,html=self.request('GET',base+'/workflow.html')
        self.assertIn((base+'/case-assets/x/a.jpg').encode(),html)
        self.assertEqual(self.request('GET',base+'/api/cases/other-case/review-flow')[0],404)
        self.assertEqual(self.request('GET',f'/api/courtside/matches/{MID}/cases/other-case/bridge/workflow.html')[0],404)
        self.assertEqual(self.request('GET',base+'/api/gpu/start')[0],404)
        # 판독 자료는 중계 경로로만 — 앞단 바로 아래로는 안 준다.
        self.assertEqual(self.request('GET',f'/case-assets/{CASE}/a.jpg')[0],404)

    def test_writes_need_server_edit_right_and_same_origin(self):
        base=f'/api/courtside/matches/{MID}/cases/{CASE}/bridge'
        self.assertEqual(self.request('POST',base+f'/api/cases/{CASE}/events',b'{}',origin=False)[0],403)
        FakeFpc.can_edit=False;laptop_front.Front.fpc.cache.clear()
        self.assertEqual(self.request('POST',base+f'/api/cases/{CASE}/events',b'{}')[0],403)
        FakeFpc.can_edit=True;laptop_front.Front.fpc.cache.clear()
        status,_=self.request('POST',base+f'/api/cases/{CASE}/events',b'{"a":1}')
        self.assertEqual(status,200)
        method,path,host,origin,body=FakeInner.calls[-1]
        self.assertEqual((method,body),('POST',b'{"a":1}'));self.assertEqual(origin,'http://'+host)

    def test_intake_is_bound_to_server_match_teams_and_date(self):
        status,data=self.request('POST',f'/api/courtside/matches/{MID}/intakes',json.dumps({'csvText':'x','media':[]}).encode())
        self.assertEqual(status,200);self.assertEqual(data['id'],INTAKE);self.assertIn(f'/intakes/{INTAKE}/bridge/workflow.html',data['url'])
        sent=json.loads(FakeInner.calls[-1][4])
        self.assertEqual((sent['fpcMatchId'],sent['home'],sent['away'],sent['expectedDate']),(MID,'시험홈','시험원정','2026-11-20'))
        self.assertEqual(self.request('POST',f'/api/courtside/matches/{MID}/intakes',json.dumps({'fpcMatchId':'x'}).encode())[0],400)

    def test_unread_post_body_never_leaks_into_next_request(self):
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=10)
        conn.request('POST','/api/gpu-notice/activity',body=b'{"surface":"courtside"}',headers={'Origin':f'http://127.0.0.1:{self.port}','Content-Type':'application/json'})
        r=conn.getresponse();r.read();self.assertEqual(r.status,404)
        conn.close();conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=10)
        conn.request('GET',f'/api/courtside/matches/{MID}/intakes');r=conn.getresponse()
        self.assertEqual(r.status,200);r.read();conn.close()
        # 같은 연결을 재사용하는 브라우저처럼: 거절된 POST 뒤 연결이 닫혀야 한다.
        sock=__import__('socket').create_connection(('127.0.0.1',self.port))
        sock.sendall(b'POST /api/gpu-notice/activity HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nOrigin: http://127.0.0.1:%d\r\nContent-Length: 5\r\n\r\nhello' % (self.port,self.port)
                     +b'GET /fpc-library.html HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n\r\n' % self.port)
        data=b''
        while chunk:=sock.recv(65536):data+=chunk
        sock.close()
        self.assertIn(b'Connection: close',data);self.assertNotIn(b'501',data)

    def test_first_write_takes_the_match_and_others_only_view(self):
        base=f'/api/courtside/matches/{MID}/cases/{CASE}/bridge'
        self.assertIsNone(SYNC.lock)
        self.request('GET',f'/api/courtside/matches/{MID}/access');self.assertIsNone(SYNC.lock)  # 열기만 하면 안 맡는다
        self.assertEqual(self.request('POST',base+f'/api/cases/{CASE}/work-sessions',b'{}')[0],200)
        self.assertIsNone(SYNC.lock)  # 활동 신호도 안 맡는다
        self.assertEqual(self.request('POST',base+f'/api/cases/{CASE}/events',b'{}')[0],200)
        self.assertEqual(SYNC.lock,'fpccsg_test')
        state=self.request('GET','/api/laptop/state')[1]
        self.assertEqual((state['matchId'],state['mine']),(MID,True))
        # 다른 경기가 마지막에 열려 있어도 물어본 경기로 답하고, 넘겨받기도 그 경기에만 한다
        laptop_front.Front.sync.current='99999999-2222-4333-8444-555555555555'
        state=self.request('GET',f'/api/laptop/state?matchId={MID}')[1];self.assertEqual((state['matchId'],state['mine']),(MID,True))
        status,state=self.request('POST',f'/api/laptop/takeover?matchId={MID}',b'{}');self.assertEqual((status,state['matchId']),(200,MID))
        self.assertEqual(self.request('GET','/api/laptop/state?matchId=x')[0],400)
        laptop_front.Front.sync.current=MID
        # 다른 노트북이 넘겨받으면: 보기만, 쓰기 거절, 활동 신호는 서버로 안 보낸다
        SYNC.lock='other';laptop_front.Front.sync.server.clear()
        self.assertFalse(self.request('GET',f'/api/courtside/matches/{MID}/access')[1]['canEdit'])
        status,data=self.request('POST',base+f'/api/cases/{CASE}/events',b'{}')
        self.assertEqual(status,403);self.assertIn('위쪽 안내',data['detail'])
        before=len(FakeInner.calls)
        self.assertEqual(self.request('POST',base+f'/api/cases/{CASE}/work-sessions',b'{}')[1],{'ok':True,'recorded':False})
        self.assertEqual(len(FakeInner.calls),before)
        self.assertEqual(self.request('POST','/api/laptop/takeover',b'{}',origin=False)[0],403)
        status,state=self.request('POST','/api/laptop/takeover',b'{}')
        self.assertEqual((status,state['mine'],SYNC.lock),(200,True,'fpccsg_test'))

    def test_server_newer_backup_is_fetched_before_opening(self):
        SYNC.backup={'seq':3,'at':'t'};SYNC.lock='other';SYNC.manifest=None  # 받을 수 없는 판 → 오류로 남고 화면은 열린다
        status,data=self.request('GET',f'/api/courtside/matches/{MID}/cases')
        self.assertEqual(status,503);self.assertIn('받아오는 중',data['detail'])
        for _ in range(200):
            if MID not in laptop_front.Front.sync.busy:break
            threading.Event().wait(0.02)
        self.assertEqual(laptop_front.Front.sync.state()['error'],'서버에 저장된 작업이 없습니다.')
        status,data=self.request('GET',f'/api/courtside/matches/{MID}/cases')  # 30초 안에는 다시 받지 않고 이유를 보인다
        self.assertEqual(status,503);self.assertIn('받지 못했습니다: 서버에 저장된 작업이 없습니다',data['detail'])

    # ── 광각 조각 ──
    # 조각 n 은 10:00:00Z + 30*(n+1)초에 저장됨. 기록 19:05:30(한국) − 판독 60초 = 10:04:30Z → 기준 자리 8.
    EVENT={'id':'review-1','recordedAt':'2026. 11. 20. 오후 7:05:30','reviewDurationSeconds':60}
    def intake(self,*events,iid=INTAKE,**extra):
        self.put(f'outputs/kbl-intake/{iid}/intake.json',{'id':iid,'linkedCaseId':CASE,'libraryMatchId':'lib-1','status':'selected','events':list(events),**extra})
    def open(self):
        self.assertEqual(self.request('GET',f'/api/courtside/matches/{MID}/access')[0],200);return self.settled()
    def settled(self):
        for _ in range(400):
            state=self.wide.state(MID)
            if state and state['state']!='running':return state
            time.sleep(.01)
        self.fail('광각 받기가 끝나지 않음')
    def files(self,iid=INTAKE):return sorted(int(p.name[16:22]) for p in (self.root/'outputs/kbl-fpc-relay'/MID/iid/SID).glob('*.mp4'))
    def prepare(self,n,iid=INTAKE,sid=SID):return self.request('POST',f'/api/courtside/matches/{MID}/intakes/{iid}/recording-sessions/{sid}/parts/{part(n)}/prepare',b'')

    def test_opening_a_match_fetches_parts_around_each_review(self):
        self.intake(self.EVENT,{'id':'review-2','recordedAt':None},{'id':'review-3','recordedAt':'2026. 11. 21. 오후 7:05:30','reviewDurationSeconds':1})
        self.assertEqual(self.open(),{'state':'done','done':7,'total':7})
        self.assertEqual(self.files(),[3,4,5,6,7,8,9])
        self.assertEqual({a for _,a in FakeS3.got},{None})                       # 서버 토큰은 S3 로 가지 않는다
        for path in (self.root/'outputs/kbl-fpc-relay'/MID/INTAKE/SID).glob('*'):
            self.assertEqual(path.name,f"{path.name[:22]}-{hashlib.sha256(path.read_bytes()).hexdigest()}.mp4")
        near=json.loads((self.root/'outputs/kbl-fpc-relay'/MID/INTAKE/'nearby.json').read_text())
        self.assertEqual((list(near),sorted(p['partName'] for p in near['review-1'])),(['review-1'],[part(n) for n in (4,5,6,7)]))
        # 다시 열어도 새로 받지 않는다
        self.wide.tried.clear();before=len(FakeS3.got);self.open();self.assertEqual(len(FakeS3.got),before)
        self.assertEqual(self.request('GET','/api/laptop/state')[1]['wide'],{'state':'done','done':7,'total':7})
        for rel in (self.root/'outputs').rglob('*.json'):self.assertNotIn('SECRET',rel.read_text())

    def test_every_other_part_is_listed_and_fetched_when_chosen(self):
        self.intake(self.EVENT);self.open()
        rows=self.request('GET',f'/api/courtside/matches/{MID}/recording-parts')[1]['recordings']
        self.assertEqual(len(rows[0]['parts']),20)                               # 계산과 상관없이 전부 보인다
        status,data=self.prepare(19)
        self.assertEqual((status,data['status'],data['partName'],data['sha256']),(200,'stored-unpaired',part(19),hashlib.sha256(video(19)).hexdigest()))
        self.assertEqual(self.files()[-1],19)
        before=len(FakeS3.got);self.assertEqual(self.prepare(19)[1]['sha256'],data['sha256']);self.assertEqual(len(FakeS3.got),before)
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=10);conn.request('GET',f'/api/recordings/matches/{MID}/{SID}/files/0');r=conn.getresponse()
        self.assertEqual((r.status,r.getheader('Location').split('?')[0]),(307,FakeFpc.s3+'/'+part(0)));conn.close()
        self.assertEqual(self.request('GET',f'/api/recordings/matches/{MID}/{SID}/files/99')[0],404)
        self.assertEqual(self.prepare(0,iid='f'*24)[0],404)

    def test_saved_pair_is_fetched_again_on_another_laptop(self):
        pair=lambda n,sha:{'selection':{'widePair':{'sourceSha256':sha,'relayOrigin':{'matchId':MID,'sessionId':SID,'partName':part(n)}}}}
        self.intake({'id':'review-1',**pair(15,hashlib.sha256(video(15)).hexdigest())});self.assertEqual(self.open()['state'],'done');self.assertEqual(self.files(),[15])
        # 녹화 원본이 바뀌었으면 알리고, 되풀이해 받지 않는다. 나머지는 받는다.
        self.intake({'id':'review-1',**pair(16,'0'*64)},self.EVENT);self.wide.tried.clear();state=self.open()
        self.assertEqual((state['state'],state['done'],state['total']),('failed',7,8));self.assertIn('다릅니다',state['error'])
        before=len(FakeS3.got);self.wide.tried.clear();self.assertIn('다릅니다',self.open()['error']);self.assertEqual(len(FakeS3.got),before)

    def test_pair_inside_the_window_is_counted_once(self):
        pair={'widePair':{'sourceSha256':hashlib.sha256(video(5)).hexdigest(),'relayOrigin':{'matchId':MID,'sessionId':SID,'partName':part(5)}}}
        self.intake({**self.EVENT,'selection':pair});self.assertEqual(self.open(),{'state':'done','done':7,'total':7})

    def test_match_list_downloads_nothing(self):
        self.intake(self.EVENT);SYNC.backup={'seq':3,'at':'t'}
        for page in ('fpc-library.html','fpc-library.html?q=1'):
            self.assertEqual(self.request('GET',f'/api/courtside/matches/{MID}/cases',page=page)[0],503)   # 서버 판이 더 새로움 → 상태 모름
        self.assertEqual((laptop_front.Front.sync.current,laptop_front.Front.sync.busy,self.wide.state(MID),FakeS3.got),(None,{},None,[]))
        SYNC.backup=None;laptop_front.Front.sync.server.clear()
        self.assertEqual(self.request('GET',f'/api/courtside/matches/{MID}/cases',page='fpc-library.html')[1]['cases'][0]['id'],CASE)
        self.assertIsNone(self.wide.state(MID))
        self.request('GET',f'/api/courtside/matches/{MID}/cases',page=f'fpc-match.html?id={MID}');self.assertEqual(self.settled()['state'],'done')

    def test_second_intake_reuses_files(self):
        self.intake(self.EVENT);self.open();before=len(FakeS3.got)
        self.intake(self.EVENT,iid='b'*24);self.wide.tried.clear();self.open()
        self.assertEqual((self.files('b'*24),len(FakeS3.got)),([3,4,5,6,7,8,9],before))

    def test_parts_saved_later_during_the_game_are_fetched(self):
        FakeFpc.parts=7;self.intake(self.EVENT);self.open();self.assertEqual(self.files(),[2,3,4,5,6])
        FakeFpc.parts=20;self.wide.lists.clear();self.wide.tried.clear()
        self.request('GET','/api/laptop/state');time.sleep(.05);self.settled()     # 화면을 다시 열지 않아도
        self.assertEqual(self.files(),[2,3,4,5,6,7,8,9])

    def test_view_only_laptop_does_not_fetch(self):
        self.intake(self.EVENT);SYNC.lock='other'
        self.assertFalse(self.request('GET',f'/api/courtside/matches/{MID}/access')[1]['canEdit'])
        self.assertIsNone(self.wide.state(MID));self.assertEqual(self.prepare(1)[0],403)
        self.assertEqual(self.request('GET',f'/api/recordings/matches/{MID}/{SID}/files/0')[0],403);self.assertEqual(FakeS3.got,[])

    def test_broken_download_leaves_nothing_and_says_why(self):
        self.intake(self.EVENT);FakeS3.cut=True
        state=self.open();self.assertEqual((state['state'],state['done']),('failed',0));self.assertTrue(state['error'])
        folder=self.root/'outputs/kbl-fpc-relay'/MID/INTAKE/SID;self.assertEqual(list(folder.iterdir()),[])
        status,data=self.prepare(1);self.assertEqual(status,503);self.assertNotIn('SECRET',json.dumps(data))
        FakeS3.cut=False;self.wide.tried.clear();self.assertEqual(self.open()['state'],'done')

    def test_server_without_the_feature_says_so(self):
        FakeFpc.old=True;self.intake(self.EVENT)
        self.assertIn('아직 없습니다',self.open()['error']);self.assertEqual(self.request('GET',f'/api/courtside/matches/{MID}/recording-parts')[0],503)

    def test_wide_screen_starts_from_the_likely_parts(self):
        import case_store,review_intake,storage_policy,wide_pairing,wide_preparation
        self.intake(self.EVENT);self.open()
        data={'id':INTAKE,'events':[self.EVENT,{'id':'review-9'}]}
        with mock.patch.object(case_store,'ROOT',self.root),mock.patch.object(storage_policy,'allowed_relay',lambda p:True),\
             mock.patch.object(wide_pairing,'context',lambda d,e:(next(x for x in d['events'] if x['id']==e),{},MID)),\
             mock.patch.object(wide_preparation,'read',lambda mid:{'recordings':[]}):
            rows=wide_pairing.sources(data,'review-1');other=wide_pairing.sources(data,'review-9')
            with mock.patch.object(review_intake,'load',lambda key:data):shown=wide_pairing.view(INTAKE,'review-1')['candidates']
        self.assertEqual([r['relayOrigin']['partName'] for r in rows if r['basis']],[part(n) for n in (4,5,6,7)])
        self.assertEqual((len(rows),[r for r in other if r['basis']]),(7,[]))
        self.assertEqual([c['sourceId'] for c in shown],[r['id'] for r in rows if r['basis']])   # 네 조각 모두 단추로
        web=[{'id':f'prepared-{i}','candidate':True,'basis':'b','suggestedSeconds':0} for i in range(9)]
        with mock.patch.object(wide_pairing,'context',lambda d,e:({},{},MID)),mock.patch.object(review_intake,'load',lambda key:data),\
             mock.patch.object(wide_pairing,'sources',lambda d,e:web):
            self.assertEqual([c['sourceId'] for c in wide_pairing.view(INTAKE,'review-1')['candidates']],['prepared-0','prepared-4','prepared-8'])   # 웹은 전처럼 셋


if __name__=='__main__':unittest.main()
