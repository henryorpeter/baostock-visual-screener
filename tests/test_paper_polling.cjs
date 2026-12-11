// Run: node tests/test_paper_polling.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
const timers = new Map(), elements = new Map(), requests = [], renders = [];
let timerId = 0, ledgerRenders = 0;
function element(id) {
  if (!elements.has(id)) elements.set(id, {textContent:"", disabled:false, classList:{toggle(){}}, setAttribute(){}});
  return elements.get(id);
}
const context = vm.createContext({
  console, AbortController,
  document:{hidden:false, getElementById:element},
  localStorage:{getItem(){ return null; }},
  setTimeout(fn, ms){ timers.set(++timerId, {fn, ms}); return timerId; },
  clearTimeout(id){ timers.delete(id); },
});
vm.runInContext(source.slice(source.indexOf("  const $ ="), source.indexOf("  const PREFS_KEY")) + ";this.state=state;", context);
vm.runInContext(source.slice(source.indexOf("  function paperExecutionReady("), source.indexOf("  function bindPaperEvents(")), context);
context.renderPaperAll = options => renders.push(options);
context.renderPaperLedger = () => ledgerRenders++;
context.apiJson = (url, opts) => new Promise((resolve, reject) => {
  assert.equal(url, "/api/paper/state?live=1");
  assert.equal(opts.method, undefined, "刷新只能读取状态");
  requests.push({resolve, reject, signal:opts.signal});
});
const makeState = price => ({
  positions:[{code:"sh.600519", current_price:price, quote_status:"live"}], picks:{items:[]},
  metrics:{total_equity:price*100}, config:{max_positions:3},
  quotes:{updated_at:"2026-12-11 14:00:00", live_count:1, estimated_count:0, delayed_count:0},
});
const tick = async () => {
  const timer = timers.get(context.state.paperPollTimer);
  assert(timer.ms >= 0 && timer.ms <= 1000, "刷新周期必须扣除请求耗时");
  return timer.fn();
};
(async () => {
  context.state.view = "paper";
  const first = context.loadPaperState();
  await context.loadPaperState();
  assert.equal(requests.length, 1, "慢请求不能重叠");
  requests[0].resolve(makeState(10));
  await first;
  assert.equal(renders[0].syncConfig, true);
  assert.equal(context.state.paperState.positions[0].current_price, 10);
  context.state.paperSettingsOpen = true;
  context.state.paperCurveMode = "backtest";
  context.state.paperBtData = {equity:[{total_equity:123}]};
  context.state.paperSelectedStrats.add("尚未保存的策略");
  const second = tick();
  requests[1].resolve(makeState(11));
  await second;
  assert.equal(context.state.paperState.metrics.total_equity, 1100);
  assert.equal(renders[1].syncConfig, false, "轮询不能覆盖配置草稿");
  assert.equal(renders[1].refreshPicks, false, "行情变化不能重建精选卡片");
  assert.equal(context.state.paperCurveMode, "backtest");
  assert.equal(context.state.paperBtData.equity[0].total_equity, 123);
  assert(context.state.paperSelectedStrats.has("尚未保存的策略"));

  const obsolete = tick();
  context.stopPaperPolling();
  assert.equal(requests[2].signal.aborted, true);
  assert.equal(timers.size, 0);
  const resumed = context.loadPaperState();
  requests[2].resolve(makeState(99));
  await obsolete;
  assert.equal(context.state.paperState.positions[0].current_price, 11, "离开前的响应不能覆盖新状态");
  assert(context.state.paperQuoteController, "旧请求收尾不能清掉新请求");
  requests[3].resolve(makeState(12));
  await resumed;
  assert.equal(context.state.paperState.positions[0].current_price, 12);

  const failure = tick();
  requests[4].reject(new Error("网络断开"));
  await failure;
  assert.equal(context.state.paperState.positions[0].current_price, 12);
  assert.match(element("ptQuoteStatus").textContent, /更新失败.*1 秒后重试/);
  assert.equal(ledgerRenders, 1);
  const recovered = tick();
  requests[5].resolve(makeState(13));
  await recovered;
  assert.equal(context.state.paperQuoteError, "");
  assert.match(element("ptQuoteStatus").textContent, /行情跟踪中.*每秒刷新/);

  for (const mode of ["hidden", "away", "action"]) {
    context.stopPaperPolling();
    context.document.hidden = mode === "hidden";
    context.state.view = mode === "away" ? "terminal" : "paper";
    context.state.paperActionBusy = mode === "action";
    await context.loadPaperState();
    assert.equal(requests.length, 6, `${mode} 时暂停轮询`);
    assert.equal(timers.size, 0);
  }
  console.log("paper polling: serial refresh, stale responses, retry, drafts, replay and pause passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
