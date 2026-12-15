// Run: node tests/test_software_update_ui.cjs. All network calls are mocked.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, { textContent: '', checked: false, disabled: false,
    classList: { toggle(name, value) { this[name] = value; } },
    removeAttribute(name) { delete this[name]; }, dataset: {},
    addEventListener(event, callback) { this[event] = callback; } });
  return elements.get(id);
}
let respond, calls = 0;
const context = vm.createContext({ URL, Date, Number, document: { hidden: false }, $: element,
  showToast() {}, apiJson: (...args) => { calls++; return respond(...args); } });
vm.runInContext(source.slice(source.indexOf('  let softwareUpdateBusy'), source.indexOf('  function formatLastSyncSummary')), context);
const render = data => context.renderSoftwareUpdate({ current_version: '2.1.0', auto_check: true, ...data });
(async () => {
  render({ status: 'available', latest_version: '2.2.0', notes: '<script>untrusted</script>',
    release_url: 'https://github.com/henryorpeter/baostock-visual-screener/releases/tag/v2.2.0',
    download_url: 'https://evil.example/installer.exe' });
  assert.equal(element('softwareDownload').href, undefined);
  assert.equal(element('softwareNotes').textContent, '<script>untrusted</script>');
  assert.equal(context.officialUpdateUrl('https://github.com.evil.example/henryorpeter/baostock-visual-screener/releases'), '');
  assert.equal(context.officialUpdateUrl('javascript:alert(1)'), '');
  assert.equal(context.officialUpdateUrl('https://github.com/henryorpeter/baostock-visual-screener/releases-evil'), '');
  let finish;
  respond = () => new Promise(resolve => { finish = resolve; });
  const pending = context.checkSoftwareUpdate();
  await context.checkSoftwareUpdate();
  assert.equal(calls, 1, 'double click must not issue a duplicate request');
  assert.equal(element('btnCheckUpdate').disabled, true);
  finish({ current_version: '2.1.0', status: 'current', auto_check: false });
  await pending;
  assert.equal(element('btnCheckUpdate').disabled, false);
  assert.equal(element('softwareUpdateStatus').textContent, '当前已是最新正式版本');
  respond = async () => { throw Error('网络失败'); };
  await context.checkSoftwareUpdate();
  assert.equal(element('softwareUpdateStatus').textContent, '网络失败');
  assert.equal(element('softwareDownload').href, undefined);
  calls = 0;
  respond = async () => ({ current_version: '2.1.0', status: 'unchecked', auto_check: false });
  await context.initSoftwareUpdates();
  assert.equal(calls, 1, 'disabled automatic checks must not contact release checker');
  assert.equal(element('softwareAutoCheck').checked, false);
  element('softwareAutoCheck').checked = true;
  respond = async () => { throw Error('保存失败'); };
  await element('softwareAutoCheck').change();
  assert.equal(element('softwareAutoCheck').checked, false, 'failed save restores the previous switch');
  assert.equal(element('softwareAutoCheck').disabled, false);
  calls = 0;
  respond = async () => { throw Error('服务返回格式错误 (404)'); };
  await context.initSoftwareUpdates();
  assert.equal(element('softwareAutoCheck').disabled, true, 'old backend must keep the switch disabled');
  assert.equal(element('btnCheckUpdate').disabled, true);
  await element('softwareAutoCheck').change();
  assert.equal(calls, 1, 'unsupported backend must not receive configuration requests');
  console.log('Software updates: safe links/text, duplicate clicks, errors, auto-check preference and save rollback passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
