// Run: node tests/test_resident_ui.cjs -- no browser, server or native jobs required.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
const elements = new Map(), requests = [];
function element(id) {
  if (!elements.has(id)) elements.set(id, {textContent:"", disabled:false, attrs:{},
    classList:{toggle(){}}, setAttribute(k,v){this.attrs[k]=v;}, addEventListener(_,fn){this.click=fn;}});
  return elements.get(id);
}
const state = {paperActionBusy:false, paperServiceError:"", paperState:{config:{enabled:false}, runtime:{}}};
const context = vm.createContext({state, $:element,
  setPtLoading(value){state.paperActionBusy=value;}, showToast(){},
  apiJson(url, opts, timeout){
    assert.equal(url, "/api/paper/config");
    assert.equal(timeout, 30000);
    return new Promise((resolve,reject)=>requests.push({resolve,reject,payload:JSON.parse(opts.body)}));
  },
});
vm.runInContext(source.slice(source.indexOf("  function renderPaperExecutionStatus("), source.indexOf("  function renderPaperKpis(")),context);
context.syncPaperConfigForm = context.renderPaperExecutionStatus;
vm.runInContext(source.slice(source.indexOf('    $("btnPtToggleAuto")?.addEventListener('), source.indexOf('    $("btnPtPicks")?.addEventListener(')),context);
const button = element("btnPtToggleAuto"), hint = element("ptServiceStatus");
(async()=>{
  const pending = button.click();
  await button.click();
  assert.equal(requests.length,1,"重复点击不得重复创建后台任务");
  assert.equal(requests[0].payload.enabled,true);
  assert.equal(button.disabled,true);
  requests[0].resolve({config:{enabled:true},state:{config:{enabled:true},runtime:{running:true,service:{enabled:true}}}});
  await pending;
  assert.equal(button.disabled,false);
  assert.equal(button.attrs["aria-pressed"],"true");
  assert.match(hint.textContent,/后台常驻已开启.*关闭网页.*登录后/);
  const pause = button.click();
  assert.equal(requests[1].payload.enabled,false);
  requests[1].resolve({config:{enabled:false},state:{config:{enabled:false},runtime:{running:false,service:{enabled:false}}}});
  await pause;
  assert.match(hint.textContent,/两套策略均已暂停/);
  state.paperState.config.tail_nextday_enabled=true;
  state.paperState.runtime.service.enabled=true;
  context.renderPaperExecutionStatus(state.paperState.config);
  assert.match(hint.textContent,/后台常驻已开启/);
  assert.equal(button.attrs["aria-pressed"],"false","普通策略开关不得跟随爱坤开关");
  state.paperState.runtime.service={enabled:null,pending:true};
  context.renderPaperExecutionStatus(state.paperState.config);
  assert.match(hint.textContent,/正在确认/);
  assert.equal(hint.attrs.role,"status","状态查询中不能误报常驻任务未开启");
  state.paperState.runtime.service={enabled:true,pending:false};
  const fail = button.click();
  requests[2].reject(new Error("系统拒绝创建常驻任务"));
  await fail;
  context.renderPaperExecutionStatus(state.paperState.config);
  assert.equal(state.paperState.config.enabled,false);
  assert.equal(hint.textContent,"系统拒绝创建常驻任务","轮询不能清掉服务配置错误");
  assert.equal(hint.attrs.role,"alert");
  console.log("resident switch: enable/pause, duplicate clicks, errors and accessible state passed");
})().catch(err=>{console.error(err);process.exitCode=1;});
