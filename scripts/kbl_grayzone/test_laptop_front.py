"""노트북 작업대 앞단(laptop_front) — 서버 읽기·노트북 중계·권한."""
import http.client,json,re,tempfile,threading,unittest
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import laptop_front
import workbench_sync
from test_workbench_sync import SERVER as SYNC

MID='11111111-2222-4333-8444-555555555555'
CASE='g067-test';INTAKE='a'*24
REPO=Path(__file__).resolve().parents[2]


def serve(handler):
    server=ThreadingHTTPServer(('127.0.0.1',0),handler);server.daemon_threads=True
    threading.Thread(target=server.serve_forever,daemon=True).start();return server


class FakeFpc(BaseHTTPRequestHandler):
    calls=[];can_edit=True;unauthorized=False
    def log_message(self,*a):pass
    def do_GET(self):self.answer()
    def do_POST(self):self.answer()
    def do_PUT(self):self.answer()
    def answer(self):
        body=self.rfile.read(int(self.headers.get('Content-Length') or 0))
        FakeFpc.calls.append((self.command,self.path,self.headers.get('Authorization'),body))
        synced=SYNC.answer(self.command,self.path,(self.headers.get('Authorization') or '').removeprefix('Bearer '),body)
        if FakeFpc.unauthorized:code,data=401,{'detail':'x'}
        elif synced:code,data=synced
        elif self.path.startswith('/api/courtside-agent/fpc/matches/page'):code,data=200,{'items':[{'id':MID}],'total':1}
        elif self.path==f'/api/courtside-agent/fpc/matches/{MID}':
            code,data=200,{'id':MID,'name':'시험홈 vs 시험원정','courtside':{'canEdit':FakeFpc.can_edit,'role':'STAFF','home':'시험홈','away':'시험원정','date':'2026-11-20'}}
        elif self.path==f'/api/courtside-agent/fpc/matches/{MID}/presence':code,data=200,{'people':[]}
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
        FakeFpc.calls.clear();FakeInner.calls.clear();FakeFpc.can_edit=True;FakeFpc.unauthorized=False;SYNC.reset()
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        def put(rel,data):
            p=root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(data))
        put('outputs/kbl-library/matches.json',{'matches':[{'id':'lib-1','fpcMatchId':MID,'caseIds':[CASE],'home':'시험홈','away':'시험원정','date':'2026-11-20'}]})
        put(f'outputs/kbl-cases/{CASE}/case.json',{'id':CASE,'intakeId':INTAKE,'fpcMatchId':MID})
        put(f'outputs/kbl-intake/{INTAKE}/intake.json',{'id':INTAKE,'linkedCaseId':CASE,'libraryMatchId':'lib-1','status':'selected'})
        patch=mock.patch.object(laptop_front,'ROOT',root);patch.start();self.addCleanup(patch.stop)
        fpc=serve(FakeFpc);inner=serve(FakeInner);self.addCleanup(fpc.shutdown);self.addCleanup(inner.shutdown)
        laptop_front.Front.fpc=laptop_front.Fpc(f'http://127.0.0.1:{fpc.server_address[1]}','fpccsg_test')
        laptop_front.Front.inner=inner.server_address
        laptop_front.Front.sync=workbench_sync.Sync(laptop_front.Front.fpc,root,merge_library=lambda rows:None,register=lambda cases:None)
        front=serve(laptop_front.Front);self.addCleanup(front.shutdown);self.port=front.server_address[1]

    def request(self,method,path,body=None,origin=True,ctype='application/json'):
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=10)
        headers={}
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

    def test_recording_relay_is_not_offered_yet(self):
        status,data=self.request('GET',f'/api/courtside/matches/{MID}/recording-parts')
        self.assertEqual(status,503);self.assertIn('준비 중',data['detail'])


if __name__=='__main__':unittest.main()
