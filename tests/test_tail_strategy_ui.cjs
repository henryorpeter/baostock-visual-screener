// Run: node tests/test_tail_strategy_ui.cjs -- isolated, never changes a real account.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "../static/index.html"), "utf8");
const elements = new Map(), requests = [], renders = [];
function element(id) {
  if (!elements.has(id)) elements.set(id, {textContent:"", value:"", disabled:false, attrs:{}, dataset:{}, error:"",
    classList:{toggle(){},add(){},remove(){}}, setAttribute(k,v){this.attrs[k]=v;}, addEventListener(type,fn){if(type==="close")this.onclose=fn;else this[type]=fn;},
    hasAttribute(name){return name==="data-market-time" && id==="ptTailExitTime";},
    setCustomValidity(error){this.error=error;}, reportValidity(){const lo=this.min??.1;return !this.error && this.value!=="" && (this.type!=="number" || (Number(this.value)>=lo && Number(this.value)<=this.max));},
    focus(){assert.equal(this.disabled,false,"必须先恢复入口按钮再归还焦点");this.focused=true;}, showModal(){this.open=true;}, close(){this.open=false;this.onclose?.();}});
  return elements.get(id);
}
const defaults={enabled:false, max_positions:3, tail_nextday_enabled:false, tail_buy_start:"14:45", tail_buy_end:"14:55",
  tail_exit_time:"14:50", tail_profit_activate_pct:2, tail_profit_drawdown_pct:.7, tail_reserve_slots:1, tail_reserve_cash_pct:30, tail_strategies:["海龟突破策略"]};
for(const [id,min,max] of [["ptTailBuyStart","14:30","14:55"],["ptTailBuyEnd","14:31","14:56"],["ptTailExitTime","09:30","14:56"]]) {
  element(id).dataset={wheelTime:"",min,max};
}
for(const [id,min,max] of [["ptTailProfitActivate",.1,30],["ptTailProfitDrawdown",.1,10],["ptTailReserveSlots",0,20],["ptTailReserveCashPct",0,100]]) Object.assign(element(id),{type:"number",min,max});
const state = {view:"paper", paperActionBusy:false, paperTailError:"", paperTailSaving:false,
  paperTailSelectedStrats:new Set(), paperSelectedStrats:new Set(["普通策略"]), paperState:{config:{...defaults}, runtime:{}}};
const context = vm.createContext({state, $:element, document:{hidden:false}, window:{},
  renderPaperStrategyChips(list,tail){assert.equal(tail,true);state.paperTailSelectedStrats=new Set(list);},
  stopPaperPolling(){}, loadPaperState(){}, showToast(){},
  renderPaperAll(options){renders.push(options);context.renderPaperTailStrategy(state.paperState.config);},
  apiJson(url,opts){
    assert.equal(url,"/api/paper/config");
    return new Promise((resolve,reject)=>requests.push({resolve,reject,payload:JSON.parse(opts.body)}));
  },
});
const wheel = fs.readFileSync(path.join(__dirname,"../static/time-wheel.js"),"utf8");
vm.runInContext(wheel.slice(wheel.indexOf("  function timeError("),wheel.indexOf("  function update(")),context);
context.window.KrTimeWheel={timeError:context.timeError,close(){}};
const timeInput={dataset:{min:"09:30",max:"14:56"},hasAttribute(){return true;}};
for(const value of ["9:30","24:00","14:60","09:29","14:57","11:30","12:59",""]) assert(context.timeError(value,timeInput));
for(const value of ["09:30","11:29","13:00","14:56"]) assert.equal(context.timeError(value,timeInput),"");
vm.runInContext(source.slice(source.indexOf("  function renderPaperTailStrategy("),source.indexOf("  function renderPaperKpis(")),context);
vm.runInContext(source.slice(source.indexOf('    $("btnPtTailSettings")?.addEventListener('),source.indexOf('    for (const [id, key] of [["ptStrategyChips"')),context);
const feedback=element("ptTailFeedback"), replay=element("btnPtBacktest");
function resolve(index) {
  const cfg={...state.paperState.config,...requests[index].payload};
  requests[index].resolve({config:cfg});
}
(async()=>{
  context.renderPaperTailStrategy(state.paperState.config);
  assert.equal(replay.disabled,false);
  assert.equal(element("btnPtTailDisable").disabled,true);
  assert.equal(element("btnPtTailEnable").disabled,false);
  assert.match(element("ptTailSummary").textContent,/14:45.*14:55.*未扣费浮盈达到 2%.*回落 0.7%.*14:50/);
  assert.match(html,/爱坤战法/);
  assert.match(html,/无法预知次日最高价/);
  assert.match(html,/两个开关分别控制各自的自动买卖/);
  assert.doesNotMatch(html,/id="ptTailNextday"|type="time" id="ptTail/);
  element("btnPtTailSettings").click();
  assert.equal(element("ptTailDialog").open,true);
  assert.equal(element("ptTailProfitDrawdown").value,"0.7","打开弹窗必须保留已保存的自定义参数");
  element("ptTailBuyStart").value="14:35";
  element("ptInitialCash").value="123456";
  const enable=element("btnPtTailEnable").click();
  await element("btnPtTailEnable").click();
  assert.equal(requests.length,1,"重复点击不得并发写入配置");
  assert.deepEqual(requests[0].payload,{tail_strategies:["海龟突破策略"],tail_buy_start:"14:35",tail_buy_end:"14:55",tail_exit_time:"14:50",
    tail_profit_activate_pct:2,tail_profit_drawdown_pct:.7,tail_reserve_slots:1,tail_reserve_cash_pct:30,tail_nextday_enabled:true});
  assert.equal(element("btnPtTailEnable").disabled,true);
  assert.equal(element("btnPtTailEnable").textContent,"开启中…");
  assert.equal(element("btnPtTailEnable").attrs["aria-busy"],"true");
  assert.equal(element("btnPtTailSave").attrs["aria-busy"],"false");
  assert.equal(element("btnPtTailDisable").attrs["aria-busy"],"false");
  assert.equal(element("btnPtTailClose").disabled,true);
  let prevented=false;
  element("ptTailDialog").cancel({preventDefault(){prevented=true;}});
  assert.equal(prevented,true,"请求完成前 Esc 不应让结果反馈消失");
  assert.equal(element("ptTailDialog").open,true,"收到成功响应前不可关闭");
  assert.equal(element("ptTailBuyStart").disabled,true,"保存中禁止继续修改被提交的参数");
  assert.equal(element("btnPtTailSettings").disabled,true);
  resolve(0); await enable;
  assert.equal(element("ptTailDialog").open,false,"开启成功且配置核对通过后自动关闭弹窗");
  assert.equal(element("btnPtTailSettings").focused,true);
  assert.equal(element("btnPtTailEnable").textContent,"已开启");
  assert.equal(element("btnPtTailEnable").attrs["aria-busy"],"false");
  assert.equal(element("btnPtTailClose").disabled,false);
  prevented=false;
  element("ptTailDialog").cancel({preventDefault(){prevented=true;}});
  assert.equal(prevented,false,"请求完成后恢复 Esc");
  assert.equal(element("ptTailBuyStart").disabled,false);
  assert.equal(state.paperState.config.enabled,false,"开启战法不得改变普通策略开关");
  assert.equal(state.paperState.config.tail_nextday_enabled,true);
  assert.equal(element("btnPtTailDisable").disabled,false);
  assert.equal(replay.disabled,false,"普通策略回放不受爱坤开关影响");
  assert.match(feedback.textContent,/已独立开启.*无需开启普通策略/);
  assert.deepEqual([...state.paperSelectedStrats],["普通策略"]);
  assert.equal(element("ptInitialCash").value,"123456");
  assert.equal(renders[0].syncConfig,false);
  element("btnPtTailSettings").click();
  element("ptTailBuyStart").value="invalid";
  const disable=element("btnPtTailDisable").click();
  assert.equal(element("btnPtTailDisable").textContent,"关闭中…");
  assert.deepEqual(requests[1].payload,{tail_nextday_enabled:false},"关闭战法不受未保存草稿限制");
  resolve(1); await disable;
  assert.equal(element("ptTailDialog").open,true,"关闭战法后保留弹窗，便于继续调整");
  assert.equal(replay.disabled,false);
  await element("btnPtTailEnable").click();
  assert.equal(requests.length,2,"无效时间禁止开启或保存");
  for(const [id,value] of [["ptTailBuyStart","14:29"],["ptTailBuyEnd","14:35"],["ptTailExitTime","11:30"],["ptTailProfitDrawdown","0"],["ptTailReserveSlots","5"],["ptTailReserveSlots","1.5"],["ptTailReserveCashPct","105"]]) {
    context.syncPaperTailForm(state.paperState.config);
    element(id).value=value;
    await element("btnPtTailSave").click();
    assert.equal(requests.length,2,`无效参数 ${id} 不得发出请求`);
  }
  context.syncPaperTailForm(state.paperState.config);
  element("ptTailProfitDrawdown").value="0.9";
  const save=element("btnPtTailSave").click();
  assert.equal(element("btnPtTailSave").textContent,"保存中…");
  assert.equal(Object.hasOwn(requests[2].payload,"tail_nextday_enabled"),false);
  assert.equal(Object.hasOwn(requests[2].payload,"strategies"),false);
  assert.deepEqual(requests[2].payload.tail_strategies,["海龟突破策略"]);
  resolve(2); await save;
  assert.equal(element("ptTailDialog").open,true,"单独保存参数不应关闭弹窗");
  assert.equal(state.paperState.config.tail_nextday_enabled,false,"保存参数不得改变开关");
  assert.equal(state.paperState.config.tail_profit_drawdown_pct,.9);
  const failed=element("btnPtTailEnable").click();
  requests[3].reject(new Error("保存失败")); await failed;
  assert.equal(element("ptTailDialog").open,true,"保存失败时保留弹窗和参数");
  assert.equal(element("ptTailProfitDrawdown").value,"0.9");
  assert.equal(element("btnPtTailEnable").textContent,"开启战法");
  assert.equal(element("btnPtTailClose").disabled,false);
  assert.equal(state.paperState.config.tail_nextday_enabled,false);
  assert.equal(feedback.textContent,"保存失败");
  assert.equal(feedback.attrs.role,"alert");
  const unsupported=element("btnPtTailEnable").click();
  requests[4].resolve({config:{...state.paperState.config,tail_nextday_enabled:true,tail_profit_drawdown_pct:1}});
  await unsupported;
  assert.equal(element("ptTailDialog").open,true,"响应配置不匹配时不能当成功关闭");
  assert.match(feedback.textContent,/配置未生效/);
  vm.runInContext(source.slice(source.indexOf('    for (const [id, key] of [["ptStrategyChips"'),source.indexOf('    $("btnPtSaveCfg")?.addEventListener(')),context);
  const chip=element("tailChip");chip.dataset.strat="阻力位突破策略";
  element("ptTailStrategyChips").click({target:{closest(){return chip;}}});
  assert.equal(state.paperTailSelectedStrats.has(chip.dataset.strat),true);
  assert.deepEqual([...state.paperSelectedStrats],["普通策略"],"战法选股草稿不得污染普通策略");
  assert.equal(chip.attrs["aria-pressed"],"true");
  chip.disabled=true;
  element("ptTailStrategyChips").click({target:{closest(){return chip;}}});
  assert.equal(state.paperTailSelectedStrats.has(chip.dataset.strat),true,"保存期间禁止修改策略草稿");
  chip.disabled=false;
  element("ptTailStrategyChips").click({target:{closest(){return chip;}}});
  assert.equal(state.paperTailSelectedStrats.has(chip.dataset.strat),false);
  const savedSelection=state.paperTailSelectedStrats;
  state.paperTailSelectedStrats=new Set();
  assert.equal(context.paperTailParameters(),null,"空选股列表不能保存或运行");
  state.paperTailSelectedStrats=savedSelection;
  console.log("sparrow strategy UI: explicit actions, atomic parameters, races, drafts, validation and errors passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
