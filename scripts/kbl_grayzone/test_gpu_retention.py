import datetime, hashlib, json, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import gpu_retention as retention

class RetentionTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.job='a'*24; self.archive=b'verified result';self.sha=hashlib.sha256(self.archive).hexdigest()
  self.local=self.root/'outputs/kbl-pose-frames'/self.job;self.local.mkdir(parents=True)
  self.path=self.local/'transport.json';(self.local/'gpu-result.tar').write_bytes(self.archive)
  self.ticket={'state':'complete','jobId':self.job,'completedAt':'2026-01-01T00:00:00+00:00','artifacts':{'gpu-result.tar':self.sha}}
  self.path.write_text(json.dumps(self.ticket))
  self.remote=self.root/'worker';self.folder=self.remote/'jobs'/self.job;self.folder.mkdir(parents=True)
  (self.folder/'phase').write_text('complete');(self.folder/'result.tar').write_bytes(self.archive)
  (self.folder/'request.json').write_text('preserve');(self.folder/'tracks.json').write_text('duplicate')
 def run_remote(self,sha=None):
  p=subprocess.run([sys.executable,'-c',retention.REMOTE,str(self.remote),json.dumps([{'job':self.job,'sha256':sha or self.sha}])],capture_output=True,text=True,check=True)
  return json.loads(p.stdout)
 def test_local_requires_old_complete_intact_verified_archive(self):
  self.assertIsNotNone(retention.verified(self.path,clock=1800000000))
  self.assertIsNone(retention.verified(self.path,clock=1767225601))
  self.ticket['state']='running';self.path.write_text(json.dumps(self.ticket));self.assertIsNone(retention.verified(self.path,clock=1800000000))
  self.ticket['state']='complete';self.path.write_text(json.dumps(self.ticket));(self.local/'gpu-result.tar').write_bytes(b'bad')
  self.assertIsNone(retention.verified(self.path,clock=1800000000))
 def test_remote_deletes_duplicate_only_when_archive_matches(self):
  self.assertEqual(self.run_remote('b'*64)['cleanedJobs'],[]);self.assertTrue((self.folder/'result.tar').exists())
  self.assertEqual(self.run_remote()['cleanedJobs'],[self.job]);self.assertFalse((self.folder/'result.tar').exists())
  self.assertFalse((self.folder/'tracks.json').exists());self.assertTrue((self.folder/'request.json').exists())
  self.assertEqual(self.run_remote()['cleanedJobs'],[self.job])
 def test_remote_preserves_running_and_busy_jobs(self):
  import fcntl
  (self.folder/'phase').write_text('running');self.assertEqual(self.run_remote()['cleanedJobs'],[])
  (self.folder/'phase').write_text('complete')
  with (self.remote/'worker.lock').open('w') as f:
   fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);self.assertEqual(self.run_remote()['cleanedJobs'],[])
  self.assertTrue((self.folder/'result.tar').exists())
 def test_remote_preserves_dispatch_locked_and_symlink_archive(self):
  import fcntl
  with (self.folder/'dispatch.lock').open('w') as f:
   fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);self.assertEqual(self.run_remote()['cleanedJobs'],[])
  archive=self.folder/'result.tar';archive.unlink();outside=self.root/'outside';outside.write_bytes(self.archive);archive.symlink_to(outside)
  self.assertEqual(self.run_remote()['cleanedJobs'],[]);self.assertTrue(outside.exists())
 def test_cleanup_records_ack_and_skips_it_later(self):
  def ssh(config,command,timeout):
   return subprocess.run(command,shell=True,capture_output=True,text=True,check=True).stdout
  with patch('gpu_bridge.ssh',side_effect=ssh):
   self.assertEqual(retention.cleanup({'workspace':str(self.remote)},self.root,1800000000),{'eligible':1,'cleaned':1})
   self.assertEqual(retention.cleanup({'workspace':str(self.remote)},self.root,1800000000),{'eligible':0})
  self.assertTrue((self.local/'gpu-result.tar').exists())

class MediaPruneTests(unittest.TestCase):
 GB=1024**3
 def setUp(self):
  import os
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.media=self.root/'media';self.media.mkdir();self.now=1800000000
 def add(self,name,idle,size=10):
  import os
  p=self.media/name;p.write_bytes(b'x'*size);t=self.now-idle;os.utime(p,(t,t));return p
 def run_remote(self,keep=(),target=0):
  policy={'maxIdle':retention.MEDIA_MAX_IDLE_SECONDS,'minIdle':retention.MEDIA_MIN_IDLE_SECONDS,'freeTarget':target,'now':self.now}
  p=subprocess.run([sys.executable,'-c',retention.REMOTE_MEDIA,str(self.root),json.dumps(list(keep)),json.dumps(policy)],capture_output=True,text=True,check=True)
  return json.loads(p.stdout)
 def test_removes_only_long_idle_when_disk_has_room(self):
  old=self.add('a'*64+'.mp4',15*86400);mid=self.add('b'*64+'.mp4',3*86400);new=self.add('c'*64+'.mp4',3600)
  out=self.run_remote()
  self.assertEqual(out['mediaRemoved'],1);self.assertFalse(old.exists());self.assertTrue(mid.exists());self.assertTrue(new.exists())
 def test_low_disk_removes_48h_idle_but_keeps_recent_current_and_pending(self):
  mid=self.add('b'*64+'.mp4',3*86400);new=self.add('c'*64+'.mp4',3600)
  cur=self.add('d'*64+'.mp4',20*86400);pend=self.add('e'*64+'.mp4',20*86400)
  job=self.root/'jobs'/('f'*24);job.mkdir(parents=True);(job/'request.json').write_text(json.dumps({'sha256':'e'*64}));(job/'phase').write_text('running');import os;os.utime(job,(self.now-3600,self.now-3600))
  out=self.run_remote(keep=['d'*64],target=1<<62)
  self.assertFalse(mid.exists());self.assertTrue(new.exists());self.assertTrue(cur.exists());self.assertTrue(pend.exists())
  self.assertEqual(out['mediaRemoved'],1)
  (job/'phase').write_text('complete');self.run_remote(keep=['d'*64])
  self.assertFalse(pend.exists());self.assertTrue(cur.exists())
 def test_ignores_symlinks_foreign_names_and_fresh_uploads(self):
  outside=self.root/'outside.mp4';outside.write_bytes(b'keep')
  link=self.media/('a'*64+'.mp4');link.symlink_to(outside)
  foreign=self.add('notes.mp4',30*86400)
  fresh=self.add('b'*64+'.mp4.upload-'+'0'*32,3600);stale=self.add('c'*64+'.mp4.upload-'+'1'*32,2*86400)
  self.run_remote(target=1<<62)
  self.assertTrue(outside.exists());self.assertTrue(link.is_symlink());self.assertTrue(foreign.exists())
  self.assertTrue(fresh.exists());self.assertFalse(stale.exists())
 def test_missing_media_dir_is_noop(self):
  self.media.rmdir();self.assertEqual(self.run_remote()['mediaRemoved'],0)
 def test_prune_media_rejects_bad_workspace_and_filters_keep(self):
  with self.assertRaises(ValueError):retention.prune_media({'workspace':'relative'})
  seen={}
  def ssh(config,command,timeout):
   seen['cmd']=command;return subprocess.run(command,shell=True,capture_output=True,text=True,check=True).stdout
  old=self.add('a'*64+'.mp4',15*86400)
  with patch('gpu_bridge.ssh',side_effect=ssh):
   out=retention.prune_media({'workspace':str(self.root)},keep=['a'*64,'bad;rm'],clock=self.now)
  self.assertTrue(old.exists());self.assertEqual(out['mediaRemoved'],0);self.assertNotIn('bad;rm',seen['cmd'])
if __name__=='__main__':unittest.main()
