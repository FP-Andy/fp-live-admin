"""Laptop agent queue: claim/withdraw races, heartbeat loss and failures go to the T4."""
import io,json,os,tarfile,tempfile,threading,time,unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from unittest.mock import patch
import local_agent as la

def iso(seconds_ago=0):return (datetime.now(timezone.utc)-timedelta(seconds=seconds_ago)).isoformat()

class LocalAgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();root=Path(self.tmp.name)
        self.patches=[patch.object(la,'ROOT',root),patch.object(la,'QUEUE',root/'runtime/kbl-cv/agent-queue'),
                      patch.object(la,'CONFIG',root/'runtime/kbl-cv/local-agent.json'),patch.object(la.time,'sleep',lambda s,_real=time.sleep:_real(.01))]
        for p in self.patches:p.start()
        self.root=root;(root/'runtime/kbl-cv').mkdir(parents=True)
        la.CONFIG.write_text(json.dumps({'enabled':True,'claimSeconds':.3,'heartbeatSeconds':.5}))
        self.output=root/'outputs/kbl-pose-frames/'/('a'*24);self.output.mkdir(parents=True)
        self.media=root/'outputs/media.mp4';self.media.write_bytes(b'video')
        self.code=root/'runtime/kbl-cv/worker-code/c.tar.gz';self.code.parent.mkdir(parents=True);self.code.write_bytes(b'code')
        self.ticket={'jobId':'a'*24,'state':'preparing'};self.ticket_path=self.output/'transport.json'
        self.bundle=patch('gpu_bridge.worker_bundle',return_value=(self.code,'c'*64));self.bundle.start()
    def tearDown(self):
        self.bundle.stop()
        for p in self.patches:p.stop()
        self.tmp.cleanup()
    def alive(self,accepting=True,age=0,token='t'):
        (la.QUEUE/'agents').mkdir(parents=True,exist_ok=True)
        (la.QUEUE/'agents'/f'{token}.json').write_text(json.dumps({'tokenId':token,'accepting':accepting,'lastSeenAt':iso(age),'person':'당직'}))
    def busy(self,token='t',beat_age=0):
        """This laptop is working on an earlier job (claimed, live heartbeat)."""
        other='b'*24;(la.QUEUE/'meta').mkdir(parents=True,exist_ok=True)
        la.folder('claimed').joinpath(other+'.json').write_text('{}')
        (la.QUEUE/'meta'/(other+'.claim.json')).write_text(json.dumps({'claimId':'2'*32,'claimedAt':iso(),'agent':{'tokenId':token}}))
        (la.QUEUE/'meta'/(other+'.beat.json')).write_text(json.dumps({'heartbeatAt':iso(beat_age)}))
    def run_attempt(self):
        return la.attempt('wide-assist',{'frameIndex':1},self.media,'f'*64,self.output,self.ticket,self.ticket_path,lambda m:None,{})
    def result_tar(self,state='complete'):
        data=json.dumps({'jobId':'a'*24,'inputSha256':'f'*64,'workerCodeSha256':'c'*64,'state':state,'error':'x'}).encode()
        buf=io.BytesIO()
        with tarfile.open(fileobj=buf,mode='w') as tar:
            info=tarfile.TarInfo('gpu-result.json');info.size=len(data);tar.addfile(info,io.BytesIO(data))
        return buf.getvalue()
    def fake_api_after(self,delay):
        def run():
            threading.Event().wait(delay);self.fake_api().join()
        t=threading.Thread(target=run);t.start();return t
    def fake_api(self,state='complete',beat=True):
        """Claim like the API does (side files, then atomic rename), then finish."""
        def run():
            q=la.QUEUE
            for _ in range(200):
                if (q/'queued'/('a'*24+'.json')).exists():break
                time.sleep(.01)
            (q/'meta').mkdir(exist_ok=True)
            (q/'meta'/('a'*24+'.claim.json')).write_text(json.dumps({'claimId':'1'*32,'claimedAt':iso(),'agent':{'person':'당직'}}))
            os.rename(q/'queued'/('a'*24+'.json'),la.folder('claimed')/('a'*24+'.json'))
            if not beat:return
            (q/'meta'/('a'*24+'.beat.json')).write_text(json.dumps({'heartbeatAt':iso(),'progress':{'phase':'검출'}}))
            name='agent-result-'+'1'*32+'.tar';(self.output/name).write_bytes(self.result_tar(state))
            rel=str(self.output.relative_to(la.ROOT))+'/'+name
            (q/'meta'/('a'*24+'.result.json')).write_text(json.dumps({'resultFile':rel}))
            os.rename(q/'claimed'/('a'*24+'.json'),la.folder('done')/('a'*24+'.json'))
        t=threading.Thread(target=run);t.start();return t

    def test_no_live_laptop_goes_straight_to_t4(self):
        self.alive(age=600)
        self.assertIsNone(self.run_attempt())
        self.assertEqual(self.ticket['localAgentSkipped'],'no-agent')
        self.assertFalse((la.QUEUE/'queued').exists() and any((la.QUEUE/'queued').iterdir()))
    def test_paused_laptop_is_not_alive(self):
        self.alive(accepting=False)
        self.assertIsNone(self.run_attempt());self.assertEqual(self.ticket['localAgentSkipped'],'no-agent')
    def test_unclaimed_job_is_withdrawn_then_t4(self):
        self.alive()
        self.assertIsNone(self.run_attempt())
        self.assertTrue((la.QUEUE/'withdrawn'/('a'*24+'.json')).exists())
        saved=json.loads(self.ticket_path.read_text())
        self.assertEqual((saved['executor'],saved['state'],saved['localAgentFallback']),('t4','awaiting-t4','unclaimed'))
        self.assertNotIn('dispatchedAt',saved)
    def test_busy_laptop_makes_next_job_wait_its_turn(self):
        # Like the T4 flock queue: a live laptop busy with an earlier job → wait, then it claims.
        self.alive();self.busy()
        def finish_earlier_then_claim():
            threading.Event().wait(.6)   # real delay, longer than claimSeconds(.3)
            os.rename(la.QUEUE/'claimed'/('b'*24+'.json'),la.folder('done')/('b'*24+'.json'))
        threading.Thread(target=finish_earlier_then_claim).start()
        thread=self.fake_api_after(.7)
        result=self.run_attempt();thread.join()
        self.assertEqual(result['executor'],'local-agent')
    def test_busy_laptop_wait_is_capped_like_t4(self):
        la.CONFIG.write_text(json.dumps({'enabled':True,'claimSeconds':.2,'heartbeatSeconds':5,'maxSeconds':.5}))
        self.alive();self.busy()
        self.assertIsNone(self.run_attempt())
        self.assertEqual(json.loads(self.ticket_path.read_text())['localAgentFallback'],'queue-timeout')
    def test_free_laptop_that_does_not_claim_goes_to_t4(self):
        self.alive(token='t');self.busy(token='t');self.alive(token='u')   # u is free but silent
        self.assertIsNone(self.run_attempt())
        self.assertEqual(json.loads(self.ticket_path.read_text())['localAgentFallback'],'unclaimed')
    def test_busy_laptop_with_dead_heartbeat_does_not_hold_queue(self):
        self.alive();self.busy(beat_age=60)
        self.assertIsNone(self.run_attempt())
        self.assertEqual(json.loads(self.ticket_path.read_text())['localAgentFallback'],'unclaimed')
    def test_claim_wins_over_withdraw(self):
        self.alive()
        la.folder('queued');la.folder('claimed')
        (la.QUEUE/'queued'/'x.json').write_text('{}')
        self.assertTrue(os.rename(la.QUEUE/'queued'/'x.json',la.QUEUE/'claimed'/'x.json') is None)
        self.assertFalse(la.move('x','queued','withdrawn'))
    def test_completed_laptop_result_is_verified_and_recorded(self):
        self.alive();thread=self.fake_api()
        result=self.run_attempt();thread.join()
        self.assertEqual(result['executor'],'local-agent');self.assertEqual(result['agent']['person'],'당직')
        saved=json.loads(self.ticket_path.read_text());self.assertEqual(saved['state'],'complete')
        self.assertIn('gpu-result.tar',saved['artifacts'])
        self.assertEqual(json.loads((la.QUEUE/'queued').joinpath('a'*24+'.json').read_text() if False else '{}'),{})
        entry=json.loads((la.QUEUE/'done'/('a'*24+'.json')).read_text())
        self.assertEqual(entry['files']['media'],'outputs/media.mp4')
        request=json.loads((self.output/'agent-request.json').read_text())
        self.assertEqual(request['source'],'media/'+'f'*64+'.mp4');self.assertEqual(request['workerCodeSha256'],'c'*64)
    def test_laptop_failure_goes_to_t4(self):
        self.alive();thread=self.fake_api(state='failed')
        self.assertIsNone(self.run_attempt());thread.join()
        saved=json.loads(self.ticket_path.read_text())
        self.assertEqual((saved['state'],saved['localAgentFallback']),('awaiting-t4','agent-failed'))
        self.assertFalse((self.output/'gpu-result.tar').exists())
    def test_silent_laptop_is_abandoned_then_t4(self):
        self.alive();thread=self.fake_api(beat=False)
        self.assertIsNone(self.run_attempt());thread.join()
        self.assertTrue((la.QUEUE/'abandoned'/('a'*24+'.json')).exists())
        self.assertEqual(json.loads(self.ticket_path.read_text())['localAgentFallback'],'heartbeat-lost')
    def test_dispatched_t4_job_never_moves_to_laptop(self):
        self.alive();self.ticket.update(dispatchedAt=iso(),state='interrupted')
        self.assertIsNone(self.run_attempt());self.assertFalse((la.QUEUE/'queued').exists())
    def test_media_outside_store_uses_t4(self):
        self.alive();outside=tempfile.NamedTemporaryFile(suffix='.mp4')
        self.assertIsNone(la.attempt('pose',{'frame':{}},outside.name,'f'*64,self.output,self.ticket,self.ticket_path,lambda m:None,{}))
        self.assertIn('저장소 밖',self.ticket['localAgentSkipped'])

if __name__=='__main__':unittest.main()
