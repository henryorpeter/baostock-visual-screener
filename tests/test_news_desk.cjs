const assert = require("node:assert/strict");
const desk = require("../static/news-desk.js");
const nodes = Object.fromEntries(["newsLeftList", "newsRightBody", "newsLeftCount",
  "newsRightTitle", "newsLeftTitle", "view-news", "newsUpdatedStamp", "newsSubbar"].map(id => [id, {
  querySelectorAll: () => [], classList: { contains: () => false },
}]));
const tags = [21103, 21105].map(id => ({
  dataset: { flashTag: String(id) },
  addEventListener(_, fn) { this.click = fn; },
}));
nodes.newsSubbar.querySelectorAll = () => tags;
global.document = { getElementById: id => nodes[id], querySelectorAll: () => [], visibilityState: "visible" };
const requests = [];
global.fetch = url => new Promise(resolve => requests.push({ url, resolve }));
async function reply(path, title) {
  const i = requests.findIndex(r => r.url.startsWith("/api/news/" + path));
  assert.notEqual(i, -1, path);
  requests.splice(i, 1)[0].resolve({ ok: true, json: async () => ({
    available: true, items: [{ id: title, title }], updated_at: title,
  }) });
  await new Promise(setImmediate);
}
(async () => {
  desk.switchMode("topics");
  desk.switchMode("flash");
  await reply("flash", "快讯甲");
  await reply("topics", "迟到的专题");
  assert.match(nodes.newsLeftList.innerHTML, /data-flash-key="快讯甲"/);
  assert.match(nodes.newsRightBody.innerHTML, /快讯甲/);
  const poll = desk.pollLatest();
  desk.switchMode("topics");
  assert.doesNotMatch(nodes.newsRightBody.innerHTML, /快讯甲/);
  await reply("topics", "专题乙");
  await reply("flash", "迟到的快讯");
  await poll;
  assert.match(nodes.newsLeftList.innerHTML, /data-topic-id="专题乙"/);
  assert.match(nodes.newsRightBody.innerHTML, /专题乙/);
  desk.switchMode("flash");
  assert.equal(nodes.newsLeftCount.textContent, "1");
  assert.match(nodes.newsRightBody.innerHTML, /快讯甲/);
  assert.match(nodes.newsUpdatedStamp.textContent, /快讯甲/);
  tags[1].click();
  tags[0].click();
  await reply("flash?tag_id=21103", "最新A股");
  await reply("flash?tag_id=21105", "迟到的港股");
  assert.match(nodes.newsLeftList.innerHTML, /最新A股/);
  assert.match(nodes.newsRightBody.innerHTML, /最新A股/);
  assert.equal(requests.length, 0);
})().catch(err => { console.error(err); process.exitCode = 1; });
