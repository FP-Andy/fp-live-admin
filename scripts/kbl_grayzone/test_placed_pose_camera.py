import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import broadcast_pose
import broadcast_reconstruction
import pose_variant
import video_map_camera
import video_pose_refit
import fit_pose
import pose_jobs
import review_flow


class PlacedPoseCameraTests(unittest.TestCase):
 def setUp(self):
  self.scene={'state':{'entities':[{'id':'p1','role':'player','x':2,'y':3}]}}
  self.person={'id':'p1','role':'player','spatialEligible':False,'keypoints':[[1,2] for _ in range(17)],'scores':[.9]*17,'depth':[0]*17,'manualJoints':{'8':[1,2]}}
  self.pose={'people':[self.person],'anchors':[]}
  self.frame={'courtRevision':'reviewed'};self.packet={'width':1920,'height':1080}
  self.camera={'source':'saved-map-and-image-footpoints','K':[[1,0,0],[0,1,0],[0,0,1]]}
  self.provenance={'method':'saved-map-and-image-footpoints','courtRevision':'reviewed'}
  self.context=patch.object(broadcast_reconstruction,'context',return_value=(None,None,self.packet,self.frame));self.context.start();self.addCleanup(self.context.stop)

 def test_unstable_court_uses_reviewed_map_camera(self):
  with patch.object(broadcast_pose,'camera_inputs',side_effect=ValueError('중계 코트 카메라 추정이 불안정합니다. 코트 보정을 확인하세요.')),patch.object(video_map_camera,'estimate',return_value=(self.camera,self.provenance)) as estimate:
   anchors,camera,provenance=pose_variant.placed_people_camera('case','review-2',self.scene,self.pose)
  self.assertEqual(anchors,[]);self.assertEqual(camera,self.camera);self.assertEqual(provenance,self.provenance)
  estimate.assert_called_once_with(self.frame,self.packet,self.scene)

 def test_missing_landmarks_do_not_bypass_calibration(self):
  with patch.object(broadcast_pose,'camera_inputs',side_effect=ValueError('코트 보정점이 부족합니다.')),patch.object(video_map_camera,'estimate') as estimate:
   with self.assertRaisesRegex(ValueError,'보정점이 부족'):pose_variant.placed_people_camera('case','review-2',self.scene,self.pose)
   estimate.assert_not_called()

 def test_unsafe_map_estimate_still_blocks(self):
  with patch.object(broadcast_pose,'camera_inputs',side_effect=ValueError('중계 코트 카메라 추정이 불안정합니다. 코트 보정을 확인하세요.')),patch.object(video_map_camera,'estimate',side_effect=ValueError('2D 위치와 중계 화면의 차이가 큽니다.')):
   with self.assertRaisesRegex(ValueError,'차이가 큽니다'):pose_variant.placed_people_camera('case','review-2',self.scene,self.pose)

 def test_existing_validated_pose_camera_is_preserved(self):
  self.pose['camera']={'source':'existing'}
  with patch.object(broadcast_pose,'camera_inputs',side_effect=ValueError('중계 코트 카메라 추정이 불안정합니다. 코트 보정을 확인하세요.')),patch.object(video_map_camera,'estimate') as estimate:
   _,camera,_=pose_variant.placed_people_camera('case','review-2',self.scene,self.pose)
   self.assertEqual(camera,{'source':'existing'});estimate.assert_not_called()

 def test_lift_uses_same_validated_camera_and_keeps_manual_joints(self):
  def fit(frame):
   self.assertEqual(frame['cameraOverride'],self.camera)
   self.assertEqual(frame['people'][0]['manualJoints'],{'8':[1,2]})
   return frame
  built={**self.person,'accepted':True,'spatialEligible':True,'meshKey':'mesh1'}
  with patch.object(pose_variant,'placed_people_camera',return_value=([],self.camera,self.provenance)),patch.object(fit_pose,'fit',side_effect=fit),patch.object(video_pose_refit,'prepare',side_effect=lambda scene,fitted:fitted),patch.object(video_pose_refit,'build',return_value=({'people':[built]},{'assets':{'mesh1':{'geometry':'test'}}})):
   pose,mesh,audit=pose_variant.lift_placed_people('case','review-2',self.scene,self.pose,{'assets':{}},'/tmp/test-only')
  self.assertEqual(pose['camera'],self.camera);self.assertEqual(pose['videoCameraProvenance'],self.provenance)
  self.assertEqual(pose['people'][0]['manualJoints'],{'8':[1,2]});self.assertIn('mesh1',mesh['assets'])
  self.assertEqual(audit['p1']['cameraSource'],'saved-map-and-image-footpoints')

 def test_only_current_matching_review_can_supply_low_confidence_joint(self):
  self.person['scores'][6]=.24
  record={'jobId':'job1','reviewedPeople':{'p1':{'role':'player','keypoints':self.person['keypoints'],'visibility':[0]*6+[1]+[0]*10}}}
  expected={'6':{'visibility':1,'source':'reviewed-2d-visibility'}}
  self.assertEqual(pose_variant.reviewed_low_confidence_joints(self.person,record,'job1'),expected)
  self.assertEqual(pose_variant.reviewed_low_confidence_joints(self.person,record,'old-job'),{})
  bad={**record,'reviewedPeople':{'p1':{**record['reviewedPeople']['p1'],'keypoints':[[9,9]]*17}}}
  self.assertEqual(pose_variant.reviewed_low_confidence_joints(self.person,bad,'job1'),{})
  record['reviewedPeople']['p1']['visibility'][6]=0
  self.assertEqual(pose_variant.reviewed_low_confidence_joints(self.person,record,'job1'),{})

 def test_reviewed_occluded_joint_is_audited_without_changing_manual_edits(self):
  self.pose['jobId']='job1';self.person['scores'][6]=.24
  record={'jobId':'job1','reviewedPeople':{'p1':{'role':'player','keypoints':self.person['keypoints'],'visibility':[0]*6+[1]+[0]*10}}}
  def fit(frame):
   self.assertEqual(frame['people'][0]['manualJoints'],{'8':[1,2],'6':[1,2]})
   return frame
  def build(fitted,path,prefix):
   person={**fitted['people'][0],'accepted':True,'meshKey':'mesh1'}
   return {'people':[person]},{'assets':{'mesh1':{'geometry':'test'}}}
  with patch.object(broadcast_pose,'current',return_value=record),patch.object(pose_variant,'placed_people_camera',return_value=([],self.camera,self.provenance)),patch.object(fit_pose,'fit',side_effect=fit),patch.object(video_pose_refit,'prepare',side_effect=lambda scene,fitted:fitted),patch.object(video_pose_refit,'build',side_effect=build):
   pose,mesh,audit=pose_variant.lift_placed_people('case','review-2',self.scene,self.pose,{'assets':{}},'/tmp/test-only')
  self.assertEqual(pose['people'][0]['manualJoints'],{'8':[1,2]})
  self.assertEqual(audit['p1']['reviewedImageJoints']['6']['visibility'],1)
  self.assertTrue(any('Occluded reviewed' in text for text in pose['limitations']))
  self.assertEqual(self.person['manualJoints'],{'8':[1,2]})

class RefereePlacementVariantTests(unittest.TestCase):
 def test_only_referee_changes_preserve_verified_player_variant(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);case='case';event='review-1';capture='a'*24;variant='b'*24
   before={'entities':[{'id':'p1','role':'player','x':2,'y':3,'bodyHeading':.5},
                       {'id':'r1','role':'referee','x':4,'y':5,'bodyHeading':0}]}
   after=copy.deepcopy(before);after['entities'][1]['x']=8
   after['entities'].append({'id':'r2','role':'referee','x':9,'y':7,'bodyHeading':0})
   base={'jobId':'job','meshSha256':'original','people':[{'id':'p1'}]}
   assets={'player':{'geometry':'verified'}};sha=pose_variant.mesh_digest(assets)
   pose={'people':[{'id':'p1','accepted':True,'spatialEligible':True,'meshKey':'player'}],'meshSha256':sha}
   meta={'caseId':case,'eventId':event,'variantId':variant,'basePoseJobId':'job','baseMeshSha256':'original',
         'sourceCaptureId':capture,'stateSignature':pose_variant.state_signature(before),'poseDigest':pose_variant.digest(pose)}
   folder=root/'reconstructions'/event/'pose-variants'/variant;folder.mkdir(parents=True)
   for name,value in [('meta.json',meta),('pose.json',pose),('meshes.json',{'schema':'kbl-mpfb-mesh/v1','geometrySha256':sha,'assets':assets})]:
    (folder/name).write_text(json.dumps(value))
   source=root/'reconstructions'/event/capture/'scene.json';source.parent.mkdir();source.write_text(json.dumps({'captureId':capture,'state':before}))
   with patch.dict(pose_variant.case_store.CASES,{case:root}):
    self.assertEqual(pose_variant.load(case,event,variant,after,base)[0],pose)
    changed=copy.deepcopy(after);changed['entities'][0]['bodyHeading']=1.0
    with self.assertRaisesRegex(RuntimeError,'배치·방향'):pose_variant.load(case,event,variant,changed,base)
    source.write_text(json.dumps({'captureId':capture,'state':after}))
    with self.assertRaisesRegex(RuntimeError,'배치·방향'):pose_variant.load(case,event,variant,after,base)


class UnstableCameraJointReviewTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.case='test-case';self.event='review-2';self.root=Path(self.tmp.name)
  self.case_data={'revision':1};self.event_data={'broadcast':{'durationSeconds':10,'file':'source.mp4'}}
  self.frame={'frameIndex':90,'courtRevision':'court-a','floorPositions':[{'id':'p1','role':'player','xy':[12,4]}],
              'boxes':[{'id':'p1','roleHint':'player','box':[.1,.1,.2,.2]}]}
  self.packet={'datasetId':'dataset','inputSha256':'source','fps':30,'width':1920,'height':1080}
  self.context=(self.case_data,self.event_data,self.packet,self.frame)
  self.cases=patch.dict(broadcast_pose.CASES,{self.case:self.root});self.cases.start();self.addCleanup(self.cases.stop)
  self.ctx=patch.object(broadcast_reconstruction,'context',return_value=self.context);self.ctx.start();self.addCleanup(self.ctx.stop)

 def test_unstable_camera_creates_image_only_job_without_changing_floor(self):
  original=copy.deepcopy(self.frame['floorPositions'])
  def submit(data,clip,scene,media,**kwargs):
   self.assertEqual(data['anchors'],[]);self.assertIsNone(kwargs['camera_override'])
   p=data['people'][0];self.assertFalse(p['spatialEligible']);self.assertIsNone(p['x']);self.assertIsNone(p['y'])
   return {'jobId':'a'*24,'state':'queued'}
  with patch.object(broadcast_pose,'current',return_value=None),patch.object(broadcast_reconstruction,'current',return_value=None),patch.object(broadcast_pose,'camera_inputs',side_effect=ValueError('중계 코트 카메라 추정이 불안정합니다. 코트 보정을 확인하세요.')),patch.object(pose_jobs,'submit',side_effect=submit):
   result=broadcast_pose.submit(self.case,self.event,{'selectionRevision':1})
  self.assertEqual(self.frame['floorPositions'],original)
  self.assertIn('불안정',result['cameraWarning']);self.assertEqual(result['courtRevision'],'court-a')

 def test_other_camera_errors_remain_blocking(self):
  with patch.object(broadcast_pose,'current',return_value=None),patch.object(broadcast_reconstruction,'current',return_value=None),patch.object(broadcast_pose,'camera_inputs',side_effect=ValueError('코트 보정점이 부족합니다.')),patch.object(pose_jobs,'submit') as submit:
   with self.assertRaisesRegex(ValueError,'보정점이 부족'):broadcast_pose.submit(self.case,self.event,{'selectionRevision':1})
   submit.assert_not_called()

 def test_image_only_review_survives_saved_floor_and_new_court_revision(self):
  person=broadcast_pose.pose_people(self.packet,self.frame)[0]
  person.update(x=None,y=None,spatialEligible=False)
  result={'poseSource':'image-only-inferred','people':[person]}
  record={'jobId':'a'*24,'frameIndex':90,'datasetId':'dataset','inputSha256':'source','courtRevision':'court-a'}
  path=broadcast_pose.path(self.case,self.event);path.parent.mkdir(parents=True)
  pose_jobs.write(path,record)
  with patch.object(pose_jobs,'status',return_value={'state':'complete','result':result}):
   self.assertIsNotNone(broadcast_pose.current(self.case,self.event))
   self.frame['courtRevision']='court-b'
   self.assertTrue(broadcast_pose.current(self.case,self.event)['imageOnlyAfterCourtReview'])
   self.frame['boxes'][0]['box']=[.2,.1,.3,.2]
   self.assertIsNone(broadcast_pose.current(self.case,self.event))

 def test_reviewed_pose_survives_new_referee_and_changed_court_position(self):
  self.frame['boxes'].append({'id':'ref','roleHint':'referee','box':[.3,.1,.4,.2]})
  people=broadcast_pose.pose_people(self.packet,self.frame)
  people[0].update(accepted=True,meshKey='reviewed-player',manualJoints={'8':[10,20]})
  people[1].update(accepted=False)
  result={'poseSource':'inferred','people':people,'jobId':'a'*24,'meshSha256':'mesh-sha'}
  record={'jobId':'a'*24,'frameIndex':90,'datasetId':'dataset','inputSha256':'source','courtRevision':'court-a',
          'reviewedPeople':{'p1':{'reviewed':True,'visibility':[2]*17}}}
  path=broadcast_pose.path(self.case,self.event);path.parent.mkdir(parents=True);pose_jobs.write(path,record)
  scene=self.root/'reconstructions'/self.event/'current.json';scene.parent.mkdir(parents=True)
  entities=[{'id':'p1','role':'player','x':13,'y':5,'positionSource':'bbox-footpoint-proxy'},
            {'id':'ref','role':'referee','x':7,'y':8,'positionSource':'manual'}]
  scene.write_text(__import__('json').dumps({'frameIndex':90,'datasetId':'dataset','state':{'entities':entities}}))
  with patch.object(pose_jobs,'status',return_value={'state':'complete','result':result}):
   current=broadcast_pose.current(self.case,self.event)
   self.assertEqual(current['jobId'],record['jobId']);self.assertEqual(current['reviewedPeople'],record['reviewedPeople'])
   self.assertEqual(current['job']['result']['people'][0]['manualJoints'],{'8':[10,20]})
   objects={'frameIndex':90,'datasetId':'dataset','inputSha256':'source','objects':[{'id':'p1','role':'player','excluded':False,'hasFloorPosition':True},{'id':'ref','role':'referee','excluded':False,'hasFloorPosition':False}]}
   base=review_flow.digest([90,'dataset','source'])
   checks={'objects':{'token':base},'joints':{'token':review_flow.digest([base,record['jobId'],record['reviewedPeople']])}}
   saved={'captureId':'saved','poseJobId':record['jobId'],'state':{'entities':entities}}
   event={'id':self.event,'number':1,'quarter':1,'gameClock':'8:04'}
   with patch.object(review_flow.broadcast_objects,'view',return_value=objects),patch.object(broadcast_reconstruction,'current',return_value=saved):
    state=review_flow.event_state(self.case,event,checks)
   self.assertTrue(state['stages']['joints']['complete']);self.assertTrue(state['stages']['spatial']['available'])
   self.assertEqual(state['unresolvedSpatialIds'],[])
   with patch.object(broadcast_pose,'once',return_value=('mesh-sha','mesh-sha')):
    self.assertIs(broadcast_pose.validate_pose(self.case,self.event,record['jobId'],entities),result)
    with self.assertRaisesRegex(RuntimeError,'역할'):
     broadcast_pose.validate_pose(self.case,self.event,record['jobId'],[{**entities[0],'role':'referee'},entities[1]])
   self.frame['boxes'][0]['box']=[.2,.1,.3,.2]
   self.assertIsNone(broadcast_pose.current(self.case,self.event))


class MirroredCourtTest(unittest.TestCase):
 """Court x-right/y-near/z-up is mirrored; chest and limb sides must follow it."""
 def torso(self,left,right):
  import numpy as np
  xyz=np.zeros((17,3));xyz[5,:2]=left;xyz[6,:2]=right;xyz[11,:2]=[v*.7 for v in left];xyz[12,:2]=[v*.7 for v in right];return xyz
 def test_heading_is_where_the_chest_points(self):
  import math
  from fit_pose import body_direction
  usable=[True]*17
  # Facing the camera (near side, +Y) the left shoulder is on screen right (+X).
  near=body_direction(self.torso((.2,0),(-.2,0)),usable,True)
  self.assertEqual(near['status'],'estimated');self.assertAlmostEqual(math.degrees(near['heading']),90)
  # Facing the right basket (+X) the left shoulder is on the far side (-Y).
  self.assertAlmostEqual(body_direction(self.torso((0,-.2),(0,.2)),usable,True)['heading'],0)
  self.assertAlmostEqual(abs(body_direction(self.torso((0,-.2),(0,.2)),usable)['heading']),math.pi)
 def test_rig_side_follows_the_mirrored_court(self):
  import ast
  tree=ast.parse(Path(__file__).with_name('build_pose_assets.py').read_text());scope={}
  body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('rig_side','rig_bone')];self.assertEqual(len(body),2)
  exec(compile(ast.Module(body=body,type_ignores=[]),'rig','exec'),scope)
  self.assertEqual(scope['rig_bone']('calf_l',{'mirroredCourt':True}),'calf_r')
  self.assertEqual(scope['rig_bone']('upperarm_r',{'mirroredCourt':True}),'upperarm_l')
  self.assertEqual(scope['rig_bone']('calf_l',{}),'calf_l')
 def test_prepare_uses_saved_heading_and_camera_handedness(self):
  import video_pose_refit as refit
  person={'id':'p1','role':'player','accepted':True,'bodyHeading':3.,'directions':{}}
  scene={'state':{'entities':[{'id':'p1','role':'player','x':1,'y':1,'bodyHeading':.5}]}}
  pose={'model':'m','modelSha256':'s','people':[person],'camera':{'worldToCamera':[[1,0,0],[0,1,0],[0,0,-1]]}}
  out=refit.prepare(scene,pose)['frames'][0]['people'][0]
  self.assertEqual((out['bodyHeading'],out['mirroredCourt']),(.5,True));self.assertNotIn('mirroredCourt',person)
 def test_old_limbs_are_not_kept_under_a_different_heading(self):
  import math
  import video_pose_refit as refit
  def person(key,built):return {'id':'p1','role':'player','accepted':True,'meshKey':key,'bodyHeading':built,'meshBodyHeading':built}
  def run(built,**extra):
   scene={'state':{'entities':[{'id':'p1','role':'player','x':1,'y':1,'bodyHeading':0.}]}}
   rows={'people':[{**person('old',built),**extra}]};chosen={}
   refit.align_remaining(scene,rows,[({'people':[person('new',0.)]},{})],{'old':{},'new':{}},chosen,None);return rows['people'][0]['meshKey'],chosen
  key,chosen=run(math.pi);self.assertEqual(key,'new');self.assertEqual(chosen['p1']['criterion'],'saved-heading-consistency-v1')
  self.assertEqual(run(math.radians(20)),('old',{}))
  self.assertEqual(run(math.pi,manualArms3D={'l':{}}),('old',{}))

class PlacedPlayerRefitTest(unittest.TestCase):
 def test_placing_one_player_still_refits_everyone(self):
  import case_store,pose_variant,broadcast_pose,broadcast_reconstruction,pose_jobs,video_pose_refit as refit
  with tempfile.TemporaryDirectory() as name:
   root=Path(name);case='case-a';job='a'*24;(root/'jobs'/job).mkdir(parents=True);(root/'jobs'/job/'meshes.json').write_text('{"assets":{}}')
   (root/case/'reconstructions/review-1').mkdir(parents=True)
   scene={'captureId':'b'*24,'poseJobId':job,'state':{'entities':[{'id':'p1','role':'player','x':1,'y':1,'bodyHeading':0.}]}}
   base={'jobId':job,'meshSha256':'m','people':[{'id':'p1','role':'player'}]}
   lifted={**base,'people':[{'id':'p1','role':'player','meshKey':'placed'}]};seen=[]
   def select(s,working,mesh,candidates,**kw):
    seen.append(working);return working,{'assets':mesh['assets']},{'p1':{'method':'refit-1'}}
   with patch.dict(case_store.CASES,{case:root/case}),patch.object(broadcast_reconstruction,'current',return_value=scene),\
        patch.object(broadcast_pose,'validate_pose',return_value=base),patch.object(pose_jobs,'folder',lambda j:root/'jobs'/j),\
        patch.object(pose_variant.storage_policy,'scratch_dir',return_value=str(root)),\
        patch.object(pose_variant,'lift_placed_people',return_value=(lifted,{'assets':{'placed':{}}},{'p1':{'method':'placed'},'p2':{'method':'placed'}})),\
        patch.object(refit,'prepare',return_value={'frames':[{}]}),patch.object(refit,'orientation_probe_fitted',return_value=None),\
        patch.object(refit,'build',return_value=({'people':[]},{'assets':{}})),patch.object(refit,'optimize',return_value=({},0)),patch.object(refit,'select',select):
    out=pose_variant.create(case,'review-1','b'*24)
   self.assertEqual(seen,[lifted]);self.assertEqual(out['selectedCount'],2)

if __name__=='__main__':unittest.main()
