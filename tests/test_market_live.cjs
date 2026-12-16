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
  '\nthis.state = state; this.rendered = []; renderLive = () => rendered.push(state.data);', context);
const snapshots = [{snapshot_time:'14:12'}, {snapshot_time:'09:31'}, {snapshot_time:'13:34'}];
assert.equal(context.liveSnapshot(snapshots, '13:35').snapshot_time, '13:34');
assert.equal(context.liveSnapshot(snapshots, '09:30'), null);
assert.equal(context.liveSnapshot([{snapshot_time:'14:99'}], '15:00'), null);
assert.equal(context.liveSnapshot(null, '14:12'), null);
const data = day => ({ data: {trade_date:day, intraday_points:[{minute_time:'15:00:00', index_value:3622.140001, leading_index_value:null}], live_items:[]}, fetched_at:day+'T15:01:00+08:00' });
const pending = [];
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
