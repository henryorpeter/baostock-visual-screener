// Run: node tests/test_auction_loading.cjs
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8');
const elements=new Map();
const get=id=>{
  if(!elements.has(id)) {
    const classes=new Set();
    elements.set(id,{value:'',textContent:'',innerHTML:'',disabled:false,classList:{
      add(name){classes.add(name);},remove(name){classes.delete(name);},contains(name){return classes.has(name);},
      toggle(name,force=!classes.has(name)){force?classes.add(name):classes.delete(name);}
    }});
  }
  return elements.get(id);
};
const context=vm.createContext({console,URLSearchParams,AbortController,document:{getElementById:get},localStorage:{getItem(){return null;}}});
const load=(start,end)=>vm.runInContext(source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start))),context);
load('  const $ =','  const PREFS_KEY');
load('  function escHtml(','  function safeHexColor(');
load('  async function loadCallAuction(','  // ==================== HOT STOCK RANKINGS VIEW');
vm.runInContext('this.state=state;',context);
context.showToast=()=>{};
const requests=[];
context.apiJson=(url,options)=>new Promise((resolve,reject)=>requests.push({url,options,resolve,reject}));
const stale=()=>{
  context.state.aucData={items:[{code:'old'}]};
  for(const id of ['aucSummaryStrip','aucSectors','aucStatsWrap','aucNotice'])get(id).classList.remove('hidden');
  get('aucNotice').textContent='旧榜说明';
};
(async()=>{
  stale();
  const first=context.loadCallAuction(true);
  assert.equal(requests.length,1);
  const query=new URL(requests[0].url,'http://localhost').searchParams;
  assert.equal(query.has('min_amt'),false,'竞价金额由后端自动筛选');
  assert.equal(query.has('min_ratio'),false,'昨额占比由后端自动筛选');
  assert.equal(get('btnAucScan').disabled,true);
  assert.match(get('aucTableBody').innerHTML,/正在扫描/);
  assert.equal(context.state.aucData,null,'新扫描不能保留旧榜作为当前数据');
  for(const id of ['aucSummaryStrip','aucSectors','aucStatsWrap','aucNotice'])assert(get(id).classList.contains('hidden'),`${id}不能冒充本次扫描`);
  await context.loadCallAuction(false);
  assert.equal(requests.length,1,'离页重进时相同筛选复用未完成的扫描');
  context.state.aucExcludeGem=true;
  const second=context.loadCallAuction(false);
  assert.equal(requests.length,2);
  assert.equal(requests[0].options.signal.aborted,true,'筛选改变必须中止旧传输');
  requests[0].resolve({notice:'过期响应',items:[]});
  await first;
  assert.equal(context.state.aucData,null,'即使已中止请求仍返回，旧响应也不能覆盖新筛选');
  assert.equal(get('btnAucScan').disabled,true,'旧请求结束不能解锁新扫描按钮');
  requests[1].resolve({source_missing:true,auction_candidates:10,auction_verified:7,auction_missing:3,notice:'',items:[]});
  await second;
  assert.equal(get('btnAucScan').disabled,false);
  assert.equal(context.state.aucController,null);
  assert.match(get('aucNotice').textContent,/7\/10.*缺失 3/,'展示后端核验覆盖及缺失数量');
  assert.match(get('aucNotice').textContent,/结果不完整/);
  assert.match(get('aucTableBody').innerHTML,/暂无可用的竞价数据/,'source_missing无notice时不能空白');
  context.state.aucData={items:[]};
  context.renderCallAuction();
  assert.match(get('aucTableBody').innerHTML,/自动筛选暂无符合条件/);
  assert.doesNotMatch(get('aucTableBody').innerHTML,/放宽|昨额占比/,'不再要求小白手动调整门槛');
  stale();
  const failure=context.loadCallAuction(true);
  requests[2].reject(new Error('<网络失败>'));
  await failure;
  assert.equal(context.state.aucData,null);
  assert.equal(get('btnAucScan').disabled,false);
  assert.match(get('aucTableBody').innerHTML,/&lt;网络失败&gt;/);
  for(const id of ['aucSummaryStrip','aucSectors','aucStatsWrap','aucNotice'])assert(get(id).classList.contains('hidden'));
  context.state.aucData={items:[{code:'a',name:'A',open_pct:2,auc_amt_wan:1000},{code:'b',name:'B',open_pct:null,auc_amt_wan:null}]};
  context.renderCallAuction();
  assert.match(get('aucSummaryStrip').innerHTML,/平均高开 \(1\/2\).*\+2\.00%/s,'missing open returns must not dilute the average with zero');
  assert.match(get('aucSummaryStrip').innerHTML,/合计竞价额.*未核验/s,'an incomplete amount sum must not be presented as a complete total');
  assert.match(get('aucTableBody').innerHTML,/未核验/,'a missing auction amount must not show0万');
  assert.doesNotMatch(get('aucSummaryStrip').innerHTML,/0板/,'unknown limits cannot be counted as failures');
  context.state.aucShowStats=true;
  context.state.aucStats=[{pattern:'弱转强',n:6,close_samples:4,limit_samples:2,limit_hits:1,limit_rate:50},
    {pattern:'高开强攻',n:3,close_samples:0,limit_samples:0,limit_hits:0,limit_rate:null,open_win:null}];
  context.renderCallAuction();
  const ledger=get('aucStatsWrap').innerHTML;
  assert.match(ledger,/4 \/ 6.*50\.0% \(1\/2\)/s);
  assert.match(ledger,/0 \/ 3.*>--<\/td>\s*<\/tr>/s);
  console.log('Auction pending deduplication, request races, coverage, missing-source fallback and stale-state checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
