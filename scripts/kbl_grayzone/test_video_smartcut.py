"""Smart-cut assembly: frame counts, bit-exact copied GOPs, A/V layout, fallback triggers."""
import shutil,subprocess,tempfile,unittest
from pathlib import Path

import cv2,numpy as np

import video_smartcut

FFMPEG=shutil.which('ffmpeg')


def make(path,seconds,pattern='testsrc2',keyint=30,extra=(),audio=True):
 cmd=[FFMPEG,'-y','-hide_banner','-loglevel','error','-f','lavfi','-i',f'{pattern}=size=1920x1080:rate=30:duration={seconds}']
 if audio:cmd+=['-f','lavfi','-i',f'sine=frequency=440:sample_rate=48000:duration={seconds}']
 cmd+=['-c:v','libx264','-preset','ultrafast','-pix_fmt','yuv420p','-g',str(keyint),'-keyint_min',str(keyint),'-sc_threshold','0']+list(extra)
 cmd+=(['-c:a','aac','-b:a','128k'] if audio else ['-an'])+[str(path)]
 subprocess.run(cmd,check=True)


def frames(path):
 cap=cv2.VideoCapture(str(path));n=round(cap.get(cv2.CAP_PROP_FRAME_COUNT));cap.release();return n


def frame(path,i):
 cap=cv2.VideoCapture(str(path));cap.set(cv2.CAP_PROP_POS_FRAMES,i);ok,f=cap.read();cap.release()
 assert ok,(path,i);return f


@unittest.skipUnless(FFMPEG and shutil.which('ffprobe'),'ffmpeg/ffprobe required')
class SmartCutTest(unittest.TestCase):
 def setUp(self):
  self.dir=Path(tempfile.mkdtemp(prefix='smartcut-test-'))
  self.insert=self.dir/'insert.mp4'
  make(self.insert,3,'testsrc',keyint=250,extra=['-profile:v','high'],audio=False)

 def tearDown(self):shutil.rmtree(self.dir,ignore_errors=True)

 def assemble(self,source,idx):
  count=frames(source);n=frames(self.insert);out=self.dir/'out.mp4'
  splice=video_smartcut.assemble(FFMPEG,source,self.insert,idx,count,n,True,out,self.dir/'work',threads=1)
  return out,splice,count,n

 def test_baseline_broadcast_clip_is_spliced_and_copies_are_exact(self):
  source=self.dir/'source.mp4';make(source,10,extra=['-profile:v','baseline','-bf','0'])
  out,splice,count,n=self.assemble(source,77)
  self.assertEqual((splice['ka'],splice['kb'],splice['cut']),(60,90,78))
  self.assertEqual(frames(out),count+n)
  for a,b in video_smartcut.copied_frame_pairs(splice,count,n):
   self.assertTrue(np.array_equal(frame(source,a),frame(out,b)),(a,b))
  # Insert lands right after the selected frame; source resumes after it.
  self.assertLess(float(np.abs(frame(out,78).astype(np.float32)-frame(self.insert,0).astype(np.float32)).mean()),8)
  self.assertLess(float(np.abs(frame(out,78+n).astype(np.float32)-frame(source,78).astype(np.float32)).mean()),8)
  self.assertLessEqual(splice['interleaveSkewSeconds'],video_smartcut.MAX_SKEW)
  probe=subprocess.run(['ffprobe','-v','error','-show_entries','stream=codec_type','-of','csv=p=0',str(out)],capture_output=True,text=True,check=True).stdout.split()
  self.assertEqual(sorted(probe),['audio','video'])
  subprocess.run([FFMPEG,'-v','error','-i',str(out),'-f','null','-'],check=True)

 def test_cut_on_keyframe(self):
  source=self.dir/'source.mp4';make(source,6,extra=['-profile:v','baseline','-bf','0'])
  out,splice,count,n=self.assemble(source,89)   # cut = 90 = keyframe
  self.assertEqual((splice['ka'],splice['kb']),(90,90))
  self.assertEqual(frames(out),count+n)

 def test_b_frames_fall_back(self):
  source=self.dir/'source.mp4';make(source,4,extra=['-profile:v','main','-bf','2'])
  with self.assertRaises(video_smartcut.Fallback):self.assemble(source,40)

 def test_long_gop_falls_back(self):
  source=self.dir/'source.mp4';make(source,6,keyint=90,extra=['-profile:v','baseline','-bf','0'])
  with self.assertRaises(video_smartcut.Fallback):self.assemble(source,40)

 def test_missing_ffprobe_falls_back(self):
  from unittest import mock
  with mock.patch.object(video_smartcut.shutil,'which',return_value=None),self.assertRaises(video_smartcut.Fallback):
   video_smartcut.ffprobe_path(str(self.dir/'nowhere'/'ffmpeg'))

if __name__=='__main__':unittest.main()
