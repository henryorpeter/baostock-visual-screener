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
      scrollIntoView(options) { this.scrolls = (this.scrolls || 0) + 1; this.scrollBlock = options.block; },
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
  await assert.rejects(context.getData("live"), /重新启动交易终端/);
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
  assert.match(context.seatHistoryButton({ seat_id: "42", seat_name: '<img src=x onerror="alert(1)">' }), /data-seat-id="42"/);
  assert.doesNotMatch(context.seatHistoryButton({ seat_id: "42", seat_name: '<img src=x onerror="alert(1)">' }), /<img/);
  assert.doesNotMatch(context.seatHistoryButton({ seat_id: "bad", seat_name: "席位" }), /<button/);
  context.seatRequests = [];
  vm.runInContext('getData = (kind, params, signal) => new Promise((resolve, reject) => seatRequests.push({ kind, params, signal, resolve, reject }));', context);
  const firstSeat = context.selectSeatHistory("42", "席位甲");
  const secondSeat = context.selectSeatHistory("43", "席位乙");
  assert.equal(context.seatRequests[0].signal.aborted, true, "switching seats cancels the previous request");
  assert.equal(context.seatRequests[1].params.date, "2026-12-09", "history is bounded by selected ranking day");
  const seatResult = name => ({ fetched_at: "2026-12-10T12:00:00+08:00", data: {
    seat_name: name, department_name: name, as_of: "2026-12-09", total: 21, page: 1, pages: 2,
    source_name: "龙虎榜", notice: "仅公开买入记录", items: [{ trade_date: "2026-12-08", stock_code: "000555",
      stock_name: '<img src=x onerror="alert(1)">', buy_amount: 12000, sell_amount: 13000, net_buy_amount: -1000, reason: "三日榜" }],
  } });
  context.seatRequests[1].resolve(seatResult("席位乙"));
  await secondSeat;
  assert.match(element("reviewDetail").innerHTML, /席位乙/);
  assert.match(element("reviewDetail").innerHTML, /三日榜/);
  assert.match(element("reviewDetail").innerHTML, /data-seat-page="2"/);
  assert.doesNotMatch(element("reviewDetail").innerHTML, /<img/);
  assert.equal(element("reviewSeatHeader").scrolls, 3, "loading and loaded records reveal the header and back button");
  assert.equal(element("reviewSeatHeader").scrollBlock, "start");
  context.seatRequests[0].resolve(seatResult("席位甲"));
  await firstSeat;
  assert.doesNotMatch(element("reviewDetail").innerHTML, /席位甲/, "late response must not replace current seat");
  assert.equal(element("reviewSeatHeader").scrolls, 3, "a stale response must not move the current view");
  const nextPage = context.selectSeatHistory("43", "席位乙", 2);
  assert.equal(context.seatRequests[2].params.page, 2);
  context.seatRequests[2].resolve({ ...seatResult("席位乙"), data: { ...seatResult("席位乙").data, page: 2 } });
  await nextPage;
  assert.equal(element("reviewSeatHeader").scrolls, 5, "pagination returns to the history header");
  const failedSeat = context.selectSeatHistory("44", "席位丙");
  assert.doesNotMatch(element("reviewDetail").innerHTML, /席位乙/, "loading clears previous seat records");
  context.seatRequests[3].reject(Error("身份无法核验"));
  await failedSeat;
  assert.match(element("reviewDetail").innerHTML, /身份无法核验/);
  assert.match(element("reviewDetail").innerHTML, /重新加载/);
  context.resetSeatHistory();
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
  context.state.tab = "dragon";
  context.state.data = { trade_date: "2026-12-09" };
  context.state.selected = "002031";
  context.state.seat = { id: "43", name: "席位乙", page: 2 };
  context.chartMarkers = []; context.chartFits = 0; context.chartRanges = []; context.chartRemoved = 0;
  context.LightweightCharts.createSeriesMarkers = (series, markers) => {
    context.chartMarkers = markers;
    return { setMarkers(next) { context.chartMarkers = next; } };
  };
  vm.runInContext(`
    getData = (kind, params, signal) => new Promise((resolve, reject) => seatRequests.push({ kind, params, signal, resolve, reject }));
    createChart = () => {
      const chart = {
        addSeries(type) { return { setData(data) { if (type === "candles") plotted.push(...data); } }; },
        priceScale() { return { applyOptions() {} }; },
        timeScale() { return { fitContent() { chartFits++; chart.range?.({ from: 0, to: 2 }); }, setVisibleLogicalRange(range) { chartRanges.push(range); chart.range?.(range); },
          subscribeVisibleLogicalRangeChange(fn) { chart.range = fn; }, unsubscribeVisibleLogicalRangeChange() { chart.range = null; } }; },
        subscribeCrosshairMove(fn) { this.hover = fn; }, subscribeClick(fn) { this.click = fn; },
        unsubscribeCrosshairMove() {}, unsubscribeClick() {}, remove() { chartRemoved++; }
      };
      state.chart = chart; return chart;
    };
  `, context);
  const oldStock = context.selectSeatStock("000555", "旧股票");
  const newStock = context.selectSeatStock("000556", "新股票");
  assert.equal(context.seatRequests[4].signal.aborted, true);
  assert.equal(context.seatRequests[5].kind, "dragon-seat-stock");
  assert.equal(context.seatRequests[5].params.code, "002031", "the original disclosure stays the identity anchor");
  assert.equal(context.seatRequests[5].params.stock, "000556");
  assert.equal(context.seatRequests[5].params.date, "2026-12-09");
  const stockResult = { data: {
    stock_name: '<img src=x onerror="alert(1)">', seat_name: "席位乙", as_of: "2026-12-09", source_name: "龙虎榜",
    first_date: "2026-12-07", last_date: "2026-12-09", price_source: "腾讯日线", adjustment: "不复权", volume_unit: "股", total: 4,
    notice: "标记不是成交价", missing_bar_dates: ["2026-12-04"],
    daily_k_lines: ["2026-12-07", "2026-12-08", "2026-12-09"].map(trade_date => ({ trade_date, open_price: 10, high_price: 12, low_price: 9, close_price: 11, volume: null })),
    items: [
      { trade_date: "2026-12-09", buy_amount: null, sell_amount: 200, net_buy_amount: null, reason: "纯卖出", period_label: "当日披露" },
      { trade_date: "2026-12-08", buy_amount: 120, sell_amount: 0, net_buy_amount: 120, reason: "连续三个交易日", period_label: "3日累计" },
      { trade_date: "2026-12-08", buy_amount: 50, sell_amount: null, net_buy_amount: null, reason: "另一统计原因", period_label: "当日披露" },
      { trade_date: "2026-12-04", buy_amount: 50, sell_amount: null, net_buy_amount: null, reason: "没有对应日K", period_label: "当日披露" }
    ]
  } };
  context.seatRequests[5].resolve(stockResult); await newStock;
  assert.match(element("reviewDetail").innerHTML, /全部公开披露/);
  assert.match(element("reviewDetail").innerHTML, /3日累计/);
  assert.doesNotMatch(element("reviewDetail").innerHTML, /<img/);
  assert.doesNotMatch(element("reviewDetail").innerHTML, /腾讯日线|获取/, "the removed source footer must stay hidden");
  assert.equal(context.chartMarkers.length, 2, "one marker per day and side; overlapping amounts are not added");
  assert.equal(context.chartMarkers[0].time, "2026-12-08");
  assert.equal(context.chartMarkers[0].text, "累计买");
  assert.equal(context.chartMarkers[1].time, "2026-12-09");
  assert.equal(context.chartMarkers[1].text, "卖", "sell-only disclosure is marked");
  context.state.chart.range({ from: 0, to: 5000 });
  assert(context.chartMarkers.every(marker => marker.text === ""), "full history keeps markers without overlapping labels");
  context.state.chart.range({ from: 0, to: 120 });
  assert.equal(context.chartMarkers[0].text, "累计买", "zooming restores the disclosure labels");
  assert.equal(context.chartFits, 1, "all available history is shown initially");
  element("reviewSeatRecent").fire("click", {});
  element("reviewSeatAll").fire("click", {});
  assert.equal(context.chartFits, 2);
  context.state.chart.hover({ time: { year: 2026, month: 12, day: 7 } });
  assert.match(element("reviewSeatBarInfo").textContent, /2026-12-07/);
  context.state.chart.click({ time: "2026-12-08" });
  assert.match(element("reviewSeatDayDetail").innerHTML, /连续三个交易日/);
  assert.match(element("reviewSeatDayDetail").innerHTML, /另一统计原因/);
  context.state.seatDay("2026-12-04");
  assert.match(element("reviewSeatBarInfo").textContent, /未取得对应日K/);
  context.seatRequests[4].resolve(stockResult); await oldStock;
  assert.doesNotMatch(element("reviewDetail").innerHTML, /旧股票/);
  element("reviewDialog").fire("keydown", { key: "Escape", preventDefault() {}, stopPropagation() {} });
  assert.equal(context.seatRequests[6].kind, "dragon-seat");
  assert.equal(context.seatRequests[6].params.page, 2, "Escape restores the previous history page");
  assert.equal(context.chartRemoved, 1, "returning releases chart handlers and the chart");
  assert.equal(context.state.seatDay, null);
  context.seatRequests[6].resolve({ ...seatResult("席位乙"), data: { ...seatResult("席位乙").data, page: 2 } });
  await new Promise(resolve => setImmediate(resolve));
  console.log("Review drag, keyboard, viewport, storage, safe rendering and historical-bar cutoff checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
