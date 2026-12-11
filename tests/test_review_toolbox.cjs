// Run: node tests/test_review_toolbox.cjs (no browser or packages required)
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/review-toolbox.js"), "utf8");
const elements = new Map(), storage = new Map(), events = new Map();
const element = id => {
  if (!elements.has(id)) {
    const listeners = new Map(), classes = new Set(), captures = new Set();
    elements.set(id, {
      style: {}, dataset: {}, open: false, value: "", innerHTML: "", offsetHeight: 62,
      classList: { add: name => classes.add(name), remove: name => classes.delete(name), toggle() {} },
      setAttribute() {}, removeAttribute() {},
      addEventListener(type, fn) { listeners.set(type, fn); },
      fire(type, data) { listeners.get(type)?.(data); },
      getBoundingClientRect() { return { left: parseFloat(this.style.left) || 20, top: parseFloat(this.style.top) || 816, width: 158, height: 62 }; },
      setPointerCapture(id) { captures.add(id); }, hasPointerCapture(id) { return captures.has(id); }, releasePointerCapture(id) { captures.delete(id); },
      showModal() { this.open = true; },
      focus() {},
    });
  }
  return elements.get(id);
};
const context = vm.createContext({
  console, URLSearchParams, Intl, Date, AbortController,
  innerWidth: 1200, innerHeight: 900,
  localStorage: { getItem: key => storage.get(key) || null, setItem: (key, value) => storage.set(key, value) },
  document: { getElementById: element, querySelectorAll() { return []; } },
  window: { history:{state:null,replaceState(state){this.state=state;}}, addEventListener: (type, fn) => events.set(type, fn) },
});
vm.runInContext(source.slice(source.indexOf("  const $ ="), source.lastIndexOf('  document.addEventListener("DOMContentLoaded"')) +
  "\nthis.state = state; this.clampPosition = clampPosition; this.clock = clock; this.stockCode = stockCode; this.stockButton = stockButton;", context);
context.bindLauncher();
const liveSnapshot = vm.runInContext('liveSnapshot', context);
const snapshots = [{snapshot_time:"14:12", top:[]}, {snapshot_time:"09:31", top:[]}, {snapshot_time:"13:34", top:[]}];
assert.equal(liveSnapshot(snapshots, "13:35").snapshot_time, "13:34", "hover must not use a future funds snapshot");
assert.equal(liveSnapshot(snapshots, "14:12").snapshot_time, "14:12");
assert.equal(liveSnapshot(snapshots, "09:30"), null, "no earlier snapshot stays missing");
assert.equal(liveSnapshot(null, "14:12"), null);
assert.equal(liveSnapshot([{snapshot_time:"14:99"}], "15:00"), null);
const launcher = element("reviewLauncher");
const pointer = (x, y) => ({ pointerId: 7, isPrimary: true, button: 0, clientX: x, clientY: y });
launcher.fire("pointerdown", pointer(40, 840));
launcher.fire("pointermove", pointer(42, 841));
assert.equal(launcher.style.top, undefined, "tiny movement remains a click");
launcher.fire("pointermove", pointer(3000, -100));
launcher.fire("pointerup", pointer(3000, -100));
assert.equal(parseFloat(launcher.style.left), 1034);
assert.equal(parseFloat(launcher.style.top), 8);
assert(storage.has("kr_review_position"), "position is saved only after drag");
launcher.fire("click", { detail: 1 });
assert.equal(element("reviewDialog").open, false, "drag must not open toolbox");
context.innerWidth = 390; context.innerHeight = 600;
events.get("resize")();
assert.equal(parseFloat(launcher.style.left), 224, "resize clamps to visible area");
let prevented = false;
launcher.fire("keydown", { key: "ArrowLeft", altKey: true, preventDefault() { prevented = true; }, stopPropagation() {} });
assert.equal(parseFloat(launcher.style.left), 204);
assert(prevented);
element("reviewResetPosition").fire("click", {});
assert.equal(parseFloat(launcher.style.left), 20);
assert.equal(parseFloat(launcher.style.top), 516);
storage.clear();
context.localStorage.getItem = () => { throw new Error("storage blocked"); };
context.localStorage.setItem = () => { throw new Error("storage blocked"); };
context.bindLauncher();
element("reviewResetPosition").fire("click", {}); // private mode cannot break the app
for (const [code, expected] of [["600519", "sh.600519"], ["002268", "sz.002268"], ["920092", "bj.920092"], ["900901", "sh.900901"], ["bad", null]]) assert.equal(context.stockCode(code), expected);
assert(!context.stockButton({ code: "000001", name: '<img src=x onerror="alert(1)">', price: null, changePercent: null }).includes("<img"));
assert.match(context.stockButton({ name: "测试", price: 0, changePercent: 0 }), /0.00%/);
assert.match(context.stockButton({ name: "测试", price: null, changePercent: null }), /--/);
assert.match(context.clock("2026/12/10 11:30:00"), /11:30:00/);
(async () => {
  context.fetch = async () => ({ ok: false, status: 502, json: async () => ({ error: "日期不匹配" }) });
  await assert.rejects(context.getData("live"), /日期不匹配/);
  context.fetch = async () => ({ ok: false, status: 404 });
  await assert.rejects(context.getData("live"), /start\.bat 打开新版页面/);
  context.fetch = async () => ({ ok: true, json: async () => ({}) });
  await assert.rejects(context.getData("live"), /格式异常/);
  // The upstream detail includes today's bar even for yesterday's ranking. It must not be plotted.
  context.state.tab = "dragon";
  context.state.data = { trade_date: "2026-12-09" };
  context.state.controller = { signal: undefined };
  const plotted = [];
  const volumes = [];
  context.plotted = plotted;
  context.volumes = volumes;
  context.LightweightCharts = { CandlestickSeries: "candles", LineSeries: "line", HistogramSeries: "volume" };
  vm.runInContext(`
    getData = async () => ({ fetched_at: "2026-12-10T12:00:00+08:00", data: {
      stock_code: "000555", trade_date: "2026-12-09", reason_groups: [],
      daily_k_lines: ["2026-12-08", "2026-12-09", "2026-12-10"].map((trade_date, i) => ({ trade_date, open_price: 10, high_price: 11, low_price: 9, close_price: 10, volume: [null, 1234, 9876][i] }))
    }});
    createChart = () => ({ addSeries(type) { return { setData(data) { if (type === "candles") plotted.push(...data); if (type === "volume") volumes.push(...data); } }; }, priceScale() { return { applyOptions() {} }; }, timeScale() { return { setVisibleLogicalRange() {} }; } });
  `, context);
  await context.selectDragon("000555");
  assert.equal(plotted.length, 2);
  assert.equal(plotted[1].time, "2026-12-09");
  assert.equal(volumes.length, 1, "missing volume is not filled with zero, future bars are excluded");
  assert.equal(volumes[0].time, "2026-12-09");
  assert.equal(volumes[0].value, 1234);
  context.state.tab = "abnormal";
  context.state.calc.code = "";
  context.renderAbnormal();
  assert.match(element("reviewContent").innerHTML, /下一交易日指数涨跌幅假设/);
  assert.doesNotMatch(element("reviewContent").innerHTML, /BIGAMAP|会员|原站|公开接口/);
  vm.runInContext('getData = async () => { throw new Error("收盘价两路不一致"); };', context);
  element("reviewAbnormalDetail").innerHTML = "old stock result";
  await context.selectAbnormal("000555");
  assert.match(element("reviewAbnormalDetail").innerHTML, /收盘价两路不一致/);
  assert.doesNotMatch(element("reviewAbnormalDetail").innerHTML, /old stock result/);
  context.window.history.state={krReview:{open:true,tab:"live",date:"2026-12-10"},krNavigation:{view:"paper"}};
  context.state.controller=null;
  context.init();
  assert.equal(context.state.tab,"live","刷新保留复盘工具子页面");
  assert.equal(context.state.date,"2026-12-10");
  assert.equal(element("reviewDialog").open,true,"刷新保留打开的工具箱");
  element("reviewDialog").fire("close",{});
  assert.equal(context.window.history.state.krReview.open,false,"关闭后刷新不重新弹出");
  assert.equal(context.window.history.state.krNavigation.view,"paper","子页记录不能覆盖主页面导航");
  console.log("Review drag, keyboard, viewport, storage, safe rendering and historical-bar cutoff checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
