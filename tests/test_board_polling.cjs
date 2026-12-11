// Run: node tests/test_board_polling.cjs (no browser or packages required)
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const source=fs.readFileSync(require("node:path").join(__dirname,"../static/board-desk.js"),"utf8");
const elements=new Map(),timers=new Map();
let id=0,viewActive=true;
const element=name=>{if(!elements.has(name))elements.set(name,{checked:true,setAttribute(){},classList:{contains:()=>viewActive,toggle(){}}});return elements.get(name);};
const context=vm.createContext({window:{history:{state:null,replaceState(state){this.state=state;}}},document:{hidden:false,getElementById:element},setTimeout(fn){timers.set(++id,fn);return id;},clearTimeout(key){timers.delete(key);}});
const start=source.indexOf("  function schedule()"),end=source.indexOf("  async function scan()",start);
vm.runInContext('const $=id=>document.getElementById(id); let active=true,timer=null;'+source.slice(start,end),context);
let finish,scans=0,loads=0;
context.load=()=>{loads++;return new Promise(resolve=>{finish=resolve;});};
context.scan=async()=>{scans++;};
context.inSession=()=>true;
vm.runInContext(source.slice(source.indexOf("  function setTab("),source.indexOf("  function metric(")),context);
viewActive=false;
context.setTab(true);
assert.equal(context.window.history.state.krBoardTab,true,"打板子页记录到浏览器当前历史，可随刷新恢复");
assert.equal(loads,0,"未显示交易台时恢复子页不提前请求");
const poll=async change=>{
  viewActive=true;context.document.hidden=false;
  context.schedule();
  const pending=timers.get(id)();
  change();finish();await pending;
};
(async()=>{
  await poll(()=>{viewActive=false;});
  assert.equal(scans,0,"等待状态接口期间离开交易台后不能再扫描全市场");
  await poll(()=>{context.document.hidden=true;});
  assert.equal(scans,0,"切后台后不能接着扫描");
  await poll(()=>{element("bdAuto").checked=false;});
  assert.equal(scans,0,"等待期间关闭自动扫描必须立即生效");
  element("bdAuto").checked=true;
  await poll(()=>{});
  assert.equal(scans,1,"当前可见且开启自动模式时正常扫描");
  assert.equal(loads,4);
  console.log("Board polling navigation, visibility and automatic-scan cancellation checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
