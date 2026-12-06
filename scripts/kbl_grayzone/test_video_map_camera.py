import unittest
import cv2
import numpy as np
import video_map_camera


class MapCameraTests(unittest.TestCase):
 def test_camera_requires_reviewed_court(self):
  with self.assertRaisesRegex(ValueError,'검토된 코트'):
   video_map_camera.estimate({'court':{}},{'width':1920,'height':1080},{'state':{'entities':[]}})

 def test_camera_does_not_invent_missing_image_correspondences(self):
  from broadcast_geometry import FLOOR_POINTS
  landmarks=[{'class_id':k,'x':100+i*50,'y':300+i*20} for i,k in enumerate(list(FLOOR_POINTS)[:6])]
  frame={'court':{'visuallyReviewed':True,'landmarks':landmarks},'boxes':[]}
  scene={'state':{'entities':[{'id':str(i),'role':'player','x':i,'y':i+1} for i in range(8)]}}
  with self.assertRaisesRegex(ValueError,'인물이 부족'):
   video_map_camera.estimate(frame,{'width':1920,'height':1080},scene)

 def narrow_broadcast_scene(self):
  from broadcast_geometry import FLOOR_POINTS
  k=np.array([[10500.,0,960],[0,10500.,540],[0,0,1.]])
  rotation=np.array([-1.23,-.01,0.]);translation=np.array([-15.,-.35,110.])
  def project(points):
   return cv2.projectPoints(np.array(points,dtype=np.float64),rotation,translation,k,None)[0].reshape(-1,2)
  ids=[15,18,12,16,17,22,10]
  pixels=project([[*FLOOR_POINTS[i],0] for i in ids])
  landmarks=[{'class_id':i,'x':float(p[0]),'y':float(p[1])} for i,p in zip(ids,pixels)]
  xy=[[13,5],[17,1],[19,6],[14,3],[21,2],[19,8],[11,12]]
  feet=project([[x,y,0] for x,y in xy])
  frame={'court':{'visuallyReviewed':True,'landmarks':landmarks},'courtRevision':'synthetic',
         'boxes':[{'id':str(i),'footpointPixels':p.tolist()} for i,p in enumerate(feet)]}
  scene={'state':{'entities':[{'id':str(i),'role':'player','x':p[0],'y':p[1]} for i,p in enumerate(xy)]}}
  return frame,scene

 def test_narrow_broadcast_focal_length_passes_geometry_checks(self):
  frame,scene=self.narrow_broadcast_scene()
  camera,provenance=video_map_camera.estimate(frame,{'width':1920,'height':1080},scene)
  self.assertGreater(camera['K'][0][0],10000)
  self.assertLess(provenance['placementMaxPixels'],1)
  self.assertTrue(provenance['provisional'])

 def test_large_individual_identity_mismatch_fails_closed(self):
  frame,scene=self.narrow_broadcast_scene()
  frame['boxes'][0]['footpointPixels'][0]+=500
  with self.assertRaisesRegex(ValueError,'인물과 중계 화면의 연결 차이'):
   video_map_camera.estimate(frame,{'width':1920,'height':1080},scene)

if __name__=='__main__':unittest.main()
