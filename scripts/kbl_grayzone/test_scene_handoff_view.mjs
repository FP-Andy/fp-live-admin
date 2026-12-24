import assert from 'node:assert/strict';
import {inheritedViewDefaults,reconcileScene,stableOrder,variantStillFits} from '../../apps/web/public/kbl-grayzone/scene-handoff.mjs';
const previous={hfov:120,vfov:75,targetHeight:2.1,reviewPoint:{x:4,y:5},entities:[{id:'p1',role:'player',x:8,y:9}]};
const defaults={observerId:'r1',...inheritedViewDefaults(previous)};
const frame={floorPositions:[{id:'p1',role:'player',xy:[1,2]}],boxes:[{id:'p1',roleHint:'player'}]};
const fresh=reconcileScene(frame,null,defaults);
assert.equal(fresh.hfov,120);assert.equal(fresh.targetHeight,2.1);assert.equal(fresh.reviewPoint,undefined);assert.equal(fresh.entities[0].x,1);
const saved=reconcileScene(frame,{hfov:80,targetHeight:0.5,entities:[]},defaults);
assert.equal(saved.hfov,80);assert.equal(saved.targetHeight,0.5);
assert.deepEqual(inheritedViewDefaults({hfov:900,targetHeight:-1}),{hfov:100,vfov:70,targetHeight:1.1});
// 심판 이름표: 광각 심판 뒤에 직접 넣은 심판이 있어도 다시 열 때 순서가 그대로다(12-24 112경기 4번 장면).
const ids=list=>list.map(e=>e.id),ref=id=>({id,role:'referee'});
const order={entities:[ref('r1'),ref('wide-ref-1'),ref('added')]};
assert.deepEqual(ids(stableOrder([ref('added'),ref('r1'),ref('wide-ref-1')],order)),['r1','wide-ref-1','added']);
assert.deepEqual(ids(stableOrder([ref('wide-ref-2'),ref('new'),ref('r1')],{entities:[ref('r1')]})),['r1','new','wide-ref-2']);
assert.deepEqual(ids(stableOrder([ref('wide-ref-1'),ref('r1')],null)),['r1','wide-ref-1']);
// 보정 자세: 선수가 돌거나 움직이면 풀고, 심판만 바뀌면 그대로 둔다.
const fitted={entities:[{id:'p1',role:'player',x:1,y:2,bodyHeading:.5},{id:'r1',role:'referee',x:3,y:4,bodyHeading:0}]};
const change=(id,patch)=>({entities:fitted.entities.map(e=>e.id===id?{...e,...patch}:e)});
assert.equal(variantStillFits(fitted,structuredClone(fitted)),true);
assert.equal(variantStillFits(fitted,change('p1',{bodyHeading:.6})),false);
assert.equal(variantStillFits(fitted,change('p1',{x:1.5})),false);
assert.equal(variantStillFits(fitted,change('r1',{x:9})),true);
assert.equal(variantStillFits(fitted,change('r1',{role:'player'})),false);
console.log('View preferences carry forward without copying scene geometry or overriding saved settings.');
