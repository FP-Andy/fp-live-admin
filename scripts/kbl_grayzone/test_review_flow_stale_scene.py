import json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import review_flow as flow

class StaleSceneFlowTests(unittest.TestCase):
 def test_manual_placements_survive_stale_court_but_scene_is_not_complete(self):
  objects={'frameIndex':11,'datasetId':'data','inputSha256':'sha','objects':[
   {'id':'ref','role':'referee','excluded':False,'hasFloorPosition':False},
   {'id':'player','role':'player','excluded':False,'hasFloorPosition':False}]}
  pose={'job':{'state':'complete','result':{'people':[]}},'jobId':'pose'}
  saved={'courtStale':True,'state':{'entities':[
   {'id':'ref','role':'referee','positionSource':'manual'},
   {'id':'player','role':'player','positionSource':'manual'}]}}
  def current(case,event,strict=False):
   if strict:raise RuntimeError('코트 보정이 변경됐습니다.')
   return saved
  event={'id':'review-3','number':3,'quarter':3,'gameClock':'3:29'}
  with patch.object(flow.broadcast_objects,'view',return_value=objects),patch.object(flow.broadcast_pose,'current',return_value=pose),\
       patch.object(flow.broadcast_reconstruction,'current',side_effect=current):
   result=flow.event_state('case',event,{})
  self.assertEqual(result['unresolvedSpatialIds'],[])
  self.assertFalse(result['stages']['spatial']['ready'])
  self.assertFalse(result['stages']['spatial']['complete'])

 def test_old_placement_does_not_satisfy_changed_role(self):
  objects={'frameIndex':1,'datasetId':'data','inputSha256':'sha','objects':[
   {'id':'person','role':'referee','excluded':False,'hasFloorPosition':False}]}
  saved={'state':{'entities':[{'id':'person','role':'player','positionSource':'manual'}]}}
  event={'id':'review-1','number':1,'quarter':1,'gameClock':'1:00'}
  def current(case,event,strict=False):
   if strict:raise RuntimeError('장면 변경')
   return saved
  with patch.object(flow.broadcast_objects,'view',return_value=objects),patch.object(flow.broadcast_pose,'current',return_value=None),\
       patch.object(flow.broadcast_reconstruction,'current',side_effect=current):
   result=flow.event_state('case',event,{})
  self.assertEqual(result['unresolvedSpatialIds'],['person'])

class UnchangedReviewReuseTests(unittest.TestCase):
 """바뀐 판독만 다시 읽고, 그 판독이 쓰는 파일이 하나라도 바뀌면 반드시 다시 읽는다."""
 def setUp(self):
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)/'case';self.store=Path(tmp.name)/'pose'
  self.put('uniforms.json','{}');self.put('selections.json','{}')
  for n in (1,2,10):
   self.put(f'broadcast-objects/review-{n}/7/current.json','{}');self.put(f'reconstructions/review-{n}/current.json','{}')
   self.put(f'broadcast-pose/review-{n}.json',json.dumps({'jobId':f'job{n}'}))
   (self.store/f'job{n}').mkdir(parents=True);(self.store/f'job{n}/status.json').write_text('{}')
  self.events=[{'id':f'review-{n}','number':n} for n in (1,2,10)];self.read=[]
  import pose_jobs
  def facts(key,event):self.read.append(event['number']);return {'id':event['id']}
  for p in (patch.dict(flow.case_store.CASES,{'case':self.root}),patch.object(pose_jobs,'STORE',self.store),patch.object(flow,'read_facts',side_effect=facts),patch.dict(flow._FACTS,clear=True)):
   p.start();self.addCleanup(p.stop)
 def put(self,name,text):
  p=self.root/name;p.parent.mkdir(parents=True,exist_ok=True);t=p.with_name(p.name+'.tmp');t.write_text(text);os.replace(t,p)
 def look(self):
  self.read.clear();marks=flow.file_marks('case')
  for e in self.events:flow.event_facts('case',e,marks)
  return list(self.read)
 def test_only_changed_review_is_read_again(self):
  self.assertEqual(self.look(),[1,2,10]);self.assertEqual(self.look(),[])
  self.put('broadcast-objects/review-1/7/current.json','{} ');self.assertEqual(self.look(),[1])
  self.put('broadcast-court/review-10-7.json','{}');self.assertEqual(self.look(),[10])
  self.put('reconstructions/review-2/abc/map.jpg','x');self.assertEqual(self.look(),[2])
  (self.store/'job2/status.json').write_text('{"state":"complete"}');self.assertEqual(self.look(),[2])
  self.events[0]['selectedBroadcastFrame']=9;self.assertEqual(self.look(),[1])
  self.assertEqual(self.look(),[])
 def test_same_size_replacement_and_removal_are_noticed(self):
  self.look();self.put('reconstructions/review-1/current.json','[]');self.assertEqual(self.look(),[1])
  (self.root/'reconstructions/review-1/current.json').unlink();self.assertEqual(self.look(),[1])
 def test_shared_file_reads_every_review_but_confirmations_do_not(self):
  self.look();self.put('uniforms.json','{"home":1}');self.assertEqual(self.look(),[1,2,10])
  self.put('review-flow.json','{}');self.assertEqual(self.look(),[])
 def test_returned_facts_cannot_change_the_kept_copy(self):
  marks=flow.file_marks('case');flow.event_facts('case',self.events[0],marks)['id']='바뀜'
  self.assertEqual(flow.event_facts('case',self.events[0],marks)['id'],'review-1')

if __name__=='__main__':unittest.main()
