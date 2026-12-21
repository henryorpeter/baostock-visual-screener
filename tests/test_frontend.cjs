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
{
  let click;
  const button = { expanded: 'false', addEventListener(_event, handler) { click = handler; },
    getAttribute() { return this.expanded; }, setAttribute(_name, value) { this.expanded = value; } };
  const label = { textContent: '展开 ▾' };
  const start = source.indexOf('    $("mobileFilterToggle").addEventListener');
  vm.runInNewContext(source.slice(start, source.indexOf('    // Popover triggers', start)), {
    $: id => id === 'mobileFilterToggle' ? button : label,
  });
  click();
  assert.equal(button.expanded, 'true');
  assert.equal(label.textContent, '收起 ▴');
  click();
  assert.equal(button.expanded, 'false');
  assert.equal(label.textContent, '展开 ▾');
}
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
load("  function buildDockRowHtml(", "  function appendMoreDockRows(");
context.renderSparkline = () => "";
const wedgeRow = {code:"sh.600000", name:"测试股", close:12.1, pctChg:-.8,
  strategies:["W底策略", "下降楔形策略"], count:2,
  reasons:{"下降楔形策略":"准备突破 · 距上沿 0.7%"}};
context.state.dockMode = "agg";
assert.match(context.buildDockRowHtml(wedgeRow, 0, false), /sr-sub mono">600000 · 准备突破/);
context.state.dockMode = "signals";
assert.match(context.buildDockRowHtml({...wedgeRow, strategy:"下降楔形策略", reason:"已突破 · 第 1 根"}, 0, false), /sr-sub mono">600000 · 已突破/);
assert.doesNotMatch(context.buildDockRowHtml(wedgeRow, 0, true), /准备突破/);
context.state.dockMode = "agg";
assert.equal(context.dataNotice(null), "");
assert.equal(context.dataNotice("行情来源：腾讯行情"), "");
assert.equal(context.dataNotice("腾讯行情请求失败"), "部分数据暂不可用，请稍后重试。");
assert.equal(context.dataNotice("缺失日期：2026-12-10"), "缺失日期：2026-12-10");
assert.equal(context.dataNotice("东方财富"), "东方财富", "不能隐藏真实股票名称");
load("  async function apiJson(", "  function chartPalette(");
load("  async function loadKline(", "  function renderTickerStrip(");
load("  function renderDiagnosisPopover(", "  async function loadDiagnosis(");
load("  function activeMiniIntradayRoot(", "  function observeHotMiniIntraday(");
load("  let _ptProgTimer =", "  function renderPaperAll(");
load("  function paperExecutionReady(", "  function bindPaperEvents(");
load("  function renderPaperPicks(", "  function renderPaperLedger(");
load("  function fmtYuan(", "  function renderPaperStrategyChips(");
load("  function renderPaperKpis(", "  function renderPaperPicks(");
load("  function getActivePaperSeries(", "  let _ptProgTimer =");
load("  function renderRadarStats(", "  function groupRadarAlerts(");
load("  function syncKlineZoomUI(", "  function stopIntradayPolling(");
load("  function positionSubpaneLegends(", "  // ==================== EXPORT");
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
  context.window = {devicePixelRatio:1};
  const replayCanvas = element("ptEquityCanvas");
  replayCanvas.getContext = () => ({setTransform(){},clearRect(){}});
  element("btnPtQuickBt").addEventListener = () => {};
  context.state.paperCurveMode = "backtest";
  context.state.paperBtData = {equity:[], metrics:{days:200, missing_index_days:199, closed_trades:48},
    data_warnings:["09:45 的盘中买入时段未还原", "<img src=x onerror=alert(1)>不可作为完整自动交易回测"]};
  for (const width of [390, 820, 1440]) {
    replayCanvas.getBoundingClientRect = () => ({width, height:240});
    context.drawPaperEquityChart();
    assert.match(element("ptBtBanner").innerHTML, /日线近似回放[\s\S]*次日开盘买入[\s\S]*199.*无上证数据/);
    assert.match(element("ptBtBanner").innerHTML, /卖出 48 笔（含分批）[\s\S]*回放条件与限制[\s\S]*09:45/);
    assert.match(element("ptBtBanner").innerHTML, /&lt;img/);
    assert.doesNotMatch(element("ptBtBanner").innerHTML, /<img/);
  }
  context.state.paperCurveMode = "live";
  context.state.paperBtData = null;
  context.setPtLoading(true, "回放中", "正在计算历史结果");
  assert.equal(element("ptProgPct").textContent, "已用 0 秒", "等待状态不能伪造百分比和处理阶段");
  context.setPtLoading(false);
  context.state.paperState = {};
  const html = fs.readFileSync(path.join(__dirname, "../static/index.html"), "utf8");
  assert.match(html, /id="chartScrollWrap"[\s\S]*?id="chartMount"[\s\S]*?id="klineZoomControls"[\s\S]*?aria-label="缩小K线"[\s\S]*?aria-label="放大K线"/);
  const zoomClicks = new Map();
  for (const id of ["btnZoomIn", "btnZoomOut", "btnResetZoom"]) {
    element(id).addEventListener = (_event, handler) => zoomClicks.set(id, handler);
  }
  load('    $("btnZoomIn").addEventListener', '    $("btnToggleSubLayout").addEventListener');
  context.hasProjectionDraw = () => false;
  let range = {from:100, to:200}, spacing = 6, paneHeight = 300;
  const scale = {
    getVisibleLogicalRange: () => range,
    setVisibleLogicalRange: next => { range = next; },
    options: () => ({barSpacing:spacing, minBarSpacing:0.5}),
    fitContent: () => { range = {from:0, to:304}; },
  };
  let margins = {top:0.09, bottom:0.11};
  const priceScale = {width:() => 64, options:() => ({scaleMargins:margins}), applyOptions:options => { margins = options.scaleMargins; }};
  context.state.chart = {timeScale:() => scale, panes:() => [{getHeight:() => paneHeight}], priceScale:() => priceScale};
  element("klineZoomControls").offsetHeight = 22;
  context.state.klineData = {bars:Array.from({length:300}, (_, i) => ({close:i + 1, volume:i * 100}))};
  const originalBars = JSON.stringify(context.state.klineData.bars);
  for (const interval of ["日线", "周线", "月线"]) {
    context.state.interval = interval;
    range = {from:100, to:200};
    zoomClicks.get("btnZoomIn")();
    assert.equal(range.to - range.from, 75, `${interval}放大应减少可见根数`);
    assert.equal(range.to, 200, "放大必须固定右端日期，不能把最新K线挤出视图");
    zoomClicks.get("btnZoomOut")();
    assert.equal(range.to - range.from, 100);
    assert.equal(range.to, 200, "缩小也应固定右端日期");
    for (let i = 0; i < 30; i++) zoomClicks.get("btnZoomIn")();
    assert.equal(range.to - range.from, 10, "连续放大应有下限");
    assert.equal(element("btnZoomIn").disabled, true);
    for (let i = 0; i < 30; i++) zoomClicks.get("btnZoomOut")();
    assert.equal(range.to - range.from, 304, "连续缩小不能超出历史范围");
    assert.equal(element("btnZoomOut").disabled, true);
    assert.equal(range.from, 0);
    zoomClicks.get("btnResetZoom")();
    assert.equal(element("btnResetZoom").textContent, "近景");
    assert.match(element("btnResetZoom").title, new RegExp(interval === "月线" ? "140" : "110"));
    zoomClicks.get("btnZoomIn")();
    assert.equal(element("btnResetZoom").textContent, "全景");
    context.positionSubpaneLegends([]);
    assert.equal(element("klineZoomControls").style.top, `${paneHeight - 4}px`, "无副图时按钮仍应位于主K线底部");
    assert.equal(element("klineZoomControls").style.right, "76px", "按钮应避开右侧价格轴");
    assert.ok(margins.bottom * paneHeight >= 30, "按钮必须位于预留空白中，不能覆盖K线");
    paneHeight += 50;
  }
  assert.equal(JSON.stringify(context.state.klineData.bars), originalBars, "缩放不能修改行情及成交量");
  spacing = 0.5;
  context.syncKlineZoomUI();
  assert.equal(element("btnZoomOut").disabled, true, "原生最小间距也应停止缩小");
  spacing = 6;
  range = {from:0, to:299};
  context.syncKlineZoomUI();
  assert.equal(element("btnZoomOut").disabled, true, "原生边界已显示全部历史时，应停止缩小");
  context.state.interval = "分时";
  const beforeIntradayZoom = range;
  zoomClicks.get("btnZoomIn")();
  zoomClicks.get("btnResetZoom")();
  assert.equal(range, beforeIntradayZoom, "K线缩放不能影响分时图");
  context.syncKlineZoomUI();
  assert.equal(element("btnZoomIn").disabled, true);
  context.state.interval = "日线";
  range = null;
  context.syncKlineZoomUI();
  zoomClicks.get("btnZoomIn")();
  context.state.chart = null;
  context.syncKlineZoomUI();
  zoomClicks.get("btnZoomOut")();
  assert.equal(element("btnZoomOut").disabled, true, "无行情或加载中禁止缩放");
  context.state.klineData = null;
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
  context.renderPaperPicks({items:[item], display_only:true, analysis:{available:true}});
  assert.match(buyButton(), /disabled/, "保存的候选不能作为最新成交依据");
  assert.match(element("ptPicksMeta").textContent, /已保存的上次候选/);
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
  const miniHost = {dataset:{miniCode:"sz.002361",miniDate:"2026-12-08"},innerHTML:""};
  element("hotTableBody").querySelectorAll = () => [miniHost];
  context.state.miniIntraRoot = element("hotTableBody");
  context.state.miniIntraVisible.add("sz.002361");
  await context.flushHotMiniQueue();
  await context.flushHotMiniQueue();
  assert.ok(timers.at(-1).ms > 9000, "断网后同一股票应退避约10秒，不可无限重试");
  context.state.view = "terminal";
  const before = timers.length;
  await context.flushHotMiniQueue();
  assert.equal(timers.length, before, "离开热榜不再发出迷你行情请求");
  context.renderPaperKpis({position_pct:null,max_drawdown_pct:null},{});
  assert.equal(element("ptKpiPosPct").textContent,"--","missing position percentage must not be shown as zero");
  assert.equal(element("ptKpiDd").textContent,"--");
  context.state.radarStats=[{tag:"急速拉升",n:1,p5:{n:1,avg:null,win:null},limit_rate:0,limit_hits:null}];
  context.renderRadarStats(element("radarStatsTest"));
  assert.match(element("radarStatsTest").innerHTML,/--%/);
  assert.doesNotMatch(element("radarStatsTest").innerHTML,/<small>0\/1<\/small>/,"missing hit counts must not become zero");
  const appCss = fs.readFileSync(path.join(__dirname, "../static/app.css"), "utf8");
  assert.doesNotMatch(appCss, /\.pt-picks-grid\s*\{\s*grid-template-columns\s*:\s*1fr\b/, "narrow picks grid must use minmax(0,1fr) to prevent right-edge clipping");
  assert.match(appCss, /@media \(max-width: 760px\), \(max-width: 1366px\) and \(any-pointer: coarse\)[\s\S]*#ptPositionsWrap[\s\S]*#ptTradesWrap[\s\S]*#view-paper \.pt-pick-card/);
  assert.match(appCss, /@media \(min-width: 768px\) and \(max-width: 1366px\) and \(any-pointer: coarse\)[\s\S]*#ptPositionsBody[\s\S]*#view-paper \.pt-picks-grid/);
  assert.match(appCss, /#ptTradesBody > \.hot-row:only-child/);
  assert.doesNotMatch(appCss, /body \* \{ scrollbar-width:none !important; \}/);
  console.log("Frontend storage, numeric validity, request race, historical disclosure and retry checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
