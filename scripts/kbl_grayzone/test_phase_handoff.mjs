import assert from 'node:assert/strict';
import {stageAllowed,nextWork} from '../../apps/web/public/kbl-grayzone/flow-progress.mjs';
import {reconcileScene,currentPoseVariant,poseForEntity,poseMatchesScene} from '../../apps/web/public/kbl-grayzone/scene-handoff.mjs';
import {restoreObjects} from '../../apps/web/public/kbl-grayzone/edit-history.mjs';
import {buildCoverage} from './report_coverage.mjs';
const data={events:Array.from({length:4},(_,i)=>({id:`r${i+1}`,stages:{objects:{complete:i===0},joints:{complete:false},spatial:{complete:false}}})),stages:{objects:{available:true},joints:{available:false},spatial:{available:false}},activeStage:'objects',nextEventId:'r2',reportReady:false};
assert.deepEqual(nextWork(data,'objects'),{stage:'objects',eventId:'r2'});
assert.equal(stageAllowed(data,'joints'),false);assert.equal(stageAllowed(data,'report'),false);
for(const e of data.events)e.stages.objects.complete=true;
data.activeStage='joints';data.nextEventId='r1';data.stages.joints.available=true;
assert.deepEqual(nextWork(data,'objects'),{stage:'joints',eventId:'r1'});
assert.equal(stageAllowed(data,'joints'),true);assert.equal(stageAllowed(data,'spatial'),false);
const frame={boxes:[{id:'R',roleSource:'manual-review'},{id:'P2'}],floorPositions:[{id:'R',role:'referee',xy:[1,2]},{id:'P2',role:'player',xy:[3,4],status:'manual-floor-contact'}]};
const previous={entities:[{id:'R',role:'player',team:'away',teamSource:'manual',x:8,y:9,positionSource:'manual',bodyHeading:1.2,viewHeading:.8},{id:'removed',role:'player',x:2,y:5}],observerId:'R'};
const result=reconcileScene(frame,previous,{heading:0});
assert.deepEqual(result.entities.map(e=>e.id),['R','P2']);assert.equal(result.entities[0].role,'referee');
assert.equal(result.entities[0].teamSource,undefined);assert.equal(result.entities[0].x,8);assert.equal(result.entities[0].viewHeading,.8);
assert.equal(result.entities[1].x,3);assert.equal(result.entities[1].positionSource,'manual-footpoint-proxy');assert.equal(previous.entities[0].role,'player');
const savedPose={poseVariantId:'v',poseJobId:'job'};
assert.equal(currentPoseVariant(savedPose,'job'),'v');
assert.equal(currentPoseVariant({...savedPose,courtStale:true},'job'),null);
assert.equal(currentPoseVariant({...savedPose,poseStale:true},'job'),null);
assert.equal(currentPoseVariant({...savedPose,evidenceStale:true},'job'),null);
assert.equal(currentPoseVariant({...savedPose,uniformStale:true},'job'),null);
assert.equal(currentPoseVariant(savedPose,'new-job'),null);
assert.equal(currentPoseVariant(savedPose,null),null);
const pose={people:[{id:'player',role:'player',x:2,y:3,spatialEligible:true,accepted:true,meshKey:'reviewed'},
 {id:'ref',role:'referee',x:null,y:null,spatialEligible:false,accepted:false}]};
const moved=[{id:'player',role:'player',x:12,y:13},{id:'ref',role:'referee',x:6,y:7,positionSource:'manual'}];
assert.equal(poseMatchesScene(pose,moved),true);
assert.equal(poseForEntity(pose,moved[0]).meshKey,'reviewed');
assert.equal(poseForEntity(pose,moved[1]),undefined);
assert.equal(poseMatchesScene(pose,[{...moved[0],role:'referee'},moved[1]]),false);
const staleFrame={boxes:[{id:'manual-ref',roleHint:'referee'},{id:'manual-player',roleHint:'player'}],floorPositions:[]};
const staleSaved={entities:[{id:'manual-ref',role:'referee',x:10,y:15,positionSource:'manual'},
 {id:'manual-player',role:'player',x:8,y:12,positionSource:'manual'}]};
assert.deepEqual(reconcileScene(staleFrame,staleSaved,{}).entities.map(({id,x,y})=>({id,x,y})),
 [{id:'manual-ref',x:10,y:15},{id:'manual-player',x:8,y:12}]);
const o={id:'P',role:'player',excluded:false};assert.equal(restoreObjects([{...o,spatialExcluded:true}],[o]).dirty.has('P'),true);
assert.equal(restoreObjects([{...o,spatialExcluded:false}],[o]).dirty.size,0);
// Recalculate a report using the exact pose rules used by the saved scene.
// The referee's posed eye is deliberately different from the neutral eye.
const snapshot={rendererVersion:'crew-visibility-v6-standing-referee',poseJobId:'fixture',
 state:{entities:[{id:'p1',role:'player',x:12,y:7,bodyHeading:0,bodyDirectionSource:'manual'},
  {id:'p2',role:'player',x:20,y:12,bodyHeading:0,bodyDirectionSource:'manual'},
  {id:'p3',role:'player',x:22,y:12,bodyHeading:0,bodyDirectionSource:'manual'},
  {id:'r1',role:'referee',x:2,y:7,bodyHeading:0,bodyDirectionSource:'manual'}],
  targetId:'p1',observerId:'r1',targetHeight:1.1,hfov:100,vfov:70},
 crewAnalysis:{rows:[{id:'r1',heading:0,counts:{visible:9,blocked:0,outside:0}}]}};
const reportPose={people:[{id:'p2',role:'player',x:19,y:12,spatialEligible:true,accepted:true,meshKey:'player-neutral',meshBodyHeading:0},
 {id:'p3',role:'player',x:null,y:null,spatialEligible:false,accepted:true,meshKey:'player-neutral'},
 {id:'r1',role:'referee',x:2,y:7,accepted:true,meshKey:'referee-neutral',eyeLocal:[0,20,1.7],meshBodyHeading:0}]};
const coverage=buildCoverage(snapshot,reportPose);
assert.equal(coverage.bodies.find(b=>b.id==='p2').meshKey,'player-neutral');
assert.equal(coverage.bodies.find(b=>b.id==='p2').x,20);
assert.equal(coverage.bodies.find(b=>b.id==='p3').meshKey,undefined);
assert.equal(coverage.bodies.find(b=>b.id==='r1').meshKey,undefined);
const bad=structuredClone(snapshot);bad.crewAnalysis.rows[0].counts={visible:8,blocked:1,outside:0};
assert.throws(()=>buildCoverage(bad,reportPose),/저장된 시야 계산이 일치하지 않습니다/);
const legacy=structuredClone(snapshot);legacy.rendererVersion='crew-visibility-v5-mannequin';
legacy.crewAnalysis.rows[0].counts={visible:0,blocked:0,outside:9};
assert.equal(buildCoverage(legacy,reportPose).bodies.find(b=>b.id==='r1').meshKey,'referee-neutral');
console.log('Match-wide phase gates, next clip, authoritative scene membership/roles, retained directions and image-only undo passed.');
