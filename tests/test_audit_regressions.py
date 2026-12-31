"""全项目审计所修复问题的回归测试：行情口径、模拟账本、策略定义与缓存失效。"""
import asyncio
from datetime import datetime
import json
import time

import numpy as np
import pandas as pd
import pytest
from starlette.requests import Request

import arbitrage
import board_trader as bt
import db
import engine
import hithink
import paper_trader as pt
import patterns
import sync
import web_server as web

CODE = "sh.600001"


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "audit.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    monkeypatch.setattr(pt, "_MANAGER", pt.PaperTradingManager())
    bt._DESK_MANAGERS.clear()
    yield
    db._invalidate_status_cache()


def history(days, close=10., volume=10000., code=CODE, source="Baostock", st="0"):
    n = len(days)
    close = np.full(n, close, float) if np.isscalar(close) else np.asarray(close, float)
    volume = np.full(n, volume, float) if np.isscalar(volume) else np.asarray(volume, float)
    return pd.DataFrame({"date": pd.to_datetime(days), "code": code, "open": close, "high": close + .1, "low": close - .1,
                         "close": close, "volume": volume, "amount": close * volume, "turn": 1., "pctChg": 0.,
                         "isST": st, "turn_source": source})


# ---------------------------------------------------------------- 行情口径

def test_302_codes_are_chinext_everywhere():
    assert engine._limit_pct_threshold("sz.302132", "", "2026-12-30") == engine._limit_pct_threshold("sz.300750", "", "2026-12-30")
    assert sync._board_limit_ratio("sz.302132", "", "2026-12-30") == .2


def test_star_market_minute_volume_is_already_in_shares():
    assert sync._tx_vol_mult("688981") == 1 and sync._tx_vol_mult("600519") == 100 and sync._tx_vol_mult("300750") == 100


def test_sources_must_agree_on_every_day():
    days = pd.bdate_range("2026-12-01", periods=5)
    left = history(days)
    assert sync._history_frames_agree(left, history(days, volume=10050.))
    assert not sync._history_frames_agree(left, history(days[1:]))
    assert not sync._history_frames_agree(left, history(days, volume=[10000.] * 4 + [1000000.]))
    assert not sync._history_frames_agree(left, history(days, close=[10.] * 4 + [10.5]))
    assert not sync._history_frames_agree(left, None)


def test_consensus_history_needs_two_sources(monkeypatch):
    days = pd.bdate_range("2026-12-01", periods=5)
    good, bad = history(days), history(days, volume=1000000.)
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    monkeypatch.setattr(sync, "_history_sina", lambda *a, **k: good)
    monkeypatch.setattr(sync, "_history_http", lambda *a, **k: good)
    assert len(sync._consensus_history(CODE, "测试", "2026-12-01", "2026-12-07")) == 5
    monkeypatch.setattr(sync, "_history_http", lambda *a, **k: bad)
    assert sync._consensus_history(CODE, "测试", "2026-12-01", "2026-12-07") is None


@pytest.mark.parametrize("agreed", [True, False])
def test_corrupt_cache_is_replaced_only_by_agreeing_sources(cache, monkeypatch, agreed):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(sync, "_GAP_RETRY_AT", {})
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-12-01", "2026-12-11")]
    # 缓存成交量被放大 100 倍，并混入一个并不存在的交易日。
    db._cache_write(pd.concat([history(days[:-1], volume=1000000.), history(["2026-12-05"], volume=1000000.)]))
    truth = history(days, source="新浪")
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a, **k: (days[-1], days[-2]))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda *a, **k: None)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {})
    def other(code, start, end, **k):
        return truth.loc[truth.date.between(start, end)].copy()
    for name in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, name, other)
    monkeypatch.setattr(sync, "_consensus_history", lambda *a: truth.copy() if agreed else None)
    monkeypatch.setattr(sync, "fetch_kline_daily_stats", lambda *a, **k: {})
    before = db._setting_get("cache_rev")
    result = sync.update_cache([(CODE, "测试")], days[0], days[-1], None)
    stored = db._cache_read(CODE, "2026-12-01", "2026-12-31")
    if agreed:
        assert result["failed"] == 0 and stored.volume.eq(10000).all() and len(stored) == len(days)
        assert db._setting_get("cache_rev") != before
    else:
        assert result["failed"] == 1 and stored.volume.eq(1000000).all() and len(stored) == len(days)


def test_todays_st_flag_is_not_applied_to_days_that_moved_beyond_it():
    frame = history(["2026-03-02", "2026-03-03"], st="1").assign(pctChg=[9.9, 1.])
    assert sync._correct_constant_st(CODE, frame).isST.tolist() == ["0", "1"]


def test_unlisted_snapshot_requires_full_evidence():
    snap = {"code": CODE, "date": "2026-12-30", "status": "U", "volume": 0, "amount": 0}
    assert sync._unlisted_snapshot(CODE, snap, "2026-12-30")
    for patch in ({"status": "S"}, {"volume": 1}, {"date": "2026-12-29"}, {"code": "sh.600002"}):
        assert not sync._unlisted_snapshot(CODE, {**snap, **patch}, "2026-12-30")
    assert not sync._unlisted_snapshot(CODE, None, "2026-12-30")


@pytest.mark.parametrize("now,last,expected", [
    ("2026-12-12 10:00", "2026-12-10", True),   # 周六，周五漏更新
    ("2026-12-12 10:00", "2026-12-11", False),
    ("2026-12-14 09:00", "2026-12-10", True),   # 周一早上
    ("2026-12-14 09:00", "2026-12-11", False),
    ("2026-12-15 09:00", "2026-12-11", True),
    ("2026-12-12 10:00", "", False),
])
def test_missed_session_is_caught_up_once(cache, now, last, expected):
    manager = sync.AutoSyncManager()
    cfg = {"enabled": True, "sync_time": "15:35", "last_date": last}
    clock = datetime.fromisoformat(now)
    assert manager.should_run_today(clock, cfg=cfg)[0] is expected
    db._setting_set("auto_sync_catchup_date", now[:10])
    assert manager.should_run_today(clock, cfg=cfg)[0] is False


def test_ex_dividends_are_per_share_and_failures_are_not_empty(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("sync_original", sync.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    row = {"SECUCODE": "600001.SH", "EX_DIVIDEND_DATE": "2026-06-12 00:00:00", "PRETAX_BONUS_RMB": 5., "BONUS_RATIO": 1., "IT_RATIO": 3.}
    replies = [{"result": {"data": [row, {**row, "SECUCODE": "600002.SH"}, {**row, "EX_DIVIDEND_DATE": None}]}},
               {"result": None, "code": 9201}, {"result": None, "code": 9501}]
    monkeypatch.setattr(module, "_https_json", lambda *a, **k: replies.pop(0))
    assert module.fetch_ex_dividends(CODE) == [("2026-06-12", .5, .4)]
    assert module.fetch_ex_dividends(CODE) == []
    with pytest.raises(RuntimeError):
        module.fetch_ex_dividends(CODE)


def test_industries_fill_only_missing_profiles(cache, monkeypatch):
    codes = [f"sh.{600000 + i}" for i in range(4100)]
    rows = [{"SECUCODE": f"{c[3:]}.SH", "BOARD_NAME": f"行业{i % 25}", "BOARD_TYPE": "行业"} for i, c in enumerate(codes)]
    with db.connect() as conn:
        conn.execute("INSERT INTO stock_profile(code,industries_json,region,concepts_json,themes_json,updated_at) "
                     "VALUES ('sh.600000','[\"原行业\"]','','[]','[]','2026-12-01 10:00:00')")
    calls = []
    def reply(url, params, *a, **k):
        calls.append(params["pageNumber"])
        return {"result": {"pages": 3, "data": rows[(params["pageNumber"] - 1) * 2000:params["pageNumber"] * 2000]}}
    monkeypatch.setattr(sync, "_https_json", reply)
    assert sync.refresh_stock_industries(codes) == 4099 and calls == [1, 2, 3]
    known = db.stock_profile_industries_map(codes)
    assert len(known) == 4100 and list(known["sh.600000"]) == ["原行业"] and list(known["sh.600001"]) == ["行业1"]
    assert sync.refresh_stock_industries(codes) == 0 and len(calls) == 3
    db._setting_set("stock_industry_updated", "2026-01-01")
    rows[:] = rows[:100]
    with pytest.raises(RuntimeError):
        sync.refresh_stock_industries(codes)
    assert len(db.stock_profile_industries_map(codes)) == 4100


def test_auction_misses_do_not_burn_quota(monkeypatch):
    calls = []
    now = datetime(2026, 12, 30, 10, 0, tzinfo=hithink._bj_now().tzinfo)
    monkeypatch.setattr(hithink, "_AUCTION_RETRY_AT", {})
    monkeypatch.setattr(hithink, "is_available", lambda: True)
    monkeypatch.setattr(hithink, "_bj_now", lambda: now)
    reply = {"data_status": "ready", "timestamp": int(now.timestamp() * 1000),
             "item": [{"thscode": "600001.SH", "auction_amount": 5e6, "open_price": 10., "pre_close_price": 9.9}]}
    def request(path, params, **k):
        calls.append(params["thscodes"])
        return reply
    monkeypatch.setattr(hithink, "request_json", request)
    items = [("sh.600001", 10., 9.9), ("sh.600002", 10., 9.9)]
    assert hithink.fetch_auction_amounts_batch(items, "2026-12-30") == {"sh.600001": 5e6}
    assert hithink.fetch_auction_amounts_batch(items[1:], "2026-12-30") == {} and len(calls) == 1
    reply["data_status"] = "pending"  # 未定格时不得记为缺失
    hithink.fetch_auction_amounts_batch([("sh.600003", 10., 9.9)], "2026-12-30")
    hithink.fetch_auction_amounts_batch([("sh.600003", 10., 9.9)], "2026-12-30")
    assert len(calls) == 3


@pytest.mark.parametrize("turn,size,basis", [(50., 2., "剩余规模"), (.1, 5., "发行规模"), (10., 5., "发行规模")])
def test_bond_size_uses_remaining_or_issued_never_quota(turn, size, basis):
    bond = {"bond_code": "sz.123001", "bond_num": "123001", "bond_name": "测试转债", "stock_code": "sz.300001", "stock_num": "300001",
            "stock_name": "测试", "convert_price": 10., "remain_yi": 5., "listing_date": "2024-01-01", "expire_date": "2030-01-01"}
    # 价格 125、换手 50% 时成交 1.25 亿，对应剩余面值 2 亿。
    snap = {"code": "sz.123001", "name": "测试转债", "date": "2026-12-29", "price": 125., "prev_close": 124., "pctChg": .8, "amt_yi": 1.25, "turn": turn}
    stock = {"code": "sz.300001", "name": "测试", "date": "2026-12-29", "close": 12., "amount": 1e8, "prev_close": 11.9, "pctChg": .8}
    result = arbitrage._build_cbond_rankings([bond], {"sz.123001": snap}, {"sz.300001": stock}, datetime(2026, 12, 29).date())
    found = []
    def walk(node):
        if isinstance(node, dict):
            if "size_basis" in node:
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)
    walk(result)
    assert found and all(r["remain_yi"] == size and r["size_basis"].startswith(basis) for r in found)


# ---------------------------------------------------------------- 模拟账本

def buy(code=CODE, shares=1000, price=10., day="2026-12-10", desk=None, stop=9.5):
    amount, fee = round(price * shares, 2), 5.1
    pos = {"code": code, "name": "测试股", "shares": shares, "cost_price": price, "buy_fee": fee, "buy_date": day, "buy_strategy": "趋势拐点",
           "buy_reason": "测试", "stop_loss": stop, "take_profit": 12., "high_water": 10.5, "score": 80., "draw_note": ""}
    trade = {"trade_date": day, "trade_time": "10:00:00", "code": code, "name": "测试股", "price": price, "shares": shares,
             "amount": amount, "fee": fee, "strategy": "趋势拐点", "reason": "测试"}
    if desk:
        db.desk_execute_buy(desk, pos, trade, round(50000 - amount - fee, 2))
    else:
        db.paper_execute_buy(pos, trade, round(50000 - amount - fee, 2))


@pytest.mark.parametrize("desk", [None, "board"])
def test_dividend_keeps_every_cent_and_applies_once(cache, desk):
    db.desk_account_reset(desk, 50000.) if desk else db.paper_account_reset(50000.)
    buy(desk=desk)
    def book():
        cash = (db.desk_account_get(desk) if desk else db.paper_account_get())["cash"]
        p = (db.desk_positions_load(desk) if desk else db.paper_positions_load())[0]
        return cash, p
    cash, p = book()
    invested = round(cash + p["shares"] * p["cost_price"] + p["buy_fee"], 2)
    assert db.apply_dividend(CODE, "2026-12-10", .5, .3, desk_id=desk) == ""  # 除权日当天买入不享有权益
    note = db.apply_dividend(CODE, "2026-12-11", .5, .3, desk_id=desk)
    assert "1000→1300" in note
    after, q = book()
    assert after == round(cash + 500, 2) and q["shares"] == 1300
    assert round(after + round(q["shares"] * q["cost_price"], 2) + q["buy_fee"], 2) == invested
    assert q["stop_loss"] == round((9.5 - .5) / 1.3, 2)
    assert db.apply_dividend(CODE, "2026-12-11", .5, .3, desk_id=desk) == "" and book()[0] == after
    # 除权后仍能按账本规则正常卖出。
    amount = 1300 * 8.
    fee = pt.calc_sell_fee(amount, bt.get_config(desk) if desk else pt.get_config())
    pnl = round(amount - fee - round(q["shares"] * q["cost_price"], 2) - q["buy_fee"], 2)
    trade = {"trade_date": "2026-12-14", "trade_time": "10:00:00", "code": CODE, "name": "测试股", "price": 8., "shares": 1300, "amount": amount,
             "fee": fee, "pnl": pnl, "pnl_pct": 1., "strategy": "趋势拐点", "reason": "测试"}
    args = (CODE, trade, round(after + amount - fee, 2))
    db.desk_execute_sell(desk, *args) if desk else db.paper_execute_sell(*args)
    assert not (db.desk_positions_load(desk) if desk else db.paper_positions_load())


def test_calibration_recomputes_fee_and_leaves_a_record(cache):
    db.paper_account_reset(50000.)
    buy()
    ok, _ = pt.PaperTradingManager().adjust_position_price(CODE, 30., 1500)
    assert ok
    p, cash = db.paper_positions_load()[0], db.paper_account_get()["cash"]
    assert p["buy_fee"] == pt.calc_buy_fee(45000., pt.get_config()) != 5.1
    assert round(cash + 45000 + p["buy_fee"], 2) == 50000.
    row = db.paper_trades_load()[0]
    assert row["action"] == "ADJUST" and round(row["amount"] - row["fee"], 2) == round(cash - (50000 - 10005.1), 2)


@pytest.mark.parametrize("code,shares,expected", [
    ("sh.600001", 100, 0), ("sh.600001", 300, 100), ("sh.600001", 1000, 500), ("sh.688001", 300, 0),
    ("sh.688001", 400, 200), ("sh.688001", 500, 250), ("sh.688001", 401, 200)])
def test_partial_exit_respects_board_lots(code, shares, expected):
    assert pt._partial_sell_shares(code, shares, 50) == expected


def test_ex_rights_guard_holds_only_fresh_unexplained_gaps(cache, monkeypatch):
    quote = {"date": "2026-12-11", "prev_close": 8.}
    db._cache_write(history(["2026-12-10"], close=10.))
    assert "疑似除权" in pt._suspected_ex_gap(CODE, quote)
    monkeypatch.setitem(pt._CORPORATE_ACTIONS, CODE, ("2026-12-11", [("2026-12-11", 2., 0.)], 0.))
    assert pt._suspected_ex_gap(CODE, quote) == ""
    # 已确认没有分红、但本地日线停在更早日期：止损必须照常执行。
    monkeypatch.setitem(pt._CORPORATE_ACTIONS, CODE, ("2026-12-15", [], 0.))
    assert pt._suspected_ex_gap(CODE, {"date": "2026-12-15", "prev_close": 8.}) == ""
    monkeypatch.setitem(pt._CORPORATE_ACTIONS, CODE, ("2026-12-11", [], 0.))
    assert pt._suspected_ex_gap(CODE, quote)


def test_closing_equity_replaces_the_intraday_mark_once(cache, monkeypatch):
    db.paper_account_reset(50000.)
    buy()
    now = [datetime(2026, 12, 11, 14, 59, tzinfo=pt._CHINA_TZ)]
    monkeypatch.setattr(pt, "_now_cn", lambda: now[0])
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **k: {"date": "2026-12-11", "close": 3900.})
    manager = pt.PaperTradingManager()
    monkeypatch.setattr(manager, "_latest_prices_for", lambda codes, live=True: {CODE: {
        "price": 11., "date": "2026-12-11", "quote_ts": "20261211150003", "source": "腾讯行情", "tradable": True}})
    assert not manager.record_closing_equity()
    now[0] = datetime(2026, 12, 11, 15, 2, tzinfo=pt._CHINA_TZ)
    assert manager.record_closing_equity() and not manager.record_closing_equity()
    row = db.paper_equity_load()[-1]
    assert row["day"] == "2026-12-11" and row["total_equity"] == round(50000 - 10005.1 + 11000, 2)


# ---------------------------------------------------------------- 策略与形态

def bars(close, **changes):
    c = np.asarray(close, float)
    o = np.r_[c[0], c[:-1]]
    data = {"o": o, "h": np.maximum(o, c) + .02, "l": np.minimum(o, c) - .02, "c": c, "v": np.full(len(c), 2e7)}
    for key, values in changes.items():
        for i, value in values.items():
            data[key][i] = value
    pct = np.r_[0., (c[1:] / c[:-1] - 1) * 100]
    return engine._fast_indicators_np(data["o"], data["h"], data["l"], data["c"], data["v"], data["c"] * data["v"], pct)


def hits(name, feat, **kwargs):
    return bool(engine._eval_strategies_np(feat, [name], **kwargs))


def test_turtle_requires_the_volume_it_describes():
    close = [10.] * 60 + [10.5]
    assert hits("海龟突破策略", bars(close, v={60: 4e7}))
    assert not hits("海龟突破策略", bars(close, v={60: 1.8e7}))


def test_immortal_guide_needs_an_earlier_shadow_and_a_recovery():
    close = [10. + i * .01 for i in range(60)] + [10.62, 11.3]
    assert hits("仙人指路策略", bars(close, h={60: 11.1}))
    assert not hits("仙人指路策略", bars(close))                        # 之前没有长上影
    assert not hits("仙人指路策略", bars(close, h={60: 11.5}))          # 没有收复上影高点
    assert not hits("仙人指路策略", bars(close[:-1], h={60: 11.1}))     # 长上影当天不算信号


def test_double_bottom_is_not_a_flat_range_breakout():
    down, up = np.linspace(12, 10, 15), np.linspace(10, 11, 8)[1:]
    shape = np.r_[np.full(30, 12.), down, up, np.linspace(11, 10.05, 8)[1:], np.linspace(10.05, 10.9, 6)[1:], 11.2]
    assert hits("W底策略", bars(shape))
    assert not hits("W底策略", bars(np.r_[shape, 11.3]))                # 只报首次突破
    assert not hits("W底策略", bars([10.] * 60 + [10.5]))


def test_2560_needs_fresh_crosses():
    close = [10.] * 58 + [9.9, 9.9, 10.3]
    assert hits("2560战法", bars(close, v={60: 6e7}))
    assert not hits("2560战法", bars(close + [10.35], v={60: 6e7}))     # 前一日已在均线上方
    assert not hits("2560战法", bars(close))


def test_morning_volume_is_not_mistaken_for_shrinkage():
    assert engine.session_fraction("20261230100000") == .125
    assert engine.session_fraction("20261230120000") == .5 == engine.session_fraction("20261230130000")
    assert engine.session_fraction("20261230150000") == 1.
    close = [10.] * 45 + list(np.linspace(10.5, 16.5, 12)) + [16.4, 16.5] * 6
    feat = bars(close, v={68: 6e6})
    assert hits("高旗形整理策略", feat) and not hits("高旗形整理策略", feat, volume_fraction=.125)


def test_wedge_prefilter_never_changes_the_verdict():
    rng = np.random.default_rng(7)
    for _ in range(150):
        n = 90
        t = np.arange(n)
        mid = 20 - .05 * t + rng.normal(0, .05, n)
        width = np.maximum(2.2 - .021 * t, .1)
        close = mid + width * np.sin(t / rng.uniform(1.8, 3.5)) / 2
        high, low = close + .05, close - .05
        volume = np.linspace(2e6, 1e6, n) * rng.uniform(.6, 1.4, n)
        if rng.random() < .5:
            close[-1] = high[-1] = close[-1] + 1.5
            volume[-1] *= 3
        for complete in (True, False):
            args = high, low, close, volume
            expected = engine._detect_falling_wedge(*args, last_bar_complete=complete)
            assert engine._falling_wedge_reason(*args, last_bar_complete=complete) == expected
            assert engine._falling_wedge_reason(*args, last_bar_complete=complete) == expected


def test_new_market_revision_releases_old_arrays(monkeypatch):
    monkeypatch.setattr(engine, "_ARRAY_CACHE", type(engine._ARRAY_CACHE)())
    monkeypatch.setattr(engine, "_FEAT_CACHE", type(engine._FEAT_CACHE)({"x": 1}))
    old, new = ("db", "a", "b", 1, "d", "1"), ("db", "a", "b", 1, "d", "2")
    engine._ARRAY_CACHE[old] = engine._ARRAY_CACHE[new] = {}
    engine._trim_array_cache_locked(new)
    assert list(engine._ARRAY_CACHE) == [new] and not engine._FEAT_CACHE


def test_limit_pillar_follows_the_board_limit():
    n = 40
    c = np.full(n, 10.)
    c[30:] = 11.
    o, v = np.r_[10., c[:-1]], np.full(n, 1e6)
    v[30] = 1.2e6
    args = o, np.maximum(o, c), np.minimum(o, c), c, v, np.full(n, 1e6), 0, "日线"
    def tags(limit):
        return json.dumps(patterns._detect_pillars(*args, np.full(n, limit)), ensure_ascii=False, default=str)
    assert '"limit"' in tags(9.5) and '"limit"' not in tags(19.5)


def test_formation_volume_uses_the_breakout_bar():
    close = np.r_[np.full(20, 9.), 10.5, np.full(9, 10.6)]
    item = {"direction": "up", "neckline": {"i1": 5, "p1": 10., "i2": 15, "p2": 10.}, "points": [{"idx": 5}, {"idx": 15}]}
    assert patterns._neckline_break(item, close, 0) == 20
    assert patterns._neckline_break({"direction": "up"}, close, 0) == 27


# ---------------------------------------------------------------- 图表与缓存

def get(handler, path, query="", **path_params):
    request = Request({"type": "http", "method": "GET", "path": path, "headers": [], "query_string": query.encode(),
                       "path_params": path_params})
    response = asyncio.run(handler(request))
    return json.loads(response.body)


def test_headline_change_is_daily_when_live_quote_is_missing(cache, monkeypatch):
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_kline_daily_stats", lambda *a, **k: {})
    monkeypatch.setattr(web, "_verified_daily_close", lambda *a, **k: None)
    stamps = ["2026-12-24 15:00", "2026-12-25 10:30", "2026-12-25 11:30", "2026-12-25 14:00", "2026-12-25 15:00"]
    frame = history(stamps, close=[10., 10.2, 10.4, 10.9, 11.]).drop(columns=["pctChg"])
    monkeypatch.setattr(sync, "fetch_minute_kline", lambda *a, **k: (frame.copy(), "腾讯分钟K线"))
    ticker = get(web.api_kline, "/api/kline", "interval=60%E5%88%86", code=CODE)["ticker"]
    assert ticker["pctChg"] == 10. and ticker["open"] == 10.2 and ticker["high"] == 11.1 and ticker["low"] == 10.1
    points = [{"idx": 0, "date": "2026-12-25", "time": "15:00", "label": "", "price": 11., "avg": 11., "volume": 1}]
    monkeypatch.setattr(sync, "fetch_fiveday_minute", lambda code: {
        "code": code, "name": "测试", "date": "2026-12-25", "prev_close": 8., "source": "腾讯五日分时", "points": points,
        "days": [{"date": "2026-12-21", "prev_close": 8.}, {"date": "2026-12-25", "prev_close": 10.}]})
    assert get(web.api_fiveday, "/api/fiveday", code=CODE)["ticker"]["pctChg"] == 10.


def test_chart_cache_sees_changes_in_the_middle_of_history():
    days = pd.bdate_range("2026-06-01", periods=80)
    frame = history(days, close=np.linspace(10, 12, 80))
    first = web._build_kline_bars(frame, "日线", False, False, None, code=CODE, name="测试")
    changed = frame.copy()
    changed.loc[40, ["open", "high", "low", "close"]] *= .9
    second = web._build_kline_bars(changed, "日线", False, False, None, code=CODE, name="测试")
    assert json.dumps(first, default=str) != json.dumps(second, default=str)


def test_settings_writes_do_not_invalidate_market_caches(cache):
    db._cache_write(history(["2026-12-10"]))
    version = db._cache_version()
    db._setting_set("unrelated", "1")
    assert db._cache_version() == version
    db._cache_write(history(["2026-12-11"]))
    assert db._cache_version() != version


def test_logout_survives_a_restart(cache, monkeypatch):
    monkeypatch.setattr(web, "_SESSION_EPOCH", None)
    assert web._session_epoch() == 0
    db._setting_set("web_session_epoch", "3")
    monkeypatch.setattr(web, "_SESSION_EPOCH", None)
    assert web._session_epoch() == 3
