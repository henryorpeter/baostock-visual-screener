// Run: node tests/test_access.cjs; no browser, network, or real credentials.
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../static/access.js"), "utf8");
function client(fetch) {
  const redirects = [], window = { fetch };
  const location = { href: "https://market.example/#hot", origin: "https://market.example", hash: "#hot", replace: url => redirects.push(url) };
  vm.runInNewContext(source, { window, location, URL, Request });
  return { fetch: window.fetch, redirects };
}
(async () => {
  const input = new Request("https://market.example/api/search?q=test");
  const options = { signal: new AbortController().signal };
  for (const status of [200, 403, 429, 500]) {
    const response = { status };
    const app = client(async (url, init) => { assert.equal(url, input); assert.equal(init, options); return response; });
    assert.equal(await app.fetch(input, options), response);
    assert.deepEqual(app.redirects, []);
  }
  for (const error of [new Error("offline"), new DOMException("cancelled", "AbortError")]) {
    const app = client(async () => { throw error; });
    await assert.rejects(app.fetch("/api/search"), actual => actual === error);
    assert.deepEqual(app.redirects, []);
  }
  for (const input of ["https://external.example/api/data", "/static/missing.css", "/api/access/login", new URL("/login", "https://market.example")]) {
    const app = client(async () => ({ status: 401 }));
    assert.equal((await app.fetch(input)).status, 401);
    assert.deepEqual(app.redirects, []);
  }
  let calls = 0;
  const app = client(async () => { calls++; return { status: 401 }; });
  const pending = [app.fetch("/api/radar/status?since=0"), app.fetch("/api/review/live")];
  for (const request of pending) await assert.rejects(request, /登录已过期/);
  assert.deepEqual(app.redirects, ["/login#hot"], "concurrent unauthorized responses redirect only once");
  const sent = calls;
  for (const url of ["/api/radar/status?since=0", "/api/screen/stream", "/api/export", "/api/review/hot", "/api/search"]) {
    await assert.rejects(app.fetch(url), /登录已过期/);
  }
  assert.equal(calls, sent, "pollers and manual actions cannot keep sending unauthorized requests");
  const html = fs.readFileSync(path.join(__dirname, "../static/index.html"), "utf8");
  for (const script of ["app.js", "review-toolbox.js", "market-live.js"]) {
    assert(html.indexOf('/static/access.js?') < html.indexOf(`/static/${script}?`), "session handling must load before every API client");
  }
  assert(!fs.readFileSync(path.join(__dirname, "../static/login.html"), "utf8").includes("/static/access.js"), "wrong passwords must remain normal login errors");
  console.log("Session expiry redirects once, blocks retries, and preserves responses, requests and login errors");
})().catch(error => { console.error(error); process.exitCode = 1; });
