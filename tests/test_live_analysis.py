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
    ({"close": float("nan")}, "字段无效"),
    ({"turn": True}, "字段无效"),
    ({"prev_close": 9., "pctChg": 16.67}, "复权"),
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


def test_calendar_failure_does_not_trust_the_local_last_date(monkeypatch):
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **kw: {})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: pytest.fail("No local fallback in strict mode"))
    assert sync._live_history_day({CODE: snapshot()}, NOW) == ""
