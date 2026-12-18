"""Smart-cut assembly: frame counts, bit-exact copied GOPs, A/V layout, fallback triggers."""
import io,os,shutil,subprocess,tempfile,unittest
from unittest import mock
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


class MemoryGuardTest(unittest.TestCase):
 def test_source_plus_insert_cap_and_memory_pressure(self):
  m=video_smartcut.MIB;reason=video_smartcut.full_encode_reason
  self.assertEqual(reason(695481984+14738883,6720+782,4096*m),'large-input')
  self.assertIsNone(reason(479313750+24061409,6000,1900*m))
  self.assertIsNone(reason(512*m-1,6000,None))
  self.assertEqual(reason(512*m,6000,None),'large-input')
  self.assertEqual(reason(300*m,6000,900*m),'low-memory')
  self.assertEqual(reason(12*m,18001,4096*m),'long-input')

 def test_cgroup_reclaimable_cache_and_missing_limits(self):
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp)
   self.assertIsNone(video_smartcut.memory_headroom(root))
   (root/'memory.max').write_text('4096')
   (root/'memory.current').write_text('3950')
   (root/'memory.stat').write_text('file 2200\ninactive_file 1800\n')
   self.assertEqual(video_smartcut.memory_headroom(root),1946)
   (root/'memory.max').write_text('max')
   self.assertIsNone(video_smartcut.memory_headroom(root))

 def test_start_codes_split_between_reads(self):
  data=b'\0\0\0\1\x67abc\0\0\1\x68de\0\0\0\1\x65\x80f\0\0\1\x41\x80g\0\0'
  for n in range(1,len(data)+1):
   with self.subTest(chunk=n):
    self.assertEqual(list(video_smartcut._access_units(video_smartcut._nals(io.BytesIO(data),n))),
                     [[b'\x67abc',b'\x68de',b'\x65\x80f'],[b'\x41\x80g']])
  with mock.patch.object(video_smartcut,'MAX_UNIT_BYTES',12):
   for bad in [b'\0\0\1\x65'+b'x'*30,b'\0\0\1\x41',b'\0\0\1\x41\x80'+b'\0\0\1\x41\x40x'*6]:
    with self.assertRaises(video_smartcut.Fallback):
     list(video_smartcut._access_units(video_smartcut._nals(io.BytesIO(bad),4)))

 def test_join_writes_before_reading_the_next_megabyte(self):
  # Fail if a refactor starts accumulating all frames before writing again.
  start=b'\0\0\0\1'
  first=start+b'\x67\x64\x0a\x1e\x80'+start+b'\x68\xc0'+start+b'\x65\x80'
  frame=start+b'\x41\x80'+b'x'*16384
  writes=[]
  class Reader(io.BytesIO):
   def read(self,n=-1):
    if not 0<n<=video_smartcut.MIB:raise AssertionError('unbounded read')
    if 0<self.tell()<len(self.getvalue()) and not writes:raise AssertionError('entire segment buffered')
    writes.clear()
    return super().read(n)
  class Writer(io.BytesIO):
   def write(self,data):
    writes.append(len(data))
    return len(data)
  path=mock.Mock();path.open.return_value=Reader(first+frame*192)
  output=mock.Mock();output.open.return_value=Writer()
  video_smartcut._join_segments((None,path,None),(0,193,0),output)

 def test_large_source_never_starts_smartcut_or_reads_segments(self):
  import video_cpu_worker as worker
  with tempfile.TemporaryDirectory() as temp:
   job=Path(temp);source=job/'source';insert=job/'insert';output=job/'out'
   with source.open('wb') as f:f.truncate(695481984)
   insert.touch()
   with mock.patch.object(worker.subprocess,'run',return_value=mock.Mock(stderr='')), \
        mock.patch.object(video_smartcut,'assemble') as fast, \
        mock.patch.object(worker,'encode_with_progress',side_effect=RuntimeError('selected')) as full, \
        mock.patch.object(worker,'emit'),mock.patch.dict(os.environ,{'KBL_VIDEO_SMARTCUT':'1'}):
    with self.assertRaisesRegex(RuntimeError,'selected'):
     worker.build_video('ffmpeg',source,insert,output,job,1930,6720,782)
    fast.assert_not_called()
    self.assertIn('대용량',full.call_args.args[1])
    self.assertEqual(full.call_args.args[2],7502)
    self.assertFalse((job/'smartcut.tmp').exists())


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

 def test_full_encode_and_verified_fallback(self):
  import video_cpu_worker as worker
  source=self.dir/'source.mp4';make(source,2,extra=['-profile:v','baseline','-bf','0'])
  for reason in ('large-input','low-memory','disabled','smartcut-failed'):
   with self.subTest(reason=reason):
    output=self.dir/(reason+'.mp4')
    def fail(*args):
     work=args[-2];work.mkdir();(work/'A.h264').write_bytes(b'partial')
     output.write_bytes(b'partial')
     raise video_smartcut.Fallback('simulated splice failure')
    with mock.patch.object(video_smartcut,'MAX_SMARTCUT_BYTES',1 if reason=='large-input' else 512*1024**2), \
         mock.patch.object(video_smartcut,'memory_headroom',return_value=0 if reason=='low-memory' else None), \
         mock.patch.dict(os.environ,{'KBL_VIDEO_SMARTCUT':'0' if reason=='disabled' else '1'}), \
         mock.patch.object(video_smartcut,'assemble',side_effect=fail) as fast, \
         mock.patch.object(worker,'emit') as emit:
     count,diffs,assembly,audio=worker.build_video(FFMPEG,source,self.insert,output,self.dir,32,60,90)
    self.assertEqual(fast.call_count,int(reason=='smartcut-failed'))
    self.assertEqual((assembly['method'],assembly['reason']),('full-reencode',reason))
    self.assertEqual(count,150);self.assertTrue(audio);self.assertLess(max(diffs),8)
    self.assertTrue(any(c.args[1:]==(150,150) and c.kwargs.get('phase')=='full-reencode' for c in emit.call_args_list))
    self.assertFalse((self.dir/'smartcut.tmp').exists())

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
