// Run: node tests/test_leaders_ui.cjs; no server, broker or account writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const elements = new Map(), timers = new Map();
let nextTimer = 0, requests = 0, response;
const element = id => {
  if (!elements.has(id)) elements.set(id, {textContent:'', innerHTML:'', attrs:{}, classList:{add(){},remove(){}}, setAttribute(k,v){this.attrs[k]=v;}});
  return elements.get(id);
};
const state = {view:'leaders', leadersReqSeq:0, leadersPollGen:0, leadersSector:'', watchlistCodes:new Set()};
const finiteNumber = v => v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v);
const context = vm.createContext({state, $:element, document:{hidden:false},
  finiteNumber, escHtml:v=>String(v ?? ''), shortCode:v=>v, pctClass:()=>'',
  fmtNum:(v,d=2)=>finiteNumber(v) === null ? '--' : Number(v).toFixed(d), fmtPct:v=>finiteNumber(v) === null ? '--' : Number(v).toFixed(2)+'%',
  setTimeout(fn){timers.set(++nextTimer,fn);return nextTimer;}, clearTimeout(id){timers.delete(id);},
  apiJson:async()=>{requests++;if(response instanceof Error)throw response;return response;}, showToast(){},
});
const start = source.indexOf('  function stopLeadersPolling()');
vm.runInContext(source.slice(source.indexOf('  function escHtml('), source.indexOf('  function safeHexColor(')),context);
vm.runInContext(source.slice(start, source.indexOf('  document.addEventListener("DOMContentLoaded",', start)),context);
const row = {code:'sz.000001',name:'测试股票',sector:'行业A',role:'换手高度候选',lbc:1,max_lbc:7,current_lbc:0,board_label:'最高7板',price:19.99,pctChg:9.99,live_price:null,live_pct:null,quote_status:'date_mismatch',quote_asof:'2026-12-08 15:00:00',last_zt_date:'2026-12-09',zt_days:1,amt_yi:1.11,seal_yi:0.22,peak_amt_yi:23.45,peak_seal_yi:6.78};
const data = {requested_days:5,days:1,trade_date:'2026-12-09',date_range:'2026-12-09',source:'东方财富涨停池',classification:'行业涨停聚类（非题材归因）',sample_dates:['2026-12-09'],missing_dates:['2026-12-10'],complete:false,notice:'上游日期缺失',items:[row],core_leaders:[row],sectors:[{sector:'行业A',count:1,active_days:1,is_mainline:false}],total_zt:200,today_zt:0,latest_day_zt:1,max_lbc:7,current_max_lbc:4,multi_board_cnt:1,leader_map:{[row.code]:{role:row.role}}};
(async()=>{
  state.leadersData=data;context.renderLeaders();
  assert.match(element('leadersTableHead').innerHTML,/核验报价/,'partial multi-day data must retain the requested multi-day view');
  assert.doesNotMatch(element('leadersTableBody').innerHTML,/19\.99|9\.99%/,'historical values must not fill a missing current quote');
  assert.match(element('leadersTableBody').innerHTML,/报价日期不符/);
  assert.match(element('leadersTableBody').innerHTML,/23\.45亿.*6\.78亿/s,'peak columns must use peak fields, not the last pool-day values');
  assert.doesNotMatch(element('leadersTableBody').innerHTML,/1\.11亿/);
  assert.match(element('leadersNotice').textContent,/上游日期缺失.*样本不完整.*2026-12-10/);
  assert.match(element('leadersMeta').textContent,/东方财富涨停池.*非题材归因.*2026-12-09/);
  assert.match(element('leadersSectors').innerHTML,/展示 1 \/ 200只/);
  assert.doesNotMatch(element('leadersKpi').innerHTML,/测试股票/,'a candidate name must not inherit another stock highest board count');
  assert.match(element('leadersKpi').innerHTML,/依据不足/,'a non-mainline sector must not be declared strongest mainline');
  assert.match(element('leadersKpi').innerHTML,/最新样本日最高连板.*4 连板.*历史样本最高记录.*7 连板/s);
  data.theme_source='同花顺涨停原因';data.theme_complete=false;data.theme_notice='题材日期缺失';
  data.themes=[{theme:'测试题材',count:2,verified_count:2,active_days:1,sample_days:5,is_mainline:true},{theme:'过往题材',count:0,is_mainline:true}];
  data.theme_leaders=[{code:'sz.000002',name:'题材候选',theme:'测试题材',role:'题材领涨候选',current_lbc:2,same_theme_sealed:2,later_sealed_count:1,reason:'<img src=x onerror=evil()>',first_seal:'09:31:00',quote_asof:'2026-12-11 15:00:00'}];
  row.theme_reason='<script>bad</script>';row.theme_source_date='2026-12-09';
  context.renderLeaders();
  assert.match(element('leadersThemes').innerHTML,/题材日期缺失.*来源观点/s);
  assert.doesNotMatch(element('leadersThemes').innerHTML,/题材领涨候选|过往题材|主线观察/,'incomplete source cannot promote a theme candidate, nor display past-only themes as current');
  assert.match(element('leadersTableBody').innerHTML,/同花顺涨停原因 · 2026-12-09：&lt;script&gt;/);
  data.complete=true;data.theme_complete=true;context.renderLeaders();
  assert.match(element('leadersThemes').innerHTML,/题材领涨候选.*测试题材.*同题材封板 2只.*此后封板 1只/s);
  assert.doesNotMatch(element('leadersThemes').innerHTML,/<img/,'theme source text must be escaped');
  assert.match(element('leadersThemes').innerHTML,/时间先后不等于因果带动/);
  data.complete=false;
  state.leadersMulti=true;context.renderLeaders();
  assert.match(element('leadersTableBody').innerHTML,/测试股票/,'historical filter must retain a previous seven-board stock even if its last pool-day lbc was one');
  assert.match(element('leadersTableBody').innerHTML,/lbc-high/);
  state.leadersMulti=false;
  response=data;state.leadersSector='已消失行业';await context.loadLeaders();
  assert.equal(state.leadersSector,'');
  response=new Error('数据超时');await context.loadLeaders(false,true);
  assert.match(element('leadersNotice').textContent,/刷新失败.*当前结果未更新/);
  assert.doesNotMatch(element('leadersThemes').innerHTML,/题材领涨候选/,'failed refresh must pause theme candidates');
  assert.equal(element('leadersNotice').attrs.role,'alert');
  assert.deepEqual(Object.keys(state.leaderMap),[],'failed refresh must clear cross-page leader badges');
  response=data;context.startLeadersPolling();const first=timers.get(state.leadersTimer),before=requests;
  await first();assert.equal(requests,before+1);assert(timers.has(state.leadersTimer));
  const stale=timers.get(state.leadersTimer);context.stopLeadersPolling();await stale();assert.equal(requests,before+1,'cancelled poll must not send another request');
  context.document.hidden=true;context.startLeadersPolling();assert.equal(state.leadersTimer,null);
  console.log('leaders UI: verified quotes, incomplete dates, candidate semantics, stale errors and visible-only polling passed');
})().catch(e=>{console.error(e);process.exitCode=1;});
