// Run: node tests/test_arbitrage_ui.cjs (no browser or packages required)
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const src = fs.readFileSync(path.join(__dirname, "../static/arbitrage-desk.js"), "utf8");
const domMap = new Map();
const listeners = new Map();

function makeEl(id) {
  if (!domMap.has(id)) {
    domMap.set(id, {
      id,
      innerHTML: "",
      textContent: "",
      value: "",
      placeholder: "",
      disabled: false,
      _handlers: {},
      classList: {
        _set: new Set(),
        toggle(c, f) {
          if (f === undefined) {
            if (this._set.has(c)) this._set.delete(c);
            else this._set.add(c);
          } else if (f) this._set.add(c);
          else this._set.delete(c);
        },
      },
      setAttribute() {},
      querySelectorAll() { return []; },
      addEventListener(ev, fn) { this._handlers[ev] = fn; },
    });
  }
  return domMap.get(id);
}

const dispatched = [];
const fetchCalls = [];
let activeIntervals = 0;

const mockPayloads = {
  tail: {
    available: true, mode: "standard", trade_date: "2026-12-29", is_live: true,
    phase_label: "14:25–15:00 黄金尾盘窗口", phase_tone: "golden",
    scanned_count: 5000, matched_count: 1, updated_at: "14:40:00",
    items: [{
      code: "sz.300127", name: "银河<磁体>", board: "创业20cm", industry: "稀土",
      price: 25.1, pctChg: 5.4, vwap_bias_pct: 2.1, close_pos_pct: 93.4,
      turn: 7.2, vol_ratio: 1.31, amt_yi: 3.89, float_cap_yi: 65, outer_ratio: 58.2,
      score: 96, tags: ["站稳均价", "光头强势"],
    }],
  },
  catchup: {
    available: true, trade_date: "2026-12-29", is_live: false, total_zt: 60, theme_count: 1, updated_at: "14:40:00",
    groups: [{
      theme: "网络安全", is_mainline: true, zt_cnt: 13, max_lbc: 4, member_total: 39,
      leaders: [{ code: "sz.002212", name: "天融信", lbc: 4, board_label: "4板", price: 10.25, amt_yi: 22.7, turn: 19.8 }],
      catchups: [{ code: "sh.688168", name: "安博通", is_20cm: true, price: 66.1, pctChg: 9.88, dist_limit_pct: 9.2, vwap_bias_pct: 3.1, turn: 8.5, amt_yi: 2.6, float_cap_yi: 30.8, tags: ["20cm弹性", "小盘31亿"] }],
    }],
  },
  cbond: {
    available: true, trade_date: "2026-12-29", is_live: false, updated_at: "14:40:00",
    summary: { total_active: 301, stock_zt_cnt: 6, median_price: 117.85, median_premium: 60.04, median_double_low: 182.5 },
    linkage: [{
      bond_code: "sh.113690", bond_num: "113690", bond_name: "金帝转债", bond_price: 152.22, bond_pct: 3.39, bond_amt_yi: 1.5,
      stock_code: "sh.603270", stock_num: "603270", stock_name: "金帝股份", stock_price: 30.1, stock_pct: 10.01, stock_sealed: true,
      convert_price: 25.4, convert_value: 118.5, premium_rt: 28.51, double_low: 180.73, lag_pct: 6.62, remain_yi: 3.2, years_left: 5.2,
      signal: "正股涨停·T+0联动", signal_tone: "hot",
    }],
    double_low: [{
      bond_code: "sh.113643", bond_num: "113643", bond_name: "风语转债", bond_price: 104.01, bond_pct: -0.2, bond_amt_yi: 0.4,
      stock_code: "sh.603466", stock_num: "603466", stock_name: "风语筑", stock_price: 10.4, stock_pct: 0.83, stock_sealed: false,
      convert_price: 10.06, convert_value: 103.38, premium_rt: 0.6, double_low: 104.61, lag_pct: 1.03, remain_yi: 5.0, years_left: 1.5,
      signal: "优质双低", signal_tone: "calm",
    }],
    active: [],
  },
};

const doc = {
  hidden: false,
  getElementById: makeEl,
  addEventListener(ev, fn) { listeners.set(ev, fn); },
  dispatchEvent(ev) { dispatched.push(ev); },
};

const ctx = vm.createContext({
  console,
  document: doc,
  CustomEvent: class CustomEvent { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
  setTimeout,
  clearTimeout,
  setInterval: () => ++activeIntervals,
  clearInterval: () => { activeIntervals = Math.max(0, activeIntervals - 1); },
  AbortController,
  fetch: async (url) => {
    fetchCalls.push(url);
    const data = url.includes("tail-buy") ? mockPayloads.tail : url.includes("catchup") ? mockPayloads.catchup : mockPayloads.cbond;
    return { ok: true, status: 200, json: async () => data };
  },
});

vm.runInContext(src, ctx);
listeners.get("DOMContentLoaded")();

(async () => {
  // 1. Activate arbitrage view -> loads tail-buy & escapes HTML safely
  listeners.get("kr-view-change")({ detail: { view: "arbitrage" } });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.match(makeEl("arbScroll").innerHTML, /银河&lt;磁体&gt;/);
  assert.equal(activeIntervals, 1, "盘中实时应启动轮询");

  // 2. Click stock row -> dispatches kr-review-stock event to jump to terminal
  makeEl("arbScroll")._handlers.click({
    target: { closest: (sel) => (sel === "[data-open-code]" ? { dataset: { openCode: "sz.300127", openName: "银河磁体" } } : null) },
  });
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].type, "kr-review-stock");
  assert.equal(dispatched[0].detail.code, "sz.300127");
  assert.equal(dispatched[0].detail.name, "银河磁体");

  // 3. Switch to catchup tab
  makeEl("arbModeTabs")._handlers.click({ target: { closest: () => ({ dataset: { arbTab: "catchup" } }) } });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.match(makeEl("arbScroll").innerHTML, /网络安全/);
  assert.match(makeEl("arbScroll").innerHTML, /安博通/);

  // 4. Switch to cbond tab & double_low sub-tab
  makeEl("arbModeTabs")._handlers.click({ target: { closest: () => ({ dataset: { arbTab: "cbond" } }) } });
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.match(makeEl("arbScroll").innerHTML, /金帝转债/);
  assert.match(makeEl("arbScroll").innerHTML, /正股涨停·T\+0联动/);

  makeEl("arbSubcontrols")._handlers.click({ target: { closest: (sel) => (sel === "[data-cb-sub]" ? { dataset: { cbSub: "double_low" } } : null) } });
  assert.match(makeEl("arbScroll").innerHTML, /风语转债/);
  assert.match(makeEl("arbScroll").innerHTML, /104\.6/);

  // 5. Filter input
  makeEl("arbFilterInput")._handlers.input({ target: { value: "不存在的标的" } });
  assert.match(makeEl("arbScroll").innerHTML, /暂无匹配的可转债标的/);

  // 6. Leave view -> stops polling cleanly
  listeners.get("kr-view-change")({ detail: { view: "terminal" } });
  assert.equal(activeIntervals, 0, "切离套利雷达必须停止轮询");
  assert.equal(fetchCalls.length, 3);
  console.log("Arbitrage desk UI, kr-review-stock navigation, XSS and polling checks passed");
})().catch((err) => { console.error(err); process.exitCode = 1; });
