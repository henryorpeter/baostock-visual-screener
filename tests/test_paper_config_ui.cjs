// Run: node tests/test_paper_config_ui.cjs; POST is mocked, no account/config changes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8');
const elements=new Map(),payloads=[],toasts=[];
const html=fs.readFileSync(path.join(__dirname,'../static/index.html'),'utf8');
const advanced=html.slice(html.indexOf('id="ptAdvGuardDetails"'),html.indexOf('</details>',html.indexOf('id="ptAdvGuardDetails"')));
const element=id=>{
 if(!elements.has(id))elements.set(id,{id,value:'',valid:true,contains(input){return advanced.includes('id="'+input.id+'"');},reportValidity(){return this.valid;},focus(){},addEventListener(_,fn){this.click=fn;}});
 return elements.get(id);
};
const state={paperSelectedStrats:new Set(['趋势策略']),paperActionBusy:false};
const context=vm.createContext({state,$:element,finiteNumber:v=>v==null||String(v).trim()===''||!Number.isFinite(Number(v))?null:Number(v),
 setPtLoading(value){state.paperActionBusy=value;},showToast(message){toasts.push(message);},
 apiJson:async(url,opts)=>{assert.equal(url,'/api/paper/config');payloads.push(JSON.parse(opts.body));return {};},
});
const start=source.indexOf('    $("btnPtDrawdown")?.addEventListener(');
vm.runInContext(source.slice(start,source.indexOf('    $("btnPtTestNotify")?.addEventListener(',start)),context);
for(const [id,value] of Object.entries({ptInitialCash:100000,ptMaxPos:5,ptMaxPosPct:20,ptStopLoss:5,ptTrailAct:8,ptTrailDrop:2.5,ptMaxHold:0,ptMinAmt:0}))element(id).value=String(value);
for(const [,id,value] of advanced.matchAll(/<input type="number" id="(pt\w+)"[^>]*value="([^"]+)"/g))element(id).value=value;
(async()=>{
 await element('btnPtSaveCfg').click();
 assert.equal(payloads[0].max_hold_days,0,'0 means no holding-day limit and must not become15');
 assert.equal(payloads[0].min_amount_yi,0,'valid zero liquidity threshold must not become1');
 assert.equal(state.paperActionBusy,false);
 assert.equal(payloads[0].confirm_rounds,1);
 element('ptMaxPosPct').value='100';element('ptWeekDd').value='0';element('ptRiskPerTrade').value='0.5';
 element('btnPtDrawdown').click();
 assert.equal(payloads.length,1,'preview must never save');
 assert.equal(element('ptMaxPosPct').value,'25');assert.equal(element('ptWeekDd').value,'3');
 assert.equal(element('ptRiskPerTrade').value,'0.5','preserve a stricter budget');
 assert.equal(element('ptAtrSizing').checked,true);assert.equal(element('ptConfirmRounds').value,'2');
 element('btnPtPresetGuards').click({preventDefault(){},stopPropagation(){}});
 for(const [,id,min,step] of advanced.matchAll(/<input type="number" id="(pt\w+)" min="([^"]+)"[^>]*step="([^"]+)"/g)){
   const steps=(Number(element(id).value)-Number(min))/Number(step);
   assert.ok(Math.abs(steps-Math.round(steps))<1e-8,id+' preset step mismatch');
 }
 element('ptConfirmRounds').valid=false;await element('btnPtSaveCfg').click();
 assert.equal(element('ptAdvGuardDetails').open,true);assert.equal(payloads.length,1);
 element('ptConfirmRounds').valid=true;
 element('ptStopLoss').valid=false;await element('btnPtSaveCfg').click();assert.equal(payloads.length,1,'native range/step failures must block save');
 element('ptStopLoss').valid=true;
 for(const value of ['', 'NaN','Infinity']){element('ptMaxHold').value=value;await element('btnPtSaveCfg').click();assert.equal(payloads.length,1,'blank and nonfinite numbers must not silently become defaults');}
 assert.match(toasts.at(-1),/有效的交易参数/);
 console.log('paper settings: valid zeros preserved; blank, range and nonfinite numeric inputs rejected before mocked POST');
})().catch(e=>{console.error(e);process.exitCode=1;});
