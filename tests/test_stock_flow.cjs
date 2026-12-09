// Run: node tests/test_stock_flow.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require("node:path").join(__dirname, "../static/app.js"), "utf8");
const context = vm.createContext({ URLSearchParams });
vm.runInContext(source.slice(source.indexOf("  async function fetchStockFlow("), source.indexOf("  async function loadTermFlow(")), context);
assert.ok(!source.includes("eastmoneyCurveJsonp"), "资金数据不得加载第三方可执行脚本");
(async () => {
  let requested;
  const payload = { code: "sz.002361", points: [{ date: "2026-12-08", t: "15:00", main: 3295.5343 }], dist: { main_pct: 5.59 } };
  context.apiJson = async url => { requested = url; return payload; };
  const live = await context.fetchStockFlow("sz.002361", false, true);
  assert.equal(requested, "/api/market/stock-flow/sz.002361?force=0&detail=1");
  assert.equal(live.points[0].main, 3295.5343);
  assert.equal(live.dist.main_pct, 5.59);
  context.apiJson = async () => ({ code: "sh.600519", points: [] });
  await assert.rejects(context.fetchStockFlow("sz.002361"), /数据无效/);
  context.apiJson = async () => { throw new Error("offline"); };
  await assert.rejects(context.fetchStockFlow("sz.002361"), /offline/);
  console.log("Stock flow same-origin transport and response checks passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
