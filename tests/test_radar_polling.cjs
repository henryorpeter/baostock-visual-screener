// Run: node tests/test_radar_polling.cjs; no browser, network, or settings writes.
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/app.js'), 'utf8');
const timers = new Map();
let nextId = 0, calls = 0, release, applied = 0;
const context = vm.createContext({document:{hidden:false},
  setInterval(fn,ms){timers.set(++nextId,{fn,ms});return nextId;},
  clearInterval(id){timers.delete(id);},
});
vm.runInContext('const state={radar:{enabled:true},radarInit:true,radarLastAlertId:7,radarReqSeq:0}; this.state=state;',context);
vm.runInContext(source.slice(source.indexOf('  function stopRadarPolling('), source.indexOf('  function applyRadarState(')),context);
context.applyRadarState = () => {applied++;};
context.apiJson = async url => {
  assert.equal(url,'/api/radar/status?since=7','polling reads memory deltas and cannot trigger market scans');
  calls++;
  return new Promise(resolve => {release=resolve;});
};
(async()=>{
  context.startRadarPolling(); context.startRadarPolling();
  assert.equal(timers.size,1);
  const timer=[...timers.values()][0];
  assert.equal(timer.ms,500);
  timer.fn(); timer.fn(); timer.fn();
  assert.equal(calls,1,'slow responses must not overlap or create a request backlog');
  assert.equal(context.state.radarReqSeq,0,'status polling must not invalidate a pending settings response');
  release({}); await new Promise(resolve=>setImmediate(resolve));
  assert.equal(context.state.radarInFlight,false);
  assert.equal(applied,1);
  timer.fn(); context.state.radarReqSeq++;
  release({}); await new Promise(resolve=>setImmediate(resolve));
  assert.equal(applied,1,'an old status response cannot overwrite newly changed settings');
  context.document.hidden=true; timer.fn(); assert.equal(calls,2);
  context.document.hidden=false; context.state.radar.enabled=false; timer.fn(); assert.equal(calls,2);
  context.stopRadarPolling(); assert.equal(timers.size,0);
  console.log('Radar 500ms delta polling, single timer, slow-response backpressure and visibility checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
