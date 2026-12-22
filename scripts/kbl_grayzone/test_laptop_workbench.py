"""Laptop (FHL) workbench: code bundle, in-workbench GPU transport, server mesh proxy.

Proves
- the bundle is reproducible, excludes tests and private web folders, and its
  content digest changes with the code (the laptop pins this hash)
- ``transport: laptop`` runs the unchanged worker contract (request → result.tar)
  in a private workspace, marks the executor, and refuses a mismatched result
- the server mesh step rejects malformed input; the laptop client writes the
  returned meshes.json and never sends anything but the fitted joints
"""
import hashlib,http.server,io,json,os,sys,tarfile,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
import workbench_bundle,laptop_gpu,mesh_proxy

def tree(root,files):
    for rel,data in files.items():
        p=Path(root)/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data if isinstance(data,bytes) else data.encode())

class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        tree(self.root,{'scripts/kbl_grayzone/serve.py':'print(1)','scripts/kbl_grayzone/test_x.py':'t',
            'scripts/kbl_grayzone/render_report_maps.mjs':'m','scripts/kbl_grayzone/video-assets/court.png':b'\x89PNG',
            'scripts/kbl_grayzone/__pycache__/serve.cpython-312.pyc':b'x','scripts/fpa_cv_bytetrack.py':'b',
            'apps/web/public/kbl-grayzone/workflow.html':'<html>','apps/web/public/kbl-grayzone/data/case.json':'{}',
            'apps/web/public/kbl-grayzone/assets/poses/p.json':'{}','apps/web/public/kbl-grayzone/index.html':'legacy',
            'apps/web/public/kbl-grayzone/.gitignore':'x','assets/courtside-report/KBLJump_R.ttf':b'font'})
        self.patch=patch.multiple(workbench_bundle,ROOT=self.root,STORE=self.root/'runtime/kbl-cv/workbench');self.patch.start()
        self.env=patch.dict(os.environ,{},clear=False);self.env.start();os.environ.pop('COURTSIDE_REPORT_ASSETS',None)
    def tearDown(self):self.patch.stop();self.env.stop();self.tmp.cleanup()

    def test_contents_reproducible_and_pinned(self):
        rows=workbench_bundle.files();names=[r for r,_ in rows]
        self.assertEqual(names,sorted(['apps/web/public/kbl-grayzone/workflow.html','assets/courtside-report/KBLJump_R.ttf',
            'scripts/fpa_cv_bytetrack.py','scripts/kbl_grayzone/render_report_maps.mjs','scripts/kbl_grayzone/serve.py',
            'scripts/kbl_grayzone/video-assets/court.png']))
        self.assertEqual(workbench_bundle.build(rows),workbench_bundle.build(rows))
        first=workbench_bundle.publish();again=workbench_bundle.publish()
        self.assertEqual(first,again)
        archive=self.root/'runtime/kbl-cv/workbench'/f"{first['sha256']}.tar.gz"
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),first['archiveSha256'])
        with tarfile.open(archive) as tar,tempfile.TemporaryDirectory() as out:
            self.assertTrue(all(m.mtime==0 and m.uid==0 for m in tar.getmembers()))
            tar.extractall(out,filter='data')
            self.assertEqual(workbench_bundle.verify_tree(out,names),first['sha256'])
        (self.root/'scripts/kbl_grayzone/serve.py').write_text('print(2)')
        self.assertNotEqual(workbench_bundle.publish()['sha256'],first['sha256'])

FAKE_WORKER='''import json,os,sys,tarfile
from pathlib import Path
p=Path(sys.argv[1]);r=json.loads(p.read_text());f=p.parent
assert Path(r['source']).read_bytes()==b'clip', 'media linked'
assert Path('runtime/kbl-pose/rtmw3d-x.onnx').read_bytes()==b'pose', 'model linked'
(f/'progress.json').write_text(json.dumps({'phase':'객체·공 추적','completed':1,'total':2,'unit':'프레임'}))
env={k:os.environ.get(k) for k in ('KBL_GPU_WORKER','KBL_MESH_STAGE','KBL_SECRET_NOT_PASSED')}
res={'jobId':r['jobId'],'inputSha256':r['sha256'],'workerCodeSha256':os.environ.get('FAKE_CODE_SHA',r['workerCodeSha256']),'state':'complete','env':env}
(f/'gpu-result.json').write_text(json.dumps(res));(f/'tracks.json').write_text('{}')
with tarfile.open(f/'result.tar','w') as t:
    t.add(f/'gpu-result.json',arcname='gpu-result.json');t.add(f/'tracks.json',arcname='tracks.json')
'''

class LaptopTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        tree(self.root,{'runtime/kbl-pose/rtmw3d-x.onnx':b'pose','outputs/case/review-1.mp4':b'clip'})
        code=self.root/'code.tar.gz';src=self.root/'src/scripts/kbl_grayzone/gpu_worker.py';src.parent.mkdir(parents=True);src.write_text(FAKE_WORKER)
        with tarfile.open(code,'w:gz') as tar:tar.add(src,arcname='scripts/kbl_grayzone/gpu_worker.py')
        self.code=code;self.code_sha='c'*64
        self.patches=[patch.multiple(laptop_gpu,ROOT=self.root,WORK=self.root/'runtime/kbl-cv/laptop-work'),
            patch('gpu_bridge.worker_bundle',return_value=(code,self.code_sha)),
            patch('local_agent.reuse_cache',return_value=(None,None)),
            patch.dict(os.environ,{'KBL_SECRET_NOT_PASSED':'x','KBL_MESH_STAGE':'server'})]
        for p in self.patches:p.start()
        self.media=self.root/'outputs/case/review-1.mp4';self.sha=hashlib.sha256(b'clip').hexdigest()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def ticket(self):
        out=self.root/'outputs/case/gpu-jobs/x';out.mkdir(parents=True,exist_ok=True)
        t={'jobId':'a'*24,'state':'preparing','inputSha256':self.sha};return out,t,out/'transport.json'

    def test_runs_worker_contract_and_marks_laptop(self):
        out,ticket,path=self.ticket();stages=[]
        result=laptop_gpu.run('tracking',{'selectedFrame':1},self.media,self.sha,out,ticket,path,stages.append,{})
        self.assertEqual(result['executor'],'laptop');self.assertEqual(result['state'],'complete')
        self.assertEqual(result['env'],{'KBL_GPU_WORKER':'1','KBL_MESH_STAGE':'server','KBL_SECRET_NOT_PASSED':None})
        saved=json.loads(path.read_text());self.assertEqual(saved['state'],'complete');self.assertEqual(saved['executor'],'laptop')
        self.assertTrue((out/'tracks.json').is_file())
        request=json.loads((out/'gpu-request.json').read_text())
        self.assertEqual((request['source'],request['workerCodeSha256']),(f'media/{self.sha}.mp4',self.code_sha))
        self.assertFalse((laptop_gpu.WORK/'jobs').exists())   # source link and job removed afterwards
        self.assertTrue(self.media.is_file())                  # the case source itself is kept

    def test_mismatched_result_is_refused(self):
        out,ticket,path=self.ticket()
        with patch.dict(os.environ,{'FAKE_CODE_SHA':'d'*64}):
            with self.assertRaises(RuntimeError):laptop_gpu.run('tracking',{},self.media,self.sha,out,ticket,path,lambda m:None,{})
        self.assertEqual(json.loads(path.read_text())['state'],'interrupted')

    def test_workspace_code_must_be_python_scripts_only(self):
        bad=self.root/'bad.tar.gz'
        with tarfile.open(bad,'w:gz') as tar:
            info=tarfile.TarInfo('runtime/kbl-cv/gpu.json');info.size=2;tar.addfile(info,io.BytesIO(b'{}'))
        with self.assertRaises(RuntimeError):laptop_gpu.prepare('a'*24,bad,self.media,self.sha,{})

class MeshProxyTests(unittest.TestCase):
    def test_server_side_validation(self):
        for payload in ({},{'jobId':'x','clipId':'c','fitted':{}},{'jobId':'a'*24,'clipId':'c-1','fitted':{'frames':[{'clipId':'other'}]}},
                        {'jobId':'a'*24,'clipId':'c-1','fitted':{'frames':[]},'path':'/etc'}):
            with self.assertRaises(ValueError):mesh_proxy.build_on_server(payload)

    def test_laptop_client_writes_meshes(self):
        seen=[]
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));seen.append((body,self.headers.get('Authorization')))
                out=json.dumps({'row':{'meshSha256':'f'*64,'clipId':'c-1'},'meshes':{'assets':{'p1':[1]}}}).encode()
                self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(out)));self.end_headers();self.wfile.write(out)
            def log_message(self,*a):pass
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),H);threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'KBL_MESH_PROXY_URL':f'http://127.0.0.1:{server.server_port}/api/courtside-agent/mesh','KBL_MESH_PROXY_TOKEN':'fpccsg_test'}):
                (Path(d)/'fitted.json').write_text(json.dumps({'frames':[{'clipId':'c-1'}]}))
                row=mesh_proxy.build_remote('a'*24,d,'c-1')
                self.assertEqual(row['meshSha256'],'f'*64)
                self.assertEqual(json.loads((Path(d)/'meshes.json').read_text()),{'assets':{'p1':[1]}})
        finally:server.shutdown()
        body,auth=seen[0]
        self.assertEqual(set(body),{'jobId','clipId','fitted'});self.assertEqual(auth,'Bearer fpccsg_test')

    def test_client_refuses_plain_http_to_remote_host(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'KBL_MESH_PROXY_URL':'http://example.com/mesh','KBL_MESH_PROXY_TOKEN':'t'}):
            with self.assertRaises(RuntimeError):mesh_proxy.build_remote('a'*24,d,'c-1')

class CourtProxyTests(unittest.TestCase):
    """서버에 코트 모델 키가 없으면 멈추지 않고 '코트 보정 필요'로, 다른 오류는 그대로 멈춘다."""
    def ask(self,code,detail):
        import http.server,json,os,threading
        import numpy as np,broadcast_frame_processing as b
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self,*a):pass
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']));data=json.dumps({'detail':detail}).encode()
                self.send_response(code);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        server=http.server.HTTPServer(('127.0.0.1',0),H);threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        image=np.zeros((1080,1920,3),np.uint8)
        with unittest.mock.patch.dict(os.environ,{'KBL_COURT_PROXY_URL':f'http://127.0.0.1:{server.server_port}/court','KBL_COURT_PROXY_TOKEN':'t'}):
            raw=b.court_prediction(image)
            from broadcast_court import infer
            return raw,infer(image,b.court_prediction)[0]
    def test_missing_server_key_leaves_court_for_manual_calibration(self):
        raw,court=self.ask(503,'서버의 코트 모델 설정이 없습니다.')
        self.assertEqual(raw,{'predictions':[]});self.assertFalse(court.get('imageToCourt'));self.assertNotEqual(court['status'],'provisional')
    def test_other_errors_still_stop(self):
        for code,detail in ((503,'점검 중'),(502,'코트 모델 응답 형식 오류.')):
            with self.assertRaises(RuntimeError):self.ask(code,detail)


if __name__=='__main__':unittest.main()
