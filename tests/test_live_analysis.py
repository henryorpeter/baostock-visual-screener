"""Latest quotes must change the strategy input, never just its display date."""
from datetime import datetime
from pathlib import Path
import shutil
import uuid

import numpy as np
import pandas as pd
import pytest

import db
import engine
import paper_trader as pt
import sync
import web_server as web


NOW = datetime(2026, 12, 11, 10, 1, tzinfo=pt._CHINA_TZ)
CODE = "sh.600001"


def frame():
    days = tuple(pd.bdate_range(end="2026-12-10", periods=90).strftime("%Y-%m-%d"))
    return (days, *(np.full(90, v) for v in (10., 10.1, 9.9, 10., 3e6, 30e6, 2., 0.)))


def snapshot(**changes):
    return dict({"code": CODE, "name": "测试股", "date": "2026-12-11", "quote_ts": "20261211100100",
                 "open": 10., "high": 10.6, "low": 10., "close": 10.5, "prev_close": 10.,
                 "volume": 30e6, "amount": 312e6, "turn": 4., "pctChg": 5.}, **changes)


def test_snapshot_recalculates_breakout_without_mutating_history():
    history = {CODE: frame()}
    original = tuple(a.copy() if isinstance(a, np.ndarray) else a for a in history[CODE])
    args = ([(CODE, "测试股")], history, ["海龟突破策略"], 0, 0, 100)
    assert engine.screen(*args)[0].empty
    merged, quotes, info = engine.merge_live_market(history, {CODE: snapshot()}, NOW, "2026-12-10")
    result, _ = engine.screen(args[0], merged, *args[2:])
    assert len(result) == 1 and result.iloc[0]["收盘"] == 10.5
    assert merged[CODE][0][-1] == info["date"] == "2026-12-11"
    assert len(merged[CODE][0]) == 91 and info["mode"] == "intraday"
    assert info["as_of_start"] == info["as_of_end"] == quotes[CODE]["quote_ts"]
    for before, after in zip(original, history[CODE]):
        np.testing.assert_array_equal(before, after)
    for array in merged[CODE][1:]:
        assert not array.flags.writeable
    # Repeated analyses replace today's cumulative bar; they never add volume twice.
    again, _, _ = engine.merge_live_market(merged, {CODE: snapshot(volume=31e6, amount=322.4e6)}, NOW, "2026-12-10")
    assert len(again[CODE][0]) == 91 and again[CODE][5][-1] == 31e6


@pytest.mark.parametrize("change,reason", [
    ({"quote_ts": "20261211095859"}, "过期"),
    ({"quote_ts": "20261211100200"}, "不匹配"),
    ({"quote_ts": "20261210150000", "date": "2026-12-10"}, "当日"),
    ({"quote_ts": "broken"}, "时间无效"),
    ({"high": 9.}, "异常"),
    ({"volume": 300000.}, "单位"),
    ({"status": "S"}, "停牌"),
    ({"status": "D"}, "退市"),
    ({"close": float("nan")}, "字段无效"),
    ({"turn": True}, "字段无效"),
    ({"prev_close": 9., "pctChg": 16.67}, "复权"),
    ({"prev_close": 9.99, "pctChg": 5.11}, "复权"),
    ({"pctChg": 4.}, "涨跌幅"),
    ({"code": "sz.000001"}, "代码"),
])
def test_invalid_snapshots_cannot_be_labelled_latest(change, reason):
    merged, _, info = engine.merge_live_market({CODE: frame()}, {CODE: snapshot(**change)}, NOW, "2026-12-10")
    assert not merged and not info["available"]
    assert any(reason in r for r in info["skipped"])


def test_history_must_cover_independently_confirmed_previous_session():
    old = frame()
    old = (old[0][:-1], *(a[:-1] for a in old[1:]))
    merged, _, info = engine.merge_live_market({CODE: old}, {CODE: snapshot()}, NOW, "2026-12-10")
    assert not merged and info["skipped"]["历史日线尚未更新"] == 1
    assert not engine.merge_live_market({CODE: frame()}, {CODE: snapshot()}, NOW, "")[0]


def test_break_time_and_close_keep_the_actual_quote_time():
    for now, stamp, mode in [
        (NOW.replace(hour=12), "20261211113000", "intraday"),
        (NOW.replace(hour=12), "20261211115416", "intraday"),
        (NOW.replace(hour=16), "20261211150000", "latest_close"),
        (NOW.replace(day=12, hour=10), "20261211150000", "latest_close"),
    ]:
        _, used, info = engine.merge_live_market({CODE: frame()}, {CODE: snapshot(quote_ts=stamp)}, now, "2026-12-10")
        assert used[CODE]["quote_ts"] == info["as_of_end"] == stamp
        assert info["mode"] == mode


@pytest.fixture
def market(monkeypatch):
    folder = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", folder / "test.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    fields = ("date", "open", "high", "low", "close", "volume", "amount", "turn", "pctChg")
    bars = pd.DataFrame(dict(zip(fields, frame())))
    bars["code"], bars["turn_source"], bars["isST"] = CODE, "测试", "0"
    db._cache_write(bars)
    db.cache_universe_save(pd.DataFrame([{"code": CODE, "code_name": "测试股"}]))
    monkeypatch.setattr(pt, "_now_cn", lambda: NOW)
    monkeypatch.setattr(web, "_today", lambda: NOW.date())
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [(CODE, "测试股")])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {CODE: snapshot()})
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a, **kw: ("2026-12-10", "2026-12-09"))
    for name in ("fetch_hot_ranks", "fetch_market_leaders", "fetch_market_flow"):
        monkeypatch.setattr(sync, name, lambda *a, **kw: {})
    try:
        yield
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(folder, ignore_errors=True)


def test_both_screens_use_today_for_price_strategy_and_drawing(market, monkeypatch):
    body = {"strategies": ["海龟突破策略"]}
    latest, error = web._run_screen_core(body)
    assert error is None and len(latest["aggregated"]) == 1
    row = latest["aggregated"][0]
    assert row["close"] == 10.5 and row["signal_date"] == "2026-12-11"
    assert row["quote_ts"] == "20261211100100"
    assert latest["stats"]["history_newest"] == "2026-12-10"
    drawings = []
    def drawing(bars, price, stop):
        drawings.append((bars.date.iloc[-1], bars.close.iloc[-1], price))
        return {"reject": False, "score_delta": 0., "tags": [], "support": 10., "resistance": 11.,
                "stop_loss": 9.9, "take_profit": 11., "note": "测试"}
    monkeypatch.setattr(pt, "_evaluate_drawing_context", drawing)
    monkeypatch.setattr(pt, "run_backtest", lambda *a, **kw: pytest.fail("No implicit backtest"))
    cfg = dict(pt.DEFAULT_CONFIG, strategies=["海龟突破策略"], min_amount_yi=0)
    picks = pt.select_good_stocks(cfg)
    assert len(picks["items"]) == 1
    item = picks["items"][0]
    assert item["price"] == 10.5 and item["signal_date"] == item["quote_date"] == "2026-12-11"
    assert item["signal_ts"] == item["quote_ts"] == "20261211100100"
    assert picks["market_context"] is None
    assert drawings == [("2026-12-11", 10.5, 10.5)]
    quote = {"source": "腾讯行情", "date": "2026-12-11", "quote_ts": "20261211100100", "price": 10.5,
             "pctChg": 5., "prev_close": 10., "tradable": True, "is_st": False, "limit_up": 11., "limit_down": 9.}
    assert pt._buy_approval(item, quote, cfg, 100000., [])["allowed"]
    assert not pt._buy_approval(dict(item, signal_ts="20261211095800"), quote, cfg, 100000., [])["allowed"]
    assert not pt._buy_approval(dict(item, history_date="2026-12-09"), quote, cfg, 100000., [])["allowed"]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily WHERE date='2026-12-11'").fetchone()[0] == 0


def test_history_never_fetches_today_and_latest_never_falls_back(market, monkeypatch):
    calls = []
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: calls.append(a) or {})
    historical, error = web._run_screen_core({"strategies": ["海龟突破策略"], "end": "2026-12-10"})
    assert error is None and historical["analysis"]["mode"] == "historical" and not calls
    daily, error = web._run_screen_core({"strategies": ["海龟突破策略"], "live": False})
    assert error is None and daily["analysis"]["date"] == "2026-12-10" and not calls
    latest, error = web._run_screen_core({"strategies": ["海龟突破策略"]})
    assert error is None and not latest["analysis"]["available"] and not latest["signals"]
    assert latest["stats"]["newest"] is None and len(calls) == 1


@pytest.mark.parametrize("closed", [False, True])
def test_both_screens_require_completed_closes_for_wedge(market, monkeypatch, closed):
    now = NOW.replace(hour=16) if closed else NOW
    stamp = "20261211150000" if closed else "20261211100100"
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {CODE: snapshot(quote_ts=stamp)})
    completed = []
    monkeypatch.setattr(engine, "_falling_wedge_reason",
                        lambda *a, **kw: completed.append(kw["last_bar_complete"]))
    strategies = ["下降楔形策略"]
    assert web._run_screen_core({"strategies": strategies})[1] is None
    pt.select_good_stocks(dict(pt.DEFAULT_CONFIG, strategies=strategies, min_amount_yi=0))
    assert completed == [closed, closed]


def test_scan_statistics_count_each_stock_once_and_require_the_limit_price(market, monkeypatch):
    codes = [CODE, "sh.600002", "sh.600003"]
    histories = {code: frame() for code in codes}
    histories[codes[0]][4][-1], histories[codes[1]][4][-1] = 11., 10.96
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [(code, code) for code in codes])
    monkeypatch.setattr(engine, "load_market_arrays", lambda *a: histories)
    rows = pd.DataFrame([(codes[i], "测试", strategy, px, pct) for i, strategy, px, pct in (
        (0, "甲", 11., 10.), (0, "乙", 11., 10.), (1, "甲", 10.96, 9.6), (2, "甲", 10., 0.),
    )], columns=["代码", "名称", "策略", "收盘", "涨跌幅%"])
    monkeypatch.setattr(engine, "screen", lambda *a, **kw: (rows, {}))
    body = {"strategies": ["海龟突破策略"], "end": "2026-12-10"}
    result, error = web._run_screen_core(body)
    assert not error
    stats = result["stats"]
    assert (stats["hit_count"], stats["unique_count"], stats["limit_up"], stats["avg_chg"]) == (4, 3, 1, 6.53)
    for invalid in ({"max_stocks": 0}, {"max_turn": -1}, {"end": "2026-12-12"}):
        assert web._run_screen_core(body | invalid)[1][1] == 400


def test_historical_scan_only_compares_stocks_on_same_session(market, monkeypatch):
    histories = {}
    for code, day in ((CODE, "2026-07-03"), ("sh.600002", "2026-07-06")):
        dates = tuple(pd.bdate_range(end=day, periods=90).strftime("%Y-%m-%d"))
        arrays = tuple(a.copy() for a in frame()[1:])
        arrays[1][-1], arrays[3][-1], arrays[7][-1] = 10.6, 10.5, 5.
        arrays[4][-1], arrays[5][-1] = 30e6, 315e6
        histories[code] = (dates, *arrays)
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [(code, "ST测试") for code in histories])
    monkeypatch.setattr(engine, "load_market_arrays", lambda *a, **kw: histories)
    monkeypatch.setattr(db, "_cache_version", lambda: (180, "2026-07-06", 0))
    result, error = web._run_screen_core({"strategies": ["海龟突破策略"], "start": "2026-06-01",
                                         "end": "2026-07-06", "live": False, "exclude_st": False})
    assert error is None and [r["code"] for r in result["aggregated"]] == ["sh.600002"]
    assert {row["signal_date"] for row in result["signals"]} == {"2026-07-06"}
    assert result["analysis"]["used"] == 1 and result["analysis"]["skipped"] == {"当日缺少日线": 1}
    assert result["stats"]["limit_up"] == 0


def test_historical_st_filter_and_concurrent_update(market, monkeypatch):
    body = {"strategies": ["海龟突破策略"], "end": "2026-12-10", "live": False}
    with db.connect() as conn:
        conn.execute("UPDATE daily SET isST='1' WHERE date='2026-12-10'")
    result, error = web._run_screen_core(body)
    assert not error and result["stats"]["filtered"] == 1
    result, _ = web._run_screen_core({**body, "exclude_st": False})
    assert result["stats"]["filtered"] == 0
    old_screen = engine.screen
    def concurrent_sync(*args, **kwargs):
        result = old_screen(*args, **kwargs)
        db._setting_set("cache_rev", "new-day")
        return result
    monkeypatch.setattr(engine, "screen", concurrent_sync)
    assert web._run_screen_core(body)[1][1] == 409


@pytest.mark.parametrize("change,sector_change,expected", [
    ({}, {}, 5.),
    ({"trade_date": "2026-12-10"}, {}, 0.),
    ({"complete": False}, {}, 0.),
    ({"available": False}, {}, 0.),
    ({}, {"is_mainline": False}, 0.),
    ({}, {"quote_verified": False}, 0.),
])
def test_only_current_complete_verified_mainline_can_add_sector_score(
        market, monkeypatch, change, sector_change, expected):
    sector = dict({"sector": "测试行业", "is_mainline": True, "quote_verified": True}, **sector_change)
    leaders = dict({"available": True, "complete": True, "trade_date": "2026-12-11",
                    "leader_map": {}, "sectors": [sector]}, **change)
    monkeypatch.setattr(sync, "fetch_market_leaders", lambda *a, **kw: leaders)
    monkeypatch.setattr(db, "stock_profiles_get", lambda codes, **kw: {c: {"industries": ["测试行业"]} for c in codes})
    cfg = dict(pt.DEFAULT_CONFIG, strategies=["海龟突破策略"], min_amount_yi=0, use_drawing_filter=False)
    result = pt.select_good_stocks(cfg)
    assert len(result["items"]) == 1
    parts = result["items"][0]["score_components"]
    assert sum(p["value"] for p in parts if p["label"].startswith("主线板块·")) == expected


@pytest.mark.parametrize("rank_group,expected", [("dual", 6.), ("ths", 3.)])
@pytest.mark.parametrize("change,row_change,valid", [
    ({}, {}, True),
    ({"trade_date": ""}, {}, False),
    ({"trade_date": "2026-12-10"}, {}, False),
    ({"available": False}, {}, False),
    ({"stale": True}, {}, False),
    ({}, {"quote_date": "2026-12-10"}, False),
    ({}, {"quote_status": "unavailable"}, False),
])
def test_hot_rank_scoring_requires_current_metadata_and_verified_individual_quote(
        market, monkeypatch, rank_group, expected, change, row_change, valid):
    row = dict({"code": CODE, "quote_date": "2026-12-11", "quote_status": "live"}, **row_change)
    hot = dict({"available": True, "stale": False, "trade_date": "2026-12-11",
                "dual": [], "ths": [], "em": []}, **change)
    hot[rank_group] = [row]
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda *a, **kw: hot)
    cfg = dict(pt.DEFAULT_CONFIG, strategies=["海龟突破策略"], min_amount_yi=0, use_drawing_filter=False)
    result = pt.select_good_stocks(cfg)
    assert len(result["items"]) == 1
    parts = result["items"][0]["score_components"]
    assert sum(p["value"] for p in parts if p["label"] in ("双榜人气", "单榜人气Top30")) == (expected if valid else 0.)


def _flow_pick(monkeypatch, breadth, flow, **change):
    base = dict({"available": True, "stale": False, "trade_date": "2026-12-11"}, **change)
    def fetch(board, *a, **kw):
        if board == "stock":
            return dict(base, inflow=[{"code": CODE, "net_yi": 10.}], outflow=[])
        return dict(base, inflow=[{"name": "测试行业"}], outflow=[], breadth=breadth, market_flow=flow)
    monkeypatch.setattr(sync, "fetch_market_flow", fetch)
    monkeypatch.setattr(db, "stock_profiles_get", lambda codes, **kw: {c: {"industries": ["测试行业"]} for c in codes})
    cfg = dict(pt.DEFAULT_CONFIG, strategies=["海龟突破策略"], min_amount_yi=0, use_drawing_filter=False)
    result = pt.select_good_stocks(cfg)
    assert len(result["items"]) == 1
    return result["market_context"], {p["label"]: p["value"] for p in result["items"][0]["score_components"]}


@pytest.mark.parametrize("change,valid", [
    ({}, True),
    ({"trade_date": ""}, False),
    ({"trade_date": "2026-12-10"}, False),
    ({"available": False}, False),
    ({"stale": True}, False),
])
def test_flow_without_verified_analysis_date_cannot_change_score(market, monkeypatch, change, valid):
    breadth = {"trade_date": "2026-12-11", "quote_status": "live", "up": 60, "down": 40}
    flow = {"status": "available", "latest": {"date": "2026-12-11", "main": 100.}}
    context, parts = _flow_pick(monkeypatch, breadth, flow, **change)
    labels = {"盘面环境", "个股资金流入前排", "资金板块·测试行业"}
    assert sum(parts.get(label, 0.) for label in labels) == (15. if valid else 0.)
    assert (context is not None) is valid


@pytest.mark.parametrize("change,expected", [
    ({}, 2.), ({"quote_status": "snapshot", "down": 0}, 2.), ({"up": 0}, -6.),
    ({"trade_date": "2026-12-10"}, 0.), ({"quote_status": "cached"}, 0.),
    ({"quote_status": None}, 0.), ({"down": None}, 0.), ({"down": -1}, 0.),
    ({"up": True}, 0.), ({"up": 12.5}, 0.), ({"up": 0, "down": 0}, 0.),
])
def test_breadth_validates_both_counts_and_its_own_timestamp(market, monkeypatch, change, expected):
    breadth = dict({"trade_date": "2026-12-11", "quote_status": "live", "up": 60, "down": 40}, **change)
    context, parts = _flow_pick(monkeypatch, breadth, {"status": "cached", "latest": {"date": "2026-12-11", "main": 100.}})
    assert parts["资金板块·测试行业"] == 6. and parts["盘面环境"] == expected
    if expected:
        assert context["main_flow_yi"] is None and context["up_cnt"] == breadth["up"] and context["down_cnt"] == breadth["down"]
    else:
        assert context is None


@pytest.mark.parametrize("status,day,main,expected", [
    ("available", "2026-12-11", 100., 2.), ("daily", "2026-12-11", 100., 2.),
    ("available", "2026-12-10", 100., 0.), ("available", None, 100., 0.),
    ("last_session", "2026-12-11", 100., 0.), ("stale", "2026-12-11", 100., 0.),
    (None, "2026-12-11", 100., 0.), ("available", "2026-12-11", float("inf"), 0.),
])
def test_market_flow_only_uses_current_verified_latest_point(market, monkeypatch, status, day, main, expected):
    flow = {"status": status, "latest": {"date": day, "main": main}}
    context, parts = _flow_pick(monkeypatch, {"up": 60, "down": 40}, flow)
    assert parts["资金板块·测试行业"] == 6. and parts["盘面环境"] == expected
    if expected:
        assert context["up_cnt"] is context["down_cnt"] is None and context["main_flow_yi"] == main
    else:
        assert context is None


def test_calendar_failure_does_not_trust_the_local_last_date(monkeypatch):
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **kw: {})
    monkeypatch.setattr(sync, "_sina_index_days", lambda *a: [])
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: pytest.fail("No local fallback in strict mode"))
    assert sync._live_history_day({CODE: snapshot()}, NOW) == ""


@pytest.mark.parametrize("hour,ts", [(13, "20261211125959"), (16, "20261211145959")])
def test_latest_rejects_midday_ticks_and_unconfirmed_closes(hour, ts):
    now = NOW.replace(hour=hour, minute=0)
    q = snapshot(quote_ts=ts)
    assert engine._snapshot_error(q, now)
    assert sync._snapshot_quote_metadata(q, q["date"], now)["quote_status"] not in ("live", "snapshot")


def test_scoring_requires_auction_basis_and_complete_active_volume(market, monkeypatch):
    cfg = dict(pt.DEFAULT_CONFIG, strategies=["海龟突破策略"], min_amount_yi=0, use_drawing_filter=False)
    q = snapshot(outer_vol=100.)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {CODE: q})
    def scores():
        item, = pt.select_good_stocks(cfg)["items"]
        return {p["label"]: p["value"] for p in item["score_components"]}
    row = dict(code=CODE, open=10., prev_close=10., auc_amt_wan=100., pattern="弱转强")
    db.auction_log_save(q["date"], [row])
    parts = scores()
    assert "竞价共振" not in parts and "快照外盘占比≥58%" not in parts
    db.auction_log_save(q["date"], [row], source="snapshot_0925")
    q["inner_vol"] = 50.
    parts = scores()
    assert parts["竞价共振"] == 8 and parts["快照外盘占比≥58%"] == 5
    q["open"] = 10.01
    assert "竞价共振" not in scores()


def test_hot_sector_only_needs_verified_data_and_uses_pct_chg(market, monkeypatch):
    cfg = dict(pt.DEFAULT_CONFIG, strategies=["海龟突破策略"], min_amount_yi=0, use_drawing_filter=False,
               hot_sector_only=True, hot_sector_top_n=1)
    monkeypatch.setattr(db, "stock_profiles_get", lambda codes, **kw: {c: {"industries": ["测试行业"]} for c in codes})
    assert not pt.select_good_stocks(cfg)["items"]
    flow = dict(available=True, trade_date="2026-12-11", stale=False,
                inflow=[{"name": "其他", "pct_chg": 1., "net_yi": 4.}],
                outflow=[{"name": "测试行业", "pct_chg": 3., "net_yi": -1.}])
    monkeypatch.setattr(sync, "fetch_market_flow", lambda *a, **kw: flow)
    assert pt.select_good_stocks(cfg)["items"][0]["code"] == CODE


@pytest.mark.parametrize("missing", [False, True])
def test_selection_reuses_one_profile_snapshot_and_successful_prefetch(market, monkeypatch, missing):
    profile = dict(available=True, code=CODE, industries=["测试行业"], concepts=["测试概念"])
    reads, fetched = [], []
    def batch(codes, max_age_days):
        reads.append((list(codes), max_age_days))
        return {} if missing else {CODE: profile}
    monkeypatch.setattr(db, "stock_profiles_get", batch)
    monkeypatch.setattr(db, "stock_profile_get", lambda *a, **kw: pytest.fail("repeated singleton profile read"))
    monkeypatch.setattr(sync, "fetch_stock_profile", lambda code: fetched.append(code) or dict(profile))
    monkeypatch.setattr(sync, "fetch_market_flow", lambda *a, **kw: dict(
        available=True, stale=False, trade_date="2026-12-11",
        inflow=[dict(name="测试行业", pct_chg=3., net_yi=1.)]))
    cfg = dict(pt.DEFAULT_CONFIG, strategies=["海龟突破策略"], min_amount_yi=0,
               use_drawing_filter=False, hot_sector_only=True, max_per_industry=1)
    item, = pt.select_good_stocks(cfg)["items"]
    assert item["industries"] == profile["industries"] and item["concepts"] == profile["concepts"]
    assert reads == [([CODE], 30)] and fetched == ([CODE] if missing else [])
    assert any(part["label"] == "资金板块·测试行业" for part in item["score_components"])


def test_live_market_guard_checks_enabled_inputs_only(market, monkeypatch):
    cfg = dict(pt.DEFAULT_CONFIG, market_guard_enabled=True)
    iq = dict(code="sh.000001", date="2026-12-11", is_live=True, quote_ts="20261211100030", pctChg=-.1)
    monkeypatch.setattr(sync, "fetch_index_quote", lambda *a: iq)
    counts = dict(up_cnt=1000, down_cnt=500)
    assert not pt._live_market_guard(cfg, counts)
    assert "涨跌家数" in pt._live_market_guard(cfg, None)
    iq["quote_ts"] = "20261211095500"
    assert "上证指数" in pt._live_market_guard(cfg, counts)
    assert not pt._live_market_guard(dict(cfg, market_max_idx_drop=0.), counts)
    assert not pt._live_market_guard(dict(cfg, market_guard_enabled=False), None)
