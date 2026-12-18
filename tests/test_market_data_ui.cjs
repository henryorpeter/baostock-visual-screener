// Run: node tests/test_market_data_ui.cjs; isolated DOM, no network or account writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const elements = new Map();
const node = () => ({textContent:'',innerHTML:'',style:{},dataset:{},className:'',classList:{add(){},remove(){},toggle(){}},querySelectorAll:()=>[],matches:()=>false,getBoundingClientRect:()=>({left:0,top:0,width:800,height:400})});
const element = id => { if(!elements.has(id)) elements.set(id,node()); return elements.get(id); };
const context = vm.createContext({console, document:{hidden:false,getElementById:element},localStorage:{getItem:()=>null},CSS:{escape:String},window:{devicePixelRatio:1}});
const load = (start,end) => vm.runInContext(source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start))),context);
load('  const $ =','  const PREFS_KEY');
load('  function escHtml(','  function safeHexColor(');
load('  function fmtYi(','  // 复刻东方财富大盘星图');
load('  function showMfTooltip(','  function getActiveFlowSeries(');
load('  function renderMarketRankTable(','  function initMarketFlowEvents(');
load('  function fmtBookVal(','  function updateIntradayInPlace(');
load('  function hotQuoteLabel(','  function renderMiniIntradaySvg(');
load('  function renderHotTable(','  function stopLeadersPolling(');
load('  function buildHotLookup(', '  function buildDockRowHtml(');
load('  function renderTickerTags(', '  function lineData(');
load('  function renderMiniIntradaySvg(', '  async function flushHotMiniQueue(');
load('  function starMapLayoutWeight(','  function renderStarMapCanvas(');
load('  function updateStarMapPopover(','  function hitTestStarMap(');
load('  const RADAR_SHORT_TAG','  // ==================== 09:25 CALL AUCTION');
load('  function renderRadarStats(','  const RADAR_SHORT_TAG');
vm.runInContext('this.state = state;',context);
for(const value of [null,undefined,'',' ',true,{},Infinity]) {
  assert.equal(context.fmtYi(value),'--');
  assert.equal(context.fmtFlowVal(value),'--');
}
context.state.mfLimit=60;
context.renderMarketTreemap({inflow:[{name:'missing',net_yi:null},{name:'good',net_yi:1,pct_chg:0}],outflow:[]});
assert.doesNotMatch(element('mfTreemap').innerHTML,/missing/,'unknown net amount must not become an inflow tile');
assert.match(element('mfTreemap').innerHTML,/good/);
context.renderMarketTreemap({sort_by:'pct',heatmap:[{name:'missingPct',pct_chg:null},{name:'flat',pct_chg:0}]});
assert.doesNotMatch(element('mfTreemap').innerHTML,/missingPct/,'unknown change must not become a flat/positive tile');
assert.match(element('mfTreemap').innerHTML,/flat/,'a verified zero remains valid');
context.showMfTooltip({name:'A',up_cnt:0,down_cnt:null,leader_pct:null},{clientX:10,clientY:20},false);
assert.match(element('mfTooltip').innerHTML,/涨0 \/ 跌--/,'missing one side must not be fabricated as zero');
context.state.mfRankSide='inflow';
context.renderMarketRankTable({inflow:[{name:'A',up_cnt:0,down_cnt:null,net_yi:null}]});
assert.match(element('mfRankBody').innerHTML,/width:0%/,'unknown net amount must not display a strength bar');
assert.match(element('mfRankBody').innerHTML,/涨0 \/ 跌--/);
context.syncMfChartHeader=()=>{};context.drawMarketFlowChart=()=>{};
context.renderMarketFlow({market_flow:{latest:{main:2,super:1}},breadth:{up:10,down:5,flat:1}});
assert.equal(element('mfMainNet').textContent,'+2.00亿');
assert.match(element('mfMoodTag').textContent,/未核验/);
const snapshot={board:'industry',sort_by:'net',available:true,is_live:true,updated_at:'18:35:01',inflow:[{name:'A',net_yi:1}],
  market_flow:{latest:{date:'2026-12-11',t:'15:00',main:2},status:'last_session'},
  breadth:{trade_date:'2026-12-11',source:'local',up:10,down:5,flat:1}};
context.renderMarketFlow(snapshot);
assert.equal(element('mfUpdatedAt').textContent,'行业榜 · 日期未核验');
assert.match(element('mfMainPeriod').textContent,/12-11 15:00.*历史/);
assert.match(element('mfMoodTag').textContent,/12-11.*多头主导/);
context.renderMarketFlow({...snapshot,sectors_trade_date:'2026-12-10',sectors_verified:true,stale:true});
assert.match(element('mfUpdatedAt').textContent,/12-10 缓存/);
context.renderMarketFlow({market_flow:{},breadth:{up:null,down:5,flat:null}});
assert.equal(element('mfMainNet').textContent,'--','missing refresh packet must clear prior headline values');
assert.equal(element('mfOrderTiers').innerHTML,'');
assert.equal(element('mfBreadthUp').textContent,'涨 --');

// Partial/newly unavailable book must clear every old level and ratio.
const rows=new Map();
for(const side of ['买','卖'])for(let i=1;i<=5;i++){
 const children=new Map(['.ob-depth','.ob-px','.ob-val'].map(s=>[s,node()]));
 const row=node();row.querySelector=s=>children.get(s);rows.set(side+i,row);
}
const bookElements=new Map(['.ob-ticks-unit','.ob-weibi-val','.ob-weibi-sum','.ob-bar-bid','.ob-bar-ask','.ob-ticks-list'].map(s=>[s,node()]));
const pane=node();pane.dataset.obInit='1';pane.querySelectorAll=()=>[];
pane.querySelector=selector=>selector.startsWith('.ob-row')?rows.get(selector.match(/data-lbl="([^"]+)"/)[1]):bookElements.get(selector);
const bookCtx={bookPaneEl:pane,prevClose:10};context.state.bookUnit='amt';
context.renderOrderbookPane(bookCtx,{orderbook:{asks:[{label:'卖1',price:11,lots:100,amt_wan:11}],bids:[{label:'买1',price:10,lots:200,amt_wan:20}],bid_total_wan:20,ask_total_wan:11,weibi:33.3}});
assert.equal(rows.get('买1').querySelector('.ob-px').textContent,'10.00');
context.renderOrderbookPane(bookCtx,{orderbook:{asks:[{label:'卖1',price:null,lots:null,amt_wan:null}],bids:[],weibi:null}});
assert.equal(rows.get('买1').querySelector('.ob-px').textContent,'--');
assert.equal(rows.get('买1').querySelector('.ob-depth').style.width,'0%');
assert.equal(bookElements.get('.ob-weibi-val').textContent,'--','missing ratio must not be shown as +0%');
assert.equal(bookElements.get('.ob-bar-ask').style.width,'0%');
context.renderOrderbookPane(bookCtx,{});
assert.equal(rows.get('卖1').querySelector('.ob-px').textContent,'--');

// Popularity, leader tags, and sampled prices must belong to the signal / ticker's session.
const code = 'sz.000001', day = '2026-12-11', prior = '2026-12-10';
const hot = {code,rank:1,quote_date:day,quote_status:'snapshot'};
Object.assign(context.state, {dockTab:'signals', dockMode:'hot_fuse', hotData:{ths:[hot],trade_date:day,available:true,stale:false},
  aggregated:[{code,signal_date:day,strategies:['突破']}], leadersData:{trade_date:day,complete:true},
  leaderMap:{[code]:{quote_asof:day+' 15:00:00',role:'换手龙',sector:'行业'}}});
assert.equal(context.computeVisibleRows().length,1);
for(const patch of [{trade_date:prior},{available:false},{stale:true},{ths:[{...hot,quote_status:'invalid'}]}]) {
  const saved=context.state.hotData; context.state.hotData={...saved,...patch};
  assert.equal(context.computeVisibleRows().length,0); context.state.hotData=saved;
}
context.renderTickerTags({code,ticker:{date:day}});
assert.match(element('tickerTags').innerHTML,/换手龙.*突破/);
context.renderTickerTags({code,ticker:{date:prior}});
assert.equal(element('tickerTags').innerHTML,'');
const mini = {trade_date:day,prev_close:10,prices:[10,11],slots:[0,60]};
assert.match(context.renderMiniIntradaySvg(mini,day), /<svg/);
assert.match(context.renderMiniIntradaySvg(mini,day), /L26\.0,/,'10:30 must stop one quarter along the full-day axis');
for(const patch of [{trade_date:prior},{prev_close:null},{prices:[10,-1]},{slots:[60,0]},{slots:[0,241]},{slots:null}]) assert.doesNotMatch(context.renderMiniIntradaySvg({...mini,...patch},day), /<svg/);
// Invalid hot quotes remain visibly unverified even if an older server sends a number.
context.syncHotBoardButtons=()=>{};context.stopHotMiniObserver=()=>{};context.observeHotMiniIntraday=()=>{};
context.renderMiniIntradaySvg=()=>'';context.state.hotBoard='ths';
context.state.hotData={ths:[{code:'sz.000001',name:'old',price:99,pctChg:9.99,quote_status:'date_mismatch',quote_asof:'2026-12-10 15:00:00',is_limit_up:true}]};
context.renderHotDock();context.renderHotTable();
for(const id of ['hotDockList','hotTableBody']){
 assert.doesNotMatch(element(id).innerHTML,/>99\.00<|涨停/);
 assert.match(element(id).innerHTML,/报价日期不符/);
 assert.match(element(id).innerHTML,/2026-12-10/);
}
context.state.hotData.ths[0].quote_status='snapshot';context.renderHotDock();
assert.match(element('hotDockList').innerHTML,/>99\.00</);
context.state.hotData.ths[0].quote_status='auction';context.renderHotDock();context.renderHotTable();
for (const id of ['hotDockList','hotTableBody']) {
 assert.match(element(id).innerHTML,/>99\.00</);
 assert.match(element(id).innerHTML,/竞价报价/);
}
context.state.hotData.ths[0].quote_status='snapshot';
Object.assign(context.state.hotData.ths[0], {industries:['计算机','IT服务'],concepts:['华为概念','人工智能','信创','云计算','算力','数据中心','网络安全']});
context.renderHotDock();context.renderHotTable();
for(const id of ['hotDockList','hotTableBody']) {
 assert.match(element(id).innerHTML,/计算机 \/ IT服务/);
 assert.doesNotMatch(element(id).innerHTML,/华为概念|人工智能|信创|云计算|算力|数据中心|网络安全|概念资料待补全|hot-more-concepts/,'热榜及悬浮提示不再显示概念');
}
context.state.hotQuery='it服务';context.renderHotTable();
assert.match(element('hotTableBody').innerHTML,/hot-stock-name/,'支持按行业过滤');
context.state.hotQuery='华为概念';context.renderHotTable();
assert.match(element('hotTableBody').innerHTML,/未匹配到符合条件的热榜股票/,'热榜筛选与可见字段一致');
context.state.hotQuery='';context.state.hotData.stale=true;
context.renderHotDock();context.renderHotTable();
for(const id of ['hotDockList','hotTableBody']) {
 assert.doesNotMatch(element(id).innerHTML,/>99\.00<|涨停/,'保留榜单不能把旧价格显示为有效报价');
 assert.match(element(id).innerHTML,/报价待更新/);
}
context.state.hotData.stale=false;
assert.equal(context.starMapLayoutWeight({cap:null,weight:1},'cap'),1);
context.state.smArea='cap';
context.updateStarMapPopover({sec:{name:'A',stocks:[]},stock:{n:'missing',cap:null,net:null,amt:null,p:null,pct:null}},{clientX:10,clientY:20});
assert.match(element('smPopover').innerHTML,/流通市值 -- · 成交额 -- · 主力净额 --/);
assert.match(element('smPopover').innerHTML,/面积数据缺失，使用布局权重/);

// A source event cannot masquerade as a measured window signal, including old-server values.
const event={id:10,code:'sz.000001',name:'来源异动',tag:'急速拉升',detail:'来源拉升 <img src=x>',live_stream:true,event_priority:3,event_amount_wan:2000,
 quote_asof:'2026-12-11 14:32:17',quote_date:'2026-12-11',time:'14:32:17',rush_score:99,abr:null,buy_net_wan:null,d_pct:null};
assert.equal(context.formatRadarCompact(event),event.detail);
assert.equal(context.formatRadarCompact({d_pct:null,buy_net_wan:null}),'测量数据未核验');
assert.equal(context.formatRadarCompact({d_pct:1.2,buy_net_wan:20,abr:70,dist_limit:2}),'短时+1.20% · 估净20万(70%) · 距板2.0%');
assert.equal(context.formatRadarCompact({d_pct:1.52,window_sec:63,buy_net_wan:20,abr:70,dist_limit:2}),'1分3秒+1.52% · 估净20万(70%) · 距板2.0%');
const olderRise={id:90,code:'sz.000002',tag:'急速拉升',quote_asof:day+' 10:00:00'};
const newerIgnition={id:91,code:'sz.000002',tag:'放量点火',quote_asof:day+' 10:04:00'};
const lateOldEvent={id:92,code:'sz.000002',tag:'冲板扫货',quote_asof:day+' 09:59:00'};
const removedAlerts=[{id:94,code:'sz.000003',tag:'蓄势吸筹',quote_asof:day+' 10:06:00'},
 {id:93,code:'sz.000002',tag:'蓄势吸筹',quote_asof:day+' 10:05:00'}];
const mixed=[...removedAlerts,lateOldEvent,newerIgnition,olderRise];
assert.equal(context.groupRadarAlerts(mixed)[0].id,91,'a late-arriving old event must not cover a newer signal');
assert.equal(context.groupRadarAlerts(mixed).length,1,'removed signals must not remain in All or its count');
assert.equal(context.groupRadarAlerts(mixed,'蓄势吸筹').length,0);
const riseGroup=context.groupRadarAlerts(mixed,'急速拉升');
assert.equal(riseGroup.length,1,'a later ignition signal must not hide the earlier rise from the rise filter');
assert.equal(riseGroup[0].id,90);assert.equal(riseGroup[0].count,3,'count only the three retained signal categories');
const markup=fs.readFileSync(path.join(__dirname,'../static/index.html'),'utf8');
assert.deepEqual(Array.from(markup.matchAll(/class="radar-pill[^\"]*" data-tag="([^\"]+)"/g),m=>m[1]),['ALL','冲板扫货','急速拉升','放量点火']);
context.state.radar={alerts:mixed};context.state.radarTagFilter='急速拉升';context.state.radarSort='time';
assert.equal(context.visibleRadarAlerts()[0].id,90);
context.state.radar={enabled:true,alerts:[event]};context.state.radarView='alerts';context.state.radarTagFilter='ALL';context.state.radarSort='score';
context.renderRadarPanel(true);
const radar=element('radarAlertList').innerHTML;
assert.match(radar,/事件P3/);
assert.match(radar,/仅表示异动事件类型的排序，不是冲板强度评分/);
assert.match(radar,/事件时间：2026-12-11 14:32:17/);
assert.doesNotMatch(radar,/冲板指数|冲板99|净0万|0\/99|<img|外内盘增量按当前价估算/);
assert.match(radar,/来源拉升 &lt;img/);
const ordered=context.sortRadarAlerts([{id:10,live_stream:true,event_priority:1,rush_score:99},{id:1,rush_score:0},{id:2,rush_score:80},{id:9,live_stream:true,event_priority:3,rush_score:0}]);
assert.deepEqual(Array.from(ordered,x=>x.id),[2,1,9,10],'measured scores and event priorities must sort within separate groups');
context.state.radar.alerts=[{id:1,code:'sz.000002',name:'窗口信号',tag:'急速拉升',rush_score:80,d_pct:1.2,buy_net_wan:20,abr:70,dist_limit:2}];
context.renderRadarPanel(true);
assert.match(element('radarAlertList').innerHTML,/(?=.*冲板指数 80\/99)(?=.*外内盘增量按当前价估算，非逐笔成交净额)/s,'window radar retains its score and explicitly labels the net amount estimate');
assert.doesNotMatch(element('radarAlertList').innerHTML,/事件P/);
// A quote-only heartbeat updates two text nodes; trigger evidence and the chart DOM stay intact.
const measured={id:101,code:'sz.000002',name:'窗口信号',tag:'急速拉升',time:'10:05:40',quote_asof:day+' 10:05:40',quote_date:day,
 price:10.2,pctChg:2,d_pct:2,window_sec:40,buy_net_wan:20,abr:70,rush_score:80};
context.state.radar={enabled:true,alerts:[measured],latest_quotes:{[measured.code]:{price:10.21,pctChg:2.1,quote_asof:day+' 10:06:00',quote_status:'live'}}};
context.state.radarTagFilter='ALL';context.renderRadarPanel(true);
const quoteHost=element('radarAlertList'), renderedQuoteHtml=quoteHost.innerHTML;
assert.match(renderedQuoteHtml,/>10\.21</);assert.match(renderedQuoteHtml,/触发 10:05:40/);
assert.match(renderedQuoteHtml,/触发价10\.20/);assert.match(renderedQuoteHtml,/40秒\+2\.00%/);
const pxText={},pctText={},pxNode={title:'',querySelector:cls=>cls==='.radar-px-price'?pxText:pctText};
const quoteCard={...node(),dataset:{code:measured.code},querySelector:()=>pxNode};
const originalQuery=quoteHost.querySelectorAll;quoteHost.querySelectorAll=()=>[quoteCard];
context.state.radar.latest_quotes[measured.code]={price:10.22,pctChg:2.2,quote_asof:day+' 10:06:03',quote_status:'live'};
context.renderRadarPanel();
assert.equal(pxText.textContent,'10.22');assert.match(pctText.textContent,/2\.20%/);
assert.equal(quoteHost.innerHTML,renderedQuoteHtml,'quote refresh must not rebuild the list or restart mini charts');
assert.equal(measured.price,10.2,'the price used by the outcome ledger stays fixed');
context.state.radar.latest_quotes[measured.code].quote_status='stale';context.renderRadarPanel();
assert.equal(pxText.textContent,'--');assert.equal(pctText.textContent,'--');assert.match(pxNode.title,/报价待更新/);
context.state.radar.latest_quotes[measured.code]={price:99,pctChg:99,quote_asof:prior+' 15:00:00',quote_status:'snapshot'};
assert.equal(context.radarDisplayQuote(measured).price,10.2,'an older quote cannot replace newer trigger evidence');
assert.match(context.radarDisplayQuote(measured).label,/触发价/);
quoteHost.querySelectorAll=originalQuery;
context.state.radarStats=[{tag:'急速拉升',n:10,p5:{n:4,avg:1,win:75},limit_rate:33.33,limit_hits:1,limit_samples:3},
 {tag:'蓄势吸筹',n:25}];
context.renderRadarStats(element('radarStatsProof'));
assert.doesNotMatch(element('radarStatsProof').innerHTML,/蓄势/,'removed signals must not remain in cached outcome statistics');
assert.match(element('radarStatsProof').innerHTML,/<small>1\/3<\/small>/,'touch rate denominator must include only samples with a verified limit price');
assert.match(element('radarStatsProof').innerHTML,/上涨占比.*报价后续表现/s);
assert.doesNotMatch(element('radarStatsProof').innerHTML,/胜率|<small>1\/10<\/small>/,'quote changes are not actual trade win rate');
context.state.radarStats=[];context.state.radarStatsUnverified=27804;
context.renderRadarStats(element('radarStatsProof'));
assert.match(element('radarStatsProof').innerHTML,/历史未核验27804条，不计入统计/,'empty verified results must explain why retained legacy records are excluded');
load('  function setMfLoading(', '  function syncMfChartHeader(');
Object.assign(context, {URLSearchParams, apiJson:async()=>({available:false})});
(async()=>{
  Object.assign(context.state,{view:'market',mfData:snapshot,mfBoard:'industry',mfSort:'net'});
  await context.loadMarketFlow(true);
  assert.equal(context.state.mfData.is_live,false);
  assert.equal(context.state.mfData.stale,true);
  assert.equal(context.state.mfData.inflow[0].name,'A');
  context.state.mfSort='pct';
  context.apiJson=async()=>{throw Error('offline')};
  await context.loadMarketFlow(false,true);
  assert.equal(context.state.mfData.available,false);
  assert.equal(element('mfTopIn').textContent,'--');
  assert.equal(element('mfMainNet').textContent,'--');
  const timers=new Map(), pending=[];
  let timerId=0;
  Object.assign(context, {
    setTimeout(fn,ms){timers.set(++timerId,{fn,ms});return timerId;},
    clearTimeout(id){timers.delete(id);},showToast(){},renderDockList(){},
    apiJson:()=>new Promise((resolve,reject)=>pending.push({resolve,reject})),
  });
  Object.assign(context.state,{view:'hot',hotData:null,hotBoard:'em',hotLoading:false,dockTab:'signals'});
  const current={available:true,stale:false,trade_date:day,updated_at:'14:00:00',ths:[{code}],em:[],dual:[],sources:{ths_ok:true,em_ok:false}};
  const first=context.loadHotRanks();
  await context.loadHotRanks();
  assert.equal(pending.length,1,'热榜慢请求不能重复启动');
  current.source_errors={em:'东方财富数据接口不可用'};
  current.notice='同花顺行情已更新';
  pending[0].resolve(current);await first;
  assert.doesNotMatch(element('hotMetaSub').textContent,/东方财富|同花顺|接口|数据源/);
  assert.match(element('hotMetaSub').textContent,/2026-12-11.*部分榜单暂不可用/);
  assert.equal(context.state.hotBoard,'ths','当前源暂缺时应显示有数据的榜单');
  assert.equal(timers.get(context.state.hotTimer).ms,30000);
  const empty=context.loadHotRanks(true);
  pending[1].resolve({ths:[],em:[],dual:[],notice:'上游暂无榜单'});await empty;
  assert.equal(context.state.hotData.ths.length,1,'空响应不能清空已有榜单');
  assert.equal(context.state.hotData.stale,true);
  assert.equal(timers.get(context.state.hotTimer).ms,5000,'失败后自动重试');
  const offline=context.loadHotRanks();
  pending[2].reject(Error('offline'));await offline;
  assert.equal(context.state.hotData.ths.length,1);
  assert.match(element('hotMetaSub').textContent,/5秒后重试/);
  const recovery=context.loadHotRanks();
  pending[3].resolve({...current,stale:false,updated_at:'14:00:10'});await recovery;
  assert.equal(context.state.hotData.stale,false);
  assert.equal(timers.get(context.state.hotTimer).ms,30000);
  context.document.hidden=true;context.scheduleHotRefresh();
  assert.equal(timers.size,0,'隐藏页面暂停刷新');
  context.document.hidden=false;context.state.view='paper';context.scheduleHotRefresh();
  assert.equal(timers.size,0,'离开热榜后停止刷新');

  // Mini charts share one visible-only queue across all three lists.
  load('  function stopHotMiniObserver(', '  function switchView(');
  load('  function activeMiniIntradayRoot(', '  function renderHotTable(');
  let now=100000;
  context.Date=class extends Date { static now(){return now;} };
  let observer;
  context.IntersectionObserver=class {
    constructor(callback){this.callback=callback;observer=this;}
    observe(){} disconnect(){this.disconnected=true;}
  };
  const hosts=Array.from({length:26},(_,i)=>({...node(),dataset:{miniCode:`sz.${String(i+1).padStart(6,'0')}`,miniDate:day}}));
  hosts.push({...node(),dataset:{...hosts[0].dataset}});
  const radarRoot=element('radarAlertList'),hotRoot=element('hotDockList');
  radarRoot.querySelectorAll=()=>hosts;
  const other={...node(),dataset:{...hosts[1].dataset,miniDate:prior}};
  hotRoot.querySelectorAll=()=>[other];
  Object.assign(context.state,{view:'terminal',dockTab:'radar',radarView:'alerts'});
  context.state.miniIntraCache.clear();
  const requests=[];
  context.apiJson=(_url,options)=>new Promise(resolve=>requests.push({codes:JSON.parse(options.body).codes,resolve}));
  const reveal=()=>observer.callback(hosts.map(target=>({target,isIntersecting:true})));
  const respond=(request,skip)=>request.resolve({items:Object.fromEntries(request.codes.filter(c=>c!==skip).map(c=>[c,mini]))});
  context.observeHotMiniIntraday(radarRoot);reveal();
  let flight=context.flushHotMiniQueue();
  assert.equal(requests.length,1);
  assert.equal(requests[0].codes.length,12,'each batch has at most twelve unique stocks');
  assert.equal(new Set(requests[0].codes).size,12);
  await context.flushHotMiniQueue();
  assert.equal(requests.length,1,'slow response cannot overlap another mini batch');
  context.state.dockTab='hot';context.observeHotMiniIntraday(hotRoot);
  respond(requests[0],hosts[0].dataset.miniCode);await flight;
  assert.doesNotMatch(other.innerHTML,/<svg/,'another session cannot inherit a completed response');
  context.state.dockTab='radar';context.observeHotMiniIntraday(radarRoot);reveal();
  assert.match(hosts[1].innerHTML,/<svg/,'returning to a list paints the shared cache');
  flight=context.flushHotMiniQueue();
  assert.equal(requests.length,2,'unavailable first rows must not block later visible stocks');
  assert.ok(!requests[1].codes.includes(hosts[0].dataset.miniCode),'missing stock has a ten second cooldown');
  respond(requests[1]);await flight;
  flight=context.flushHotMiniQueue();respond(requests[2]);await flight;
  assert.equal(requests.length,3);
  await context.flushHotMiniQueue();assert.equal(requests.length,3,'valid cache avoids duplicate fetches');
  now+=10001;flight=context.flushHotMiniQueue();
  assert.deepEqual(requests[3].codes,[hosts[0].dataset.miniCode],'missing data is retried after cooldown');
  respond(requests[3]);await flight;
  context.document.hidden=true;context.stopHotMiniObserver();
  await context.flushHotMiniQueue();assert.equal(requests.length,4,'hidden page sends no mini requests');
  context.document.hidden=false;context.observeHotMiniIntraday(radarRoot);
  observer.callback(hosts.map((target,i)=>({target,isIntersecting:i===0})));
  now+=45001;flight=context.flushHotMiniQueue();
  assert.equal(requests.length,5);
  assert.deepEqual(requests[4].codes,[hosts[0].dataset.miniCode],'refresh only visible expired stocks');
  requests[4].resolve({items:{[hosts[0].dataset.miniCode]:{...mini,trade_date:prior}}});await flight;
  assert.doesNotMatch(hosts[0].innerHTML,/<svg/,'wrong-day response clears expired line');
  assert.match(hosts[0].ariaLabel,/暂不可用/);
  context.state.view='paper';await context.flushHotMiniQueue();
  assert.equal(requests.length,5,'unrelated views cannot fetch mini prices');
  console.log('Mini charts: visible batches, one in-flight request, shared cache, expiry, day matching and retry passed');
})().catch(err=>{console.error(err);process.exitCode=1});
console.log('Market UI missing values, partial books, hot quotes, honest layout weights and source-event radar passed');
