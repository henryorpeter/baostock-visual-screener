// Direct module test for static/board-desk.js (no brittle source.indexOf slicing).
const assert = require("node:assert/strict");
const desk = require("../static/board-desk.js");

const host = { innerHTML: "" };
desk.renderSubDesk(host, "board", { tab: "positions", settingsOpen: true, selectedStrats: new Set() }, {
  desk_id: "board",
  label: "打板专用仓",
  config: {
    enabled: true, initial_cash: 50000, max_positions: 2, max_pos_pct: 45,
    min_rush_score: 70, max_dist_limit_pct: 2, buy_start_time: "09:35", buy_end_time: "14:30",
    stop_loss_pct: 5, profit_activate_pct: 3, profit_drawdown_pct: 2, exit_time: "14:45",
    slippage_bps: 10, skip_one_word: true, exclude_st: true, exclude_gem_star: false,
  },
  metrics: {
    initial_cash: 50000, cash: 28000, market_value: 23500, total_equity: 51500,
    total_return_pct: 3.0, unrealized_pnl: 1500, position_pct: 45.6, positions_count: 1,
    realized_pnl: 0, closed_trades: 0, win_rate: null, profit_factor: null,
  },
  positions: [{
    code: "sz.002361", name: "神剑<script>", shares: 1000, cost_price: 10.5, current_price: 11.55,
    day_pct: 10.0, unrealized_pnl: 1045, unrealized_pct: 9.95, buy_date: "2026-12-21",
    buy_reason: "冲板扫货", sellable: true, at_limit_up: true,
  }],
  trades: [],
  candidates: [{
    code: "sh.600519", name: "冲板测试", tag: "冲板扫货", score: 86, dist_limit: 0.8,
    price: 20.1, pctChg: 9.1, summary: "距涨停 0.8%",
  }],
  runtime: { running: true, last_run_at: "10:15:00", last_run_msg: "巡检正常" },
});

assert.ok(host.innerHTML.includes("打板专用仓"), "should render board desk title");
assert.ok(host.innerHTML.includes("51,500.00"), "should format equity");
assert.ok(host.innerHTML.includes("涨停格局中"), "should render limit-up hold badge");
assert.ok(host.innerHTML.includes("模拟打板"), "should render board buy CTA");
assert.ok(!host.innerHTML.includes("<script>"), "must escape HTML in stock names");

const tailHost = { innerHTML: "" };
desk.renderSubDesk(tailHost, "tail", { tab: "trades", settingsOpen: true, selectedStrats: new Set() }, {
  desk_id: "tail",
  label: "IKUN战法独立仓",
  all_strategies: [],
  config: {
    enabled: false, initial_cash: 50000, max_positions: 2, max_pos_pct: 45,
    tail_mode: "standard", min_score: 75,
    buy_start_time: "14:30", buy_end_time: "14:55", exit_time: "14:50",
    profit_activate_pct: 2, profit_drawdown_pct: 1, stop_loss_pct: 5, min_amount_yi: 1.2,
    exclude_st: true, exclude_kcb: false, exclude_gem_star: false,
  },
  metrics: {
    initial_cash: 50000, cash: 50000, market_value: 0, total_equity: 50000,
    total_return_pct: 0, unrealized_pnl: 0, position_pct: 0, positions_count: 0,
    realized_pnl: 0, closed_trades: 0, win_rate: null, profit_factor: null,
  },
  positions: [], trades: [], candidates: [], runtime: { running: false, last_run_at: "", last_run_msg: "就绪" },
});
assert.ok(tailHost.innerHTML.includes("IKUN战法独立仓"), "should render independent tail arbitrage desk");
assert.ok(tailHost.innerHTML.includes('data-f="tail_mode"') && tailHost.innerHTML.includes('data-f="min_score"'), "should render tail arbitrage mode and score controls");
assert.ok(tailHost.innerHTML.includes("交割单分析"), "should render trade analysis tab");

// Verify 交割单分析 tab, clickable stocks, trade filter, and CSV export helper
const anaHost = { innerHTML: "" };
desk.renderSubDesk(anaHost, "board", { tab: "analysis", settingsOpen: false, selectedStrats: new Set() }, {
  desk_id: "board",
  label: "打板专用仓",
  config: { enabled: false, max_positions: 2, buy_start_time: "09:35", buy_end_time: "14:30" },
  metrics: {
    initial_cash: 50000, cash: 51200, market_value: 0, total_equity: 51200,
    total_return_pct: 2.4, unrealized_pnl: 0, position_pct: 0, positions_count: 0,
    realized_pnl: 1200, total_fees: 25, closed_trades: 3, total_trades: 6,
    win_rate: 66.7, profit_factor: 2.5, max_drawdown_pct: 1.8,
  },
  analysis: {
    total_trades: 6, buy_count: 3, closed_trades: 3, wins: 2, losses: 1, flat: 0,
    win_rate: 66.7, profit_factor: 2.5, avg_win: 750, avg_loss: 300, avg_pnl_pct: 2.1,
    expectancy: 400, realized_pnl: 1200, total_fees: 25, fee_to_init_pct: 0.05,
    max_drawdown_pct: 1.8, max_win_streak: 2, max_loss_streak: 1,
    best_trade: { code: "sz.002361", name: "神剑股份", pnl: 900, pnl_pct: 8.5, trade_date: "2026-12-22" },
    worst_trade: { code: "sh.600519", name: "测试标的", pnl: -300, pnl_pct: -2.5, trade_date: "2026-12-21" },
    by_exit: [{ exit_type: "冲高回落止盈", trades: 2, wins: 2, win_rate: 100, avg_pnl_pct: 6.2, profit_factor: null, pnl: 1500 }],
    by_strategy: [{ strategy: "冲板扫货", trades: 3, wins: 2, win_rate: 66.7, avg_pnl_pct: 2.1, profit_factor: 2.5, pnl: 1200 }],
    by_stock: [{ code: "sz.002361", name: "神剑股份", trades: 2, wins: 2, win_rate: 100, avg_pnl_pct: 6.2, pnl: 1500 }],
    by_day: [{ date: "2026-12-21", trades: 1, wins: 0, win_rate: 0, pnl: -300 }, { date: "2026-12-22", trades: 2, wins: 2, win_rate: 100, pnl: 1500 }],
  },
  positions: [],
  trades: [
    { trade_date: "2026-12-22", trade_time: "10:12:00", action: "SELL", code: "sz.002361", name: "神剑股份", price: 11.2, shares: 1000, amount: 11200, fee: 10, pnl: 900, pnl_pct: 8.5, strategy: "冲板扫货", reason: "冲高回落止盈" },
  ],
  equity: [
    { day: "2026-12-21", total_equity: 49700, return_pct: -0.6 },
    { day: "2026-12-22", total_equity: 51200, return_pct: 2.4 },
  ],
  candidates: [],
  runtime: { running: false, last_run_at: "", last_run_msg: "就绪" },
});
assert.ok(anaHost.innerHTML.includes("独立资金净值曲线"), "should render equity curve SVG");
assert.ok(anaHost.innerHTML.includes("退出原因归因") && anaHost.innerHTML.includes("冲高回落止盈"), "should render exit attribution");
assert.ok(anaHost.innerHTML.includes("个股盈亏红黑榜") && anaHost.innerHTML.includes('data-open-code="sz.002361"'), "should render clickable stock leaderboard");
assert.ok(anaHost.innerHTML.includes("连胜 2 · 连亏 1"), "should render streak metrics");

const csv = desk.buildTradesCsv([
  { trade_date: "2026-12-22", trade_time: "10:12:00", action: "SELL", code: "sz.002361", name: "神剑股份", price: 11.2, shares: 1000, amount: 11200, fee: 10, pnl: 900, pnl_pct: 8.5, strategy: "冲板扫货", reason: "冲高,止盈" },
]);
assert.ok(csv.includes("日期,时间,方向,代码") && csv.includes('"冲高,止盈"'), "should quote CSV cells containing commas");

// Verify pre-warning conditional order card & copy text helper
const preHost = { innerHTML: "" };
const preCand = {
  code: "sz.002361", name: "神剑股份", tag: "急速拉升", stage: "prewarn", score: 78,
  dist_limit: 3.1, price: 10.67, pctChg: 6.7, limit_up: 11.0, trigger_price: 10.98,
  suggested_shares: 2000, est_amount: 22000, re_seal: true, sector: "军工", sector_limit_ups: 2,
  summary: "距涨停 3.1% · 额 3.20亿 · 板块助攻×2(军工) · 炸板回封",
};
desk.renderSubDesk(preHost, "board", { tab: "positions", settingsOpen: true, selectedStrats: new Set() }, {
  desk_id: "board", label: "打板专用仓",
  config: { enabled: true, max_positions: 2, min_amount_yi: 1.5, prewarn_enabled: true, prewarn_dist_pct: 4, prewarn_min_score: 65, require_sector_assist: false, buy_start_time: "09:35", buy_end_time: "14:30" },
  metrics: { initial_cash: 50000, cash: 50000, market_value: 0, total_equity: 50000, total_return_pct: 0, unrealized_pnl: 0, position_pct: 0, positions_count: 0, realized_pnl: 0, closed_trades: 0, win_rate: null, profit_factor: null },
  positions: [], trades: [], equity: [], candidates: [preCand], runtime: { running: true, last_run_at: "10:12:00", last_run_msg: "巡检正常" },
});
assert.ok(preHost.innerHTML.includes("提前预警 · 备条件单"), "should render prewarn badge");
assert.match(preHost.innerHTML, /data-act="buy"[^>]+disabled>仅观察/, "提前预警不能直接买入");
assert.ok(preHost.innerHTML.includes("炸板回封") && preHost.innerHTML.includes("板块助攻×2"), "should render re-seal & sector assist badges");
assert.ok(preHost.innerHTML.includes("复制条件单") && preHost.innerHTML.includes("10.98"), "should render conditional order bar & copy CTA");
const condTxt = desk.formatCondOrderText(preCand);
assert.ok(condTxt.includes("002361 神剑股份") && condTxt.includes(">=10.98") && condTxt.includes("2000股"), "should format conditional order text");

// Verify Leader (龙头主线独立仓) desk rendering: sentiment pill, settings tooltips, core & trend badges
const leaderHost = { innerHTML: "" };
desk.renderSubDesk(leaderHost, "leader", { tab: "positions", settingsOpen: true }, {
  desk_id: "leader",
  label: "龙头主线独立仓",
  sentiment: { phase: "分歧加剧", phase_tone: "warn", zt_count: 30, zb_rate: 38.8, max_lbc: 5 },
  config: {
    enabled: false, initial_cash: 50000, max_positions: 3, max_pos_pct: 33,
    buy_start_time: "09:40", buy_end_time: "14:45", min_buy_pct: -3, max_buy_pct: 7.5,
    stop_loss_pct: 5, profit_activate_pct: 8, profit_drawdown_pct: 3, max_hold_days: 5,
    confirm_rounds: 2, max_vwap_gap_pct: 3, max_intraday_pullback_pct: 3,
    loss_streak_limit: 2, cooldown_days: 2, week_drawdown_limit: 3,
    slippage_bps: 5, use_core_leaders: true, use_capacity_leaders: true, use_trend_midcaps: true,
    only_mainline_trend: false, pause_on_ice_phase: true, trend_only_on_divergence: true,
    require_vwap_above: true, ma5_exit_enabled: true, exclude_st: true, exclude_gem_star: false,
  },
  metrics: {
    initial_cash: 50000, cash: 50000, market_value: 0, total_equity: 50000,
    total_return_pct: 0, unrealized_pnl: 0, position_pct: 0, positions_count: 0,
    realized_pnl: 0, closed_trades: 0, win_rate: null, profit_factor: null,
  },
  positions: [], trades: [], equity: [],
  candidates: [
    { code: "sz.000573", name: "粤宏远A", tag: "空间龙", bucket: "core", buy_block: "分歧加剧，仅观察趋势中军", score: 99, lbc: 5, price: 10.4, pctChg: 4.0, summary: "5连板 · 房地产开发 · 额 4.13亿" },
    { code: "sz.002432", name: "九安医疗", tag: "主线趋势中军", bucket: "trend", confirmed: 1, score: 88.8, lbc: 0, mainline_match: "人形机器人", price: 68.98, pctChg: 3.4, summary: "主线共振·人形机器人 · 额 37.9亿 · 市值 322亿" },
  ],
  watch_candidates: [
    { code: "sz.002086", name: "东方海洋", tag: "趋势大票", bucket: "trend", lbc: 0, price: 7.08, pctChg: 7.08, summary: "农林牧渔 · 额 26.4亿", watch_only: true, buy_block: "MA5 未上穿 MA10 · 仅观察", quote_asof: "2026-12-24 10:25:00" },
  ],
  runtime: { running: false, last_run_at: "", last_run_msg: "就绪" },
});
assert.ok(leaderHost.innerHTML.includes("龙头主线独立仓"), "should render leader desk title");
assert.ok(leaderHost.innerHTML.includes("情绪：分歧加剧 · 涨停30家 · 炸板38.8% · 最高5板"), "should render sentiment telemetry pill");
assert.ok(leaderHost.innerHTML.includes("刷新龙头") && leaderHost.innerHTML.includes("龙头 / 中军 / 趋势候选"), "should render leader actions & panel");
assert.ok(leaderHost.innerHTML.includes("冰点防御停买") && leaderHost.innerHTML.includes("尾盘跌破 5 日线(MA5)离场"), "should render leader settings controls");
assert.ok(leaderHost.innerHTML.includes("龙头跟踪（二波龙 / 龙头反包 / 强势人气龙）"), "should render memory leader toggle");
assert.ok(leaderHost.innerHTML.includes("最大开板次数") && leaderHost.innerHTML.includes('data-f="max_open_times"'), "should render configurable max_open_times");
assert.ok(leaderHost.innerHTML.includes("过滤脉冲毛刺") && leaderHost.innerHTML.includes("近 5 个交易日内账户净值"), "should render help tooltips on risk protection fields");
assert.ok(!leaderHost.innerHTML.includes("单笔计划风险"), "should not render removed risk_per_trade_pct input");
assert.ok(leaderHost.innerHTML.includes("主线观察 · 未达买入条件") && leaderHost.innerHTML.includes("MA5 未上穿 MA10 · 仅观察"), "should render watch_candidates with reason");
assert.ok(leaderHost.innerHTML.includes("5连板") && leaderHost.innerHTML.includes("主线共振"), "should render core lbc & mainline trend badges");

assert.match(leaderHost.innerHTML, /disabled>仅观察/);
assert.ok(leaderHost.innerHTML.includes("复核 1/2") && leaderHost.innerHTML.includes("开仓保护 · 2 轮确认"));
desk.renderSubDesk(leaderHost, "leader", { tab: "positions" }, {
  config: {}, metrics: { valuation_ok: false, total_equity: null, position_pct: null, unrealized_pnl: null },
  leader_issue: "刷新失败，暂停买入", positions: [{ code: "sz.000573", current_price: null, unrealized_pnl: null }],
});
assert.ok(leaderHost.innerHTML.includes("估值待核验") && leaderHost.innerHTML.includes("刷新失败，暂停买入"));
assert.ok(leaderHost.innerHTML.includes("浮盈 --") && !leaderHost.innerHTML.includes("null%"));
desk.renderSubDesk(leaderHost, "leader", { tab: "positions" }, {
  desk_id: "leader", label: "龙头主线独立仓", config: { buy_start_time: "09:40", buy_end_time: "14:45" },
  metrics: { initial_cash: 50000, cash: 50000, total_equity: 50000, total_return_pct: 0, unrealized_pnl: 0, position_pct: 0, positions_count: 0, realized_pnl: 0, closed_trades: 0 },
  positions: [], trades: [], candidates: [], watch_candidates: [], leader_loading: true, runtime: { running: false },
});
assert.ok(leaderHost.innerHTML.includes("正在同步全市场龙头与实时行情") && leaderHost.innerHTML.includes("同步中…"), "should show non-blocking loading state");

console.log("Board, independent Tail, and Leader desk UI rendering, analytics, prewarn and CSV checks passed");
