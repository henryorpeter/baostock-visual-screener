// Run: node tests/test_tail_strategy_ui.cjs -- isolated, never changes a real account.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "../static/index.html"), "utf8");
const elements = new Map(), requests = [], renders = [];
function element(id) {
  if (!elements.has(id)) elements.set(id, {textContent:"", value:"", checked:false, disabled:false, attrs:{},
    classList:{toggle(){}}, setAttribute(k,v){this.attrs[k]=v;}, addEventListener(_,fn){this.change=fn;}});
  return elements.get(id);
}
const state = {view:"paper", paperActionBusy:false, paperTailError:"", paperTailSaving:false,
  paperState:{config:{enabled:false,tail_nextday_enabled:false}, runtime:{}}};
const context = vm.createContext({state, $:element, document:{hidden:false},
  stopPaperPolling(){}, loadPaperState(){}, showToast(){},
  renderPaperAll(options){renders.push(options);context.renderPaperTailStrategy(state.paperState.config);},
  apiJson(url,opts){
    assert.equal(url,"/api/paper/config");
    return new Promise((resolve,reject)=>requests.push({resolve,reject,payload:JSON.parse(opts.body)}));
  },
});
vm.runInContext(source.slice(source.indexOf("  function renderPaperTailStrategy("),source.indexOf("  function renderPaperKpis(")),context);
vm.runInContext(source.slice(source.indexOf('    $("ptTailNextday")?.addEventListener('),source.indexOf('    $("ptStrategyChips")?.addEventListener(')),context);
const toggle=element("ptTailNextday"), feedback=element("ptTailFeedback"), replay=element("btnPtBacktest");
(async()=>{
  context.renderPaperTailStrategy(state.paperState.config);
  assert.equal(toggle.checked,false);
  assert.equal(replay.disabled,false);
  assert.match(element("ptTailSummary").textContent,/14:45.*14:55.*未扣费浮盈达到 2%.*回落 1%.*14:50/);
  assert.match(html,/无法预知次日最高价/);
  assert.match(html,/已有策略持仓仍按建仓时的退出计划/);
  element("ptTailBuyStart").value="14:35"; // Unsaved form draft must survive a switch.
  toggle.checked=true;
  const enable=toggle.change();
  await toggle.change();
  assert.equal(requests.length,1,"重复切换不得并发写入配置");
  assert.deepEqual(requests[0].payload,{tail_nextday_enabled:true});
  assert.equal(toggle.disabled,true);
  requests[0].resolve({config:{enabled:false,tail_nextday_enabled:true}});
  await enable;
  assert.equal(state.paperState.config.enabled,false,"策略开关不得启用后台自动运行");
  assert.equal(toggle.checked,true);
  assert.equal(toggle.disabled,false);
  assert.equal(replay.disabled,true,"日线回放不能冒充盘中策略回放");
  assert.match(replay.title,/日线数据无法还原/);
  assert.match(feedback.textContent,/自动运行已暂停/);
  assert.equal(element("ptTailBuyStart").value,"14:35");
  assert.equal(renders[0].syncConfig,false);
  toggle.checked=false;
  const disable=toggle.change();
  requests[1].resolve({config:{enabled:false,tail_nextday_enabled:false}});
  await disable;
  assert.equal(replay.disabled,false);
  toggle.checked=true;
  const failed=toggle.change();
  requests[2].reject(new Error("保存失败"));
  await failed;
  context.renderPaperTailStrategy(state.paperState.config);
  assert.equal(toggle.checked,false,"失败时恢复服务端已保存的开关");
  assert.equal(feedback.textContent,"保存失败");
  assert.equal(feedback.attrs.role,"alert");
  const unsupported=toggle.change();
  requests[3].resolve({config:{enabled:false}});
  await unsupported;
  assert.match(feedback.textContent,/配置未生效/);
  console.log("tail strategy UI: isolated switch, races, drafts, replay limits and errors passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
