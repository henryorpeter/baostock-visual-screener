// Run: node tests/test_stock_flow.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require("node:path").join(__dirname, "../static/app.js"), "utf8");
const context = vm.createContext({ URLSearchParams });
vm.runInContext(source.slice(source.indexOf("  async function fetchStockFlow("), source.indexOf("  async function loadTermFlow(")), context);
assert.ok(!source.includes("eastmoneyCurveJsonp"), "资金数据不得加载第三方可执行脚本");
{
  let compact = true;
  const arcs = [], labels = [];
  const g = { setTransform() {}, clearRect() {}, beginPath() {}, moveTo() {}, closePath() {}, fill() {},
    lineTo() {}, stroke() {}, arc(...args) { arcs.push(args); }, fillText(text) { labels.push(text); } };
  const canvas = { getBoundingClientRect: () => ({width: compact ? 74 : 300, height: compact ? 100 : 168}),
    getContext: () => g };
  const dist = {super_in:770.4,big_in:2991,mid_in:4723,retail_in:7702,
    super_out:843.2,big_out:3295,mid_out:4569,retail_out:7489};
  const pie = vm.createContext({$: () => canvas, state: {theme:"dark",tfData:{dist}},
    window: {devicePixelRatio:2, matchMedia: () => ({matches:compact})}});
  vm.runInContext(source.slice(source.indexOf("  function drawTermFlowPie("), source.indexOf("  function drawTermFlowLine(")), pie);
  pie.drawTermFlowPie();
  assert.equal(canvas.width, 148, "窄屏画布必须使用实际尺寸，不能拉伸饼图");
  assert.equal(arcs.length, 8, "手机端保留全部八档成交分布");
  assert.deepEqual(labels, [], "手机端使用旁边明细，避免饼图引线文字互相遮挡");
  const sweeps = arcs.map(([, , , start, end]) => end - start);
  compact = false; arcs.length = 0;
  pie.drawTermFlowPie();
  assert.equal(canvas.width, 600);
  assert.deepEqual(arcs.map(([, , , start, end]) => end - start), sweeps, "响应式排布不得改变分布比例");
  assert.ok(labels.includes("小单流入"), "桌面端仍保留饼图标签");
  compact = true; pie.state.tfData = {dist:{super_in:1}}; arcs.length = 0; labels.length = 0;
  pie.drawTermFlowPie();
  assert.deepEqual(labels, ["分布不完整"]);
  assert.equal(arcs.length, 0, "数据缺失不得绘制不完整的饼图");
}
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
