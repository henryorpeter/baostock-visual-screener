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
const timers = new Map();
let timerId = 0;
const context = vm.createContext({
  console, document:{hidden:false,getElementById:element},
  localStorage:{getItem(){return null;}},
  setInterval(fn,ms){timers.set(++timerId,{fn,ms});return timerId;},
  clearInterval(id){timers.delete(id);},
});
const load = (start,end) => vm.runInContext(source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start))),context);
load("  const $ =", "  const PREFS_KEY");
load("  function stopIntradayPolling(", "  function startIntradayPolling(");
load("  function startIntradayPolling(", "  async function openStock(");
load("  async function loadIntraday(", "  // 行情源可能同时返回上午收盘");
load("  const INTRADAY_SLOTS =", "  function renderIntradayLegendBar(");
load("  function updateIntradaySeries(", "  function updateIntradayInPlace(");
const series = (points) => ({
  points:structuredClone(points), replaced:0, updated:0,
  data(){return this.points;},
  setData(data){this.replaced++;this.points=structuredClone(data);},
  update(point){
    this.updated++;
    assert.ok(!this.points.length || point.time>=this.points.at(-1).time);
    if(this.points.at(-1)?.time===point.time)this.points[this.points.length-1]=structuredClone(point);
    else this.points.push(structuredClone(point));
  },
});
const initial=[{time:1,value:10},{time:2,value:11},{time:3,value:12}];
for(const [next,replaced,updated] of [
  [initial,0,0],
  [[...initial.slice(0,2),{time:3,value:13}],0,1],
  [[...initial,{time:4,value:14}],0,1],
  [[...initial.slice(0,2),{time:3,value:13},{time:4,value:14}],0,2],
  [[{time:1,value:9},...initial.slice(1)],1,0],
  [initial.slice(0,2),1,0],
  [[...initial.slice(0,2),{time:4,value:13}],1,0],
  [[],1,0],
  [[...initial.slice(0,2),{time:3}],0,1],
  [[...initial.slice(0,2),{time:3,value:12,color:"green"}],0,1],
  [[...initial.slice(0,2),{time:3,value:12,topLineColor:"white",bottomLineColor:"white"}],0,1],
]){
  const chartSeries=series(initial);
  context.updateIntradaySeries(chartSeries,next);
  assert.deepEqual(chartSeries.points,next,"增量刷新和完整数据必须完全一致，包括修正、缺值和颜色");
  assert.equal(chartSeries.replaced,replaced);
  assert.equal(chartSeries.updated,updated);
}
const emptySeries=series([]);
context.updateIntradaySeries(emptySeries,initial);
assert.deepEqual(emptySeries.points,initial);
assert.equal(emptySeries.replaced,1);
vm.runInContext("this.state=state; this.slots=INTRADAY_SLOTS;",context);
load("  function chartPalette(", "  function applyTheme(");
load("  function drawAuctionCanvas(", "  function fmtBookVal(");
context.window={devicePixelRatio:1};
{
  const compactAxis = {matches:true};
  let options = {layout:{fontSize:8.5}}, format, resize;
  const chart = {
    addSeries(_type, opts) { format=opts.priceFormat; return {applyOptions(opts){format=opts.priceFormat;}}; },
    options:()=>options, applyOptions(next){options=next;},
  };
  const chartContext = vm.createContext({compactAxis,chart,ctx:{},
    finiteNumber:vm.runInContext('finiteNumber',context),
    chartViewportHeight:(w)=>Math.max(280,w?.clientHeight||0),
    LightweightCharts:{HistogramSeries:{}},mount:{style:{}},scrollWrap:{clientHeight:400},
    state:{chart,interval:'分时'},ResizeObserver:class {constructor(fn){resize=fn;}},
    cancelAnimationFrame(){},requestAnimationFrame(fn){fn();},fitStandardDay(){},});
  const fmtStart=source.indexOf('    const fmtVolCompact =');
  vm.runInContext(source.slice(fmtStart,source.indexOf('    const chart =',fmtStart)),chartContext);
  const start=source.indexOf('    ctx.volSeries = chart.addSeries(');
  vm.runInContext(source.slice(start,source.indexOf('    ctx.anchorSeries.setData',start)),chartContext);
  assert.equal(format.type,'custom');
  assert.equal(format.formatter(400000),'40万','手机成交量沿用万/亿单位，保留原始数据');
  assert.equal(format.formatter(150000000),'1.5亿','手机成交量亿级保留紧凑单位');
  const observer=source.indexOf('    state.chartResizeObs = new ResizeObserver',start);
  vm.runInContext(source.slice(observer,source.indexOf('    mount.onpointerup',observer)),chartContext);
  compactAxis.matches=false; resize();
  assert.equal(options.layout.fontSize,11);
  assert.equal(format.type,'volume','宽屏恢复原成交量格式');
  compactAxis.matches=true; resize();
  assert.equal(options.layout.fontSize,8.5);
  assert.equal(format.formatter(400000),'40万','缩回手机宽度恢复紧凑刻度');
}
for (const [width,height,top,zero,theme,dpr] of [
  [228,360,264,57,"dark",1], [184,480,345,95,"light",2],
  [228,620,420,142,"dark",1.25], [184,360,180,137,"dark",1],
  [228,360,264,null,"dark",1],
  [64,360,264,57,"dark",2], [80,480,345,95,"light",1],
]) {
  const bars=[],ends=[],lines=[],labels=[];
  const graphics=new Proxy({
    fillRect(x,y,w,h){bars.push({x,y,w,h,color:this.fillStyle});},
    lineTo(x,y){lines.push({x,y});},
    arc(x,y){ends.push({x,y});},
    fillText(text,x,y){labels.push({text,x,y});},
    measureText(){return {width:42};},
  },{get(target,key){return key in target?target[key]:()=>{};}});
  context.window.devicePixelRatio=dpr;
  context.state.theme=theme;
  context.state.chart={
    panes:()=>[{getHeight:()=>top-1},{getHTMLElement:()=>({getBoundingClientRect:()=>({top:top+100,bottom:height+100-28,height:height-28-top})})}],
    timeScale:()=>({height:()=>28}),
  };
  const auction={aucCanvas:{getBoundingClientRect:()=>({width,height,top:100}),getContext:()=>graphics},
    aucPts:[{sec:0,price:9,vol:100,time:"09:15"},{sec:600,price:11,vol:200,time:"09:25"}],
    prevClose:10,yMin:9,yMax:11,aucHoverIdx:1,volSeries:{priceToCoordinate:()=>zero}};
  const original=JSON.stringify(auction.aucPts);
  context.drawAuctionCanvas(auction);
  const volumeBars=bars.filter(b=>b.color=== (theme==="light"?"#cf3a52":"#e85d70") || b.color===(theme==="light"?"rgba(21, 153, 103, 0.32)":"rgba(34, 181, 126, 0.36)"));
  assert.equal(volumeBars.length,2,"成交量保留涨跌配色");
  for(const bar of volumeBars) assert.equal(bar.y+bar.h,zero===null?height-28:top+zero,"竞价柱底跟随右侧实际零轴，包括调整副图高度");
  assert.equal(ends[0].x,width,"09:25 端点贴合右侧分时图，不再留空");
  assert.ok(lines.some(p=>p.x===width && p.y===height-28+0.5),"时间轴独立于成交量零轴");
  assert.equal(labels.find(p=>p.text==="09:25" && p.y===height-28+15)?.x,width-28,"悬停时间留在时间轴内");
  assert.equal(JSON.stringify(auction.aucPts),original,"布局不能修改竞价行情数据");
}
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
{
  const only = {...data(), phase:'auction', points:[], quote_time:'09:25:00', auction_points:[
    {time:'09:15:00',sec:0,price:9.9,vol:100}, {time:'09:25:00',sec:600,price:10.1,vol:300},
  ]};
  context.state.showAuction=false;
  const built=context.buildIntradaySeriesData(only,{upAlpha:'red',downAlpha:'green'});
  assert.equal(built.auctionOnly,true);
  assert.equal(built.hasAuc,false,'竞价期间使用主图，不能只留一个窄边栏');
  assert.deepEqual(Array.from(built.priceData,p=>p.time),[33300,33900]);
  assert.deepEqual(Array.from(built.priceData,p=>p.value),[9.9,10.1]);
  assert.equal(built.ptByTs.get(33900).isAuction,true);
  assert.equal(built.latestPt.time,'09:25:00');
  assert.equal(built.anchorData.at(-1).time,33900,'竞价图不能占着整天分时轴');
  const noVolume=context.buildIntradaySeriesData({...only,auction_points:[{time:'09:25:00',sec:600,price:10.1,vol:null,amt:null,observed_quote:true}]},{});
  assert.equal(noVolume.volData.length,0,'报价不能补造竞价成交量');
  context.state.showAuction=true;
  const opened=context.buildIntradaySeriesData({...only,...data()},{});
  assert.equal(opened.auctionOnly,false,'有真实分时后自动切回连续交易图');
  assert.equal(opened.hasAuc,true);
}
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
  context.stopIntradayPolling();
  context.state.intradayData={...data(),is_live:false};
  context.state.intradayCtx=null;
  let toastCount=0, chartCount=0, emptyMessage='';
  context.showToast=()=>toastCount++;
  context.clearPriceChart=message=>{emptyMessage=message;context.state.intradayCtx=null;};
  context.setChartLoading=()=>{};
  context.renderTickerStrip=()=>{};
  context.renderIntradayChart=packet=>{chartCount++;context.state.intradayCtx={code:packet.code,date:packet.date};};
  context.apiJson=async()=>{throw new Error('provider unavailable');};
  await context.loadIntraday('sz.000001','测试股');
  assert.match(emptyMessage,/正在重试/);
  assert.equal(toastCount,0,'分时图已显示错误时，不应叠加底部报错弹框');
  assert.equal(timers.size,2,'首次失败也应启动现有的盘口及曲线刷新');
  assert.equal(context.state.intradayInFlight,false);
  const retry=Array.from(timers.values()).find(t=>t.ms===4000);
  context.apiJson=async()=>data();
  retry.fn();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(chartCount,1,'数据恢复后应自动渲染分时图，无需重新点选股票');
  assert.equal(context.state.intradayData.code,'sz.000001');
  assert.equal(toastCount,0);
  // An old stock's failed request must not erase a newer selection or start its polling.
  context.stopIntradayPolling();
  let rejectOld;
  context.apiJson=()=>new Promise((_,reject)=>{rejectOld=reject;});
  const oldRequest=context.loadIntraday('sz.000001','测试股',true);
  context.state.currentCode='sh.600547';
  rejectOld(new Error('old request failed'));
  await oldRequest;
  assert.equal(timers.size,0);
  assert.equal(chartCount,1);

  // Intraday T+0 detection: high/low anchors, buy/sell signals, non-repainting, limit-seal silence, and fast live alert
  const slots = context.slots.list;
  const makeWave = (vals, avgVal = 10.0) => vals.map((price, idx) => ({
    hhmm: slots[idx].hhmm, price, avg: avgVal, vol: 1000, pct: (price / 10 - 1) * 100,
  }));
  // Dip sharply below VWAP then rebound, then surge sharply above VWAP then pull back
  const waveVals = [
    10.0, 9.98, 9.95, 9.92, 9.88, 9.82, 9.76, 9.70, 9.65, 9.72, 9.80, 9.88,
    9.96, 10.04, 10.12, 10.22, 10.30, 10.38, 10.45, 10.36, 10.28, 10.22,
  ];
  const waveData = {
    code: "sz.000001", date: "2026-12-29", is_live: true, prev_close: 10.0,
    limit_up: 11.0, limit_down: 9.0, ticker: { high: 10.48, low: 9.63 },
    points: makeWave(waveVals, 10.0),
    ticks: Array.from({ length: 12 }, () => ({ bs: 1, amt_wan: 80, lots: 80 })),
  };
  const tFull = context.analyzeIntradayT(waveData, { price: 10.40, high: 10.48, low: 9.63, ticks: waveData.ticks, orderbook: { weibi: -25, bid_total_wan: 120, ask_total_wan: 200 } });
  assert.equal(tFull.highAnchor.officialPrice, 10.48, "极值高点必须对齐盘口官方最高价");
  assert.equal(tFull.lowAnchor.officialPrice, 9.63, "极值低点必须对齐盘口官方最低价");
  assert.ok(tFull.signals.some(s => s.dir === "buy" && s.label === "低吸"), "超跌回升必须产出低吸信号");
  assert.ok(tFull.signals.some(s => s.dir === "sell" && s.label === "高抛"), "冲高回落必须产出高抛信号");
  assert.ok(tFull.bands.length >= 10 && tFull.bands.every(b => b.upper > b.lower), "必须生成有效自适应上下轨");
  assert.ok(tFull.tSpreadPct > 5, "低吸→高抛配对应产出合理正参考T空间");
  assert.equal(tFull.fastAlert?.kind, "sell", "距高回落且卖盘占优必须产出秒级高抛窗口预警");
  assert.match(tFull.fastAlert.detail, /委比 -25%/, "快警报应展示五档委比共振信息");

  // O(1) split base+live must match analyzeIntradayT identically
  const baseCached = context.computeIntradayTBase(waveData);
  const liveObTest = { price: 10.40, high: 10.48, low: 9.63, ticks: waveData.ticks, orderbook: { weibi: -25, bid_total_wan: 120, ask_total_wan: 200 } };
  assert.deepEqual(context.applyIntradayTLive(baseCached, waveData, liveObTest), tFull, "O(1) 增量叠加结果必须与全量分析完全一致");

  // Orderbook resonance guard: strong bid wall + big-order buy suppresses false sell alert
  const tGuardedSell = context.applyIntradayTLive(baseCached, waveData, {
    price: 10.40, high: 10.48, low: 9.63,
    ticks: [
      { bs: 2, amt_wan: 180, lots: 180 },
      ...Array.from({ length: 12 }, () => ({ bs: 1, amt_wan: 20, lots: 20 })),
    ],
    orderbook: { weibi: 58, bid_total_wan: 600, ask_total_wan: 150 },
  });
  assert.equal(tGuardedSell.fastAlert, null, "强买盘大单托盘且委比≥45%时必须抑制假高抛预警");

  // Non-repainting invariant: prefix up to k must emit identical signals & bands for indices <= k-2
  const k = 12;
  const tPrefix = context.analyzeIntradayT({ ...waveData, points: waveData.points.slice(0, k) });
  const prefixFromFull = tFull.signals.filter(s => s.idx <= k - 2);
  assert.deepEqual(tPrefix.signals, prefixFromFull, "已确认的低吸/高抛点不得因后续新分钟数据而漂移或消失");
  assert.deepEqual(tPrefix.bands, tFull.bands.slice(0, tPrefix.bands.length), "自适应通道必须严格因果、不得重绘历史轨道");

  // Limit-up sealed stock must not emit fake high-sell signals
  const sealedVals = Array.from({ length: 24 }, (_, i) => (i < 6 ? 10.2 + i * 0.13 : 11.0));
  const tSealed = context.analyzeIntradayT({
    code: "sz.000001", date: "2026-12-29", is_live: true, prev_close: 10.0,
    limit_up: 11.0, limit_down: 9.0, points: makeWave(sealedVals, 10.7),
  });
  assert.equal(tSealed.signals.length, 0, "涨停封死期间不得产出假高抛信号");
  assert.equal(tSealed.fastAlert, null, "涨停封死期间不得触发快警报");

  console.log("Intraday quote day, monotonic time, minute alignment and missing-data checks passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
