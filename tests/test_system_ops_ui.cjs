// Direct module test for static/system-health.js (no brittle source.indexOf slicing).
const assert = require("node:assert/strict");
const ops = require("../static/system-health.js");

const host = { innerHTML: "" };
ops.renderSystemHealth(host, {
  updated_at: "2026-12-22 10:55:00",
  db_mb: 12.34,
  table_counts: { watchlist: 5, paper_positions: 2, paper_trades: 18, daily: 50000, stock_profile: 120 },
  resident: { enabled: true },
  sources: [
    { host: "qt.gtimg.cn", status: "ok", ok_count: 10, err_count: 0, consecutive_err: 0, last_latency_ms: 35, last_error: "" },
    { host: "push2.eastmoney.com", status: "error", ok_count: 1, err_count: 3, consecutive_err: 3, last_latency_ms: null, last_error: "<img src=x onerror=alert(1)>" },
  ],
  logs: [
    { ts: "12-22 10:54:00", level: "ERROR", logger: "sync", message: "failed <script>evil()</script>" },
  ],
});

assert.ok(host.innerHTML.includes("12.34 MB"), "should display DB size");
assert.ok(host.innerHTML.includes("50,000"), "should format large row counts cleanly");
assert.ok(host.innerHTML.includes("qt.gtimg.cn"), "should render upstream source host");
assert.ok(host.innerHTML.includes("35ms"), "should render latency");
assert.ok(host.innerHTML.includes("异常"), "should render error status label");
assert.ok(host.innerHTML.includes("sys-orb-svg"), "should render holographic health ring");
assert.ok(!host.innerHTML.includes("<script>"), "must escape HTML in log messages");
assert.ok(!host.innerHTML.includes("<img src=x"), "must escape HTML in source error tooltips");
assert.ok(ops.computeHealthScore([], []) === 100, "healthy empty state scores 100");

ops.renderSystemHealth(host, null);
assert.ok(host.innerHTML.includes("暂不可用"), "should handle null payload gracefully");

console.log("System health UI module rendering, escaping and fallback checks passed");
