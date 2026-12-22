// Run: node tests/test_paper_polling.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
const timers = new Map(), elements = new Map(), requests = [], picksRequests = [], renders = [];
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
context.renderPaperPicks = () => {};
context.showToast = () => {};
context.apiJson = (url, opts) => new Promise((resolve, reject) => {
  if (url === "/api/paper/picks") {
    assert.equal(opts.method, "POST");
    assert.equal(JSON.parse(opts.body).live, true);
    picksRequests.push({resolve, reject, body: JSON.parse(opts.body)});
    return;
  }
  assert.equal(url, "/api/paper/state?live=1");
  assert.equal(opts.method, undefined, "刷新只能读取状态");
  requests.push({resolve, reject, signal:opts.signal});
});
const makeState = price => ({
  positions:[{code:"sh.600519", current_price:price, quote_status:"live"}], picks:{items:[]},
  trades:[{id:1, code:"sh.600519", price:10, shares:100}],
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
  const originalTrades = context.state.paperState.trades;
  assert.equal(picksRequests.length, 1, "进入交易台应自动选股");
  assert.equal(picksRequests[0].body.force, false, "自动选股复用服务端缓存");
  context.state.paperSettingsOpen = true;
  context.state.paperCurveMode = "backtest";
  context.state.paperBtData = {equity:[{total_equity:123}]};
  context.state.paperSelectedStrats.add("尚未保存的策略");
  const second = tick();
  requests[1].resolve(makeState(11));
  await second;
  assert.equal(context.state.paperState.metrics.total_equity, 1100);
  assert.equal(context.state.paperState.trades, originalTrades, "未变化的交割单应复用，避免每秒重建历史表格");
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
  const corrected = makeState(13);
  corrected.trades[0].price = 11;
  requests[5].resolve(corrected);
  await recovered;
  assert.notEqual(context.state.paperState.trades, originalTrades, "同一笔成交的内容变化也必须更新");
  assert.equal(context.state.paperState.trades[0].price, 11);
  assert.equal(context.state.paperQuoteError, "");
  assert.match(element("ptQuoteStatus").textContent, /行情跟踪中.*每秒刷新/);
  assert.equal(picksRequests.length, 1, "持仓每秒刷新不能重复扫描全市场");

  const selected = {items:[{code:"sh.600519", price:13}], analysis:{available:true, generated_at:"2026-12-16 13:41:00"}};
  picksRequests[0].resolve(selected);
  await Promise.resolve(); await Promise.resolve();
  assert.equal(context.state.paperState.picks, selected);
  assert.equal(context.state.paperPicksLoading, false);
  await context.refreshPaperPicks();
  assert.equal(picksRequests.length, 1, "一分钟内无需重复选股");
  const failedScan = context.refreshPaperPicks(true);
  await context.refreshPaperPicks(true);
  assert.equal(picksRequests.length, 2, "手动和自动请求不能重叠");
  picksRequests[1].resolve({items:[], analysis:{available:false}, summary:"行情暂不可用"});
  await failedScan;
  assert.equal(context.state.paperState.picks.items[0].price, 13, "失败应保留上次有效候选");
  assert.equal(context.state.paperState.picks.display_only, true, "保留结果只能查看");
  assert.match(context.state.paperPicksError, /行情暂不可用/);

  context.state.paperPicksAt = Date.now() - 61000;
  const retryScan = context.refreshPaperPicks();
  assert.equal(picksRequests.length, 3, "一分钟后自动重试");
  picksRequests[2].resolve({items:[], analysis:{available:true}, summary:"当前无符合条件的候选"});
  await retryScan;
  assert.equal(context.state.paperState.picks.items.length, 0, "有效的空结果应替换过期候选");
  assert.equal(context.state.paperPicksError, "");

  for (const mode of ["hidden", "away", "action"]) {
    context.stopPaperPolling();
    context.document.hidden = mode === "hidden";
    context.state.view = mode === "away" ? "terminal" : "paper";
    context.state.paperActionBusy = mode === "action";
    await context.loadPaperState();
    await context.refreshPaperPicks(true);
    assert.equal(requests.length, 6, `${mode} 时暂停轮询`);
    assert.equal(picksRequests.length, 3, `${mode} 时暂停自动选股`);
    assert.equal(timers.size, 0);
  }
  const replayRequests = [], notices = [];
  let replayClick;
  context.state.paperActionBusy = false;
  context.setPtLoading = busy => { context.state.paperActionBusy = busy; };
  context.drawPaperEquityChart = () => {};
  context.showToast = (message, error = false) => notices.push({message, error});
  context.apiJson = (url, opts, timeout) => new Promise((resolve, reject) => {
    replayRequests.push({url, opts, timeout, resolve, reject});
  });
  element("ptBtDays").value = "180";
  element("btnPtBacktest").addEventListener = (_event, handler) => { replayClick = handler; };
  for (const id of ["ptCurveModeSeg", "ptLedgerSeg"]) element(id).querySelectorAll = () => [];
  const replayStart = source.indexOf('    $("btnPtBacktest")?.addEventListener');
  vm.runInContext(source.slice(replayStart, source.indexOf('    $("btnPtReset")?.addEventListener', replayStart)), context);
  const replay = replayClick();
  await replayClick();
  assert.equal(replayRequests.length, 1, "等待回放时重复点击不能创建新请求");
  assert.equal(replayRequests[0].url, "/api/paper/backtest");
  assert.equal(JSON.parse(replayRequests[0].opts.body).days, 180);
  assert.equal(replayRequests[0].timeout, 600000, "长回放应允许等待十分钟");
  assert.equal(element("btnPtBacktest").disabled, true);
  replayRequests[0].resolve({metrics:{days:180, total_return_pct:1.5}});
  await replay;
  assert.equal(context.state.paperCurveMode, "backtest");
  assert.equal(context.state.paperBtData.metrics.days, 180);
  assert.equal(context.state.paperActionBusy, false);
  assert.equal(element("btnPtBacktest").disabled, false);
  const timedOut = replayClick();
  replayRequests[1].reject(new Error("请求超时，请稍后重试"));
  await timedOut;
  assert.match(notices.at(-1).message, /相同参数.*尚未完成/);
  assert.equal(notices.at(-1).error, false, "等待超时不能误报后台计算已经失败");
  assert.equal(context.state.paperBtData.metrics.days, 180, "等待失败时保留上次完整结果");
  assert.equal(context.state.paperActionBusy, false);
  console.log("paper polling: serial refresh, stale responses, retry, drafts, replay queue and pause passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
