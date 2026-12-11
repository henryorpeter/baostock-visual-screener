// Run: node tests/test_paper_config_ui.cjs; POST is mocked, no account/config changes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8');
const elements=new Map(),payloads=[],toasts=[];
const element=id=>{
 if(!elements.has(id))elements.set(id,{value:'',valid:true,reportValidity(){return this.valid;},focus(){},addEventListener(_,fn){this.click=fn;}});
 return elements.get(id);
};
const state={paperSelectedStrats:new Set(['趋势策略']),paperActionBusy:false};
const context=vm.createContext({state,$:element,finiteNumber:v=>v==null||String(v).trim()===''||!Number.isFinite(Number(v))?null:Number(v),
 setPtLoading(value){state.paperActionBusy=value;},showToast(message){toasts.push(message);},
 apiJson:async(url,opts)=>{assert.equal(url,'/api/paper/config');payloads.push(JSON.parse(opts.body));return {};},
});
const start=source.indexOf('    $("btnPtSaveCfg")?.addEventListener(');
vm.runInContext(source.slice(start,source.indexOf('    $("btnPtTestNotify")?.addEventListener(',start)),context);
for(const [id,value] of Object.entries({ptInitialCash:100000,ptMaxPos:5,ptMaxPosPct:20,ptStopLoss:5,ptTrailAct:8,ptTrailDrop:2.5,ptMaxHold:0,ptMinAmt:0}))element(id).value=String(value);
(async()=>{
 await element('btnPtSaveCfg').click();
 assert.equal(payloads[0].max_hold_days,0,'0 means no holding-day limit and must not become15');
 assert.equal(payloads[0].min_amount_yi,0,'valid zero liquidity threshold must not become1');
 assert.equal(state.paperActionBusy,false);
 element('ptStopLoss').valid=false;await element('btnPtSaveCfg').click();assert.equal(payloads.length,1,'native range/step failures must block save');
 element('ptStopLoss').valid=true;
 for(const value of ['', 'NaN','Infinity']){element('ptMaxHold').value=value;await element('btnPtSaveCfg').click();assert.equal(payloads.length,1,'blank and nonfinite numbers must not silently become defaults');}
 assert.match(toasts.at(-1),/有效的交易参数/);
 console.log('paper settings: valid zeros preserved; blank, range and nonfinite numeric inputs rejected before mocked POST');
})().catch(e=>{console.error(e);process.exitCode=1;});
