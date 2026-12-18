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
  context.state.radar.enabled=true;context.state.radar.alerts_revision='rev-a';
  context.apiJson=async url=>{
    assert.equal(url,'/api/radar/status?since=7&revision=rev-a','a reset or restart must invalidate deltas from the previous alert list');
    return {incremental:false,alerts:[]};
  };
  await context.refreshRadarStatus();
  for (const incremental of [true, false]) {
    let beeps = 0, renders = 0;
    const elements = new Map();
    const radarState = {radar:{alerts:[{id:7}]},radarInit:true,radarLastAlertId:7,
      radarSound:true,view:'terminal',dockTab:'radar'};
    const quiet = vm.createContext({state:radarState,
      $:id=>{if(!elements.has(id))elements.set(id,{classList:{toggle(){}}});return elements.get(id);},
      showToast(){assert.fail('automatic radar alerts must not cover the page');},
      playRadarBeep(){beeps++;}, groupRadarAlerts:alerts=>alerts,
      startRadarPolling(){},stopRadarPolling(){},renderRadarPanel(){renders++;},
    });
    vm.runInContext(source.slice(source.indexOf('  function applyRadarState('),source.indexOf('  async function loadRadarStats(')),quiet);
    quiet.applyRadarState({enabled:true,incremental,max_id:8,alerts:[{id:8,name:'测试股',tag:'放量'}]});
    assert.equal(radarState.radarLastAlertId,8);
    assert.equal(radarState.radar.alerts[0].id,8);
    assert.equal(elements.get('badgeRadar').textContent,incremental?'2':'1');
    assert.equal(renders,1); assert.equal(beeps,1);
  }
  console.log('Radar 500ms delta polling, single timer, slow-response backpressure and visibility checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
