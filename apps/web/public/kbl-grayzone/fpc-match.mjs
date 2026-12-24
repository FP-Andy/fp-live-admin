import {$,api,bridge,dateText,intakeId,node,uuid} from './fpc-ui.mjs';
import {workProgress} from './match-progress.mjs';
const id=new URLSearchParams(location.search).get('id');
const states={uploading:'업로드 미완료',matching:'영상·시계 확인 중','awaiting-selection':'프레임 선택 대기',selected:'프레임 선택 저장됨',failed:'처리 확인 필요'};
async function load(){
 if(!uuid(id))throw Error('경기를 확인해 주세요.');
 const access=await api(`/api/courtside/matches/${id}/access`),[match,cases,drafts]=await Promise.all([api(`/api/matches/${id}`),api(`/api/courtside/matches/${id}/cases`),api(`/api/courtside/matches/${id}/intakes`)]);
 $('matchTitle').textContent=match.name;document.title=`${match.name} | COURTSIDE`;$('matchMeta').textContent=`${dateText(match)} · KBL`;
 $('uploadData').href=`./fpc-intake.html?match=${encodeURIComponent(id)}`;$('uploadData').hidden=!access.canEdit;
 $('sourceNote').textContent=access.canEdit?'FPC 경기 정보가 연결되어 있습니다. 중계 영상·CSV를 등록한 뒤 같은 순간의 광각 프레임을 확인하세요.':'이 경기는 읽기 권한만 있습니다.';
 if(access.canManageEditors)loadEditors();
 const completed=Array.isArray(cases.cases)?cases.cases:[];
 if(completed.length){$('inputTitle').textContent='판독 자료가 등록되어 있습니다.';$('sourceNote').textContent=access.canEdit?'저장된 판독 작업은 위의 진행 상태에서 이어갈 수 있습니다.':'이 경기는 읽기 권한만 있습니다.';$('resumeCase').hidden=false;$('resumeCase').href=bridge(id,completed[0].id,'cases');loadProgress(completed[0].id);}
 if(completed.length){loadPresence();setInterval(loadPresence,30000);}
 const items=Array.isArray(drafts.intakes)?drafts.intakes.filter(i=>intakeId(i.id)):[];$('intakeCount').textContent=`${items.length}건`;
 $('intakes').replaceChildren(...items.map(item=>{
  const link=node('a','intake-row');link.href=item.status==='uploading'?`./fpc-intake.html?match=${encodeURIComponent(id)}&resume=${encodeURIComponent(item.id)}`:bridge(id,item.id);
  const info=node('div');info.append(node('strong','','영상·판독 자료'),node('p','',item.receivedAt?new Date(item.receivedAt).toLocaleString('ko-KR'):'등록 시각 미확인'));
  link.append(info,node('span','',`${states[item.status]||'상태 확인 필요'} →`));return link;
 }));
 if(!items.length)$('intakes').append(node('p','help','아직 등록한 자료가 없습니다. 위의 영상·CSV 등록에서 시작하세요.'));
}
async function loadPresence(){
 try{const data=await api(`/api/courtside/matches/${encodeURIComponent(id)}/presence`),names={frame:'경기·프레임',objects:'객체',joints:'관절',spatial:'2D·3D',report:'리포트'};
  $('workProgressPeople').textContent=data.people?.length?'최근 2분 활동 · '+data.people.map(person=>`${person.name} (${names[person.stage]||'작업'}${/^review-\d+$/.test(person.eventId||'')?' · '+person.eventId.replace('review-','')+'번':''})`).join(' · '):'최근 2분 내 작업 활동 없음';
 }catch{$('workProgressPeople').textContent='작업자 활동을 확인할 수 없습니다.';}
}
async function loadEditors(){
 $('editorPanel').hidden=false;const status=$('editorStatus'),list=$('editorList'),select=$('editorSelect'),save=$('saveEditors');save.disabled=true;select.disabled=true;
 try{
  let info=await api(`/api/courtside/matches/${encodeURIComponent(id)}/editors`);
  const selected=new Set(info.editorIds||[]);
  const users=Array.isArray(info.users)?info.users:[],counts=new Map();let saving=false;for(const person of users)counts.set(person.name,(counts.get(person.name)||0)+1);
  const label=person=>person.name+(counts.get(person.name)>1?` · ${person.id.slice(-6)}`:'');
  const render=()=>{
   const placeholder=node('option','','관리자 선택');placeholder.value='';
   select.replaceChildren(placeholder,...users.filter(person=>!selected.has(person.id)).map(person=>{const option=node('option','',label(person));option.value=person.id;return option;}));
   select.disabled=saving||users.length===0||selected.size===users.length;
   list.replaceChildren(...users.filter(person=>selected.has(person.id)).map(person=>{const chip=node('span','editor-chip');chip.append(document.createTextNode(label(person)));const remove=node('button','editor-remove','×');remove.type='button';remove.disabled=saving;remove.setAttribute('aria-label',`${label(person)} 제외`);remove.onclick=()=>{selected.delete(person.id);status.textContent='';render();};chip.append(remove);return chip;}));
   if(!selected.size)list.append(node('span','help','선택한 작업자 없음'));
  };
  select.onchange=()=>{if(select.value){selected.add(select.value);status.textContent='';render();}};
  render();save.disabled=false;status.textContent='';
  save.onclick=async()=>{save.disabled=true;saving=true;render();try{
   const editorIds=[...selected];
   info=await api(`/api/courtside/matches/${encodeURIComponent(id)}/editors`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:info.version,editorIds})});
   status.textContent='작업자를 저장했습니다.';
  }catch(e){status.textContent=e.message;}finally{saving=false;render();save.disabled=false;}};
 }catch(e){status.textContent=e.message;}
}
async function loadProgress(caseId){
 if(!/^[a-z0-9-]+$/.test(caseId))return;
 const base=`/api/courtside/matches/${encodeURIComponent(id)}/cases/${encodeURIComponent(caseId)}/bridge`;
 $('workProgress').hidden=false;
 try{
  const [flow,batches]=await Promise.all([api(`${base}/api/cases/${caseId}/review-flow`),api(`${base}/api/cases/${caseId}/report-video-batches`).catch(()=>({}))]);
  const progress=workProgress(flow,batches.job);
  $('workProgressTitle').textContent=progress.title;$('workProgressStages').textContent=progress.stages;$('workProgressVideo').textContent=progress.video;
  $('workProgressLink').href=base+'/'+progress.path;$('workProgressLink').hidden=false;
 }catch{$('workProgressTitle').textContent='진행 상태를 불러오지 못했습니다.';$('workProgressStages').textContent='아래 현재 판독 작업 이어가기에서 확인하세요.';}
}
load().catch(e=>{$('status').textContent=e.message;$('uploadData').hidden=true;});
// 노트북 작업대(FHL)와 같은 경기 잠금. 노트북에서 작업한 적 없는 경기는 보이지 않는다(노트북 화면에서도 숨김).
const hm=v=>v?new Date(v).toLocaleTimeString('ko-KR',{hour:'2-digit',minute:'2-digit',hour12:false}):'';
const ago=v=>{const m=Math.max(0,Math.round((Date.now()-new Date(v).getTime())/60000));return !v?'':m<1?'방금':m<60?`${m}분 전`:`${Math.floor(m/60)}시간 전`;};
// 받기·넘기기는 몇 분 걸릴 수 있다. 끝날 때까지 진행률을 보여 주고, 끝나면 화면을 새로 연다.
function syncBusy(s,poll=true){
 const job=s.job,mb=v=>(v/1048576).toFixed(0),percent=job.total?Math.floor(job.done/job.total*100):0,since=job.startedAt?Math.max(0,Math.round((Date.now()-new Date(job.startedAt).getTime())/1000)):0;
 $('syncTitle').textContent=job.kind==='restore'?`노트북 작업을 받아오는 중${job.total?` · ${percent}%`:''}`:'저장한 뒤 노트북으로 넘기는 중';
 $('syncNote').textContent=`${job.total?`${mb(job.done)} / ${mb(job.total)}MB · `:''}${since?`${since}초째 · `:''}끝나면 화면이 새로 열립니다. 다시 누르지 않아도 됩니다.`;
 const bar=$('syncBar');bar.hidden=false;if(job.total)bar.value=percent;else bar.removeAttribute('value');
 $('syncAction').disabled=true;$('syncPanel').hidden=false;
 if(poll)setTimeout(async()=>{
  try{const r=await fetch(`/api/courtside/matches/${id}/workbench-sync`);if(r.ok){const next=await r.json();if(!next.job){location.reload();return;}s=next;}}catch{}
  syncBusy(s);
 },2000);
}
async function loadSync(){
 if(!uuid(id))return;
 let r;try{r=await fetch(`/api/courtside/matches/${id}/workbench-sync`);}catch{return;}
 if(!r.ok)return;
 const s=await r.json().catch(()=>null);if(!s||!s.active)return;
 const lock=s.lock,saved=s.backup?`서버 저장 ${hm(s.backup.at)}(${s.backup.person}${s.backup.label==='웹'?' · 웹':''})`:'';
 let title,note='',action=null;
 if(s.job){syncBusy(s);return;}
 if(lock&&s.mine){title=`웹에서 내가 작업 중 · ${hm(lock.since)}부터`;if(s.behind){title='노트북에서 한 작업을 아직 다 받지 못했습니다';note=`${saved} · 다시 받아 오세요.`;action=['다시 받기','takeover',''];}else{note='노트북에서 이어서 하려면 넘기세요. 지금까지 한 작업을 저장한 뒤 넘깁니다.';action=['노트북으로 넘기기','handover',''];}}
 else if(lock){title=`${lock.person}(${lock.label}) 님이 ${hm(lock.since)}부터 작업 중`;note=`마지막 신호 ${ago(lock.seenAt)} · ${saved} · 웹에서는 보기만 할 수 있습니다.`;
  action=['이어받기','takeover',`${lock.person} 님의 작업을 웹에서 넘겨받습니다.\n${s.backup?`서버에 저장된 ${hm(s.backup.at)} 상태부터 이어서 합니다. `:''}그 뒤 ${lock.person} 님 노트북에서 한 작업은 반영되지 않습니다.`];}
 else if(s.behind){title='노트북에서 한 작업이 저장되어 있습니다';note=`${saved} · 웹에서 고치려면 먼저 받아 오세요.`;action=['이어받기','takeover',''];}
 else{title='작업 중인 사람 없음';note=saved;}
 if(s.jobError)note=`${s.jobError} · ${note}`;
 $('syncTitle').textContent=title;$('syncNote').textContent=note;$('syncPanel').hidden=false;
 const b=$('syncAction');b.hidden=!(action&&s.canEdit);b.textContent=action?action[0]:'';
 if(action)b.onclick=async()=>{
  if(action[2]&&!confirm(action[2]))return;
  syncBusy({job:{kind:action[1]==='takeover'?'restore':'handover',done:0,total:0}},false);
  try{const next=await api(`/api/courtside/matches/${id}/workbench-sync/${action[1]}`,{method:'POST'});if(next.job)syncBusy(next);else location.reload();}
  catch(e){$('syncBar').hidden=true;$('syncTitle').textContent=title;$('syncNote').textContent=e.message;b.disabled=false;}
 };
}
loadSync();
