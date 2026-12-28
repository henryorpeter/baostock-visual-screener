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
    id, value: "", dataset: {}, style: {}, textContent: "", scrollTop: 0, open: false,
    setAttribute(name, value) { this[name] = value; },
    append(child) { child.parentElement = this; },
    after(child) { child.parentElement = this.parentElement; },
    showModal() { this.open = true; },
    close() { this.open = false; this.fire("close"); },
    classList: {
      add(value) { classes.add(value); }, remove(value) { classes.delete(value); },
      contains(value) { return classes.has(value); },
      toggle(value, force = !classes.has(value)) { force ? classes.add(value) : classes.delete(value); return force; },
    },
    querySelector(selector) { return selector === ".page-wrap" ? this.wrap : null; },
    querySelectorAll() { return []; },
    contains() { return false; },
    focus(options) { this.focusOptions = options; document.activeElement = this; },
    getBoundingClientRect() { return {left:70, right:164, top:80, bottom:80, width:94}; },
    click() { this.fire("click", {detail:0, stopPropagation() {}}); },
    blur() { document.activeElement = { tagName: "BODY" }; },
  }));
}
const get = id => elements.get(id);
const views = ["terminal", "paper", "leaders", "auction", "hot", "market", "live", "cache", "strategies"];
for (const view of views) get(`view-${view}`).wrap = { scrollTop: 0 };
const popovers = ["stratPickerPopover", "moreFilterPopover", "exportDropdown", "globalSearchResults", "drawPickerPopover", "diagPickerPopover", "navMarketMenu"];
const document = emitter({
  dispatchEvent(event) { this.fire(event.type, event); },
  activeElement: { tagName: "BODY" },
  getElementById: get,
  querySelector() { return popovers.map(get).find(el => !el.classList.contains("hidden")) || null; },
  querySelectorAll(selector) { return selector === ".view" ? views.map(view => get(`view-${view}`)) : []; },
});
const queue = [];
const entries = [null];
let cursor = 0;
let backCalls = 0;
const narrow = emitter({matches: false});
const window = emitter({ innerWidth:343, matchMedia: () => narrow, history: {
  get state() { return entries[cursor]; },
  replaceState(state) { entries[cursor] = structuredClone(state); },
  pushState(state) { entries.splice(++cursor, entries.length, structuredClone(state)); },
  back() { backCalls++; queue.push(() => { if (cursor > 0) window.fire("popstate", { state: entries[--cursor] }); }); },
  forward() { queue.push(() => { if (cursor + 1 < entries.length) window.fire("popstate", { state: entries[++cursor] }); }); },
} });
const context = vm.createContext({
  document, window, console, URLSearchParams, CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } },
  localStorage: { getItem() { return null; } },
  setTimeout() {}, clearTimeout() {}, requestAnimationFrame(fn) { fn(); },
});
for (const name of ["refreshSyncStatus", "stopMarketFlowPolling", "loadMarketFlow", "startMarketFlowPolling", "renderHotTable", "loadHotRanks", "loadLeaders", "renderLeaders", "loadCallAuction", "loadPaperState", "runScreen", "toggleCurrentWatchlist", "triggerSync", "saveSyncConfig", "stopIntradayPolling", "startIntradayPolling", "stopTermFlowPolling", "startTermFlowPolling", "syncDiagSummaryBadges", "renderProfileStrip", "syncToolbarModeUI", "updateWatchlistStarUI", "loadStockProfile", "loadDiagnosis"]) context[name] = () => {};
context.loadKline = async () => {};
context.loadIntraday = async () => {};
context.loadFiveday = async () => {};
context.savePrefs = () => {};
context.stopPaperPolling = () => {};
context.stopLeadersPolling = () => {};
context.startLeadersPolling = () => {};
context.scheduleHotRefresh = () => {};
context.stopHotPolling = () => {};
context.hotViewVisible = () => false;
context.activeMiniIntradayRoot = () => null;
context.toggleMfFullscreen = next => { context.state.mfFullscreen = next; };
const load = (start, end) => vm.runInContext(source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))), context);
load("  const $ =", "  const PREFS_KEY");
load("  const MORE_INTERVALS =", "  function applyTheme(");
load("  // ==================== NAVIGATION & POPOVERS", "  // ==================== STRATEGY UI");
load("  async function openStock(", "  function positionPopoverInViewport(");
load("  async function fetchGlobalSearch(", "  // ==================== SCREENING");
load("  function bindPaperEvents(", '  document.addEventListener("DOMContentLoaded", init);');
vm.runInContext("this.state = state;", context);
context.state.tfOpen = false;
context.bindStaticEvents();
context.bindPaperEvents();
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
  const marketNav = html.match(/<span class="nav-market-control popover-anchor"[^>]*>([\s\S]*?)<\/span>\s*<button/)[1];
  assert.match(marketNav, /id="navMarketButton"/, "盘面监控主入口按钮存在");
  assert.match(marketNav, />盘面监控<\/span>/);
  assert.match(marketNav, /id="navMarketLiveInline"[\s\S]*?>大盘直播<\/span>/, "展开侧栏时大盘直播作为子菜单嵌入盘面监控下");
  const menuHtml = html.match(/id="navMarketMenu"[^>]*>(.*?)<\/nav>/)[1];
  assert.equal((menuHtml.match(/<button/g) || []).length, 1);
  assert.match(menuHtml, />大盘直播<\/button>/);
  assert.doesNotMatch(menuHtml, /盘面监控|资金监控/);
  const marketButton = get("navMarketButton"), marketMenu = get("navMarketMenu"), marketGroup = get("navMarketGroup");
  // 1) 展开侧栏模式：点击盘面监控直接展开内嵌子菜单，不弹浮层遮挡内容
  marketButton.fire("click", {stopPropagation() {}});
  assert.equal(context.state.view, "market", "点击主入口返回盘面监控");
  assert.equal(marketGroup.classList.contains("is-open"), true);
  assert.equal(marketMenu.classList.contains("hidden"), true);
  assert.equal(marketButton["aria-expanded"], "true");
  marketButton.fire("click", {stopPropagation() {}});
  assert.equal(marketGroup.classList.contains("is-open"), false, "再次点击盘面监控收起内嵌子菜单");
  assert.equal(marketButton["aria-expanded"], "false");
  // 2) 收起为 52px 图标栏模式：点击盘面监控向右侧弹出浮层菜单
  get("appShell").classList.add("sidebar-collapsed");
  for (let i = 0; i < 2; i++) {
    marketButton.fire("click", {stopPropagation() {}});
    assert.equal(context.state.view, "market", "点击主入口返回盘面监控");
    assert.equal(marketMenu.classList.contains("hidden"), false);
    assert.equal(marketButton["aria-expanded"], "true");
    assert.equal(marketMenu.style.width, "128px", "收起图标栏时浮层菜单宽度紧凑");
    document.activeElement = get("navMarketLive");
    get("navMarketLive").fire("click");
    assert.equal(context.state.view, "live", "菜单唯一一项打开大盘直播");
    assert.equal(marketMenu.classList.contains("hidden"), true);
    assert.equal(document.activeElement, marketButton);
  }
  marketButton.fire("click", {stopPropagation() {}});
  assert.equal(escape().defaultPrevented, true);
  assert.equal(marketMenu.classList.contains("hidden"), true, "Esc 关闭菜单");
  marketButton.fire("click", {stopPropagation() {}});
  marketButton.fire("click", {stopPropagation() {}});
  assert.equal(marketButton["aria-expanded"], "false", "再次点击整个按钮收起菜单");
  marketButton.fire("keydown", {key:"ArrowDown", preventDefault() {}});
  assert.equal(document.activeElement, get("navMarketLive"), "向下键直接进入唯一选项");
  escape(get("navMarketLive"));
  assert.equal(document.activeElement, marketButton, "Esc 返回入口焦点");
  marketButton.fire("click", {stopPropagation() {}});
  document.fire("click", {target:{closest:()=>null}});
  assert.equal(marketMenu.classList.contains("hidden"), true, "点击外部关闭菜单");
  marketButton.fire("click", {stopPropagation() {}});
  document.activeElement = get("navMarketLive");
  document.fire("scroll");
  assert.equal(marketMenu.classList.contains("hidden"), true, "页面或内部容器滚动时关闭悬空导航菜单");
  assert.equal(marketButton["aria-expanded"], "false");
  assert.equal(document.activeElement, marketButton);
  assert.equal(marketButton.focusOptions.preventScroll, true, "收起菜单时不能把已下滑的页面拉回顶部");
  get("appShell").classList.remove("sidebar-collapsed");
  get("drawPickerPopover").classList.remove("hidden");
  document.fire("scroll");
  assert.equal(get("drawPickerPopover").classList.contains("hidden"), false, "导航菜单未打开时滚动不影响其他工具弹窗");
  context.closeAllPopovers();
  context.switchView("terminal");
  const opener = get("mobileDockToggle"), dialog = get("mobileDockDialog"), dock = get("rightDock");
  const home = {};
  opener.parentElement = dock.parentElement = home;
  const sameList = get("dockList");
  const updateDock = context.updateDockTabsUI;
  context.updateDockTabsUI = () => {};
  opener.fire("click");
  assert.equal(dialog.open, false, "宽屏保留侧栏");
  narrow.matches = true;
  opener.fire("click");
  assert.equal(dialog.open, true);
  assert.equal(dock.parentElement, dialog, "弹窗复用原列表及事件");
  assert.equal(opener["aria-expanded"], "true");
  const backBeforeDialog = backCalls;
  escape();
  assert.equal(backCalls, backBeforeDialog, "弹窗的 Esc 由原生 dialog 处理，不触发页面后退");
  await context.openStock("sh.600519", "测试股票");
  assert.equal(dialog.open, false, "选股后关闭弹窗返回图表");
  assert.equal(dock.parentElement, home);
  assert.equal(get("dockList"), sameList, "开关弹窗不复制或清空列表");
  opener.fire("click");
  narrow.matches = false;
  narrow.fire("change");
  assert.equal(dialog.open, false, "横屏变宽时自动恢复侧栏");
  assert.equal(dock.parentElement, home);
  assert.equal(opener["aria-expanded"], "false");
  context.updateDockTabsUI = updateDock;
  context.state.currentCode = null;
  assert.equal(escape().defaultPrevented, false, "没有返回目标时 Esc 不退出当前网站");
  context.switchView("paper");
  window.fire("board-open-stock", {detail:{code:"sh.600519", name:"打板观察股票"}});
  assert.equal(context.state.view, "terminal", "打板工作台行情按钮必须实际进入行情终端");
  assert.equal(context.state.currentCode, "sh.600519");
  assert.equal(context.state.openedFromView, "paper");
  escape(); flush();
  assert.equal(context.state.view, "paper", "打板详情返回交易台");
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
  const searchInput=get("globalSearchInput"),searchResults=get("globalSearchResults");
  let searches=0,finishSearch;
  context.apiJson=()=>{searches++;return new Promise(resolve=>{finishSearch=resolve;});};
  document.activeElement=searchInput;
  await context.fetchGlobalSearch("   ");
  assert.equal(searches,0,"空搜索不能请求或弹出下拉");
  assert.equal(searchResults.classList.contains("hidden"),true);
  const obsolete=context.fetchGlobalSearch("600519");
  await context.fetchGlobalSearch("");
  finishSearch({items:[]});await obsolete;
  assert.equal(searchResults.classList.contains("hidden"),true,"清空后旧响应不能重新弹出搜索框");
  searchResults.classList.remove("hidden");
  window.fire("pageshow",{});
  assert.notEqual(document.activeElement,searchInput,"刷新展示时不恢复搜索框焦点");
  assert.equal(searchResults.classList.contains("hidden"),true);
  for (const view of ["paper","leaders","auction","hot","market","live","cache","strategies"]) {
    context.switchView(view);
    const saved=structuredClone(window.history.state.krNavigation);
    context.state.view="terminal";
    context.bindNavigation();
    assert.equal(window.history.state.krNavigation.view,view,"刷新初始化不能先覆盖原页面记录");
    context.restoreNavigation(saved);
    assert.equal(context.state.view,view,"刷新恢复当前页面");
  }
  assert.match(fs.readFileSync(path.join(__dirname,"../static/app.css"),"utf8"),/#globalSearchInput:focus-visible\s*\{\s*outline: none;/);
  assert.match(fs.readFileSync(path.join(__dirname,"../static/app.css"),"utf8"),/\.search-box:has\(input:focus-visible\)/,"去掉白色内框后保留主题键盘焦点提示");
  context.switchView("terminal");
  context.state.interval="日线";
  await context.openStock("sh.600519","刷新周期检查",{restoreHistory:false});
  get("intervalGroup").fire("click",{target:{closest:()=>({dataset:{interval:"分时"}})}});
  assert.equal(window.history.state.krNavigation.interval,"分时","周期切换必须立即写入当前历史，不能等pagehide");
  const savedIntraday=structuredClone(window.history.state.krNavigation);
  context.state.currentCode=null;
  context.state.interval="日线";
  context.restoreNavigation(savedIntraday);
  assert.equal(context.state.currentCode,"sh.600519");
  assert.equal(context.state.interval,"分时","刷新必须恢复切换后的周期");
  context.marketToday=()=>"2026-12-12";
  context.state.scanRange={start:"2026-01-01",end:"2026-07-06"};
  await context.openStock("sh.600519","历史信号",{useScanRange:true});
  assert.equal(context.state.interval,"日线","历史信号不能自动打开最新分时");
  const historical=structuredClone(window.history.state.krNavigation);
  context.state.scanRange=null;
  context.state.klineRange=null;
  context.restoreNavigation(historical);
  assert.equal(context.state.klineRange.end,"2026-07-06","刷新恢复历史截止日");
  console.log("Navigation Esc, source button, native back/forward, scrolling and editing-priority checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
