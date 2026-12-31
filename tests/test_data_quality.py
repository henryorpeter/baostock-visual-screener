"""Data provenance, trading clock, cache and indicator regression checks."""
from collections import OrderedDict
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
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
import patterns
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


def test_forward_returns_use_exact_market_sessions_and_valid_prices(data_db):
    days = pd.bdate_range('2026-01-05', periods=13).strftime('%Y-%m-%d').tolist()
    first, second, stale = 'sh.600001', 'sh.600002', 'sh.600003'
    with db.connect() as conn:
        conn.executemany('INSERT INTO daily (code,date,close,volume) VALUES (?,?,?,10000)', [
            (code, day, 10. + i if code == first else 10. - i / 10.)
            for code in (first, second, stale) for i, day in enumerate(days)
            if not (code == first and i == 5 or code == stale and i == 0)
        ])
        conn.execute('INSERT INTO daily(code,date,close,volume) VALUES(?,?,?,0)', (first, days[5], 12.))
        conn.execute('UPDATE daily SET close=0 WHERE code=? AND date=?', (second, days[10]))
    hits = pd.DataFrame([{'代码': code, '策略': '测试', '收盘': 10.} for code in (first, second, stale)])
    result = engine.compute_forward_returns(hits, days[0]).iloc[0]
    assert result['5日均涨幅%'] == -5. and result['5日胜率%'] == 0.
    assert result['10日均涨幅%'] == 100. and result['10日胜率%'] == 100.
    assert result['样本数'] == 3 and result['5日样本数'] == result['10日样本数'] == 1


def test_legacy_estimates_are_not_traded_or_promoted_on_turnover_patch(data_db):
    code, day = 'sh.600001', '2026-12-07'
    row = pd.DataFrame([dict(code=code, date=day, open=10., high=11., low=9., close=10.,
                             volume=1000., amount=10000., turn=2., isST='0', pctChg=0.)])
    db._cache_write(row)
    assert pd.isna(db._cache_read(code, day, day).iloc[0].amount)
    assert np.isnan(engine._load_market_arrays_raw(day, day)[code][6][0])
    assert not db.prev_day_summary('2026-12-08')[1][code]['amount']
    # The old cache could also multiply the unadjusted price by reported lots.
    with db.connect() as conn:
        conn.execute("UPDATE daily SET amount=10200,turn=2 WHERE code=?", (code,))
    assert pd.isna(db._cache_read(code, day, day).iloc[0].amount)
    db._cache_write(row.assign(turn_source='同花顺', amount=None))
    assert pd.isna(db._cache_read(code, day, day).iloc[0].amount)
    db._cache_write(row.assign(turn_source='同花顺'))
    assert db._cache_read(code, day, day).iloc[0].amount == 10000.


def test_previous_five_day_gain_requires_six_closes(data_db):
    days = pd.bdate_range('2026-01-05', periods=7).strftime('%Y-%m-%d').tolist()
    with db.connect() as conn:
        conn.executemany('INSERT INTO daily (code,date,close,volume) VALUES (?,?,?,10000)',
                         [('sh.600001', day, 10. + i) for i, day in enumerate(days)])
    assert db.prev_day_summary(days[5])[1]['sh.600001']['gain_5d'] is None
    assert db.prev_day_summary(days[6])[1]['sh.600001']['gain_5d'] == 50.


def test_scan_ignores_suspended_bars_and_unverified_turnover(data_db):
    code = 'sh.600001'
    frame = pd.DataFrame({'code': code, 'date': pd.bdate_range('2026-01-05', periods=121),
                          'open': 10., 'high': 10.1, 'low': 9.9, 'close': 10., 'volume': 1e7,
                          'amount': 1e8, 'pctChg': 0., 'turn': 5., 'turn_source': '核验'})
    frame.loc[120, ['high', 'close', 'pctChg', 'amount', 'volume']] = [10.5, 10.5, 5., 2e8, 2e7]
    def scan(rows, max_turn=100):
        return engine.screen([(code, '测试')], {code: rows}, ['RPS强势突破', '海龟突破策略'], 0, 0, max_turn)

    assert len(scan(frame, 20)[0]) == 2
    frame.loc[120, 'turn_source'] = None
    db._cache_write(frame)
    with db.connect() as conn:
        conn.execute('UPDATE daily SET turn=5, turn_source=NULL WHERE code=?', (code,))
    cached = engine._load_market_arrays_raw('2026-01-01', '2026-12-31')[code]
    for rows in (frame, cached):
        hits, stats = scan(rows, 20)
        assert hits.empty and stats['missing_turn'] == 1
        assert scan(rows)[0]['换手率%'].isna().all()
    for invalid in (0., np.nan):
        frame.loc[120, 'volume'] = invalid
        assert scan(frame)[0].empty
        with db.connect() as conn:
            conn.execute('UPDATE daily SET volume=? WHERE date=(SELECT MAX(date) FROM daily)', (invalid,))
        assert scan(engine._load_market_arrays_raw('2026-01-01', '2026-12-31')[code])[0].empty


def test_missing_volume_is_not_a_zero_or_a_complete_period():
    frame = pd.DataFrame({'date': pd.bdate_range('2026-01-05', periods=30), 'open': 10.,
                          'high': 11., 'low': 9., 'close': 10., 'volume': 1000.})
    frame.loc[28, 'volume'] = np.nan
    daily = charts._resample_kline(frame, '日线')
    assert pd.isna(daily.volume.iloc[28]) and pd.isna(daily.vol_ma5.iloc[-1])
    assert patterns.analyze_kline(daily)['volume']['vol_ratio_5'] is None
    for interval in ('周线', '月线'):
        bars = charts._resample_kline(frame, interval)
        assert pd.isna(bars.volume.iloc[-1]) and bars.volume.iloc[0] > 0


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


@pytest.mark.parametrize("broken", [None, {}, {"data": {"sz002361": {}}},
    {"data": {"sh002361": {"day": []}}}, {"data": {"sz002361": {"day": {}}}},
    {"code": 1, "data": {"sz002361": {"day": []}}}])
def test_historical_request_never_returns_partial_history_after_a_broken_segment(monkeypatch, broken):
    calls = []
    def source(path, params, **kwargs):
        calls.append(params["param"])
        return {"data": {"sz002361": {"day": [["2020-01-02", "10", "10", "11", "9", "100"]]}}} if len(calls) == 1 else broken
    monkeypatch.setattr(sync, "_ifzq_json", source)
    with pytest.raises(RuntimeError, match="分段"):
        sync._history_http("sz.002361", "2020-01-01", "2023-12-31")
    assert len(calls) == 2


def test_unadjusted_seat_chart_preserves_early_bars_without_changing_sync_default(monkeypatch):
    calls = []
    def source(path, params, **kwargs):
        calls.append(params["param"])
        return {"data": {"sz000559": {
            "day": [["1994-01-10", "8.4", "8.75", "9.35", "8.1", "53334"],
                    ["1994-01-11", "8.7", "8.8", "9", "8.5", "100"]],
            "qfqday": [["1994-01-10", "-2.521", "-2.508", "-2.485", "-2.532", "53334"],
                       ["1994-01-11", "10", "10.5", "11", "9", "100"]]}}}
    monkeypatch.setattr(sync, "_ifzq_json", source)
    unadjusted = sync._history_http("sz.000559", "1994-01-10", "1994-01-11", adjustment="")
    default = sync._history_http("sz.000559", "1994-01-10", "1994-01-11")
    assert len(unadjusted) == 2 and unadjusted.iloc[0].open == 8.4
    assert unadjusted.iloc[0].volume == 5333400
    assert len(default) == 1 and default.iloc[0].close == 10.5
    assert calls[0].endswith(",800,") and calls[1].endswith(",800,qfq")
    with pytest.raises(ValueError):
        sync._history_http("sz.000559", "1994-01-10", "1994-01-11", adjustment="bad")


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
    monkeypatch.setattr(sync, "_sina_index_days", lambda *a, **k: [])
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


def test_market_breadth_ignores_suspensions_and_cannot_redate_curve(data_db):
    day = "2020-01-02"
    with db.connect() as conn:
        conn.executemany("INSERT INTO daily(code,date,close,volume,pctChg) VALUES (?,?,?,?,?)", [
            ("sh.600000", day, 10, 100, 1), ("sh.600001", day, 11, 200, 0),
            ("sh.600002", day, 10, 0, 0), ("sh.600003", day, 0, 100, -1),
            ("sh.600000", "2020-01-03", 10, 0, 0), ("sh.600001", "2020-01-03", 10, 100, None)])
        conn.commit()
    breadth = sync._local_latest_breadth()
    assert breadth == dict(trade_date=day, up=1, flat=1, down=0, source="local", quote_status="cached")
    key = ("industry", "net")
    prev = {"market_flow": {"latest": {"date": "2019-12-31"}, "period": "intraday", "points": [{}]}}
    sync._mflow_save_persisted(key, {"breadth": breadth, "trade_date": day}, prev)
    assert sync._mflow_load_persisted(key)[1]["trade_date"] == "2019-12-31"


def test_switching_board_cannot_rewind_market_curve(data_db, monkeypatch):
    day = "2020-01-02"
    def packet(t, main):
        point = {"date": day, "t": t, "main": main}
        return {"source": "eastmoney", "market_flow": {"period": "intraday", "latest": point, "points": [point]}}
    key = ("concept", "net")
    early, close = packet("11:16", 1.), packet("15:00", 2.)
    sync._mflow_save_persisted(key, early, close)
    db._setting_set("mflow_snap_concept_net", json.dumps(early))
    monkeypatch.setattr(sync, "_MFLOW_CACHE", {})
    monkeypatch.setattr(sync, "_MFLOW_SHARED_MEM", {"mflow_ts": 0., "mflow": None, "br_ts": 0., "breadth": None})
    monkeypatch.setattr(sync, "_is_mflow_trading_time", lambda: False)
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: {})
    result = sync.fetch_market_flow(board="concept", force=True)
    assert result["market_flow"]["latest"] == close["market_flow"]["latest"]
    assert result["stale"] and not result["is_live"]
    assert sync._mflow_load_persisted(key)[1]["market_flow"]["latest"]["t"] == "15:00"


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


@pytest.mark.parametrize("meta", [
    {"code": "600002", "market": 1}, {"code": "600001", "market": 0},
    {"code": "600001", "market": True}, {"code": None}, {"market": "invalid"},
])
def test_history_source_rejects_conflicting_em_identity(monkeypatch, meta):
    data = dict(meta, klines=["2026-02-27,10,10,11,9,100,100000,0,1,0,1"])
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: {"data": data})
    with pytest.raises(RuntimeError):
        sync._history_eastmoney("sh.600001", "2026-02-26", "2026-03-02")


@pytest.mark.parametrize("meta", [{"code": "000001", "market": "0"}, {"code": "000001", "market": 0}, {}])
def test_history_source_preserves_em_symbol_and_excludes_invalid_dates(monkeypatch, meta):
    days = ["2026-02-25", "2026-02-27", "2026-02-28", "2026-02-30", "2026-03-1", "2026-03-03"]
    data = dict(meta, klines=[f"{d},10,10,11,9,100,100000,0,1,0,1" for d in days])
    monkeypatch.setattr(sync, "_https_json", lambda *a, **k: {"data": data})
    frame = sync._history_eastmoney("sz.000001", "2026-02-26", "2026-03-02")
    assert frame.code.tolist() == ["sz.000001"]
    assert frame.date.dt.strftime("%Y-%m-%d").tolist() == ["2026-02-27"]


def test_history_source_excludes_bad_dates_before_tencent_previous_close(monkeypatch):
    rows = [[day, price, price, price, price, 100] for day, price in (
        ("2026-02-27", 10), ("2026-02-30", 100), ("2026-02-28", 500),
        ("2026-03-02", 11), ("2026-03-03", 20))]
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sz000001": {"day": rows}}})
    monkeypatch.setattr(sync, "_KLINE_EXT_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_KLINE_EXT_OFFLINE_UNTIL", 0.)
    frame = sync._history_http("sz.000001", "2026-03-02", "2026-03-02")
    assert frame.pctChg.tolist() == pytest.approx([10.])
    chart = sync.fetch_kline_history("sz.000001", end_str="2026-03-02")
    assert chart.date.dt.strftime("%Y-%m-%d").tolist() == ["2026-02-27", "2026-03-02"]


def test_history_source_rejects_baostock_mismatched_symbol_and_bounds(monkeypatch):
    rows = pd.DataFrame({"date": ["2026-02-25", "2026-02-27", "2026-02-30", "2026-03-03"],
                         "code": "sh.600001", "open": 10., "high": 10., "low": 10., "close": 10.,
                         "volume": 1000., "amount": 10000., "turn": .5, "pctChg": 1.})
    monkeypatch.setattr(sync, "bs", SimpleNamespace(query_history_k_data_plus=lambda *a, **kw: rows.copy()))
    monkeypatch.setattr(sync, "_rows", lambda result: result)
    frame = sync._history("sh.600001", "2026-02-26", "2026-03-02")
    assert frame.date.dt.strftime("%Y-%m-%d").tolist() == ["2026-02-27"]
    rows.loc[1, "code"] = "sh.600002"
    with pytest.raises(RuntimeError):
        sync._history("sh.600001", "2026-02-26", "2026-03-02")


def test_history_source_sina_accepts_full_timestamp_but_not_invalid_day_suffix(monkeypatch):
    rows = [{"day": day, "open": price, "high": price, "low": price, "close": price, "volume": 100}
            for day, price in (("2026-02-26", 10), ("2026-02-27junk", 100),
                               ("2026-02-30", 50), ("2026-03-02 15:00:00", 11))]
    def get(url, **kw):
        data = {"data": [{"d": "2026-01-01", "f": "1"}]} if url.endswith("qfq.js") else rows
        return SimpleNamespace(status_code=200, text="callback(" + json.dumps(data) + ")", raise_for_status=lambda: None)
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=get))
    frame = sync._history_sina("sz.000001", "2026-03-02", "2026-03-02")
    assert frame.pctChg.tolist() == pytest.approx([10.])


def test_history_source_month_end_accepts_weekend_cutoff_and_rejects_malformed_request(monkeypatch):
    calls = []
    def data(path, params, **kw):
        calls.append(params["param"])
        return {"data": {"sz000001": {"month": [["2026-02-28", 10, 10, 10, 10, 100]]}}}
    monkeypatch.setattr(sync, "_ifzq_json", data)
    monkeypatch.setattr(sync, "_KLINE_EXT_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_KLINE_EXT_OFFLINE_UNTIL", 0.)
    result = sync.fetch_kline_history("sz.000001", "月线", "2026-02-28")
    assert result.date.dt.strftime("%Y-%m-%d").tolist() == ["2026-02-28"]
    assert sync.fetch_kline_history("sz.000001", "月线", "2026-02-30") is None
    assert len(calls) == 1


def test_source_calendar_strict_remote_uses_only_closed_shanghai_sessions(monkeypatch):
    now = datetime(2026, 3, 2, 6, 59, tzinfo=timezone.utc)
    rows = [["2026-02-26"], ["2026-02-27"], ["2026-02-28"], ["2026-02-30"], ["2026-03-02"],
            ["2026-03-03"], ["2026-3-1"], ["2026-02-27junk"], None, [], [123], "2026-02-27"]
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sh000001": {"day": rows}}})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: pytest.fail("No fallback in strict mode"))
    assert sync._recent_trade_days("2026-03-03", now, True) == ("2026-02-27", "2026-02-26")
    close = now.replace(hour=7, minute=0)
    assert sync._recent_trade_days("2026-03-03", close, True) == ("2026-03-02", "2026-02-27")
    assert sync._recent_trade_days("2026-02-27", close, True) == ("2026-02-27", "2026-02-26")
    rows[:] = [["2026-02-30"], ["2026-03-02"], ["2026-02-27", 1, 1, 1, 1, "inf"]]
    with pytest.raises(RuntimeError):
        sync._recent_trade_days("2026-03-03", now, True)


def test_source_calendar_checks_fallbacks_and_snapshot_dates(data_db, monkeypatch):
    now = datetime(2026, 3, 2, 11, 0, tzinfo=sync._CHINA_TZ)
    days = ["2026-02-26", "2026-02-27", "2026-02-28", "2026-02-30", "2026-03-02", "2026-03-03"]
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-02-31")
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: True)
    monkeypatch.setattr(sync, "_query", lambda fn: pd.DataFrame({"date": days}))
    assert sync._recent_trade_days("2026-03-03", now) == ("2026-02-27", "2026-02-26")
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    with db.connect() as conn:
        conn.executemany("INSERT INTO daily (code,date,close) VALUES ('sh.600001',?,10)", [(d,) for d in days])
    assert sync._recent_trade_days("2026-03-03", now) == ("2026-02-27", "2026-02-26")
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sh000001": {"day": [[d] for d in days]}}})
    assert sync._live_history_day({"a": {"date": "2026-02-30"}, "b": {"date": "2026-02-27"}}, now) == "2026-02-26"


def test_source_calendar_rejects_false_index_identity_and_nontrading_dates(monkeypatch):
    fields = [""] * 31
    fields[2], fields[30] = "000002", "20260227150000"
    def get(*a, **kw):
        return SimpleNamespace(text='v_sh000001="' + "~".join(fields) + '";', raise_for_status=lambda: None)
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=get))
    assert sync._probe_snapshot_date() == ""
    fields[2] = "000001"
    assert sync._probe_snapshot_date() == "2026-02-27"
    fields[30] = "20260228150000"
    assert sync._probe_snapshot_date() == ""


def test_source_calendar_leaders_skip_invalid_volume_and_holiday_probe(monkeypatch):
    rows = [[day, 1, 1, 1, 1, amount] for day, amount in (
        ("2026-02-25", 100), ("2026-2-26", 100), ("2026-02-27", "inf"), ("2026-03-02", 100))]
    monkeypatch.setattr(sync, "_LEADER_SESSION_CACHE", None)
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-02-28")
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sh000001": {"day": rows}}})
    assert sync._leader_sessions(5, datetime(2026, 2, 28, 16, 0)) == ["20260225"]


def _qt_ipo_fields():
    # 2026-12-11：上市第 4 个交易日，有实际成交，腾讯上下限均为 -1。
    qt = [""] * 49
    for index, value in {1: "C猎奇智能", 2: "301661", 3: "460.88", 4: "468.61", 5: "438.24", 6: "38465",
                         30: "20261211161445", 32: "-1.65", 33: "468.00", 34: "433.50", 37: "172359",
                         38: "42.08", 40: "", 47: "-1", 48: "-1"}.items():
        qt[index] = value
    return qt


def test_ipo_universe_retains_unlimited_and_suspended_but_rejects_delisted(monkeypatch):
    ipo = _qt_ipo_fields()
    def response(url, **kwargs):
        lines = []
        for sym in url.partition("q=")[2].split(","):
            if sym == "sz301661":
                row = ipo
            elif sym == "sh688496":
                row = ipo.copy()
                row[1], row[2], row[40] = "*ST清越", "688496", "D"
            elif sym == "sh603213":
                row = ipo.copy()
                row[1], row[2], row[40], row[47], row[48] = "镇洋发展", "603213", "S", "16.23", "13.28"
            elif sym.startswith("sz00"):
                row = ["", "样本", sym[2:], "10.50"]
            else:
                continue
            lines.append(f'v_{sym}="' + "~".join(row) + '";')
        return SimpleNamespace(text="\n".join(lines), raise_for_status=lambda: None)
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=response))
    codes = set(sync._tencent_stock_list().code)
    assert {"sz.301661", "sh.603213"} <= codes
    assert "sh.688496" not in codes


def test_ipo_limit_status_survives_snapshot_minute_orderbook_and_normal_limit_return(monkeypatch):
    code = "sz.301661"
    qt = _qt_ipo_fields()
    def response(url, **kwargs):
        line = 'v_sz301661="' + "~".join(qt) + '";'
        return SimpleNamespace(text=line, content=line.encode("gbk"), raise_for_status=lambda: None)
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=response))
    monkeypatch.setattr(sync, "_INTRADAY_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_OB_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_INTRADAY_OFFLINE_UNTIL", 0.)
    monkeypatch.setattr(sync, "fetch_intraday_ticks", lambda *a: [])
    minute = {"data": {"date": "20261211", "data": ["1500 460.88 38465 1723592654.94"]}, "qt": {"sz301661": qt}}
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sz301661": minute}})
    snap = sync._fetch_tencent_snapshots([code])[code]
    assert not snap["is_delisted"] and snap["volume"] == 3846500 and snap["close"] == 460.88
    view = sync.fetch_intraday_minute(code, include_auction=False)
    book = sync.fetch_live_orderbook(code)
    for quote in (snap, view, view["quote"], book):
        assert quote["no_price_limit"] is True
        assert quote["limit_up"] is None and quote["limit_down"] is None
        assert sync._calc_limit_up(code, qt[1], dict(quote, prev_close=468.61)) == 0.
    qt[40] = "D"
    removed = sync._fetch_tencent_snapshots([code])[code]
    assert removed["is_delisted"] and not removed["no_price_limit"]
    assert sync._calc_limit_up(code, qt[1], removed) == 0.
    qt[1], qt[40], qt[47], qt[48] = "猎奇智能", "", "562.33", "374.89"
    normal = sync._fetch_tencent_snapshots([code])[code]
    assert not normal["no_price_limit"] and not normal["is_delisted"]
    assert (normal["limit_up"], normal["limit_down"]) == (562.33, 374.89)
    assert sync._calc_limit_up(code, qt[1], normal) == 562.33
    assert sync._calc_limit_up(code, qt[1], {"prev_close": 100.}) == 120.


@pytest.mark.parametrize("price,pct", [(120., 20.), (80., -20.)])
def test_ipo_hot_rank_never_reconstructs_a_price_limit(monkeypatch, price, pct):
    code = "sz.301661"
    snap = dict(code=code, date="2026-12-11", quote_ts="20261211161445", name="C猎奇智能",
                close=price, prev_close=100., pctChg=pct, no_price_limit=True, limit_up=None, limit_down=None)
    monkeypatch.setattr(sync, "_HOT_CACHE", {"ts": 0., "day": "", "data": None})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-12-11")
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda *a: [{"rank": 1, "code": code}])
    monkeypatch.setattr(sync, "_fetch_em_hot", lambda *a: [])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {code: snap})
    rank = sync.fetch_hot_ranks(force=True)["ths"][0]
    assert rank["price"] == price and not rank["is_limit_up"] and not rank["is_limit_down"]


def test_ipo_universe_upgrades_the_legacy_cache_once_per_database(data_db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    cached = pd.DataFrame([{"code": f"sz.{i:06}", "code_name": f"样本{i}"} for i in range(4000)])
    db.cache_universe_save(cached)
    current = pd.concat([cached, pd.DataFrame([{"code": "sz.301661", "code_name": "C猎奇智能"}])], ignore_index=True)
    today = datetime.now(sync._CHINA_TZ).date().isoformat()
    attempts = []
    def fetch(day):
        attempts.append(day)
        return (current.iloc[:900] if len(attempts) == 1 else current), day, "测试"
    monkeypatch.setattr(sync, "_fetch_stock_list", fetch)
    with pytest.raises(RuntimeError, match="不完整"):
        sync._get_universe_for_sync(today)
    assert len(db.cache_universe_load()) == 4000
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(sync._get_universe_for_sync, [today] * 3))
    assert all(("sz.301661", "C猎奇智能") in rows for rows, *_ in results)
    assert len(attempts) == 2
    assert len(sync._get_universe_for_sync(today)[0]) == 4001
    assert len(attempts) == 2


def test_ipo_radar_a_rapid_rise_is_not_a_limit_run(data_db):
    radar = sync.IntradayRadar()
    now = datetime(2026, 12, 11, 10, 2, tzinfo=sync._CHINA_TZ)
    code = "sz.301661"
    for second, pct, amount in ((10, 14., 5e7), (30, 15., 6e7), (50, 18., 1e8)):
        snap = dict(date="2026-12-11", code=code, name="C猎奇智能", quote_ts=f"202612111001{second}",
                    no_price_limit=True, limit_up=None, limit_down=None, prev_close=100., close=100. + pct,
                    pctChg=pct, amount=amount, volume=amount / 110., outer_vol=amount / 150., inner_vol=1e5)
        alerts = radar._process_snapshots({code: snap}, second, now)
    assert len(alerts) == 1 and alerts[0]["tag"] == "急速拉升"
    assert alerts[0]["dist_limit"] is None and alerts[0]["hit_limit"] is None


def test_same_size_universe_refresh_removes_only_verified_delistings(data_db, monkeypatch):
    day = "2026-12-11"
    old = [(f"sh.{600000+i}", f"旧股{i}") for i in range(9)]
    current = [("sh.600008", "更新名称")] + [(f"sz.{301660+i}", f"新股{i}") for i in range(8)]
    columns = ["code", "code_name"]
    db.cache_universe_save(pd.DataFrame(old, columns=columns))
    monkeypatch.setattr(sync, "_fetch_stock_list", lambda d: (pd.DataFrame(current, columns=columns), d, "test"))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: day)
    def verify(missing, **kwargs):
        assert missing == old[:-1]
        overrides = [{"status": ""}, {"status": "S", "quote_ts": "20261211150000"}, {"volume": 1.},
                     {"amount": 1.}, {"quote_ts": "20261210150000"}, {"code": "sh.600008"}, {}]
        return {code: dict(dict(code=code, status="D", date=day, quote_ts="20261211093000", volume=0., amount=0.), **change)
                for (code, _), change in zip(missing, overrides)}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", verify)
    expected = dict(old + current)
    del expected["sh.600006"]
    rows, *_ = sync._get_universe_for_sync("2026-12-12")
    assert dict(rows) == dict(db.cache_universe_load()) == expected


def _halt_start(monkeypatch, through="2026-12-08"):
    code, last = "sh.603213", "2026-12-08"
    stock = [(code, "测试")]
    bars = pd.DataFrame([dict(code=code, date=pd.Timestamp(last), open=10., high=10., low=10., close=10.,
                              volume=1000., amount=10000., turn=1., pctChg=0., isST="0", turn_source="test")])
    db._cache_write(bars)
    with db.connect() as conn:
        conn.execute("INSERT INTO sync_meta VALUES(?,?,?)", (code, last, through))
    monkeypatch.setattr(sync, "_GAP_RETRY_AT", OrderedDict())
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    return code, stock, bars


@pytest.mark.parametrize("second_status", ["S", "D"])
def test_checked_halt_advances_one_day_without_fabricating_a_bar_or_repolling(data_db, monkeypatch, second_status):
    code, stock, _ = _halt_start(monkeypatch)
    calls = []
    def quote(requested, **kwargs):
        calls.append(end)
        return {code: dict(code=code, date=end, quote_ts=end.replace("-", "") + ("093000" if status == "D" else "150000"),
                           status=status, volume=0., amount=0.)}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", quote)
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: end)
    monkeypatch.setattr(sync, "_recent_trade_days", lambda day: (end, previous))
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: pytest.fail("no history requests during a verified halt"))
    for previous, end, status in [("2026-12-08", "2026-12-09", "S"), ("2026-12-09", "2026-12-10", second_status)]:
        for _ in range(2):
            result = sync.update_cache(stock, "2026-12-08", end, None)
            assert result["skipped"] == 1 and result["failed"] == result["updated"] == 0
        with db.connect() as conn:
            assert conn.execute("SELECT through_date FROM sync_meta").fetchone() == (end,)
            assert conn.execute("SELECT date FROM daily").fetchall() == [("2026-12-08",)]
    assert calls == ["2026-12-09", "2026-12-10"]


@pytest.mark.parametrize("through, change", [("2026-12-09", {}), ("2026-12-10", {"quote_ts": "20261211145959"}),
                                            ("2026-12-10", {"volume": 1.}), ("2026-12-10", {"status": ""})])
def test_halt_must_not_bridge_unverified_sessions_or_accept_ambiguous_snapshots(data_db, monkeypatch, through, change):
    code, stock, bars = _halt_start(monkeypatch, through)
    end = "2026-12-11"
    snap = dict(code=code, date=end, quote_ts="20261211150000", status="S", volume=0., amount=0.)
    monkeypatch.setattr(sync, "_recent_trade_days", lambda day: (end, "2026-12-10"))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {code: dict(snap, **change)})
    for name in ("_history_eastmoney", "_history_http", "_history_sina"):
        monkeypatch.setattr(sync, name, lambda *a, **k: bars)
    result = sync.update_cache(stock, "2026-12-08", end, None)
    assert result["failed"] == 1 and result["skipped"] == result["updated"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT through_date FROM sync_meta").fetchone() == (through,)
        assert conn.execute("SELECT date FROM daily").fetchall() == [("2026-12-08",)]


def test_resumption_after_suspension_still_validates_and_inserts_traded_day(data_db, monkeypatch):
    code, stock, bars = _halt_start(monkeypatch, "2026-12-10")
    end = "2026-12-11"
    snap = dict(bars.iloc[0], date=end, quote_ts="20261211150000", status="", prev_close=10.)
    monkeypatch.setattr(sync, "_recent_trade_days", lambda day: (end, "2026-12-10"))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {code: snap})
    prices = pd.concat([bars, bars.assign(date=pd.Timestamp(end))], ignore_index=True)
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: prices)
    for name in ("_history_http", "_history_sina"):
        monkeypatch.setattr(sync, name, lambda *a, **k: pytest.fail("valid history was discarded"))
    result = sync.update_cache(stock, "2026-12-08", end, None)
    assert result["updated"] == 1 and result["failed"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT date FROM daily ORDER BY date").fetchall() == [("2026-12-08",), (end,)]
