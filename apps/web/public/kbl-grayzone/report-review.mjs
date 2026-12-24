import {mountFlow,flowUrl} from './review-flow.mjs';
import {bindReportDownload} from './report-download.mjs';
import {mountReportVideoBox} from './report-video-box.mjs';
import {planCommentImport,FIELD_LABELS} from './comment-csv.mjs';
const $=id=>document.getElementById(id),caseId=new URLSearchParams(location.search).get('id')||'';
const keys=['focus','observation','difficultyFactors','viewComment','initialCall','callerBasis','decisionBasis','takeaway','assessment'];
let data,editorial,active,busy=false,pdfJob=null,pdfRestoring=true,pdfTimer=null;const drafts=new Map(),dirty=new Set();
let videoBox,composed=null,pendingImport=null,commentImportGeneration=0,packageJob=null,packageTimer=null,packageGeneration=0;
const message=s=>$('status').textContent=s;
bindReportDownload($('download'),caseId,message);
const flow=mountFlow({stage:'report',caseId,eventId:()=>active||location.hash.slice(1)||data?.events[0]?.id,message});
async function api(path,payload){let r;try{r=await fetch(path,payload===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});}catch{throw Error('서버 연결이 끊겼습니다. 입력을 유지한 채 연결을 확인하고 다시 시도하세요.');}let d;try{d=await r.json();}catch{throw Error(`서버 응답을 읽지 못했습니다 (${r.status}). 입력은 화면에 유지되어 있습니다.`);}if(!r.ok)throw Error(d.error||d.detail||'처리하지 못했습니다.');return d;}
function buttonState(){const stale=editorial?.events.filter(e=>e.sceneChanged)||[],ready=!!data?.reportReady&&!!editorial&&!stale.length;if(data?.reportReady&&stale.length)$('readyNote').textContent=`판독 ${stale.map(e=>e.number).join(', ')}의 기록·장면·기준 순간이 바뀌었습니다. 코멘트를 다시 확인하고 입력을 저장하세요.`;else if(data?.reportReady&&editorial)$('readyNote').textContent='장면별 쟁점과 심판 정보를 확인한 뒤 PDF를 생성하세요.';$('generate').disabled=busy||pdfRestoring||['queued','running'].includes(pdfJob?.state)||!ready||(videoBox&&!videoBox.canGenerate());$('generate').textContent=busy?'요청 처리 중':videoBox?.isRunning()?'PDF·영상 제작 중':['queued','running'].includes(pdfJob?.state)?'PDF 제작 중':videoBox?.selected()?'PDF와 영상 제작':'PDF 생성';$('saveAll').disabled=busy||!dirty.size;$('compose').disabled=busy||!editorial?.events.some(e=>e.id===active&&e.ready);$('eventSelect').disabled=busy;$('exportPackage').disabled=busy||['queued','running'].includes(packageJob?.state)||!data?.reportReady||!editorial;$('editor').inert=busy;}
videoBox=mountReportVideoBox({caseId,api,onChange:buttonState,getRevision:()=>data?.revision,getTotal:()=>data?.events?.length||0,canRetry:()=>!busy&&!dirty.size&&!!data?.reportReady&&!editorial?.events.some(e=>e.sceneChanged),onComplete:async job=>{
 message(batchResult(job));await loadReadyVideos();
 if(job.report?.pdf){$('download').href=job.report.pdf;$('download').hidden=!!job.reportNeedsRefresh;await loadVersions();}
},onRetryPdf:()=>{$('includeVideos').checked=false;buttonState();$('generate').click();}});
function batchResult(job){
 const made=(job.videos||[]).filter(v=>v.state==='complete').length,total=job.events?.length||0;
 if(job.state==='complete')return `PDF와 영상 ${made}개를 다 만들었습니다.`;
 if(job.reportIssue)return `PDF를 만들지 못했습니다. ${job.reportIssue}${made?` 영상 ${made}/${total}개는 만들었습니다.`:''}`;
 return job.error?`만들지 못했습니다. ${job.error}`:`${job.stage||'제작 확인 필요'} · 영상 ${made}/${total}개 완료. 아래 내용을 확인해 주세요.`;
}
function pageFit(event){
 const over=editorial?.events.filter(e=>e.pageOverLines>0)||[];
 $('pageFitNote').hidden=!over.length;
 $('pageFitNote').textContent=over.length?`글이 PDF 한 쪽을 넘습니다: ${over.map(e=>`판독 ${e.number} 약 ${e.pageOverLines}줄`).join(', ')}. 총평이나 시야 해설을 그만큼 줄여 저장해 주세요.`:'';
}
function capture(){if(!active||!drafts.has(active))return;const d=drafts.get(active);for(const k of keys)d.fields[k]=$(k).value;d.fields.callerNumber=$('callerNumber').value?Number($('callerNumber').value):null;d.reviewedCurrentScene=$('recheck').checked;for(const s of $('refereeCards').querySelectorAll('select'))d.fields.refereeAssignments[s.dataset.track]=s.value?Number(s.value):null;}
function changed(key){capture();dirty.add(active);$('saveState').textContent='저장하지 않은 입력';$('download').hidden=true;$('packageDownload').hidden=true;$('packageNote').textContent='입력이 바뀌었어요. 최신 문안으로 ZIP을 다시 만들어 주세요.';if(key!=='assessment')$('draftNotice').textContent='답변을 수정했어요. 총평에 반영하거나 직접 다듬어 주세요.';count();buttonState();}
function count(){$('assessmentCount').textContent=`${$('assessment').value.length} / 520자`;$('callerBasisWrap').hidden=!$('callerNumber').value;}
function option(value,label){const o=document.createElement('option');o.value=value;o.textContent=label;return o;}
function rosterSelect(select,value){select.replaceChildren(option('','미확정'),...editorial.referees.map(r=>option(r.number,`#${r.number} ${r.name}`)));select.value=value??'';}
$('mapPreview').addEventListener('load',()=>{$('mapPreview').hidden=false;$('mapError').hidden=true;});
$('mapPreview').addEventListener('error',()=>{$('mapPreview').hidden=true;$('mapError').hidden=false;});
function renderEvent(id){active=id;const event=editorial.events.find(e=>e.id===id),draft=drafts.get(id);$('eventSelect').value=id;$('editor').hidden=!event?.ready;if(!event?.ready){message(event?.error||'공간 장면을 먼저 저장하세요.');buttonState();return;}
 for(const k of keys)$(k).value=draft.fields[k]||'';rosterSelect($('callerNumber'),draft.fields.callerNumber);$('recheck').checked=!!draft.reviewedCurrentScene;$('sceneChanged').hidden=!event.sceneChanged;$('recheckWrap').hidden=!event.sceneChanged;
 $('record').textContent=`${event.recordedDecision} · ${event.recordedReason}`;$('sourceContext').textContent=event.context||'상황 기록이 없습니다.';$('mapPreview').src=event.map;$('spatialLink').href=flowUrl('spatial',caseId,id);$('saveState').textContent=dirty.has(id)?'저장하지 않은 입력':event.savedAt?'입력 저장됨':'현재 분석 기반 초안';$('draftNotice').textContent='';
 pageFit();composed=null;$('composeUndo').hidden=true;const delivery=event.delivery||{};$('deliveryStatus').textContent=`3심 위치 ${delivery.referees??0}/3 · 배번 매칭 ${delivery.matchedReferees??0}/${delivery.referees??0} · 대상 높이 ${delivery.targetHeight??'—'}m · 기준 순간 ${({contact:'접촉 순간',before:'접촉 전',after:'접촉 직후',context:'배치 참고'})[delivery.moment?.phase]||'미확인'}`;
 $('refereeCards').replaceChildren(...event.referees.map(ref=>{const card=document.createElement('div'),image=document.createElement('img'),label=document.createElement('label'),name=document.createElement('span'),select=document.createElement('select');image.src=ref.image;image.alt=ref.label+' 원본 영상의 심판';label.className='field';name.textContent=ref.label+' 심판 매칭';select.dataset.track=ref.id;select.setAttribute('aria-label',ref.label+' 심판 매칭');rosterSelect(select,draft.fields.refereeAssignments[ref.id]);select.onchange=()=>changed('referee');label.append(name,select);card.append(image,label);return card;}));
 $('evidenceWarnings').replaceChildren(...event.warnings.map(note=>{const p=document.createElement('p');p.className='help';p.textContent=note;return p;}));count();buttonState();}
function acceptEditorial(next){editorial=next;drafts.clear();for(const e of next.events)drafts.set(e.id,{id:e.id,captureId:e.captureId,fields:{...structuredClone(e.fields),refereeAssignments:structuredClone(e.refereeAssignments||{})},reviewedCurrentScene:false});dirty.clear();$('eventSelect').replaceChildren(...next.events.map(e=>option(e.id,`장면 ${e.number} · ${e.quarter}Q ${e.gameClock}${e.sceneChanged?' · 의견 재확인':''}`)));const id=next.events.some(e=>e.id===active)?active:next.events.some(e=>e.id===location.hash.slice(1))?location.hash.slice(1):next.events[0]?.id;if(id)renderEvent(id);}
async function refreshFlow(){data=await flow.refresh();$('fixture').textContent=data.title;const done=data.events.filter(e=>e.stages.spatial.complete).length;$('readyTitle').textContent=`${done} / ${data.events.length} 장면 준비 · PDF ${data.events.length+1}페이지`;$('readyNote').textContent=data.reportReady?'장면별 쟁점과 심판 정보를 확인한 뒤 PDF를 생성하세요.':'남은 객체·관절·공간 단계를 먼저 완료하세요.';$('cards').replaceChildren(...data.events.map(e=>{const c=document.createElement('section'),h=document.createElement('h3'),p=document.createElement('p'),a=document.createElement('a');c.className='review-card';h.textContent=`판독 ${e.number} · ${e.quarter}Q ${e.gameClock}`;p.textContent=Object.entries(e.stages).map(([k,s])=>`${{objects:'객체',joints:'관절',spatial:'2D·3D'}[k]} ${s.complete?'✓':'대기'}`).join(' · ');a.href=flowUrl(e.nextStage==='report'?'spatial':e.nextStage,caseId,e.id);a.textContent='장면 확인 →';c.append(h,p,a);return c;}));buttonState();}
async function persist(){capture();if(!dirty.size)return;const payload={revision:editorial.revision,version:editorial.version,events:[...dirty].map(id=>drafts.get(id))};const next=await api(`/api/cases/${caseId}/report-editorial`,payload);acceptEditorial(next);message('장면별 입력과 심판 매칭을 저장했습니다.');}
$('eventSelect').onchange=()=>{capture();location.hash=$('eventSelect').value;renderEvent($('eventSelect').value);};
window.addEventListener('hashchange',()=>{const id=location.hash.slice(1);if(!busy&&editorial?.events.some(e=>e.id===id)&&id!==active){capture();renderEvent(id);}});
for(const k of keys)$(k).addEventListener('input',()=>changed(k));$('callerNumber').onchange=()=>changed('callerNumber');$('recheck').onchange=()=>changed('recheck');
$('saveAll').onclick=async()=>{busy=true;buttonState();try{await persist();}catch(e){message(e.message);}finally{busy=false;buttonState();}};
$('downloadDelivery').onclick=async()=>{
 const button=$('downloadDelivery'),note=$('deliveryDownloadNote');button.disabled=true;note.textContent='PDF와 장면별 영상을 확인하고 있습니다.';
 try{
  const result=await api(`/api/cases/${encodeURIComponent(caseId)}/delivery-package`);
  const a=document.createElement('a');a.href=`/api/cases/${encodeURIComponent(caseId)}/delivery-package.zip`;a.download=`${result.folder}.zip`;document.body.append(a);a.click();a.remove();
  note.textContent=`${result.folder} 폴더에 PDF와 영상 ${result.videoCount}개를 묶어 다운로드합니다.`;
 }catch(e){note.textContent=e.message;}
 finally{button.disabled=false;}
};
function clearCommentImport(){commentImportGeneration++;pendingImport=null;$('commentImportPreview').hidden=true;$('commentImportChanges').replaceChildren();$('commentCsv').value='';}
$('commentCsv').onchange=async()=>{
 const file=$('commentCsv').files?.[0],generation=++commentImportGeneration;if(!file)return;
 $('commentImportPreview').hidden=true;pendingImport=null;$('commentImportNote').textContent='';
 try{
  if(busy||!editorial)throw Error('리포트 정보를 불러온 뒤 다시 시도하세요.');
  if(dirty.size)throw Error('저장하지 않은 입력이 있습니다. 먼저 저장한 뒤 CSV를 불러오세요.');
  if(file.size>512*1024)throw Error('CSV 파일은 512KB 이하여야 합니다.');
  const text=await file.text();if(generation!==commentImportGeneration)return;if(busy||dirty.size)throw Error('입력이 변경됐습니다. 먼저 저장한 뒤 CSV를 불러오세요.');if(text.includes('\uFFFD'))throw Error('UTF-8로 저장한 CSV 파일을 선택하세요.');
  const plan=planCommentImport(text,editorial);pendingImport=plan;
  $('commentImportWarning').textContent=plan.stale?'자료 묶음을 만든 뒤 기존 입력이 변경됐습니다. 변경 전후를 주의해서 대조하세요.':'기존 문안과 가져올 문안을 대조해 주세요.';
  const list=$('commentImportChanges');list.replaceChildren();
  for(const change of plan.changes){
   const section=document.createElement('section'),heading=document.createElement('h4');heading.textContent=`판독 ${change.number}`;section.append(heading);
   for(const [key,value] of Object.entries(change.fields)){
    const field=document.createElement('div'),title=document.createElement('strong'),before=document.createElement('p'),after=document.createElement('p');
    field.className='comment-import-diff';title.textContent=FIELD_LABELS[key];before.textContent='기존: '+(drafts.get(change.id).fields[key]||'미입력');after.textContent='가져올 문안: '+value;field.append(title,before,after);section.append(field);
   }
   list.append(section);
  }
  $('commentImportPreview').hidden=false;$('commentImportNote').textContent=`${plan.changes.length}개 장면의 변경 내용을 확인하세요.`;message('');
 }catch(error){if(generation!==commentImportGeneration)return;$('commentImportNote').textContent=error.message;message(error.message);$('commentCsv').value='';}
};
$('commentImportCancel').onclick=()=>{clearCommentImport();$('commentImportNote').textContent='가져오기를 취소했습니다.';message('');};
$('commentImportApply').onclick=()=>{
 if(!pendingImport)return;
 if(busy||dirty.size||editorial.version!==pendingImport.version){clearCommentImport();return message('입력이 변경됐습니다. 먼저 저장한 뒤 CSV를 다시 확인하세요.');}
 const count=pendingImport.changes.length;
 for(const change of pendingImport.changes){Object.assign(drafts.get(change.id).fields,change.fields);dirty.add(change.id);}
 clearCommentImport();$('download').hidden=true;$('packageDownload').hidden=true;$('packageNote').textContent='입력이 바뀌었어요. 최신 문안으로 ZIP을 다시 만들어 주세요.';
 renderEvent(active);buttonState();$('commentImportNote').textContent=`${count}개 장면의 문안을 입력에 반영했습니다. 검토 후 입력 저장을 눌러주세요.`;message('CSV 문안을 가져왔습니다. 각 장면을 검토하고 입력 저장을 눌러주세요.');
};
$('composeUndo').onclick=()=>{if(!composed||composed.id!==active)return;$('assessment').value=composed.text;composed=null;$('composeUndo').hidden=true;changed('assessment');$('draftNotice').textContent='쓰던 총평으로 되돌렸습니다.';};
$('compose').onclick=async()=>{const before=$('assessment').value;
 if(before.trim()&&!confirm('지금 총평을 지우고 위 답변으로 새로 구성합니다. 바꿀까요?'))return;
 busy=true;buttonState();capture();try{const result=await api(`/api/cases/${caseId}/report-editorial/preview`,{version:editorial.version,revision:editorial.revision,events:[drafts.get(active)]});$('assessment').value=result.previews[active].assessment;changed('assessment');if(before.trim()){composed={id:active,text:before};$('composeUndo').hidden=false;}$('draftNotice').textContent='입력한 관찰·근거·시사점으로 구성했어요. 내용을 확인하고 저장하세요.';}catch(e){message(e.message);}finally{busy=false;buttonState();}};
function pdfProgress(job){const p=job.progress;return `${job.stage||'PDF 제작 중'}${p?.total?` · ${p.completed}/${p.total}${p.unit||'개'}`:''}`;}
async function pollPdf(){
 if(!pdfJob||!['queued','running'].includes(pdfJob.state))return;
 try{
  pdfJob=(await api(`/api/report-jobs/${pdfJob.jobId}`)).job;buttonState();
  if(['queued','running'].includes(pdfJob.state)){message(pdfProgress(pdfJob));pdfTimer=setTimeout(pollPdf,2000);return;}
  if(pdfJob.state!=='complete'){message(pdfJob.error||'PDF 작업이 중단됐습니다. 저장된 이전 개정은 보존되어 있습니다.');return;}
  const r=pdfJob.result;$('download').href=r.pdf;$('download').hidden=false;await loadVersions();
  const delivery=r.delivery?.state==='complete'?'아이탑 전달 폴더 저장됨':r.delivery?.state==='ready-for-download'?'PDF 다운로드 준비됨':r.delivery?.state==='failed'?`전달 폴더 저장 실패: ${r.delivery.message}`:'전달 폴더 저장 상태 확인 필요';
  message(`${r.pageCount}페이지 PDF 개정 보관 완료 · ${delivery}`);
 }catch(e){message('PDF 제작 상태를 다시 확인하고 있습니다. '+e.message);pdfTimer=setTimeout(pollPdf,10000);}
}
async function restorePdf(){
 try{const result=await api(`/api/cases/${caseId}/report-jobs`);if(['queued','running'].includes(result.job?.state)){pdfJob=result.job;message(pdfProgress(pdfJob));pollPdf();}pdfRestoring=false;buttonState();}
 catch(e){message('PDF 제작 상태를 다시 확인하고 있습니다. '+e.message);pdfTimer=setTimeout(restorePdf,10000);}
}
$('generate').onclick=async()=>{if(busy||pdfRestoring||['queued','running'].includes(pdfJob?.state)||videoBox.isRunning())return;busy=true;message('저장된 입력을 확인하고 제작 요청을 준비하고 있습니다.');buttonState();try{await persist();await refreshFlow();if(!data.reportReady)throw Error('변경된 장면의 검수를 먼저 완료하세요.');if(videoBox.selected()){await videoBox.start(data.revision);message('PDF와 판독 영상 제작을 시작했습니다. 영상은 장면별로 순서대로 제작됩니다.');return;}message('PDF 제작 요청을 등록하고 있습니다.');pdfJob=(await api(`/api/cases/${caseId}/report-jobs`,{revision:data.revision})).job;buttonState();if(['queued','running'].includes(pdfJob.state)){message(pdfProgress(pdfJob));clearTimeout(pdfTimer);pollPdf();}else if(pdfJob.state==='complete'){const r=pdfJob.result;$('download').href=r.pdf;$('download').hidden=false;await loadVersions();message(`${r.pageCount}페이지 PDF 다운로드 준비됨`);}else throw Error(pdfJob.error||'PDF 작업이 중단됐습니다.');}catch(e){message(e.message);}finally{busy=false;buttonState();}};
function renderPackageJob(){
 if(!packageJob)return;
 $('packageDownload').hidden=true;
 if(packageJob.state==='complete'&&packageJob.result){
  if(dirty.size||packageJob.payload?.version!==editorial?.version||packageJob.payload?.revision!==editorial?.revision||editorial?.events.some(e=>e.sceneChanged)){
   $('packageNote').textContent='입력이나 장면이 바뀌었습니다. 확인하고 저장한 뒤 해설 자료를 다시 만들어 주세요.';
  }else{
   const r=packageJob.result;$('packageDownload').href=r.download;$('packageDownload').download=`KBL-${caseId}-해설자료.zip`;$('packageDownload').hidden=false;
   $('packageNote').textContent=`${r.sceneCount}개 장면 · ${(r.bytes/1024/1024).toFixed(1)} MB · ${r.pdfIncluded?'현재 PDF 포함':'PDF는 생성 후 다시 묶으면 포함됩니다.'}`;
  }
 }else $('packageNote').textContent=packageJob.error||packageJob.stage||'해설 자료 상태를 확인하고 있습니다.';
 buttonState();
}
async function pollPackage(){
 if(!packageJob)return;
 const generation=packageGeneration,jobId=packageJob.jobId;
 try{
  const result=await api(`/api/cases/${caseId}/review-package-jobs/${jobId}`);if(generation!==packageGeneration)return;packageJob=result.job;renderPackageJob();
  if(['queued','running'].includes(packageJob.state))packageTimer=setTimeout(pollPackage,3000);
  else if(packageJob.state==='complete'&&!$('packageDownload').hidden)message('해설 자료 ZIP을 만들었습니다. 내려받은 파일과 추가 설명을 AI에 전달하세요.');
 }catch(e){if(generation!==packageGeneration)return;$('packageNote').textContent='작업 상태 연결을 확인하고 있습니다. '+e.message;packageTimer=setTimeout(pollPackage,10000);}
}
async function restorePackage(){
 const generation=++packageGeneration;
 try{const result=await api(`/api/cases/${caseId}/review-package-jobs`);if(generation===packageGeneration&&result.job){packageJob=result.job;renderPackageJob();if(['queued','running'].includes(packageJob.state))pollPackage();}}
 catch(e){if(generation===packageGeneration)$('packageNote').textContent='해설 자료 상태를 확인하지 못했습니다. '+e.message;}
}
$('exportPackage').onclick=async()=>{packageGeneration++;clearTimeout(packageTimer);busy=true;buttonState();$('packageDownload').hidden=true;try{await persist();await refreshFlow();if(!data.reportReady)throw Error('변경된 장면의 검수를 먼저 완료하세요.');$('packageNote').textContent='현재 입력을 저장하고 작업을 등록하고 있습니다.';packageJob=(await api(`/api/cases/${caseId}/review-package-jobs`,{revision:editorial.revision,version:editorial.version})).job;renderPackageJob();if(['queued','running'].includes(packageJob.state))pollPackage();}catch(e){$('packageNote').textContent=e.message;message(e.message);}finally{busy=false;buttonState();}};
window.addEventListener('beforeunload',e=>{if(dirty.size){e.preventDefault();e.returnValue='';}});
async function init(){await refreshFlow();acceptEditorial(await api(`/api/cases/${caseId}/report-editorial`));await loadVersions();loadReadyVideos();videoBox.restore();restorePdf();restorePackage();}init().catch(e=>message(e.message));

// Videos saved with the case, whichever computer made them.
async function loadReadyVideos(){
 const box=$('readyVideos');
 try{
  const saved=await api(`/api/cases/${encodeURIComponent(caseId)}/review-videos`),rows=[];
  for(const event of saved.events||[]){
   const item=(event.items||[]).find(v=>v.state==='ready'&&v.playerOrientation==='map'&&v.poseMode!=='refit');if(!item)continue;
   const a=document.createElement('a');a.href=item.download;a.className='button secondary';a.textContent=`${event.number}번 영상 내려받기 ↗`;rows.push(a);
  }
  const total=(saved.events||[]).length,note=document.createElement('p');note.className='help';
  note.textContent=rows.length?`지금 장면으로 만든 영상 ${rows.length}/${total}개`:'지금 장면으로 만든 영상이 없습니다.';box.replaceChildren(note,...rows);
 }catch{box.replaceChildren();}
}
async function loadVersions(){
 const saved=await api(`/api/cases/${caseId}/reports`);
 $('publishedState').textContent=saved.publishedAt?'납품본 확정 '+new Date(saved.publishedAt).toLocaleString('ko-KR'):'';
 $('reportVersions').replaceChildren(...saved.versions.map(v=>{
  const row=document.createElement('div');row.className='result-actions';const a=document.createElement('a'),note=document.createElement('span'),publish=document.createElement('button');
  a.href=v.pdf;a.className='button secondary';a.textContent=`${v.pageCount}페이지 PDF${v.kind==='layout-preview'?' · 배치 개선본':''} · ${v.id.slice(0,6)} 내려받기`;bindReportDownload(a,caseId,message);
  note.textContent=(v.createdAt?new Date(v.createdAt).toLocaleString('ko-KR'):'기존 저장본')+(v.published?' · 납품본':'');
  publish.textContent=v.published?'납품본 확정됨':'이 개정을 납품본으로 확정';publish.disabled=v.published;publish.className='secondary';
  publish.onclick=async()=>{publish.disabled=true;try{await api(`/api/cases/${caseId}/reports/${v.id}/publish`,{});await loadVersions();message('납품본을 확정했습니다. 문안을 수정해도 이 개정은 보관됩니다.');}catch(e){message(e.message);publish.disabled=false;}};
  row.append(a,note,publish);return row;
 }));
 if(!saved.versions.length)$('reportVersions').textContent='PDF를 생성하면 이전 개정까지 이곳에 보관됩니다.';
}
