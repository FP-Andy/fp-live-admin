"""Smart-cut assembly for the courtside review video (step 2 of video_cpu_worker).

Output timeline is identical to the full re-encode: source[0..cut) + insert +
source[cut..end). Only the GOP(s) touching the cut are re-encoded together
with the 3D insert; every other source GOP is stream-copied, so it decodes
bit-identically to the original. The re-encoded segment uses x264 with
SPS/PPS id 1 and the MP4 avcC carries both parameter sets (source id 0 and
x264 id 1); in-band parameter sets are stripped.

Any precondition or verification failure raises ``Fallback``; the worker then
builds the video with the full re-encode. Browser playback of this layout was
checked on Chrome (hardware and software decoders) and WebKit on 2026-12-07
(_exports/delegation/smartcut-test/REPORT.md), and the naive variant (single
parameter set) was confirmed broken, so the multi layout is required.
"""
import json,shutil,subprocess
from contextlib import ExitStack
from itertools import chain
from pathlib import Path

FPS=30
MAX_GOP=60          # frames; longer GOPs would re-encode too much and are unusual for broadcast clips
MAX_SKEW=2.0        # seconds of audio/video drift in file order; larger stalls WebKit/Safari mid-playback
FRAME_TOLERANCE=8   # same per-frame mean-abs-diff limit as the full re-encode check
MIB=1024*1024
MAX_SMARTCUT_BYTES=512*MIB
MAX_SMARTCUT_FRAMES=10*60*FPS  # also bound ffprobe's per-packet tables
ENCODER_RESERVE=768*MIB
MAX_UNIT_BYTES=16*MIB


class Fallback(Exception):
 """Smart-cut is not safe for this input or output; use the full re-encode."""


def memory_headroom(root=Path('/sys/fs/cgroup')):
 """Cgroup v2 working-set headroom. Inactive file cache is reclaimable."""
 try:
  limit=int((root/'memory.max').read_text())
  used=int((root/'memory.current').read_text())
  stats=dict(line.split() for line in (root/'memory.stat').read_text().splitlines())
  inactive=max(0,int(stats.get('inactive_file',0)))
  return max(0,limit-max(0,used-inactive))
 except (OSError,ValueError):
  # Unrestricted or non-Linux workers still have the fixed size/frame caps.
  return None


def full_encode_reason(size,frames,available):
 """Choose before ffprobe, segment extraction or any H.264 parsing."""
 if size>=MAX_SMARTCUT_BYTES:return 'large-input'
 if frames>MAX_SMARTCUT_FRAMES:return 'long-input'
 if available is not None and available<ENCODER_RESERVE+size:return 'low-memory'
 return None


def ffprobe_path(ffmpeg):
 """ffprobe next to the configured ffmpeg, else on PATH; missing -> Fallback."""
 sibling=Path(ffmpeg).with_name('ffprobe')
 if sibling.is_file():return str(sibling)
 found=shutil.which('ffprobe')
 if not found:raise Fallback('ffprobe not available')
 return found


def _run(cmd):
 try:return subprocess.run(cmd,check=True,capture_output=True)
 except subprocess.CalledProcessError as exc:
  raise Fallback('ffmpeg step failed: '+(exc.stderr or b'').decode(errors='replace')[-300:]) from None


def _probe(ffprobe,path):
 return json.loads(_run([ffprobe,'-v','error','-show_streams','-show_format','-of','json',str(path)]).stdout)


def _packets(ffprobe,path):
 out=_run([ffprobe,'-v','error','-select_streams','v:0','-show_entries','packet=pts_time,dts_time,flags','-of','csv=p=0',str(path)]).stdout.decode()
 rows=[]
 for line in out.splitlines():
  parts=line.split(',')
  if len(parts)<3:continue
  try:rows.append((float(parts[0]),float(parts[1]),'K' in parts[2]))
  except ValueError:raise Fallback('unreadable packet timestamps') from None
 return rows


# Annex B helpers -------------------------------------------------------------
START=b'\x00\x00\x01'


def _nals(stream,chunk_size=MIB):
 """Read Annex B incrementally, retaining the last incomplete NAL only."""
 tail=b'';started=False
 while block:=stream.read(chunk_size):
  data=tail+block
  # A start code can straddle the read boundary. Don't rescan a large slice.
  search=max(0,len(tail)-2);start=0
  while (pos:=data.find(START,search))!=-1:
   if started:
    nal=data[start:pos].rstrip(b'\x00')
    if not nal or len(nal)>MAX_UNIT_BYTES:raise Fallback('invalid NAL size')
    yield nal
   started=True
   start=search=pos+len(START)
  tail=data[start:]
  if len(tail)>MAX_UNIT_BYTES+3:raise Fallback('oversized NAL')
 last=tail.rstrip(b'\x00')
 if not started or not last or len(last)>MAX_UNIT_BYTES:raise Fallback('invalid final NAL')
 yield last


def _type(n):return n[0]&0x1f


def _access_units(nal_list):
 """AU boundary: AUD/SPS/PPS/SEI after a slice, or a slice with first_mb_in_slice==0."""
 cur=[];seen=False;size=0
 for n in nal_list:
  t=_type(n)
  if t in (1,5) and len(n)<2:raise Fallback('truncated slice')
  if seen and (t in (9,7,8,6) or (t in (1,5) and n[1]&0x80)):
   yield cur
   cur=[];seen=False;size=0
  if t in (1,5):seen=True
  size+=len(n)
  if size>MAX_UNIT_BYTES or len(cur)>=4096:raise Fallback('oversized access unit')
  cur.append(n)
 if cur:yield cur


def _bits(n,limit=16):
 b=bytearray();zeros=0
 for byte in n[1:1+limit]:
  if zeros>=2 and byte==3:zeros=0;continue   # emulation prevention byte
  b.append(byte);zeros=zeros+1 if byte==0 else 0
 return ''.join(f'{x:08b}' for x in b)


def _ue(bits,pos):
 z=0
 while bits[pos]=='0':z+=1;pos+=1
 pos+=1
 return (1<<z)-1+(int(bits[pos:pos+z],2) if z else 0),pos+z


def _sps_id(n):return _ue(_bits(n),24)[0]


def _pps_ids(n):
 bits=_bits(n);p,pos=_ue(bits,0);s,_=_ue(bits,pos);return p,s


def _audio_filter(cut,duration):
 return (f'[0:a]asplit=2[ab][aa];[ab]atrim=end={cut/30:.9f},asetpts=PTS-STARTPTS[a0];'
         f'anullsrc=r=48000:cl=stereo,atrim=duration={duration:.9f}[a1];'
         f'[aa]atrim=start={cut/30:.9f},asetpts=PTS-STARTPTS[a2];[a0][a1][a2]concat=n=3:v=0:a=1[a]')


def check_interleave(ffprobe,path,limit=MAX_SKEW):
 out=_run([ffprobe,'-v','error','-show_entries','packet=stream_index,dts_time,pos','-of','csv=p=0',str(path)]).stdout.decode()
 rows=[]
 for line in out.splitlines():
  p=line.split(',')
  if len(p)>=3 and p[1] not in ('','N/A') and p[2] not in ('','N/A'):rows.append((int(p[2]),int(p[0]),float(p[1])))
 rows.sort();last={};skew=0.
 for _,stream,ts in rows:
  last[stream]=ts
  if len(last)>1:skew=max(skew,max(last.values())-min(last.values()))
 if skew>limit:raise Fallback(f'A/V interleave skew {skew:.1f}s')
 return skew


def _join_segments(paths,expected,output):
 """Write one access unit at a time, keeping both parameter sets in avcC."""
 with ExitStack() as stack:
  segments={}
  for label,path,count in zip('ABC',paths,expected):
   if not count:continue
   units=_access_units(_nals(stack.enter_context(path.open('rb'))))
   first=next(units,[])
   if not any(_type(n)==5 for n in first):raise Fallback(label+' does not start with IDR')
   segments[label]=(first,units,count)
  def params(label):
   return [n for n in segments[label][0] if _type(n) in (7,8)]
  mid_ps=params('B')
  src_ps=params('A' if 'A' in segments else 'C') if len(segments)>1 else []
  if not mid_ps or (len(segments)>1 and not src_ps):raise Fallback('parameter sets missing')
  if src_ps:
   try:
    if {_sps_id(n) for n in src_ps if _type(n)==7}!={0} or {_pps_ids(n) for n in src_ps if _type(n)==8}!={(0,0)}:raise Fallback('source SPS/PPS ids not 0')
    if {_sps_id(n) for n in mid_ps if _type(n)==7}!={1} or {_pps_ids(n) for n in mid_ps if _type(n)==8}!={(1,1)}:raise Fallback('x264 did not use sps/pps id 1')
   except (IndexError,ValueError):raise Fallback('unreadable parameter sets') from None
  header=[n for t in (7,8) for n in src_ps+mid_ps if _type(n)==t]
  with output.open('wb',buffering=MIB) as dest:
   for label,(first,units,count) in segments.items():
    actual=0
    for au in chain((first,),units):
     actual+=1
     if actual>count:raise Fallback(label+' segment too long')
     dest.write(b'\x00\x00\x00\x01\x09\xf0')
     for n in header:
      dest.write(b'\x00\x00\x00\x01');dest.write(n)
     header=()
     for n in au:
      if _type(n) in (7,8):
       if n not in (mid_ps if label=='B' else src_ps):raise Fallback('parameter sets change mid-stream')
      elif _type(n)!=9:
       dest.write(b'\x00\x00\x00\x01');dest.write(n)
    if actual!=count:raise Fallback(f'{label} segment frame count {actual} != {count}')


def assemble(ffmpeg,source,insert,idx,count,n_insert,audio,output,work,threads=1):
 """Build `output` by smart-cut. Returns splice info; raises Fallback when unsafe."""
 ffprobe=ffprobe_path(ffmpeg);cut=idx+1;work=Path(work);work.mkdir(parents=True,exist_ok=True)
 info=_probe(ffprobe,source);streams=[x for x in info['streams'] if x['codec_type']=='video']
 if not streams:raise Fallback('no video stream')
 v=streams[0]
 if v.get('codec_name')!='h264':raise Fallback('source is not H.264')
 if int(v.get('has_b_frames',0))!=0:raise Fallback('source has B-frames / reorder')
 if v.get('pix_fmt')!='yuv420p':raise Fallback('pix_fmt '+str(v.get('pix_fmt')))
 if (int(v['width']),int(v['height']))!=(1920,1080):raise Fallback('resolution')
 if v.get('r_frame_rate')!='30/1' or v.get('avg_frame_rate')!='30/1':raise Fallback('not CFR 30')
 pk=_packets(ffprobe,source)
 if len(pk)!=count:raise Fallback(f'packet count {len(pk)} != frames {count}')
 for i,(pts,dts,_) in enumerate(pk):
  if abs(pts-i/FPS)>0.002 or abs(dts-pts)>0.002:raise Fallback('timestamps not CFR/in-order at packet %d'%i)
 keys=[i for i,(_,_,k) in enumerate(pk) if k]
 if not keys or keys[0]!=0:raise Fallback('first packet not key')
 if any(b-a>MAX_GOP for a,b in zip(keys,keys[1:])):raise Fallback('GOP longer than 2s')
 ka=max(k for k in keys if k<=cut);after=[k for k in keys if k>=cut];kb=after[0] if after else count
 A=work/'A.h264';B=work/'B.h264';C=work/'C.h264';V=work/'all.h264';AU=work/'audio.m4a';VM=work/'video.mp4'
 t=['-threads',str(threads)]
 base=[ffmpeg,'-y','-hide_banner','-loglevel','error']
 if ka>0:_run(base+t+['-i',str(source),'-map','0:v:0','-c','copy','-frames:v',str(ka),'-bsf:v','h264_mp4toannexb','-f','h264',str(A)])
 if kb<count:_run(base+t+['-ss',f'{kb/FPS:.6f}','-i',str(source),'-map','0:v:0','-c','copy','-bsf:v','h264_mp4toannexb','-f','h264',str(C)])
 pre=cut-ka;post=kb-cut;parts=[];chains=[]
 if pre or post:
  chains.append(f'[0:v]trim=end_frame={kb-ka},setpts=N/(30*TB),setsar=1,split=2[p][q]')
  if pre:chains.append(f'[p]trim=end_frame={pre},setpts=N/(30*TB)[v0]');parts.append('[v0]')
  else:chains.append('[p]nullsink')
  chains.append(f'[1:v]trim=end_frame={n_insert},setpts=N/(30*TB),setsar=1[v1]');parts.append('[v1]')
  if post:chains.append(f'[q]trim=start_frame={pre},setpts=N/(30*TB)[v2]');parts.append('[v2]')
  else:chains.append('[q]nullsink')
  inputs=t+['-ss',f'{ka/FPS:.6f}','-t',f'{(kb-ka)/FPS+0.5/FPS:.6f}','-i',str(source)]+t+['-i',str(insert)]
 else:
  chains.append(f'[0:v]trim=end_frame={n_insert},setpts=N/(30*TB),setsar=1[v1]');parts.append('[v1]')
  inputs=t+['-i',str(insert)]
 chains.append(''.join(parts)+f'concat=n={len(parts)}:v=1:a=0[v]')
 _run(base+['-filter_threads',str(threads)]+inputs+['-filter_complex',';'.join(chains),'-map','[v]','-r','30','-fps_mode','cfr',
      '-c:v','libx264','-preset','fast','-crf','17','-pix_fmt','yuv420p','-threads',str(threads),
      '-x264-params','sps-id=1:keyint=30:min-keyint=30:scenecut=0','-profile:v','baseline','-level:v','4.1','-f','h264',str(B)])
 _join_segments((A,B,C),(ka,pre+n_insert+post,count-kb),V)
 if audio:_run(base+t+['-i',str(source),'-filter_complex',_audio_filter(cut,n_insert/30),'-map','[a]','-c:a','aac','-b:a','128k','-threads',str(threads),str(AU)])
 # Two steps on purpose: muxing raw H.264 together with audio in one pass leaves
 # video in ~40 s runs and WebKit/Safari stalls; a timestamped video-only MP4
 # first, then the audio, interleaves normally. 40000 ticks/frame = exact CFR.
 _run(base+['-fflags','+genpts','-framerate','30','-f','h264','-i',str(V),'-map','0:v','-c','copy','-bsf:v','setts=ts=N*40000:duration=40000','-video_track_timescale','15360',str(VM)])
 _run(base+['-i',str(VM)]+(['-i',str(AU)] if audio else [])+['-map','0:v']+(['-map','1:a'] if audio else [])+['-c','copy','-movflags','+faststart',str(output)])
 skew=check_interleave(ffprobe,output)
 return {'ka':ka,'kb':kb,'cut':cut,'reencodedSourceFrames':pre+post,'copiedFrames':ka+count-kb,'interleaveSkewSeconds':round(skew,3)}


def copied_frame_pairs(splice,count,n_insert):
 """(source_index, output_index) pairs that must decode bit-identically."""
 ka,kb=splice['ka'],splice['kb'];pairs=[]
 if ka>0:pairs+=[(0,0),(ka-1,ka-1)]
 if kb<count:pairs+=[(kb,kb+n_insert),(count-1,count-1+n_insert)]
 return pairs
