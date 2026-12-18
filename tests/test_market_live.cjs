// Run: node tests/test_market_live.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/market-live.js'), 'utf8');
const elements = new Map(), timers = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id, { value: '', textContent: '', innerHTML: '', disabled: false,
    setAttribute() {}, removeAttribute() {}, classList: { contains: () => false } });
  return elements.get(id);
};
const context = vm.createContext({ console, URLSearchParams, AbortController, Intl, Date,
  document: { hidden: false, getElementById: element },
  window: { history: { state: { krNavigation: { view: 'live' } }, replaceState(value) { this.state = value; } } },
  setTimeout(fn) { const id = timers.size + 1; timers.set(id, fn); return id; },
  clearTimeout(id) { timers.delete(id); },
});
vm.runInContext(source.slice(source.indexOf('  const $ ='), source.indexOf('  function init()')) +
  '\nthis.state = state; this.renderPage = renderLive; this.rendered = []; renderLive = () => rendered.push(state.data);', context);
const snapshots = [{snapshot_time:'14:12'}, {snapshot_time:'09:31'}, {snapshot_time:'13:34'}];
assert.equal(context.liveSnapshot(snapshots, '13:35').snapshot_time, '13:34');
assert.equal(context.liveSnapshot(snapshots, '09:30'), null);
assert.equal(context.liveSnapshot([{snapshot_time:'14:99'}], '15:00'), null);
assert.equal(context.liveSnapshot(null, '14:12'), null);
const data = day => ({ data: {trade_date:day, intraday_points:[{minute_time:'15:00:00', index_value:3622.140001, leading_index_value:null}], live_items:[]}, fetched_at:day+'T15:01:00+08:00' });
// Layout changes must preserve time ordering, escaping and exact values.
{
  let mobile = true, openRecords = [];
  context.window.matchMedia = () => ({matches:mobile});
  context.document.querySelectorAll = () => openRecords;
  const records = [
    {published_at:'2026-12-10T09:37:00+08:00',comment:'早盘记录',related_stocks:[]},
    {published_at:'2026-12-10T14:30:00+08:00',comment:'尾盘 <script>不执行</script>',related_stocks:[{code:'002361',name:'示例',change_percent:null}]},
  ];
  context.state.data = {trade_date:'2026-12-10',previous_close:3622.140001,intraday_points:[],live_items:records};
  context.renderPage();
  let html = element('marketLiveContent').innerHTML;
  assert(html.indexOf('<section') < html.indexOf('<aside'), 'mobile reading order puts the chart before records');
  assert(html.indexOf('14:30:00') < html.indexOf('09:37:00'), 'records show latest first');
  assert(!/<details[^>]* open/.test(html), 'mobile records initially show summaries');
  assert(!html.includes('<script>'), 'record comments remain escaped');
  assert(html.includes('3622.14') && html.includes('示例') && html.includes('--'));
  assert.equal(records[0].comment,'早盘记录','sorting cannot mutate the payload');
  assert.match(element('marketLiveChart').innerHTML,/暂无分时/);
  context.state.data = {...context.state.data,phase:'auction',auction_quote:{quote_time:'09:25:01',quote:{close:3650.123456}}};
  context.renderPage();
  assert.match(element('marketLiveContent').innerHTML,/集合竞价/);
  assert.match(element('marketLiveContent').innerHTML,/3650\.12/);
  assert.match(element('marketLiveContent').innerHTML,/09:25:01/);
  assert.match(element('marketLiveContent').innerHTML,/早盘记录/,'分时未开始时也要保留直播记录');
  assert.match(element('marketLiveChart').innerHTML,/集合竞价中.*自动显示分时/);
  assert.doesNotMatch(element('marketLiveChart').innerHTML,/review-error/);
  delete context.state.data.phase;
  openRecords = [{dataset:{record:JSON.stringify([records[1].published_at,records[1].comment])}}];
  context.renderPage();
  assert.equal((element('marketLiveContent').innerHTML.match(/<details[^>]* open/g)||[]).length,1,'refresh preserves an expanded record');
  mobile = false; context.renderPage();
  assert.equal((element('marketLiveContent').innerHTML.match(/<details[^>]* open/g)||[]).length,2,'desktop initially retains full records');
  context.document.querySelectorAll = () => [];
}
{
  const mobile = {matches:true}, host = {style:{},clientWidth:320,after(){this.card='below';},append(){this.card='inside';}};
  const nodes = {}, chart = {panes:()=>[{getHeight:()=>1000},{setHeight:value=>{chart.volume=value;}}],priceScale:()=>({applyOptions:value=>{chart.scale=value;}})};
  const annotations = [{i:0,button:{style:{},offsetHeight:1000}}];
  const layout = vm.createContext({mobile,host,nodes,chart,tooltip:{},annotations,positionNodes(){},cancelAnimationFrame(){},requestAnimationFrame:()=>1});
  vm.runInContext(source.slice(source.indexOf('    let nodeFrame;'),source.indexOf('    chart.timeScale().subscribeVisibleLogicalRangeChange(positionNodes);'))+'\nthis.layoutNodes=layoutNodes;',layout);
  layout.layoutNodes();
  assert.equal(nodes.hidden,true,'mobile chart hides long annotations');
  assert.equal(host.style.minHeight,'0','long news cannot inflate the mobile chart');
  assert.equal(host.card,'below','point details belong below the mobile chart');
  assert.equal(chart.volume,64);
  mobile.matches=false;layout.layoutNodes();
  assert.equal(nodes.hidden,false);
  assert.equal(host.card,'inside');
  assert.equal(chart.volume,90);
  assert(parseFloat(host.style.minHeight)>1000,'desktop leaves room for full annotations');
}
const pending = [];
{
  let click, shown, focused;
  const selection = vm.createContext({chart:{subscribeClick:fn=>{click=fn;}},events:new Map([[123,[0]]]),
    showPoint:time=>{shown=time;},focusEvent:time=>{focused=time;}});
  vm.runInContext(source.slice(source.indexOf('    chart.subscribeClick(param => {'),source.indexOf('    document.querySelectorAll(".review-live-item")')),selection);
  click({time:124,hoveredObjectId:'123'});
  assert.equal(shown,123,'tapping a marker selects its exact event time');
  assert.equal(focused,123);
  click({time:124});assert.equal(shown,124,'ordinary points retain their own timestamp');
}
context.fetch = (url, options) => new Promise(resolve => pending.push({url, signal:options.signal, resolve:value=>resolve({ok:true,json:async()=>value})}));
(async () => {
  context.state.active = true;
  context.state.date = '2026-12-09';
  const old = context.loadLive();
  context.state.date = '2026-12-10';
  const current = context.loadLive();
  assert(pending[0].signal.aborted, 'date change cancels the earlier request');
  pending[1].resolve(data('2026-12-10')); await current;
  pending[0].resolve(data('2026-12-09')); await old;
  assert.equal(context.rendered.length, 1, 'late response cannot replace the selected date');
  assert.equal(context.rendered[0].trade_date, '2026-12-10');
  assert.equal(context.rendered[0].intraday_points[0].index_value, 3622.140001);
  assert.equal(context.rendered[0].intraday_points[0].leading_index_value, null);
  assert.equal(timers.size, 0, 'historical dates do not poll');
  const mismatch = context.loadLive(); pending[2].resolve(data('2026-12-09')); await mismatch;
  assert.match(element('marketLiveContent').innerHTML, /未通过核验/);
  assert.equal(context.state.data, null, 'wrong-day data is not displayed');
  context.state.date = '';
  const latest = context.loadLive(); pending[3].resolve(data('2026-12-10')); await latest;
  assert.equal(timers.size, 1, 'latest mode schedules one serial refresh');
  const leaving = context.loadLive(); context.state.active = false; context.stop();
  pending[4].resolve(data('2026-12-10')); await leaving;
  assert.equal(timers.size, 0, 'leaving the page cancels polling');
  assert.equal(context.rendered.length, 2, 'leaving the page rejects pending results');
  assert.equal(context.window.history.state.krNavigation.view, 'live');
  console.log('Market broadcast: snapshot cutoff, dates, precision, races and polling passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
