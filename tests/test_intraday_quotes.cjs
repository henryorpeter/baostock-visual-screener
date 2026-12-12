// Run: node tests/test_intraday_quotes.cjs (no browser or packages required)
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require("node:path").join(__dirname, "../static/app.js"), "utf8");
const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, {textContent:"", classList:{add(){},remove(){}},style:{}});
  return elements.get(id);
};
const context = vm.createContext({
  console, document:{hidden:false,getElementById:element},
  localStorage:{getItem(){return null;}}, clearInterval(){},
});
const load = (start,end) => vm.runInContext(source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start))),context);
load("  const $ =", "  const PREFS_KEY");
load("  function stopIntradayPolling(", "  function startIntradayPolling(");
load("  const INTRADAY_SLOTS =", "  function renderIntradayLegendBar(");
vm.runInContext("this.state=state; this.slots=INTRADAY_SLOTS;",context);
const data = () => ({code:"sz.000001",date:"2026-12-11",is_live:true,quote_time:"09:31:59",prev_close:10,
  points:[{hhmm:"09:30",price:10,avg:10,vol:100},{hhmm:"09:31",price:10.1,avg:10.05,vol:200}]});
const quote = overrides => ({code:"sz.000001",date:"2026-12-11",quote_ts:"20261211093201",quote_time:"09:32:01",price:10.2,pctChg:2,...overrides});
const build = () => context.buildIntradaySeriesData(data(),{upAlpha:"red",downAlpha:"green"});
const noon=context.buildIntradaySeriesData({...data(),is_live:false,points:[
  {hhmm:"11:30",price:10.2,avg:10.1,vol:9300},
  {hhmm:"13:00",price:10.3,avg:10.1,vol:0},
  {hhmm:"13:01",price:10.4,avg:10.2,vol:800},
]},{});
assert.deepEqual(Array.from(noon.priceData, p=>context.slots.byTs.get(p.time)),["11:30","13:00","13:01"],"午后开盘不能覆盖上午收盘");
assert.deepEqual(Array.from(noon.priceData, p=>p.value),[10.2,10.3,10.4]);
assert.deepEqual(Array.from(noon.avgData, p=>p.value),[10.1,10.1,10.2]);
assert.deepEqual(Array.from(noon.volData, p=>p.value),[9300,0,800]);
const withAuction=data();
withAuction.auction_points=[{time:"09:25:00",hhmm:"09:25",sec:600,price:10,vol:50,amt:500}];
const auctionBuilt=context.buildIntradaySeriesData(withAuction,{upAlpha:"red",downAlpha:"green"});
assert.equal(auctionBuilt.volData[0].value,100,"真实首分钟成交量不能因为存在竞价子图而被整根丢弃");
context.state.lastLiveOb = quote();
let built = build();
assert.equal(built.priceData.length,3,"新一分钟的盘口价格应追加到对应分钟");
assert.equal(built.priceData[1].value,10.1,"新分钟不能篡改前一分钟的真实价格");
assert.equal(built.priceData[2].time,context.slots.byHHMM.get("09:32"));
const missingFields=data();
missingFields.points[1].avg=null;
missingFields.points[1].vol=null;
built=context.buildIntradaySeriesData(missingFields,{upAlpha:"red",downAlpha:"green"});
assert.equal("value" in built.avgData[1],false,"缺失均价使用图表原生空白点，不传null价格或补前值");
assert.equal("value" in built.volData[1],false,"缺失成交量使用空白点，不补零");
assert.equal(built.latestPt.hhmm,"09:32");
assert.equal(built.ptByTs.get(built.priceData[2].time).price,10.2,"十字光标与最新线端必须一致");
assert.equal(built.latestPt.avg,null,"新分钟缺失的均价不能沿用上一分钟");
assert.equal(built.latestPt.vol,null,"新分钟缺失的量不能伪造成零");
assert.equal(built.avgData.length,2);
assert.equal(built.volData.length,2);
const newerPacket=data();
newerPacket.quote_time="09:32:05";
newerPacket.ticker={date:"2026-12-11",quote_time:"09:32:05",close:10.3,pctChg:3};
built=context.buildIntradaySeriesData(newerPacket,{upAlpha:"red",downAlpha:"green"});
assert.equal(built.latestPt.price,10.3,"全量包中比盘口更新的真实快照也必须同步到曲线");
assert.equal(built.priceData[1].value,10.1);
assert.equal(built.priceData[2].time,context.slots.byHHMM.get("09:32"));
context.state.lastLiveOb = quote({quote_time:"09:31:59",price:99});
assert.equal(build().priceData.at(-1).value,10.1,"同时间不覆盖真实分钟点");
for (const overrides of [{date:"2026-12-10"},{code:"sh.600519"},{quote_time:"25:00:00"},{price:Infinity}]) {
  context.state.lastLiveOb = quote(overrides);
  assert.equal(build().priceData.length,2,"异日、异股、非法时间和非有限价格不能混进图表");
}
(async () => {
  context.state.view="terminal";
  context.state.interval="分时";
  context.state.currentCode="sz.000001";
  context.state.intradayData=data();
  context.state.intradayCtx={code:"sz.000001",hasBook:true};
  context.state.lastLiveOb=quote();
  let rendered=0;
  context.renderOrderbookPane=()=>rendered++;
  context.apiJson=async()=>({available:true,...quote({quote_time:"09:31:58"})});
  await context.pollLiveOrderbook();
  assert.equal(rendered,0,"倒退报价不能覆盖盘口和现价");
  assert.equal(context.state.lastLiveOb.quote_time,"09:32:01");
  context.apiJson=async()=>({available:true,...quote({date:"2026-12-10"})});
  await context.pollLiveOrderbook();
  assert.equal(rendered,0,"隔日旧报价不能标记为实时");
  context.apiJson=async()=>({available:true,...quote({code:"sh.600519"})});
  await context.pollLiveOrderbook();
  assert.equal(rendered,0,"错误股票响应不能写入当前盘口");
  context.apiJson=async()=>({available:true,...quote({quote_time:"09:32:02"})});
  await context.pollLiveOrderbook();
  assert.equal(rendered,1,"同日更新报价正常刷新");
  context.state.lastLiveOb=quote({date:"2026-12-10",quote_time:"15:00:00"});
  await context.pollLiveOrderbook();
  assert.equal(rendered,2,"跨日遗留盘口不能阻止新交易日的有效更新");
  console.log("Intraday quote day, monotonic time, minute alignment and missing-data checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
