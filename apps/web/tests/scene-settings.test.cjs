// 씬모션 편집 설정 이어 적용(2026-12-04) — 클립을 열 때 화면에 놓을 값.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const ts=require('typescript'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const context={exports:{}};
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname,'../lib/sceneSettings.ts'),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,context);
const {resolveClipSettings,homeToActing,actingToHome,describePoint}=context.exports;
const plain=(v)=>JSON.parse(JSON.stringify(v));
const SUB=[{jersey:'12',positionSlot:'player_1_0',isSubstitute:false},{jersey:'7',positionSlot:'SUB',isSubstitute:true}];
const view=(o)=>({clip:{id:'c4',number:4},effective:{},sources:{},points:[],has_scenes:false,recorded:{},...o});

test('홈 공격 방향 ↔ 행위 팀 방향',()=>{
 assert.equal(homeToActing('left','home'),'left');
 assert.equal(homeToActing('left','away'),'right');
 assert.equal(actingToHome('right','away'),'left');
});
test('씬 없는 클립: 지점 값을 쓴다(어웨이 클립은 방향을 뒤집어)',()=>{
 const v=view({effective:{half:'2H',homeDirection:'left',roster:{home:SUB,away:'original'}}});
 assert.deepEqual(plain(resolveClipSettings(v,'home')),{mode:'carried',half:'2H',direction:'left',roster:{home:SUB}});
 assert.equal(resolveClipSettings(v,'away').direction,'right');
});
test('지점이 없는 항목은 건드리지 않는다(화면 기본값 유지)',()=>{
 const r=plain(resolveClipSettings(view({}),'home'));
 assert.deepEqual(r,{mode:'carried',roster:{}});
});
test('씬 있는 클립: 기록된 명단을 쓰고 지점은 무시',()=>{
 const v=view({has_scenes:true,effective:{homeDirection:'left',roster:{home:SUB}},recorded:{half:'1H',direction:'right',team:'home',roster:{}}});
 assert.deepEqual(plain(resolveClipSettings(v,'home')),{mode:'recorded',roster:{}});
});
test('씬 있는 옛 클립(명단 기록 없음)은 지점 명단으로 대신',()=>{
 const v=view({has_scenes:true,effective:{roster:{home:SUB}},recorded:{half:'1H'}});
 assert.deepEqual(plain(resolveClipSettings(v,'home')).roster,{home:SUB});
});
test('표시 문구',()=>{
 assert.equal(describePoint({clipId:'c3',clipNumber:3,labels:['홈 공격 왼쪽','홈 명단']}),'클립 3부터 홈 공격 왼쪽 · 홈 명단');
});
