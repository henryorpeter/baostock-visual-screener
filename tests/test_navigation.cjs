// Run: node tests/test_navigation.cjs (no browser or packages required)
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "../static/index.html"), "utf8");
const emitter = object => Object.assign(object, {
  listeners: new Map(),
  addEventListener(type, fn) { this.listeners.set(type, [...(this.listeners.get(type) || []), fn]); },
  fire(type, event) { for (const fn of this.listeners.get(type) || []) fn(event); },
});
const elements = new Map();
for (const [, id] of html.matchAll(/\bid="([^"]+)"/g)) {
  const classes = new Set(["hidden"]);
  elements.set(id, emitter({
    id, value: "", dataset: {}, style: {}, textContent: "", scrollTop: 0,
    classList: {
      add(value) { classes.add(value); }, remove(value) { classes.delete(value); },
      contains(value) { return classes.has(value); },
      toggle(value, force = !classes.has(value)) { force ? classes.add(value) : classes.delete(value); return force; },
    },
    querySelector(selector) { return selector === ".page-wrap" ? this.wrap : null; },
    querySelectorAll() { return []; },
    blur() { document.activeElement = { tagName: "BODY" }; },
  }));
}
const get = id => elements.get(id);
const views = ["terminal", "paper", "leaders", "auction", "hot", "market", "cache", "strategies"];
for (const view of views) get(`view-${view}`).wrap = { scrollTop: 0 };
const popovers = ["stratPickerPopover", "moreFilterPopover", "exportDropdown", "globalSearchResults", "drawPickerPopover", "diagPickerPopover"];
const document = emitter({
  activeElement: { tagName: "BODY" },
  getElementById: get,
  querySelector() { return popovers.map(get).find(el => !el.classList.contains("hidden")) || null; },
  querySelectorAll(selector) { return selector === ".view" ? views.map(view => get(`view-${view}`)) : []; },
});
const queue = [];
const entries = [null];
let cursor = 0;
let backCalls = 0;
const window = emitter({ history: {
  get state() { return entries[cursor]; },
  replaceState(state) { entries[cursor] = structuredClone(state); },
  pushState(state) { entries.splice(++cursor, entries.length, structuredClone(state)); },
  back() { backCalls++; queue.push(() => { if (cursor > 0) window.fire("popstate", { state: entries[--cursor] }); }); },
  forward() { queue.push(() => { if (cursor + 1 < entries.length) window.fire("popstate", { state: entries[++cursor] }); }); },
} });
const context = vm.createContext({
  document, window, console, URLSearchParams,
  localStorage: { getItem() { return null; } },
  setTimeout() {}, clearTimeout() {}, requestAnimationFrame(fn) { fn(); },
});
for (const name of ["refreshSyncStatus", "stopMarketFlowPolling", "loadMarketFlow", "startMarketFlowPolling", "renderHotTable", "loadHotRanks", "loadLeaders", "renderLeaders", "loadCallAuction", "loadPaperState", "runScreen", "toggleCurrentWatchlist", "triggerSync", "saveSyncConfig", "stopIntradayPolling", "syncDiagSummaryBadges", "renderProfileStrip", "syncToolbarModeUI", "updateWatchlistStarUI", "loadStockProfile", "loadDiagnosis"]) context[name] = () => {};
context.loadKline = async () => {};
context.toggleMfFullscreen = next => { context.state.mfFullscreen = next; };
const load = (start, end) => vm.runInContext(source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))), context);
load("  const $ =", "  const PREFS_KEY");
load("  // ==================== NAVIGATION & POPOVERS", "  // ==================== STRATEGY UI");
load("  async function openStock(", "  function positionPopoverInViewport(");
vm.runInContext("this.state = state;", context);
context.state.tfOpen = false;
context.bindStaticEvents();
const flush = () => { while (queue.length) queue.shift()(); };
function escape(target = { tagName: "BODY" }, extra = {}) {
  document.activeElement = target;
  const event = { key: "Escape", defaultPrevented: false, stopped: false, ...extra,
    preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; } };
  target.fire?.("keydown", event);
  if (!event.stopped) document.fire("keydown", event);
  return event;
}
async function detail(origin, code = "sh.600519") {
  context.switchView(origin);
  get(`view-${origin}`).wrap.scrollTop = 470;
  context.switchView("terminal");
  await context.openStock(code, "测试股票", { fromView: origin, useScanRange: false });
  get(`view-${origin}`).wrap.scrollTop = 0;
}
(async () => {
  assert.equal(escape().defaultPrevented, false, "没有返回目标时 Esc 不退出当前网站");
  for (const origin of ["paper", "leaders", "auction", "hot", "market"]) {
    await detail(origin);
    assert.equal(get("btnBackHot").classList.contains("hidden"), false);
    const length = entries.length;
    const calls = backCalls;
    assert.equal(escape().defaultPrevented, true);
    escape(); // 连续按键发生在异步 popstate 前，也只能后退一次。
    escape(undefined, { repeat: true });
    assert.equal(backCalls, calls + 1);
    flush();
    assert.equal(context.state.view, origin);
    assert.equal(get(`view-${origin}`).wrap.scrollTop, 470, `${origin} 必须恢复自身滚动位置`);
    assert.equal(entries.length, length, "返回不能把来源页再压入历史造成来回循环");
    window.history.forward(); flush();
    assert.equal(context.state.view, "terminal");
    assert.equal(context.state.openedFromView, origin);
    await context.openStock("sz.000001", "下一只", { useScanRange: false });
    assert.equal(context.state.openedFromView, origin, "详情内切换股票不能丢失来源");
    assert.equal(entries.length, length, "切换股票不能堆积页面历史");
    get("btnBackHot").fire("click", {}); flush();
    assert.equal(context.state.view, origin, "可见按钮与 Esc 必须返回相同页面");
    window.history.forward(); flush();
    window.history.back(); flush(); // 浏览器后退（鼠标侧键使用同一历史）。
    assert.equal(context.state.view, origin);
    assert.equal(entries.length, length, "原生后退不能额外再退一层或创建新历史");
  }
  await detail("paper");
  const calls = backCalls;
  get("diagPickerPopover").classList.remove("hidden");
  escape();
  assert.equal(get("diagPickerPopover").classList.contains("hidden"), true);
  assert.equal(backCalls, calls, "Esc 先关闭弹窗，不同时返回页面");
  context.state.mfFullscreen = true;
  escape();
  assert.equal(context.state.mfFullscreen, false);
  assert.equal(backCalls, calls, "Esc 先关闭全屏");
  for (const target of [{ tagName: "INPUT" }, { tagName: "TEXTAREA" }, { tagName: "SELECT" }, { tagName: "DIV", isContentEditable: true }]) escape(target);
  escape(undefined, { isComposing: true });
  escape(undefined, { defaultPrevented: true });
  assert.equal(backCalls, calls, "编辑、输入法与已处理的 Esc 不能误触导航");
  const search = get("globalSearchInput");
  search.tagName = "INPUT";
  escape(search);
  assert.equal(backCalls, calls, "搜索框自身的 Esc 必须优先处理");
  context.switchView("cache");
  context.switchView("terminal");
  assert.equal(get("btnBackHot").classList.contains("hidden"), true, "手动切换导航不保留过期的返回目标");
  await context.openStock("sh.600519", "右侧热榜股票", { fromHot: true });
  assert.equal(window.history.state.krNavigation.previousView, "hot", "从右侧热榜直接打开也必须具备原生后退目标");
  escape(); flush();
  assert.equal(context.state.view, "hot");
  window.history.forward(); flush();
  window.history.back(); flush();
  assert.equal(context.state.view, "hot", "右侧热榜的鼠标后退须与按钮、Esc 一致");
  await detail("paper", "sh.600519");
  context.state.interval = "周线";
  await detail("leaders", "sz.000001");
  window.history.back(); flush();
  window.history.back(); flush();
  assert.equal(context.state.currentCode, "sh.600519", "浏览器回退须恢复该历史页选中的股票");
  assert.equal(context.state.interval, "周线");
  assert.equal(context.state.openedFromView, "paper");
  assert.match(html, /id="btnBackHot"[^>]*aria-keyshortcuts="Escape"/);
  console.log("Navigation Esc, source button, native back/forward, scrolling and editing-priority checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
