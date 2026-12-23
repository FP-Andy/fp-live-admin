"""노트북 작업대 서버 백업·이어받기(workbench_sync) — 노트북 두 대(폴더 둘)와 서버 대역.

증명하는 것
- 한 경기의 범위: 경기 행·판독·접수·끝난 자세 작업·PDF 개정·광각 준비. 잠금 파일·기록·남의 경기·안 끝난 자세 작업은 뺀다
- A 가 저장한 것을 B 가 받으면 같은 파일이 되고, JSON 안의 A 노트북 경로는 B 경로로 바뀐다
- 두 번째 저장은 바뀐 파일만 올린다
- B 가 넘겨받으면 A 는 다음 신호에서 잠금을 잃고, A 의 늦은 저장은 거절된다
- B 에 남아 있던 옛 파일은 받을 때 지워진다. 경기 행은 B 목록에 합쳐진다
"""
import hashlib,json,re,tempfile,threading,unittest,unittest.mock
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path

import laptop_front
import workbench_sync

MID='11111111-2222-4333-8444-555555555555'
OTHER='99999999-2222-4333-8444-555555555555'
CASE='game67-abc';INTAKE='a'*24;POSE='b'*24;POSE_RUNNING='c'*24


class SyncServer:
    """서버 API(courtside_workbench_sync) 대역 — 토큰이 노트북 하나."""
    def __init__(self):self.reset()
    def reset(self):
        self.lock=None;self.backup=None;self.manifest=None;self.blobs={};self.puts=[];self.history=[]
    def view(self,token):
        return {'matchId':MID,'lock':{'person':'관리자','label':self.lock,'since':'t0','seenAt':'t1'} if self.lock else None,
                'mine':self.lock==token,'backup':self.backup,'history':self.history}
    def answer(self,method,path,token,body):
        m=re.fullmatch(rf'/api/courtside-agent/workbench/matches/{MID}/(.+)',path)
        if not m:return None
        rest=m[1]
        if rest=='sync':return 200,self.view(token)
        if rest=='lock':
            action=json.loads(body)['action']
            if action=='takeover' or action=='acquire' and self.lock in (None,token):self.lock=token
            elif action=='release' and self.lock==token:self.lock=None
            elif not (action=='heartbeat' and self.lock==token):return 409,{'detail':{'message':'다른 노트북이 작업 중','sync':self.view(token)}}
            return 200,self.view(token)
        if rest=='blobs/missing':return 200,{'missing':[s for s in json.loads(body)['shas'] if s not in self.blobs]}
        if rest.startswith('blobs/') and method=='PUT':
            if self.lock!=token:return 409,{'detail':{'message':'잠금이 넘어갔습니다.','sync':self.view(token)}}
            sha=rest[6:]
            if hashlib.sha256(body).hexdigest()!=sha:return 400,{'detail':'손상'}
            self.blobs[sha]=body;self.puts.append(sha);return 200,{'ok':True}
        if rest.startswith('blobs/'):return (200,self.blobs[rest[6:]]) if rest[6:] in self.blobs else (404,{'detail':'없음'})
        if rest=='backup' and method=='GET':return (200,self.manifest) if self.manifest else (404,{'detail':'서버에 저장된 작업이 없습니다.'})
        if rest=='backup':
            data=json.loads(body);seq=(self.backup or {}).get('seq',0)
            if self.lock!=token:return 409,{'detail':{'message':'잠금이 넘어갔습니다.','sync':self.view(token)}}
            if data['baseSeq']!=seq:return 409,{'detail':{'message':'서버에 더 새로운 저장이 있습니다.','sync':self.view(token)}}
            self.manifest={**data,'seq':seq+1,'at':f'at{seq+1}'};self.backup={'seq':seq+1,'at':f'at{seq+1}','person':'관리자','label':token,'files':len(data['files'])}
            return 200,self.view(token)
        return 404,{'detail':'없음'}


SERVER=SyncServer()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):self.go()
    def do_POST(self):self.go()
    def do_PUT(self):self.go()
    def go(self):
        body=self.rfile.read(int(self.headers.get('Content-Length') or 0))
        token=(self.headers.get('Authorization') or '').removeprefix('Bearer ')
        code,data=SERVER.answer(self.command,self.path,token,body) or (404,{'detail':'없음'})
        raw=data if isinstance(data,bytes) else json.dumps(data).encode()
        self.send_response(code);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)


def put(root,rel,data):
    p=Path(root)/rel;p.parent.mkdir(parents=True,exist_ok=True)
    p.write_bytes(data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode());return p


class WorkbenchSyncTest(unittest.TestCase):
    def setUp(self):
        SERVER.reset()
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
        threading.Thread(target=server.serve_forever,daemon=True).start();self.addCleanup(server.shutdown)
        url=f'http://127.0.0.1:{server.server_address[1]}'
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        base=Path(self.tmp.name).resolve()
        self.a_root=base/'laptopA/fhl-app/courtside/workbench';self.b_root=base/'laptop B/fhl-app/courtside/workbench'
        self.a=workbench_sync.Sync(laptop_front.Fpc(url,'A'),self.a_root,merge_library=lambda rows:self.merge(self.a_root,rows))
        self.registered=[]
        self.b=workbench_sync.Sync(laptop_front.Fpc(url,'B'),self.b_root,merge_library=lambda rows:self.merge(self.b_root,rows),
                                   register=self.registered.extend)
        a=self.a_root
        put(a,'outputs/kbl-library/matches.json',{'matches':[{'id':'fpc-'+MID,'fpcMatchId':MID,'caseIds':[CASE],'caseId':CASE},
                                                             {'id':'fpc-'+OTHER,'fpcMatchId':OTHER,'caseIds':['game1-zzz']}]})
        put(a,f'outputs/kbl-cases/{CASE}/case.json',{'id':CASE,'intakeId':INTAKE,'fpcMatchId':MID})
        put(a,f'outputs/kbl-cases/{CASE}/review-flow.json',{'events':{}})
        put(a,f'outputs/kbl-cases/{CASE}/broadcast/review-7.mp4',b'\x00video'*5000)
        put(a,f'outputs/kbl-cases/{CASE}/broadcast/process.lock',b'')
        put(a,f'outputs/kbl-cases/{CASE}/gpu-jobs/review-7/laptop-worker.log',b'log')
        put(a,f'outputs/kbl-cases/game1-zzz/case.json',{'id':'game1-zzz'})
        put(a,f'outputs/kbl-intake/{INTAKE}/intake.json',{'id':INTAKE,'libraryMatchId':'fpc-'+MID,'linkedCaseId':CASE})
        put(a,f'outputs/kbl-pose-frames/{POSE}/request.json',{'clipId':CASE+'-review-7-broadcast'})
        put(a,f'outputs/kbl-pose-frames/{POSE}/status.json',{'state':'complete'})
        put(a,f'outputs/kbl-pose-frames/{POSE}/recovery.json',{'media':str(a/f'outputs/kbl-cases/{CASE}/broadcast/review-7.mp4'),
                                                                'cache':str(a.parent/'coreml-cache'),'elsewhere':'/opt/x'})
        put(a,f'outputs/kbl-pose-frames/{POSE_RUNNING}/request.json',{'clipId':CASE+'-review-7-broadcast'})
        put(a,f'outputs/kbl-pose-frames/{POSE_RUNNING}/status.json',{'state':'running'})
        put(a,f'output/pdf/versions/{CASE}/r1.pdf',b'%PDF-1')

    def merge(self,root,rows):
        path=Path(root)/'outputs/kbl-library/matches.json'
        data=json.loads(path.read_text()) if path.exists() else {'matches':[]}
        ids={r['id'] for r in rows};data['matches']=[r for r in data['matches'] if r['id'] not in ids]+rows
        put(root,'outputs/kbl-library/matches.json',data)

    def test_scope(self):
        files=workbench_sync.Scope(self.a_root,MID).files()
        self.assertIn(f'outputs/kbl-cases/{CASE}/broadcast/review-7.mp4',files)
        self.assertIn(f'outputs/kbl-pose-frames/{POSE}/recovery.json',files)
        self.assertIn(f'output/pdf/versions/{CASE}/r1.pdf',files)
        self.assertIn(f'outputs/kbl-intake/{INTAKE}/intake.json',files)
        for rel in files:
            self.assertFalse(rel.endswith(('.lock','.log')),rel)
            self.assertNotIn('game1-zzz',rel)
            self.assertNotIn(POSE_RUNNING,rel)

    def test_backup_restore_takeover(self):
        self.assertEqual(self.a.claim(MID),None)
        self.a.backup(MID)
        self.assertEqual(self.a.local(MID)['seq'],1)
        first=len(SERVER.puts)
        # 단계가 바뀌면 바뀐 파일만 올린다
        put(self.a_root,f'outputs/kbl-cases/{CASE}/review-flow.json',{'events':{'review-7':{'objects':{}}}})
        self.assertNotEqual(workbench_sync.Scope(self.a_root,MID).marker(),self.a.local(MID)['marker'])
        self.a.backup(MID)
        self.assertEqual(len(SERVER.puts),first+1)
        # B 에 옛 파일이 있었다 → 받으면 지워진다
        put(self.b_root,f'outputs/kbl-cases/{CASE}/stale.json',{'old':True})
        self.assertIn('관리자(A) 님이 이 경기를 작업 중',self.b.claim(MID) or '')
        self.assertEqual(self.b.open(MID)['restoring'],True)
        for _ in range(200):
            if MID not in self.b.busy:break
            threading.Event().wait(0.02)
        self.assertIsNone(self.b.errors.get(MID))
        self.assertEqual(self.b.local(MID)['seq'],2)
        self.assertEqual(self.b.local(MID)['restores'],1)
        video=f'outputs/kbl-cases/{CASE}/broadcast/review-7.mp4'
        self.assertEqual((self.b_root/video).read_bytes(),(self.a_root/video).read_bytes())
        self.assertFalse((self.b_root/f'outputs/kbl-cases/{CASE}/stale.json').exists())
        recovery=json.loads((self.b_root/f'outputs/kbl-pose-frames/{POSE}/recovery.json').read_text())
        self.assertEqual(recovery['media'],str(self.b_root/video))
        self.assertEqual(recovery['cache'],str(self.b_root.parent/'coreml-cache'))
        self.assertEqual(recovery['elsewhere'],'/opt/x')
        rows=json.loads((self.b_root/'outputs/kbl-library/matches.json').read_text())['matches']
        self.assertEqual([r['id'] for r in rows],['fpc-'+MID])
        self.assertEqual(self.registered,[CASE])  # 작업대가 받아 온 판독을 바로 알게
        self.assertEqual(workbench_sync.Scope(self.b_root,MID).marker(),self.b.local(MID)['marker'])  # 받자마자 다시 올리지 않는다
        # 넘겨받기: A 는 다음 신호에서 잃고, 늦은 저장은 거절
        self.assertEqual(self.b.takeover(MID)[0],200)
        self.a.beats.clear();self.a.tick()
        self.assertFalse(self.a.server[MID][1]['mine'])
        put(self.a_root,f'outputs/kbl-cases/{CASE}/review-flow.json',{'events':{'late':{}}})
        with self.assertRaises(RuntimeError):self.a.backup(MID)
        self.assertEqual(SERVER.backup['seq'],2)
        # 잠금을 가진 쪽은 바뀐 뒤 한 번 조용하면 저장한다(계속 바뀌는 동안은 기다림)
        self.b.beats[MID]=1e18
        put(self.b_root,f'outputs/kbl-cases/{CASE}/report-comments.json',{'review-7':'B 코멘트'})
        self.b.tick();self.assertNotIn(MID,self.b.busy)
        self.b.tick()
        for _ in range(200):
            if MID not in self.b.busy:break
            threading.Event().wait(0.02)
        self.assertEqual(SERVER.backup['seq'],3)
        # B 가 이어서 저장하고 넘긴다
        put(self.b_root,f'outputs/kbl-cases/{CASE}/review-flow.json',{'events':{'review-7':{'joints':{}}}})
        self.b.backup(MID,release=True)
        self.assertEqual((SERVER.backup['seq'],SERVER.lock),(4,None))
        self.assertTrue(SERVER.manifest['base'].endswith('laptop B/fhl-app/courtside/workbench'))

    def test_unsaved_work_is_copied_before_the_newer_server_version_replaces_it(self):
        self.a.claim(MID);self.a.backup(MID)
        self.b.restore(MID);self.assertIsNone(self.b.local(MID).get('kept'))          # 이 노트북에 작업이 없었으면 사본도 없다
        flow=f'outputs/kbl-cases/{CASE}/review-flow.json';note=f'outputs/kbl-cases/{CASE}/comment.json'
        self.b.takeover(MID);put(self.b_root,flow,{'events':{'by':'B'}});self.b.backup(MID)
        put(self.a_root,flow,{'events':{'by':'A 저장 전'}});put(self.a_root,note,{'text':'A 메모'})
        with unittest.mock.patch.object(self.a.fpc,'get_file',return_value=(502,{'detail':'끊김'})):
            with self.assertRaises(RuntimeError):self.a.restore(MID)
        self.a.restore(MID)
        self.assertEqual(json.loads((self.a_root/flow).read_text())['events'],{'by':'B'});self.assertFalse((self.a_root/note).exists())
        kept=Path(self.a.local(MID)['kept']['folder']);self.assertEqual(len(list(kept.parent.iterdir())),1)
        self.assertEqual(json.loads((kept/flow).read_text())['events'],{'by':'A 저장 전'})
        self.assertEqual(json.loads((kept/note).read_text()),{'text':'A 메모'})
        self.a.takeover(MID);put(self.a_root,note,{'text':'이어서'});self.a.backup(MID)
        self.assertIsNone(self.a.local(MID)['kept']);self.assertTrue((kept/note).is_file())   # 표시만 지우고 사본은 둔다

    def test_backup_follows_a_file_saved_again_while_uploading(self):
        self.a.lock_action(MID,'acquire');rel=f'outputs/kbl-cases/{CASE}/annotations.json';put(self.a_root,rel,{'v':1})
        real=self.a.fpc.put_file;calls=[]
        def busy(path,file):
            if Path(file).name=='annotations.json' and not calls:calls.append(1);put(self.a_root,rel,{'v':2,'again':True})
            return real(path,file)
        with unittest.mock.patch.object(self.a.fpc,'put_file',busy):self.a.backup(MID)
        self.assertEqual(calls,[1])
        digest=SERVER.manifest['files'][rel][0];self.assertEqual(json.loads(SERVER.blobs[digest]),{'v':2,'again':True})
        put(self.a_root,rel,{'v':3})
        with unittest.mock.patch.object(self.a.fpc,'put_file',lambda path,file:(507,{'detail':'저장 공간 부족'})):
            with self.assertRaisesRegex(RuntimeError,'저장 공간 부족'):self.a.backup(MID)
    def test_state_for_fhl(self):
        self.a.open(MID)
        state=self.a.state()
        self.assertEqual((state['matchId'],state['lock'],state['mine'],state['pending']),(MID,None,False,True))
        self.a.claim(MID);self.a.backup(MID)
        state=self.a.state()
        self.assertEqual((state['mine'],state['pending'],state['backup']['seq']),(True,False,1))
        # 다른 경기를 열어도 물어본 경기의 상태를 준다(두 경기를 같이 돌릴 때).
        self.a.current='99999999-2222-4333-8444-555555555555'
        state=self.a.state(MID);self.assertEqual((state['matchId'],state['mine']),(MID,True))

    def test_rewrite_paths_only_prefix(self):
        old='/Users/a/fhl-app/courtside'
        value={'x':[old+'/workbench/a.mp4',old+'-other/b',old,'/elsewhere'+old]}
        self.assertEqual(workbench_sync.rewrite_paths(value,old,'C:/fhl/courtside'),
                         {'x':['C:/fhl/courtside/workbench/a.mp4',old+'-other/b','C:/fhl/courtside','/elsewhere'+old]})


class ServerSideTest(WorkbenchSyncTest):
    """웹(서버 작업대) 쪽: 같은 디스크의 저장본을 서버 판독 자료로 풀고(server_restore), 웹 작업을 저장본으로(server_snapshot)."""
    def test_server_restore_and_snapshot(self):
        s_root=Path(self.tmp.name).resolve()/'server/runtime/courtside-v2'
        put(s_root,'outputs/kbl-library/matches.json',{'matches':[{'id':'fpc-'+MID,'fpcMatchId':MID,'caseIds':['game67-web'],'caseId':'game67-web'}]})
        put(s_root,'outputs/kbl-cases/game67-web/case.json',{'id':'game67-web'})
        # 노트북 A 저장본이 서버 저장소에 있다(API 가 받은 것과 같은 모양)
        scope=workbench_sync.Scope(self.a_root,MID);store=workbench_sync.DiskStore(s_root);files={}
        for rel in scope.files():
            data=(self.a_root/rel).read_bytes();digest=hashlib.sha256(data).hexdigest();files[rel]=[digest,len(data)]
            store.put(self.a_root/rel,digest)
        put(s_root,f'runtime/kbl-workbench-sync/matches/{MID}.manifest.json',{'seq':4,'base':str(self.a_root),'files':files,'library':scope.rows})
        registered=[];merged=[]
        def merge(rows):
            merged.extend(rows)
            data=json.loads((s_root/'outputs/kbl-library/matches.json').read_text())
            data['matches']=[workbench_sync.merge_row(data['matches'][0],rows[0])];put(s_root,'outputs/kbl-library/matches.json',data)
        self.assertEqual(workbench_sync.server_restore(MID,s_root,merge_library=merge,register=registered.extend),{'seq':4})
        video=f'outputs/kbl-cases/{CASE}/broadcast/review-7.mp4'
        self.assertEqual((s_root/video).read_bytes(),(self.a_root/video).read_bytes())
        recovery=json.loads((s_root/f'outputs/kbl-pose-frames/{POSE}/recovery.json').read_text())
        self.assertEqual(recovery['media'],str(s_root/video))
        row=json.loads((s_root/'outputs/kbl-library/matches.json').read_text())['matches'][0]
        self.assertEqual(row['caseIds'],['game67-web',CASE])  # 웹에서 따로 등록한 판독 연결은 남는다
        self.assertTrue((s_root/'outputs/kbl-cases/game67-web/case.json').exists())
        self.assertIn(CASE,registered)
        # 웹에서 고친 뒤 저장본 만들기: 바뀐 내용이 저장소에 들어가고, 웹 판독도 포함
        put(s_root,f'outputs/kbl-cases/{CASE}/review-flow.json',{'events':{'web':{}}})
        snap=workbench_sync.server_snapshot(MID,s_root)
        self.assertEqual(snap['base'],str(s_root))
        digest=snap['files'][f'outputs/kbl-cases/{CASE}/review-flow.json'][0]
        self.assertTrue(store.blob(digest).is_file())
        self.assertIn('outputs/kbl-cases/game67-web/case.json',snap['files'])
        self.assertFalse(any(k.startswith('runtime/') for k in snap['files']))
        # 넘기며 저장이 확정된 작업은 다음 이어받기에서 사본을 만들지 않는다. 확정 전이거나 그 뒤 바뀌었으면 만든다.
        home=s_root/'runtime/kbl-workbench-sync/server/unsaved'/MID;copies=lambda:len(list(home.iterdir())) if home.is_dir() else 0
        before=copies()
        def commit(seq,confirmed):
            body=workbench_sync.server_snapshot(MID,s_root)
            put(s_root,f'runtime/kbl-workbench-sync/matches/{MID}.manifest.json',{'seq':seq,**body})
            if confirmed:put(s_root,f'runtime/kbl-workbench-sync/matches/{MID}.json',{'server':{'seq':seq}})
        restore=lambda:workbench_sync.server_restore(MID,s_root,merge_library=lambda rows:None,register=lambda c:None)
        commit(5,True);restore();self.assertEqual(copies(),before)
        with unittest.mock.patch.object(workbench_sync.time,'strftime',lambda f:'20260101-000001'):
            put(s_root,f'outputs/kbl-cases/{CASE}/review-flow.json',{'events':{'확정 전':{}}});commit(6,False);restore()
        self.assertEqual(copies(),before+1)

    def test_merge_row_keeps_local_cases(self):
        self.assertEqual(workbench_sync.merge_row({'id':'x','caseIds':['a'],'note':1},{'id':'x','caseIds':['b'],'caseId':'b'}),
                         {'id':'x','caseIds':['a','b'],'note':1,'caseId':'b'})


if __name__=='__main__':unittest.main()
