"""Data provenance, trading clock, cache and indicator regression checks."""
from collections import OrderedDict
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
import uuid

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import charts
import db
import engine
import sync


def test_st_price_limits_and_strategy_context_follow_effective_dates():
    assert sync._price_limit(1.15, .10) == 1.27
    assert sync._price_limit(10.35, .10) == 11.39
    assert sync._price_limit(1.15, -.10) == 1.04
    for code in ("sh.600001", "sz.000001"):
        assert sync._board_limit_ratio(code, "*ST测试", "2026-07-03") == .05
        assert sync._board_limit_ratio(code, "*ST测试", "2026-07-06") == .10
        assert sync._board_limit_ratio(code, "普通股", "2026-07-03") == .10
        context = engine._strategy_limit_context(code, "*ST测试",
            ("2026-07-02", "2026-07-03", "2026-07-06"), np.array([0., 5., 0.]))
        assert context == {"limit_pct": 9.5, "previous_limit_pct": 4.5, "recent_limit": True}
        context = engine._strategy_limit_context(code, "*ST测试",
            ("2026-07-06", "2026-07-07", "2026-07-08"), np.array([0., 5., 0.]))
        assert context["recent_limit"] is False
    assert sync._board_limit_ratio("sz.300001", "*ST测试", "2026-07-03") == .20
    assert sync._board_limit_ratio("bj.430001", "*ST测试", "2026-07-03") == .30


@pytest.fixture
def data_db(monkeypatch):
    tmp_path = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    tmp_path.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "quality.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    try:
        yield
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(tmp_path, ignore_errors=True)


def test_cache_keeps_provenance_only_for_matching_volume(data_db):
    row = pd.DataFrame([{"date": "2026-12-07", "code": "sh.600519", "open": 10., "high": 11.,
        "low": 9., "close": 10.5, "volume": 1000., "amount": 10000., "turn": .35,
        "pctChg": 2., "isST": "0", "turn_source": "东方财富"}])
    db._cache_write(row)
    db._cache_write(row.assign(amount=np.nan, turn=np.nan, turn_source=None))
    cached = db._cache_read("sh.600519", "2026-12-07", "2026-12-07").iloc[0]
    assert cached.turn == .35 and cached.amount == 10000.
    db._cache_write(row.assign(volume=500., amount=np.nan, turn=np.nan, turn_source=None))
    cached = db._cache_read("sh.600519", "2026-12-07", "2026-12-07").iloc[0]
    assert pd.isna(cached.turn) and pd.isna(cached.amount) and cached.turn_source is None
    with pytest.raises(ValueError):
        db._cache_write(row.assign(close=float("inf")))
    assert db._cache_read("sh.600519", "2026-12-07", "2026-12-07").iloc[0].volume == 500.


def test_turnover_prefers_consistent_circulating_share_basis(monkeypatch):
    day = "2026-12-07"
    monkeypatch.setattr(sync, "_em_turnover", lambda *a: {day: (8.85, "东方财富", 74728000, 590000000)})
    monkeypatch.setattr(sync, "_ths_turnover", lambda *a: {day: (7.858, "同花顺", 74728000, 590000000)})
    assert sync.fetch_kline_daily_stats("sz.002361", {day})[day] == (8.85, "东方财富", 590000000)
    monkeypatch.setattr(sync, "_em_turnover", lambda *a: {})
    assert sync.fetch_kline_daily_stats("sz.002361", {day})[day][1] == "同花顺公开日线口径"


def test_historical_request_paginates_requested_dates(monkeypatch):
    calls = []
    def fake_json(path, params, **kwargs):
        parts = params["param"].split(",")
        calls.append(parts)
        return {"data": {"sz002361": {"qfqday": [[parts[2], "10", "10.5", "11", "9", "100"]]}}}
    monkeypatch.setattr(sync, "_ifzq_json", fake_json)
    frame = sync._history_http("sz.002361", "2020-01-01", "2025-12-31")
    assert len(calls) == 4 and calls[-1][3] == "2025-12-31"
    assert calls[0][2] == "2019-12-18"
    assert all(call[4] == "800" for call in calls)
    assert frame.date.max().strftime("%Y") == "2025"
    assert frame.amount.isna().all() and frame.turn.isna().all()


def test_kline_history_cache_respects_historical_cutoff(monkeypatch):
    calls = []
    def fake_json(path, params, **kwargs):
        calls.append(params["param"])
        end = params["param"].split(",")[3]
        return {"data": {"sz002361": {"qfqday": [[end, "10", "10.5", "11", "9", "100"]]}}}
    monkeypatch.setattr(sync, "_ifzq_json", fake_json)
    monkeypatch.setattr(sync, "_KLINE_EXT_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_KLINE_EXT_OFFLINE_UNTIL", 0.)
    for end in ("2023-12-29", "2024-12-31"):
        assert sync.fetch_kline_history("sz.002361", end_str=end).date.iloc[-1].strftime("%Y-%m-%d") == end
    assert len(calls) == 2


def test_scan_indicators_match_chart_and_flat_market():
    rng = np.random.default_rng(7)
    c = np.cumsum(rng.normal(.02, .15, 160)) + 15
    h, l, o, v = c + .2, c - .3, c - .1, np.full(len(c), 1000.)
    frame = pd.DataFrame({"date": pd.bdate_range("2026-01-01", periods=len(c)), "open": o,
        "high": h, "low": l, "close": c, "volume": v, "amount": c * v, "pctChg": 1.})
    feat = engine._fast_indicators_np(o, h, l, c, v, c * v, np.ones(len(c)))
    kdf = charts._resample_kline(frame, "日线")
    for actual, expected in ((feat[12], charts._rsi_series(frame.close, 14)),
                             (feat[15], kdf.kdj_k), (feat[16], kdf.kdj_d)):
        np.testing.assert_allclose(actual, expected.iloc[-len(actual):], atol=1e-10)
    flat = frame.assign(open=10., high=10., low=10., close=10.)
    kdf = charts._resample_kline(flat, "日线")
    assert kdf.kdj_k.iloc[-1] == pytest.approx(50.) and kdf.kdj_d.iloc[-1] == pytest.approx(50.)
    assert kdf.rsi6.iloc[-1] == 50.


def test_trading_clock_uses_shanghai_and_partial_sync_still_runs():
    utc = datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc)
    assert sync._is_radar_trading_time(utc) and sync._is_mflow_trading_time(utc)
    manager = sync.AutoSyncManager()
    run, _ = manager.should_run_today(datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc),
        local_status={"newest": "2026-12-08"},
        cfg={"enabled": True, "sync_time": "15:35", "last_date": "2026-12-07"})
    assert run


def test_unknown_trading_calendar_never_marks_requested_day_complete(data_db, monkeypatch):
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {}})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "")
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    with pytest.raises(RuntimeError, match="无法确认"):
        sync._recent_trade_days("2026-12-08")


def test_real_stock_curve_survives_restart_but_not_next_session(data_db, monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 12, 8, 16, 0, tzinfo=sync._CHINA_TZ)
        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)
    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(sync, "_SFLOW_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_fetch_em_stock_dist", lambda *a: None)
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: {"data": {"code": "002361", "market": 0,
        "name": "神剑股份", "klines": ["2026-12-08 15:00,32955343,-37262422,4307081,20718556,12236787"]}})
    live = sync.fetch_stock_intraday_flow("sz.002361")
    assert live["latest"]["main"] == 3295.5343 and live["intraday_status"] == "available"
    sync._SFLOW_CACHE.clear()
    def offline(*a, **k):
        raise RuntimeError("offline")
    monkeypatch.setattr(sync, "_https_json", offline)
    cached = sync.fetch_stock_intraday_flow("sz.002361")
    assert cached["intraday_status"] == "cached" and cached["updated_at"] == live["updated_at"]
    assert cached["intraday_error"] and cached["intraday_source"] == "东方财富"
    Clock.current = datetime(2026, 12, 9, 10, 0, tzinfo=sync._CHINA_TZ)
    sync._SFLOW_CACHE.clear()
    unavailable = sync.fetch_stock_intraday_flow("sz.002361")
    assert unavailable["intraday_status"] == "unavailable" and not unavailable["points"]
    Clock.current = datetime(2026, 12, 12, 10, 0, tzinfo=sync._CHINA_TZ)
    sync._SFLOW_CACHE.clear()
    closed = sync.fetch_stock_intraday_flow("sz.002361")
    assert closed["intraday_status"] == "last_session" and closed["trade_date"] == "2026-12-08"


def test_incomplete_universe_keeps_existing_pool(data_db, monkeypatch):
    stocks = pd.DataFrame([{"code": f"sh.{600000+i}", "code_name": str(i)} for i in range(1000)])
    db.cache_universe_save(stocks)
    monkeypatch.setattr(sync, "_fetch_stock_list", lambda *a: (stocks.iloc[:500], "2026-12-08", "test"))
    with pytest.raises(RuntimeError, match="列表明显不完整"):
        sync._get_universe_for_sync("2026-12-08", force=True)
    assert len(db.cache_universe_load()) == 1000
    with pytest.raises(ValueError):
        db.cache_universe_save(stocks.iloc[:0])


def test_sina_never_marks_recent_unadjusted_data_as_old_history(monkeypatch):
    class Response:
        status_code = 200
        def __init__(self, text):
            self.text = text
        def raise_for_status(self):
            pass
    factor = Response('factor({"data":[{"d":"2020-01-01","f":"1"}]})')
    bars = Response('callback(' + json.dumps([{"day": "2026-12-07", "open": "10",
        "high": "11", "low": "9", "close": "10.5", "volume": "1000"}]) + ')')
    class Session:
        def get(self, url, **kwargs):
            return factor if url.endswith("qfq.js") else bars
    monkeypatch.setattr(sync, "_http_session", Session)
    with pytest.raises(RuntimeError, match="未覆盖"):
        sync._history_sina("sz.002361", "2020-01-01", "2020-12-31")
    factor.status_code = 404
    with pytest.raises(RuntimeError, match="前复权因子请求失败"):
        sync._history_sina("sz.002361", "2020-01-01", "2026-12-08")


def test_market_curve_outage_preserves_original_trading_day(data_db, monkeypatch):
    today = datetime.now(sync._CHINA_TZ).date().isoformat()
    old = {"available": True, "source": "eastmoney", "trade_date": "2020-01-02",
        "is_live": True, "market_flow": {"period": "intraday",
        "latest": {"date": "2020-01-02", "t": "15:00", "main": 1.},
        "points": [{"date": "2020-01-02", "t": "15:00", "main": 1.}]}}
    monkeypatch.setattr(sync, "_MFLOW_CACHE", {})
    monkeypatch.setattr(sync, "_MFLOW_SHARED_MEM", {"mflow_ts": 0., "mflow": None, "br_ts": 0., "breadth": None})
    monkeypatch.setattr(sync, "_mflow_load_persisted", lambda *a: (old, None))
    monkeypatch.setattr(sync, "_is_mflow_trading_time", lambda *a: True)
    monkeypatch.setattr(sync, "_fetch_em_day_flow", lambda *a, **k: None)
    def offline(*a, **k):
        raise RuntimeError("offline")
    monkeypatch.setattr(sync, "_https_json", offline)
    result = sync.fetch_market_flow(force=True)
    assert result["trade_date"] != today and result["trade_date"] == "2020-01-02"
    assert not result["is_live"] and result["stale"]
    assert result["market_flow"]["status"] == "last_session"


def test_star_board_orderbook_scales_shares_to_lots_and_pre_auction_not_cached(monkeypatch):
    qt = [""] * 30
    qt[2] = "688981"
    qt[7], qt[8] = "12000", "8000"
    for i in range(5):
        qt[9 + i * 2], qt[10 + i * 2] = "50.00", "2000"
        qt[19 + i * 2], qt[20 + i * 2] = "50.10", "1000"
    ob_star = sync._parse_orderbook_from_qt(qt, symbol="688981")
    assert ob_star["bids"][0]["lots"] == 20 and ob_star["bids"][0]["amt_wan"] == 10.0
    assert ob_star["outer_vol"] == 120 and ob_star["inner_vol"] == 80
    ob_main = sync._parse_orderbook_from_qt(qt, symbol="600519")
    assert ob_main["bids"][0]["lots"] == 2000 and ob_main["bids"][0]["amt_wan"] == 1000.0

    class EarlyClock(datetime):
        @classmethod
        def now(cls, tz=None):
            dt = datetime(2026, 12, 9, 9, 10, tzinfo=sync._CHINA_TZ)
            return dt.astimezone(tz) if tz else dt.replace(tzinfo=None)

    monkeypatch.setattr(sync, "datetime", EarlyClock)
    monkeypatch.setattr(sync, "_CCA_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_urllib_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("pre-09:15 must not fetch")))
    assert sync.fetch_intraday_auction_curve("sh.600519", trade_date="2026-12-09") == []
    assert len(sync._CCA_CACHE) == 0


def test_loose_index_scan_status_and_string_date_resample_cci(data_db):
    rows = []
    for code in ("sh.600001", "sh.600519", "sz.000001"):
        for d in ("2026-12-01", "2026-12-02", "2026-12-08"):
            rows.append({"date": d, "code": code, "open": 10.0, "high": 11.0, "low": 9.5,
                         "close": 10.5, "volume": 1000.0, "amount": 10500.0, "turn": 1.0, "pctChg": 0.5, "isST": "0"})
    db._cache_write(pd.DataFrame(rows))
    st = db.cache_status(force=True)
    assert st["stocks"] == 3 and st["rows"] == 9 and st["earliest"] == "2026-12-01" and st["newest"] == "2026-12-08"

    dates = pd.bdate_range("2026-01-01", periods=50).strftime("%Y-%m-%d")
    c = np.linspace(10.0, 15.0, 50) + np.sin(np.arange(50))
    df = pd.DataFrame({"date": dates, "open": c - 0.1, "high": c + 0.3, "low": c - 0.3, "close": c, "volume": 1e5})
    wk = charts._resample_kline(df, "周线")
    assert not wk.empty and "cci" in wk.columns
    kdf = charts._resample_kline(df, "日线")
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    tp_ma = tp.rolling(14).mean()
    mad_ref = tp.rolling(14).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    cci_ref = (tp - tp_ma) / (0.015 * mad_ref.replace(0, np.nan))
    np.testing.assert_allclose(kdf["cci"].iloc[13:], cci_ref.iloc[13:], atol=1e-10)
