// 2026-12-02 작업 도구 맞추기 — 클립 기본 앞 7초(브라우저 저장값 옮기기), 신청 팀명 그대로·'상대팀', 상대 유니폼 색 확인.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const ts=require('typescript'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const load=(rel)=>{const context={exports:{}};vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname,rel),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,context);return context.exports;};
const pad=load('../lib/clipPad.ts');
const teams=load('../lib/requestTeams.ts');
const store=(init={})=>{const m=new Map(Object.entries(init));return{getItem:(k)=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),m};};

test('새 브라우저는 앞 7초·뒤 3초',()=>{
 assert.deepEqual({...pad.loadClipPads(store())},{before:7,after:3});
});
test('옛 기본(앞 10초)이 저장돼 있으면 7초로 옮긴다',()=>{
 assert.deepEqual({...pad.loadClipPads(store({'fp-clip-pad-before-v2':'10','fp-clip-pad-after-v2':'3'}))},{before:7,after:3});
});
test('일부러 바꾼 값은 그대로',()=>{
 assert.deepEqual({...pad.loadClipPads(store({'fp-clip-pad-before-v2':'12','fp-clip-pad-after-v2':'5'}))},{before:12,after:5});
});
test('v3 로 옮긴 뒤 일부러 고른 10 은 유지된다',()=>{
 const s=store({'fp-clip-pad-before-v2':'10'});
 pad.saveClipPads(s,{before:10,after:3});
 assert.equal(pad.loadClipPads(s).before,10);
});

test('신청 팀명은 그대로, 상대가 비면 상대팀',()=>{
 const m={team:{teamName:'FC 서울 United '},opponent:{name:'  '}};
 assert.deepEqual({...teams.requestTeamNames(m,'home')},{home:'FC 서울 United ',away:'상대팀'});
 assert.deepEqual({...teams.requestTeamNames({team:{teamName:'우리'},opponent:{name:'Real 강남'}},'away')},{home:'Real 강남',away:'우리'});
 assert.deepEqual({...teams.requestTeamNames({team:{teamName:'우리'}},'home')},{home:'우리',away:'상대팀'});
});
test('작업자가 고친 칸은 덮지 않는다',()=>{
 assert.equal(teams.shouldAutofill('','상대팀',true),true);
 assert.equal(teams.shouldAutofill('상대팀','상대팀',true),true);
 assert.equal(teams.shouldAutofill('강남FC','상대팀',true),false);
 assert.equal(teams.shouldAutofill('강남FC','상대팀',false),true,'다른 작업으로 넘어오면 새로 채운다');
});
test('상대 유니폼 색이 없으면 확인 대상',()=>{
 assert.equal(teams.opponentUniformMissing({opponent:{name:'x'}}),true);
 assert.equal(teams.opponentUniformMissing({opponent:{jerseyColorArgb:4278190335}}),false);
 assert.equal(teams.opponentUniformMissing({opponent:{uniform:{primaryArgb:4294967295}}}),false);
 assert.equal(teams.opponentUniformMissing({}),true);
});
