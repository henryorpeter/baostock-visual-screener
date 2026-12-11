// Run: node tests/test_frontend.cjs (no browser or packages required)
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, { innerHTML: "", textContent: "", style: {}, classList: { add() {}, remove() {}, toggle() {} } });
  return elements.get(id);
};
const timers = [];
const context = vm.createContext({
  URLSearchParams, AbortController, console,
  document: { hidden: false, getElementById: element },
  localStorage: { getItem() { throw new Error("storage blocked"); } },
  setTimeout(fn, ms) { timers.push({ fn, ms }); return timers.length; }, clearTimeout() {},
  setInterval(fn, ms) { timers.push({ fn, ms }); return timers.length; }, clearInterval() {},
});
vm.runInContext(source.slice(source.indexOf("  const $ ="), source.indexOf("  const PREFS_KEY")) +
  "; this.state = state; this.fmtNum = fmtNum; this.fmtPct = fmtPct; this.finiteNumber = finiteNumber;", context);
for (const value of [null, undefined, "", " ", NaN, Infinity, -Infinity, true, {}]) {
  assert.equal(context.fmtNum(value), "--");
  assert.equal(context.fmtPct(value), "--");
}
assert.equal(context.fmtPct(0), "0.00%");
assert.equal(context.fmtNum("7.858", 3), "7.858");
assert.equal(context.state.theme, "dark", "存储禁用不能中断初始化");
assert.equal(context.fmtQuoteTime("20261211120405"), "2026-12-11 12:04:05");
assert.equal(context.fmtQuoteTime(null), "--");
assert.match(context.analysisStatus({mode:"intraday", date:"2026-12-11", available:true, as_of_end:"20261211120405", generated_at:"2026-12-11 12:04:07"}), /盘中未收盘.*2026-12-11 12:04:05.*生成 2026-12-11 12:04:07/);
assert.match(context.analysisStatus({available:false}), /未生成信号/);
assert.match(context.analysisStatus({mode:"historical", date:"2026-12-10", available:true}), /收盘日线.*2026-12-10/);
const load = (start, end) => vm.runInContext(source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))), context);
load("  function escHtml(", "  function safeHexColor(");
load("  async function apiJson(", "  function chartPalette(");
load("  async function loadKline(", "  function renderTickerStrip(");
load("  function renderDiagnosisPopover(", "  async function loadDiagnosis(");
load("  async function flushHotMiniQueue(", "  function observeHotMiniIntraday(");
load("  let _ptProgTimer =", "  function renderPaperAll(");
load("  function paperExecutionReady(", "  function bindPaperEvents(");
load("  function renderPaperPicks(", "  function renderPaperLedger(");
load("  function fmtYuan(", "  function renderPaperStrategyChips(");
load("  function renderPaperKpis(", "  function renderPaperPicks(");
load("  function renderRadarStats(", "  function groupRadarAlerts(");
context.shortCode = code => code;
context.pctClass = () => "";
context.fmtLocalDate = () => "2026-12-08";
context.marketToday = () => "2026-12-08";
const cleared = [];
const rendered = [];
context.clearPriceChart = message => cleared.push(message);
context.renderTickerStrip = () => {};
context.setChartLoading = () => {};
context.showToast = () => {};
context.renderChart = data => rendered.push(data);
context.loadDiagnosis = () => {};
(async () => {
  context.setPtLoading(true, "回放中", "正在计算历史结果");
  assert.equal(element("ptProgPct").textContent, "已用 0 秒", "等待状态不能伪造百分比和处理阶段");
  context.setPtLoading(false);
  context.state.paperState = {};
  const html = fs.readFileSync(path.join(__dirname, "../static/index.html"), "utf8");
  assert.doesNotMatch(html, /btnPtRiskLock|紧急锁定开仓|日亏损锁|回撤锁/);
  assert.doesNotMatch(html, /ptUseFund|财报排雷（开仓必检）/);
  assert.doesNotMatch(html, /ptRiskTitle|pt-risk-guard|ptRiskValidation|单笔计划风险|历史回放参考|临板2%以内仅观察/);
  assert.doesNotMatch(source, /\/api\/paper\/risk\/lock/);
  assert.doesNotMatch(source, /renderPaperRisk|paperRiskReady|decision\.allowed|decision\.version/);
  const execution = {version:"strategy-score-v1", execution_mode:"paper", algorithm_enabled:false, analysis_version:"snapshot-analysis-v1", account_lock_enabled:false,
    locked:false, latched:false, reasons:[]};
  context.state.paperState = {risk:{version:"donchian-atr-risk-v1", execution_mode:"paper"}};
  const item = {code:"sh.600001", name:"测试", score:60, strategies:["2560战法"], amount_yi:2};
  const buyButton = () => element("ptPicksList").innerHTML.match(/<button class="pt-btn-buy"[^>]*>/)[0];
  context.renderPaperPicks({items:[item]});
  assert.match(buyButton(), /disabled/, "仍在执行旧算法的服务必须先更新");
  context.state.paperState = {risk:{...execution}, positions:[]};
  for (const decision of [undefined, {allowed:false, version:"old", reasons:["趋势未满足"]}, {allowed:true, version:"old"}]) {
    context.renderPaperPicks({items:[{...item, decision}], validation:{passed:false, reasons:["样本不足"]}});
    assert.doesNotMatch(buyButton(), /disabled/, "旧算法准入与历史报告不再影响买入申请");
    assert.doesNotMatch(element("ptPicksList").innerHTML, /趋势准入|趋势未满足|仅观察|ATR|开仓受限/);
  }
  context.renderPaperPicks({items:[{...item, fundamental_status:"not_checked"}]});
  assert.doesNotMatch(buyButton(), /disabled/, "财报未核查不能阻止合格候选申请模拟买入");
  assert.doesNotMatch(element("ptPicksList").innerHTML, /财报|基本面排雷/, "移除财报状态与必检提示");
  context.state.paperState.positions = [{code:item.code}];
  context.renderPaperPicks({items:[item]});
  assert.match(buyButton(), /disabled/, "已有持仓不能重复申请买入");
  context.state.paperState.positions = [];
  context.state.paperState.risk.execution_mode = "live";
  context.renderPaperPicks({items:[item]});
  assert.match(buyButton(), /disabled/, "此次调整仅适用于模拟盘");
  context.state.paperState.risk.execution_mode = "paper";
  context.state.paperState.risk.latched = true;
  context.state.paperState.risk.locked = true;
  context.renderPaperPicks({items:[item]});
  assert.doesNotMatch(buyButton(), /disabled/, "已停用的旧锁状态不能拦截合格模拟买入");
  context.state.paperState.risk.version = "old";
  context.renderPaperPicks({items:[item]});
  assert.match(buyButton(), /disabled/, "服务版本必须与移除算法后的前端匹配");
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) });
  await context.apiJson("/api/paper/backtest", {}, 120000);
  assert.equal(timers.at(-1).ms, 120000, "回测超时必须使用调用方指定的 120 秒");
  context.fetch = async () => ({ ok: true, status: 200, json: async () => { throw new Error("HTML returned"); } });
  await assert.rejects(context.apiJson("/api/test"), /格式错误/);
  context.fetch = async () => ({ ok: true, status: 200, json: async () => null });
  await assert.rejects(context.apiJson("/api/test"), /数据无效/);
  context.state.currentCode = "sz.002361";
  context.state.startDate = "2020-01-01";
  context.state.interval = "日线";
  context.state.chart = { stale: true };
  const pending = [];
  context.apiJson = () => new Promise(resolve => pending.push(resolve));
  const old = context.loadKline("sz.002361", "神剑股份");
  context.state.interval = "周线";
  const current = context.loadKline("sz.002361", "神剑股份");
  pending[1]({ code: "sz.002361", interval: "周线", bars: [] });
  await current;
  pending[0]({ code: "sz.002361", interval: "日线", bars: [] });
  await old;
  assert.equal(rendered.length, 1);
  assert.equal(rendered[0].interval, "周线", "旧周期响应不得覆盖当前图");
  context.apiJson = async () => { throw new Error("offline"); };
  await context.loadKline("sz.002361", "神剑股份");
  assert.match(cleared.at(-1), /加载失败/);
  assert.equal(context.state.klineData, null, "失败后不能留下旧行情数据");
  context.renderDiagnosisPopover({ code: "sz.002361", name: "神剑股份", fundamental_status: "historical_unavailable",
    scores: { overall: '<img src=x onerror=alert(1)>', fundamental: null }, verdict: { tone: '" onclick="evil()' }, fundamentals: {} });
  assert.ok(!element("diagBody").innerHTML.includes("<img"));
  assert.ok(!element("diagBody").innerHTML.includes("onclick"));
  assert.ok(element("diagBody").innerHTML.includes("历史基本面未提供"));
  assert.ok(!element("diagBody").innerHTML.includes("暂未触发显性财务"));
  context.state.view = "hot";
  context.state.miniIntraVisible.add("sz.002361");
  await context.flushHotMiniQueue();
  assert.equal(timers.at(-1).ms, 10000, "断网时不可 120ms 无限重试");
  context.state.view = "terminal";
  const before = timers.length;
  await context.flushHotMiniQueue();
  assert.equal(timers.length, before, "离开热榜不再发出迷你行情请求");
  context.renderPaperKpis({position_pct:null,max_drawdown_pct:null},{});
  assert.equal(element("ptKpiPosPct").textContent,"--","missing position percentage must not be shown as zero");
  assert.equal(element("ptKpiDd").textContent,"--");
  context.state.radarStats=[{tag:"test",n:1,p5:{n:1,avg:null,win:null},limit_rate:0,limit_hits:null}];
  context.renderRadarStats(element("radarStatsTest"));
  assert.match(element("radarStatsTest").innerHTML,/--%/);
  assert.doesNotMatch(element("radarStatsTest").innerHTML,/<small>0\/1<\/small>/,"missing hit counts must not become zero");
  console.log("Frontend storage, numeric validity, request race, historical disclosure and retry checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
