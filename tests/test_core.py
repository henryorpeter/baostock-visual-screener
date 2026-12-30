"""KLineRadar 核心模块 pytest 回归测试套件。

运行：pytest -v
"""
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import sqlite3
import sys
import uuid

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import charts
import db
import engine
import sync


@pytest.fixture
def isolated_db(monkeypatch):
    """为每个数据库/同步测试隔离独立的临时 SQLite 库，绝不污染本地行情缓存。"""
    tmp_dir = ROOT / ".pytest_tmp" / uuid.uuid4().hex
    tmp_dir.mkdir(parents=True, exist_ok=True)
    test_db = tmp_dir / "test_cache.sqlite3"
    monkeypatch.setattr(db, "CACHE_DB", test_db)
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    monkeypatch.setattr(sync, "fetch_kline_daily_stats", lambda *a: {})
    db._invalidate_status_cache()
    db._init_cache()
    try:
        yield test_db
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _make_ohlcv(n=140, seed=42, trend=0.002, start="2026-01-02", code="sh.600000"):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start=start, periods=n)
    rets = rng.normal(trend, 0.018, size=n)
    close = 10.0 * np.cumprod(1.0 + rets)
    open_ = close * (1.0 + rng.normal(0.0, 0.006, size=n))
    high = np.maximum(open_, close) * (1.0 + rng.uniform(0.001, 0.015, size=n))
    low = np.minimum(open_, close) * (1.0 - rng.uniform(0.001, 0.015, size=n))
    vol = rng.uniform(1e6, 5e6, size=n)
    amt = close * vol
    turn = rng.uniform(1.0, 6.0, size=n)
    pct = pd.Series(close).pct_change().mul(100.0).fillna(0.0).to_numpy()
    return pd.DataFrame({
        "date": dates,
        "code": code,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": vol,
        "amount": amt,
        "turn": turn,
        "turn_source": "Baostock",
        "pctChg": pct,
        "isST": "0",
    })


# ==================== 1. db.py tests ====================

def test_db_schema_indexes_and_settings(isolated_db):
    with sqlite3.connect(isolated_db) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        idxs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"daily", "sync_meta", "stock_names", "app_settings", "watchlist"}.issubset(tables)
    assert "idx_daily_date" in idxs
    assert "idx_daily_code_date" not in idxs

    db.save_auto_sync_config(False, "16:00")
    cfg = db.get_auto_sync_config()
    assert cfg["enabled"] is False
    assert cfg["sync_time"] == "16:00"


def test_watchlist_latest_traded_bar_preserves_missing_and_suspended(isolated_db):
    import web_server
    codes = ["sh.600001", "sh.600002", "sh.600003", "sh.600004"]
    for code in codes:
        db.watchlist_add(code, code)
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO daily(code,date,close,pctChg,turn,turn_source,volume,amount) VALUES(?,?,?,?,?,?,?,?)", [
                (codes[0], "2026-12-14", 10., 1., 3., "test", 1000., 10000.),
                (codes[0], "2026-12-15", 11., 10., 4., "test", 1000., 11000.),
                (codes[0], "2026-12-16", 11., 0., 0., "test", 0., 0.),
                (codes[1], "2026-12-16", 20., 2., 7., "", 1000., None),
                (codes[2], "2026-12-16", 30., 0., 0., "test", 0., 0.),
            ])
    items = web_server._watchlist_with_quotes()
    assert [item["code"] for item in items] == [row[0] for row in db.watchlist_load()]
    by_code = {item["code"]: item for item in items}
    assert by_code[codes[0]]["date"] == "2026-12-15" and by_code[codes[0]]["close"] == 11.
    assert by_code[codes[0]]["turn"] == 4. and by_code[codes[0]]["pctChg"] == 10.
    assert by_code[codes[1]]["date"] == "2026-12-16" and by_code[codes[1]]["turn"] is None
    assert by_code[codes[1]]["amount_yi"] is None
    for code in codes[2:]:
        assert by_code[code]["date"] == "" and by_code[code]["close"] is None


def test_db_cache_read_write_status_and_watchlist(isolated_db):
    df = _make_ohlcv(n=30, code="sh.600519")
    db._cache_write(df)
    read_back = db._cache_read("sh.600519", "2026-01-01", "2026-12-31")
    assert len(read_back) == 30

    st1 = db.cache_status(force=True)
    assert st1["stocks"] == 1 and st1["rows"] == 30
    st2 = db.cache_status()
    assert st2 == st1

    rows, newest, rev1 = db._cache_version()
    assert rows == 30 and newest != "" and rev1 != "0"
    # 覆写同区间数据（模拟除权前复权回补，行数与最新日期不变）必须刷新 cache_rev 使内存选股缓存失效
    df_adj = df.copy()
    df_adj[["open", "high", "low", "close"]] *= 0.5
    db._cache_write(df_adj)
    rows2, newest2, rev2 = db._cache_version()
    assert rows2 == rows and newest2 == newest and rev2 != rev1

    # Watchlist CRUD
    db.watchlist_add("sh.600519", "贵州茅台")
    wl = db.watchlist_load()
    assert len(wl) == 1 and wl[0][0] == "sh.600519"
    db.watchlist_remove("sh.600519")
    assert db.watchlist_load() == []

    # Universe save / load
    uni = pd.DataFrame([{"code": "sh.600519", "code_name": "贵州茅台"}])
    db.cache_universe_save(uni)
    assert db.cache_universe_load() == [("sh.600519", "贵州茅台")]
    import web_server as web
    assert web._get_universe_cached() == [("sh.600519", "贵州茅台")]
    db.cache_universe_save(pd.DataFrame([("sh.600519", "新名称"), ("sz.000001", "另一只")], columns=uni.columns))
    assert web._get_universe_cached() == [("sh.600519", "新名称"), ("sz.000001", "另一只")]
    status = db.cache_status()
    assert (status["stocks"], status["named"], status["newest_named"]) == (1, 2, 1)


def test_invalid_price_relationships_cannot_enter_cache(isolated_db):
    frame = _make_ohlcv(n=30)
    frame.loc[0, "high"] = frame.loc[0, "low"] / 2
    with pytest.raises(ValueError, match="高低开收"):
        db._cache_write(frame)
    assert db.cache_status(force=True)["rows"] == 0
    assert len(sync._sanitize_ohlcv(frame)) == len(frame) - 1


# ==================== 2. engine.py tests ====================

def test_numpy_indicators_match_pandas_exactly():
    df = _make_ohlcv(n=150, seed=7)
    pd_feat = engine.indicators(df)
    np_feat = engine._fast_indicators_np(
        df["open"].to_numpy(),
        df["high"].to_numpy(),
        df["low"].to_numpy(),
        df["close"].to_numpy(),
        df["volume"].to_numpy(),
        df["amount"].to_numpy(),
        df["pctChg"].to_numpy(),
    )
    assert np_feat is not None
    # feat order: o, h, l, c, v, amt, pct, ma5, ma10, ma20, ma25, ma60, rsi, macd, sig, k, d, vol_ma5, vol_ma20
    _, _, _, _, _, _, _, ma5, ma10, ma20, ma25, ma60, rsi, macd, sig, k, d, v5, v20 = np_feat
    assert len(ma5) == len(pd_feat)
    for arr, col in (
        (ma5, "ma5"), (ma10, "ma10"), (ma20, "ma20"), (ma25, "ma25"),
        (rsi, "rsi"), (macd, "macd"), (sig, "signal"), (k, "k"), (d, "d"),
        (v5, "vol_ma5"), (v20, "vol_ma20"),
    ):
        np.testing.assert_allclose(arr, pd_feat[col].to_numpy(), rtol=1e-9, atol=1e-9, equal_nan=True)
    np.testing.assert_allclose(ma60, pd_feat["ma60"].to_numpy(), rtol=1e-9, atol=1e-9, equal_nan=True)


def test_untrimmed_indicators_match_every_historical_prefix():
    frame = _make_ohlcv(n=180, seed=71)
    raw = [frame[col].to_numpy() for col in ("open", "high", "low", "close", "volume", "amount", "pctChg")]
    full = engine._fast_indicators_np(*raw, trim=False)
    assert len(full[3]) == len(frame)
    for stop in (65, 80, 110, 150, 180):
        prefix = engine._fast_indicators_np(*(a[:stop] for a in raw))
        for actual, expected in zip(full, prefix):
            np.testing.assert_allclose(actual[24:stop], expected, rtol=1e-12, atol=1e-12, equal_nan=True)
        pattern_bars = tuple(a[:stop] for a in (raw[1], raw[2], raw[3], raw[4]))
        assert engine._eval_strategies_np(tuple(a[:stop] for a in full), list(engine.STRATEGIES), pattern_bars=pattern_bars) == engine._eval_strategies_np(prefix, list(engine.STRATEGIES), pattern_bars=pattern_bars)


def test_falling_wedge_strategy_ready_breakout_failures_and_api(isolated_db, monkeypatch):
    import web_server as web

    strategy = "下降楔形策略"
    knots = [(0, 16.), (6, 18.), (14, 13.), (22, 16.4), (30, 12.6),
             (38, 14.8), (46, 12.2), (54, 13.2), (62, 11.8)]
    base = np.r_[np.full(35, 16.), np.interp(np.arange(63), *zip(*knots))]

    def bars(tail):
        close = np.r_[base, tail]
        frame = _make_ohlcv(n=len(close))
        frame["date"] = pd.bdate_range(end="2026-12-16", periods=len(close))
        frame["open"], frame["close"] = close, close
        frame["high"], frame["low"] = close + .08, close - .08
        frame["volume"] = 3e6
        if 12.8 in tail:
            frame.loc[len(base) + tail.index(12.8), "volume"] = 4.2e6
        frame["amount"] = close * frame["volume"]
        frame["pctChg"] = np.r_[0., np.diff(close) / close[:-1] * 100]
        return frame

    def reason(frame, last_bar_complete=True):
        return engine._falling_wedge_reason(*(frame[col].to_numpy() for col in ("high", "low", "close", "volume")),
                                           last_bar_complete=last_bar_complete)

    ready = bars([11.9, 12.2, 12.1])  # 阴线也可临近上沿。
    broken = bars([11.9, 12., 12.8, 12.7])
    assert strategy in engine.STRATEGY_GROUPS["形态反转"]["items"]
    assert reason(ready).startswith("准备突破")
    assert reason(broken).startswith("已突破 · 放量站稳 2 个收盘")
    assert reason(broken, last_bar_complete=False) is None
    assert "站稳 2 个收盘" in reason(bars([11.9, 12., 12.8, 12.7, 12.6]), last_bar_complete=False)
    assert "站稳 5 个收盘" in reason(bars([11.9, 12., 12.8, 12.5, 12.4, 12.4, 12.4]))
    for tail in ([11.9, 12., 12.8],  # 突破当天不抢跑。
                 [11.9, 12., 13.6],  # 已涨离上沿。
                 [11.7, 11.6, 11.5],  # 向下破位。
                 [11.9, 12., 12.8, 11.7, 12.4],  # 突破后失守。
                 [11.9, 12., 12.8, 12.1, 12.4],  # 小幅跌回突破位也不能算站稳。
                 [11.9, 12., 12.8, 12.5, 12.4, 12.4, 12.4, 12.4]):  # 信号过期。
        assert reason(bars(tail)) is None
    no_volume = broken.copy()
    no_volume["volume"] = 3e6
    assert reason(no_volume) is None
    late_volume = no_volume.copy()
    late_volume.loc[len(late_volume) - 1, "volume"] = 9e6
    assert reason(late_volume) is None  # 后来放量不能补成突破当天放量。
    expanding = ready.copy()
    expanding.loc[len(expanding) - 5:, "volume"] = 6e6
    assert reason(expanding) is None
    intraday = expanding.copy()
    intraday.loc[len(intraday) - 1, "volume"] = 1e4
    assert reason(intraday, last_bar_complete=False) is None  # 未收盘的小成交量不能伪装成缩量。
    flat = ready.copy()
    flat["high"], flat["low"], flat["close"] = 10.1, 9.9, 10.
    assert reason(flat) is None
    tiny = ready.copy()
    tiny[["high", "low", "close"]] *= .00001
    assert reason(tiny) is None  # 价格精度不足以区分上下沿时，不计算距离百分比。
    for col, value in (("high", np.nan), ("low", 0.), ("close", 99.), ("volume", np.nan), ("volume", 0.)):
        invalid = ready.copy()
        invalid.loc[50, col] = value
        assert reason(invalid) is None
    assert reason(ready.iloc[-60:]) is None
    assert engine._falling_wedge_reason(*(ready[col].to_numpy() for col in ("high", "low", "close")), ready.volume.to_numpy()[:-1]) is None

    codes = [("sh.600000", "楔形测试")]
    result, _ = engine.screen(codes, {codes[0][0]: ready}, [strategy], 0, 0, 100)
    assert len(result) == 1 and result.iloc[0]["信号说明"].startswith("准备突破")
    assert engine.screen(codes, {codes[0][0]: ready}, [strategy], 2, 0, 100)[0].empty
    arrays = (tuple(ready.date.dt.strftime("%Y-%m-%d")), *(ready[col].to_numpy() for col in
              ("open", "high", "low", "close", "volume", "amount", "turn", "pctChg")))
    array_result, _ = engine.screen(codes, {codes[0][0]: arrays}, [strategy], 0, 0, 100)
    pd.testing.assert_frame_equal(result, array_result)

    # 用未来完整指标的历史前缀，必须和只提供当时数据的结果一致。
    future = bars([11.9, 12., 12.8, 12.7, 15., 17.])
    raw = [future[col].to_numpy() for col in ("open", "high", "low", "close", "volume", "amount", "pctChg")]
    full = engine._fast_indicators_np(*raw, trim=False)
    stop = len(broken)
    actual = engine._eval_strategies_np(tuple(a[:stop] for a in full), [strategy])
    prefix = engine._fast_indicators_np(*(a[:stop] for a in raw), trim=False)
    assert actual == engine._eval_strategies_np(prefix, [strategy]) == [(strategy, reason(broken))]

    db._cache_write(ready)
    monkeypatch.setattr(web, "_today", lambda: datetime(2026, 12, 17).date())
    monkeypatch.setattr(web, "_get_universe_cached", lambda: codes)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: pytest.fail("Historical wedge must not fetch live quotes"))
    response, error = web._run_screen_core({"strategies": [strategy], "end": "2026-12-16", "live": False})
    assert error is None and len(response["signals"]) == len(response["aggregated"]) == 1
    assert response["signals"][0]["reason"] == response["aggregated"][0]["reasons"][strategy] == reason(ready)
    assert response["aggregated"][0]["signal_date"] == "2026-12-16"


def test_swings_keep_confirmed_edges_of_equal_price_plateaus():
    import patterns
    highs = np.array([1., 1., 3., 3., 3., 2., 1., 4.])
    upper, lower = patterns._swing_points(highs, 10. - highs, 2)
    assert upper == [(2, 3.), (4, 3.)]
    assert lower == [(2, 7.), (4, 7.)]


def test_drawing_fast_path_preserves_all_consumed_analysis():
    import patterns
    frame = _make_ohlcv(n=180, seed=27)
    full = charts._resample_kline(frame, "日线")
    fast = charts._resample_kline(frame, "日线", for_drawing=True)
    for col in ("atr14", "dif", "dea", "macd_hist", "vol_ma5", "vol_ma10", "obv", "obv_ma30"):
        np.testing.assert_allclose(fast[col], full[col], rtol=1e-12, atol=1e-12, equal_nan=True)
    full_analysis = patterns.analyze_kline(full)
    fast_analysis = patterns.analyze_kline(fast, for_drawing=True)
    for key in ("sr", "channel", "box", "chan", "volume"):
        assert fast_analysis[key] == full_analysis[key]


def test_market_ranges_keep_features_and_concurrent_loads_share_work(isolated_db, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    frame = _make_ohlcv(n=90, seed=27)
    db._cache_write(frame)
    engine._ARRAY_CACHE.clear()
    engine._FEAT_CACHE.clear()
    first, last = frame.date.iloc[0].strftime("%Y-%m-%d"), frame.date.iloc[-1].strftime("%Y-%m-%d")
    version = db._cache_version()
    calls = []
    original = engine._load_market_arrays_raw
    entered, release = threading.Event(), threading.Event()
    def slow_load(start, end):
        calls.append((start, end))
        entered.set()
        assert release.wait(3)
        return original(start, end)
    monkeypatch.setattr(engine, "_load_market_arrays_raw", slow_load)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(engine.load_market_arrays, first, last, *version)
        assert entered.wait(3)
        b = pool.submit(engine.load_market_arrays, first, last, *version)
        release.set()
        market = a.result(3)
        assert b.result(3) is market
    assert calls == [(first, last)]
    feat = engine._cached_indicators("sh.600000", market["sh.600000"])
    engine.load_market_arrays("2025-01-01", last, *version)
    assert engine._cached_indicators("sh.600000", market["sh.600000"]) is feat
    assert not market["sh.600000"][4].flags.writeable
    import web_server as web
    web._cache_analysis_put("sh.600000", "日线", last, "测试", {}, {}, version)
    assert web._cache_analysis_get("sh.600000", "日线", last) is not None
    assert db.cache_status()["rows"] == 90
    with db.connect() as conn:
        conn.execute("DELETE FROM daily WHERE date=?", (first,))
        conn.execute("UPDATE app_settings SET value='external-writer' WHERE key='cache_rev'")
    assert db.cache_status()["rows"] == 89
    assert db._cache_version()[2] == "external-writer", "External updates must invalidate caches immediately"
    assert web._cache_analysis_get("sh.600000", "日线", last) is None
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600000", "code_name": "新名称"}]))
    assert db._cache_version()[2] != "external-writer", "Universe/name changes must invalidate result caches"


def test_board_thresholds_and_export_formatters():
    assert engine._limit_pct_threshold("sh.600519") == 9.5
    assert engine._limit_pct_threshold("sz.000001") == 9.5
    assert engine._limit_pct_threshold("sz.300750") == 19.5
    assert engine._limit_pct_threshold("sh.688981") == 19.5
    assert engine._limit_pct_threshold("bj.430047") == 29.5
    assert engine._is_gem_or_star("sz.300750") is True
    assert engine._is_gem_or_star("sh.600519") is False

    assert engine._format_tdx_ebk(["sh.600467", "sz.002771", "sh.600467"]) == b"1600467\r\n0002771\r\n"
    assert engine._format_plain_codes(["sh.600467", "sz.002771", "sh.600467"]) == "600467\n002771"


def test_screen_filters_and_golden_triangle_distinctness():
    # 构造一只确定触发“金叉不绿 + 阻力位突破 + 海龟突破”的主板股、一只 ST 股和一只创业板股
    base = _make_ohlcv(n=130, seed=11, trend=0.001)
    # 最后一根 K 线强放量阳线突破前 20 日高点且成交额 > 2 亿
    base.iloc[-1, base.columns.get_loc("open")] = base["close"].iloc[-2] * 1.01
    base.iloc[-1, base.columns.get_loc("close")] = base["high"].iloc[-21:-1].max() * 1.04
    base.iloc[-1, base.columns.get_loc("high")] = base["close"].iloc[-1] * 1.01
    base.iloc[-1, base.columns.get_loc("low")] = base["open"].iloc[-1] * 0.99
    base.iloc[-1, base.columns.get_loc("volume")] = base["volume"].iloc[-21:-1].mean() * 3.0
    base.iloc[-1, base.columns.get_loc("amount")] = 2.5e8
    base.iloc[-1, base.columns.get_loc("turn")] = 5.0
    base.iloc[-1, base.columns.get_loc("pctChg")] = 6.5

    frames = {
        "sh.600100": base.copy(),
        "sh.600101": base.copy(),
        "sz.300100": base.copy(),
    }
    codes = [
        ("sh.600100", "正常测试股"),
        ("sh.600101", "*ST风险股"),
        ("sz.300100", "创业测试股"),
    ]
    res, stats = engine.screen(
        codes, frames, ["海龟突破策略", "阻力位突破策略"],
        min_change=0.0, min_turn=0.0, max_turn=20.0,
        on_progress=lambda *a, **k: None,
        exclude_st=True, exclude_gem_star=True, min_amount=1.0,
    )
    assert stats["filtered"] == 2
    assert set(res["代码"]) == {"sh.600100"}
    assert set(res["策略"]) == {"海龟突破策略", "阻力位突破策略"}
    assert "成交额(亿)" in res.columns


def test_compute_forward_returns_with_resonance(isolated_db):
    df_up = _make_ohlcv(n=25, seed=1, trend=0.015, code="sh.600100")
    df_up["close"] = np.linspace(10.0, 14.0, 25)
    df_dn = _make_ohlcv(n=25, seed=2, trend=-0.01, code="sh.600101")
    df_dn["close"] = np.linspace(10.0, 8.0, 25)
    for frame in (df_up, df_dn):
        frame["high"] = frame[["open", "close"]].max(axis=1) * 1.01
        frame["low"] = frame[["open", "close"]].min(axis=1) * .99
    db._cache_write(pd.concat([df_up, df_dn], ignore_index=True))

    sig_date = df_up["date"].iloc[5].strftime("%Y-%m-%d")
    res_df = pd.DataFrame([
        {"策略": "海龟突破策略", "代码": "sh.600100", "名称": "A", "收盘": float(df_up["close"].iloc[5])},
        {"策略": "阻力位突破策略", "代码": "sh.600100", "名称": "A", "收盘": float(df_up["close"].iloc[5])},
        {"策略": "海龟突破策略", "代码": "sh.600101", "名称": "B", "收盘": float(df_dn["close"].iloc[5])},
    ])
    fwd = engine.compute_forward_returns(res_df, sig_date)
    assert not fwd.empty
    assert "★ 多策略共振 (≥2)" in fwd["策略"].tolist()
    res_row = fwd[fwd["策略"] == "★ 多策略共振 (≥2)"].iloc[0]
    assert res_row["样本数"] == 1 and res_row["5日胜率%"] == 100.0 and res_row["5日均涨幅%"] > 0


# ==================== 3. charts.py tests ====================

def test_charts_resample_indicators_and_formatters():
    df = _make_ohlcv(n=120, seed=5)
    for iv in ("日线", "周线", "月线"):
        kdf = charts._resample_kline(df, iv)
        assert not kdf.empty and "time" in kdf.columns

    kdf_all = charts._resample_kline(df, "日线")
    for col in (
        "ma5", "ma20", "ema12", "ema60", "boll_up", "boll_dn", "bbi", "sar", "kc_up", "kc_dn",
        "vol_ma5", "dif", "dea", "macd_hist",
        "kdj_k", "kdj_d", "kdj_j", "rsi6", "rsi12", "rsi24",
        "wr10", "wr6", "cci", "obv", "obv_ma30", "atr14",
    ):
        assert col in kdf_all.columns and kdf_all[col].dropna().size > 50

    assert charts._fmt_amount(1.09e12) == "1.09 万亿"
    assert charts._fmt_amount(2.5e8) == "2.50 亿"
    assert charts._fmt_amount(3.2e4) == "3 万"
    assert charts._fmt_volume(1.5e6) == "1.50 M"


# ==================== 4. sync.py unit tests ====================

def test_sync_recent_trade_days_and_auto_sync_schedule(isolated_db, monkeypatch):
    df = _make_ohlcv(n=10, start="2026-11-10", code="sh.600000")
    db._cache_write(df)
    last_two = sorted(df["date"].dt.strftime("%Y-%m-%d").tolist())[-2:]

    # 模拟 ifzq 不可用且 qt 返回本地最新日，验证在 15:00 前会自动排除当日盘中 Bar
    class _BrokenSession:
        def get(self, *a, **k):
            raise RuntimeError("mock network down")

    monkeypatch.setattr(sync, "_http_session", lambda: _BrokenSession())
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: last_two[-1])
    monkeypatch.setattr(sync, "BAOSTOCK_AVAILABLE", False)

    eff_after, prev_after = sync._recent_trade_days(
        last_two[-1], now=datetime.strptime(last_two[-1] + " 15:30", "%Y-%m-%d %H:%M")
    )
    assert eff_after == last_two[-1] and prev_after == last_two[-2]

    eff_intraday, _ = sync._recent_trade_days(
        last_two[-1], now=datetime.strptime(last_two[-1] + " 11:00", "%Y-%m-%d %H:%M")
    )
    assert eff_intraday == last_two[-2]

    mgr = sync.AutoSyncManager()
    # 周末休市
    ok, reason = mgr.should_run_today(now=datetime(2026, 11, 21, 16, 0), local_status={"newest": "2026-11-20"})
    assert ok is False and "周末" in reason
    # 盘中未到触发时间
    db.save_auto_sync_config(True, "15:35")
    ok, reason = mgr.should_run_today(now=datetime(2026, 11, 25, 14, 0), local_status={"newest": "2026-11-24"})
    assert ok is False and "等待收盘后" in reason
    # 收盘后到达触发时间且本地尚未更新到今天
    ok, reason = mgr.should_run_today(now=datetime(2026, 11, 25, 15, 40), local_status={"newest": "2026-11-24"})
    assert ok is True


# ==================== 5. Web API (Starlette ASGI) tests ====================

def _asgi_call(app, method, path, query_string="", json_body=None, raw_bytes=None, extra_headers=None):
    """零外部依赖（无需 httpx）的轻量 Starlette ASGI 直接调用器。"""
    import asyncio
    import json

    if raw_bytes is not None:
        raw_body = raw_bytes
    elif json_body is not None:
        raw_body = json.dumps(json_body).encode("utf-8")
    else:
        raw_body = b""
    headers = [(b"host", b"testserver")]
    if json_body is not None:
        headers.append((b"content-type", b"application/json"))
    if extra_headers:
        for k, v in extra_headers.items():
            headers.append((k.lower().encode("latin1"), v.encode("latin1")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string.encode("utf-8"),
        "headers": headers,
        "client": ("127.0.0.1", 0),
        "server": ("testserver", 8506),
    }
    sent = {"done": False}
    done_evt = asyncio.Event()
    status_code = 500
    resp_headers = {}
    chunks = []

    async def receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await done_evt.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            for k, v in message.get("headers", []):
                resp_headers[k.decode("latin1").lower()] = v.decode("latin1")
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                done_evt.set()

    async def run():
        await app(scope, receive, send)

    asyncio.run(run())
    body_bytes = b"".join(chunks)
    return status_code, resp_headers, body_bytes


def test_web_server_api_end_to_end(isolated_db, monkeypatch):
    import json
    import web_server

    # 离线确定性测试：禁用外网拉取，验证本地 SQLite 回退与全部端点
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)

    df = _make_ohlcv(n=130, seed=17, trend=0.002, code="sh.600519")
    df.iloc[-1, df.columns.get_loc("open")] = df["close"].iloc[-2] * 1.01
    df.iloc[-1, df.columns.get_loc("close")] = df["high"].iloc[-21:-1].max() * 1.04
    df.iloc[-1, df.columns.get_loc("high")] = df["close"].iloc[-1] * 1.01
    df.iloc[-1, df.columns.get_loc("low")] = df["open"].iloc[-1] * 0.99
    df.iloc[-1, df.columns.get_loc("volume")] = df["volume"].iloc[-21:-1].mean() * 3.0
    df.iloc[-1, df.columns.get_loc("amount")] = 3.2e8
    df.iloc[-1, df.columns.get_loc("turn")] = 4.5
    df.iloc[-1, df.columns.get_loc("pctChg")] = 6.2
    db._cache_write(df)
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600519", "code_name": "贵州茅台"}]))
    web_server._get_universe_cached(force=True)

    # 1. Index HTML & bootstrap
    st, _, html_bytes = _asgi_call(web_server.web_app, "GET", "/")
    assert st == 200 and b"KLineRadar" in html_bytes

    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/bootstrap")
    assert st == 200
    boot = json.loads(raw)
    assert boot["status"]["stocks"] == 1
    assert boot["strategies"] == engine.STRATEGIES
    assert "BOLL" in boot["main_overlays"] and "KDJ" in boot["sub_indicators"]

    # 2. Search
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/search", "q=600519")
    assert st == 200 and json.loads(raw)["items"][0]["code"] == "sh.600519"

    # 3. Screen (also verifies dict-based column mapping for pctChg/turn/amount_yi)
    last_day = df["date"].iloc[-1].strftime("%Y-%m-%d")
    first_day = df["date"].iloc[0].strftime("%Y-%m-%d")
    st, _, raw = _asgi_call(
        web_server.web_app,
        "POST",
        "/api/screen",
        json_body={
            "strategies": ["海龟突破策略", "阻力位突破策略"],
            "start": first_day,
            "end": last_day,
            "exclude_st": True,
        },
    )
    assert st == 200
    scr = json.loads(raw)
    assert len(scr["aggregated"]) == 1
    sig = scr["signals"][0]
    assert sig["code"] == "sh.600519"
    assert sig["pctChg"] == 6.2 and sig["turn"] == 4.5 and sig["amount_yi"] == 3.2

    # 3b. Streaming NDJSON progress endpoint (/api/screen/stream)
    st, hdrs, stream_raw = _asgi_call(
        web_server.web_app,
        "POST",
        "/api/screen/stream",
        json_body={
            "strategies": ["海龟突破策略"],
            "start": first_day,
            "end": last_day,
            "exclude_st": True,
        },
    )
    assert st == 200 and "ndjson" in hdrs.get("content-type", "")
    events = [json.loads(line) for line in stream_raw.decode("utf-8").splitlines() if line.strip()]
    assert any(e["type"] == "progress" for e in events)
    res_evts = [e for e in events if e["type"] == "result"]
    assert len(res_evts) == 1 and len(res_evts[0]["data"]["aggregated"]) == 1

    # 4. K-line with all 14 indicators
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600519", f"interval=日线&start={first_day}&end={last_day}")
    assert st == 200
    kl = json.loads(raw)
    assert kl["code"] == "sh.600519" and len(kl["bars"]) == 130
    last_bar = kl["bars"][-1]
    for col in ("ma5", "ema12", "boll_up", "bbi", "sar", "kc_up", "dif", "kdj_k", "rsi6", "wr10", "cci", "obv", "atr14"):
        assert last_bar[col] is not None

    # 5. Watchlist CRUD & Export
    st, _, raw = _asgi_call(web_server.web_app, "POST", "/api/watchlist", json_body={"code": "sh.600519", "name": "贵州茅台"})
    assert st == 200 and len(json.loads(raw)["items"]) == 1
    st, _, raw = _asgi_call(web_server.web_app, "DELETE", "/api/watchlist/sh.600519")
    assert st == 200 and json.loads(raw)["items"] == []

    st, hdrs, ebk = _asgi_call(web_server.web_app, "POST", "/api/export", json_body={"format": "ebk", "codes": ["sh.600519"]})
    assert st == 200 and ebk == b"1600519\r\n" and ".ebk" in hdrs.get("content-disposition", "")


def test_extended_multi_year_kline_history_and_resample(isolated_db, monkeypatch):
    import json
    import web_server

    # 构造本地仅 30 根日线，但模拟腾讯 fqkline 返回 120 根周线（跨 2+ 年），验证 api_kline 自动采用多年周线并正确算出 MA20/BOLL
    df_local = _make_ohlcv(n=30, seed=9, code="sh.600519")
    db._cache_write(df_local)
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600519", "code_name": "贵州茅台"}]))
    web_server._get_universe_cached(force=True)

    weekly_dates = pd.date_range("2024-01-05", periods=120, freq="W-FRI")
    mock_rows = [
        [d.strftime("%Y-%m-%d"), f"{100 + i * 0.2:.2f}", f"{101 + i * 0.2:.2f}", f"{102 + i * 0.2:.2f}", f"{99 + i * 0.2:.2f}", "5000"]
        for i, d in enumerate(weekly_dates)
    ]
    sync._KLINE_EXT_CACHE.clear()
    sync._KLINE_EXT_OFFLINE_UNTIL = 0.0
    monkeypatch.setattr(
        sync,
        "_https_json",
        lambda url, params, referer, timeout=12, retries=3: {"data": {"sh600519": {"qfqweek": mock_rows}}},
    )

    from urllib.parse import urlencode
    cutoff = weekly_dates[99].strftime("%Y-%m-%d")
    # This historical request predates the local fixture; no competing local prices exist.
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600519", urlencode({"interval": "周线", "end": cutoff}))
    assert st == 200
    kl = json.loads(raw)
    assert kl["history_source"] == "extended"
    assert kl["bar_count"] == 100 and len(kl["bars"]) == 100
    assert kl["bars"][-1]["volume"] == 500000  # 非科创板手转股 ×100
    assert kl["bars"][-1]["boll_up"] is not None and kl["bars"][-1]["ema60"] is not None


def test_extended_daily_tail_requires_matching_adjustment_scale(isolated_db, monkeypatch):
    import json
    import web_server as web
    frame = _make_ohlcv(n=130, code="sh.600519")
    db._cache_write(frame.tail(30))
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a: None)
    extended = frame.iloc[:-1][["date", "open", "high", "low", "close", "volume"]].copy()
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a: extended)
    last = frame.date.iloc[-1].strftime("%Y-%m-%d")
    status, _, raw = _asgi_call(web.web_app, "GET", "/api/kline/sh.600519", f"end={last}")
    payload = json.loads(raw)
    assert status == 200 and payload["bar_count"] == len(frame)
    assert payload["history_source"] == "extended+local" and payload["ticker"]["quote_source"] == "本地日线"
    assert payload["bars"][-1]["time"] == payload["ticker"]["date"] == last
    assert payload["bars"][-1]["close"] == round(frame.close.iloc[-1], 3)
    extended.loc[extended.index[-1], "volume"] = 500.
    status, _, raw = _asgi_call(web.web_app, "GET", "/api/kline/sh.600519", f"end={last}")
    payload = json.loads(raw)
    assert status == 200 and payload["history_source"] == "local"
    assert any("成交量不一致" in w for w in payload["data_warnings"])
    extended.loc[extended.index[-1], "volume"] = frame.volume.iloc[-2]
    extended[["open", "high", "low", "close"]] *= .5
    status, _, raw = _asgi_call(web.web_app, "GET", "/api/kline/sh.600519", f"end={last}")
    payload = json.loads(raw)
    assert status == 200 and payload["history_source"] == "local" and payload["bar_count"] == 30
    assert any("价格口径不一致" in w for w in payload["data_warnings"])


def test_extended_week_month_snapshot_never_adds_daily_tail(isolated_db, monkeypatch):
    import json
    from urllib.parse import urlencode
    import web_server as web
    frame = _make_ohlcv(n=130, code="sh.600519")
    db._cache_write(frame.tail(30))
    last = frame.date.iloc[-1].strftime("%Y-%m-%d")
    monkeypatch.setattr(web, "_today", lambda: frame.date.iloc[-1])
    quote = frame.iloc[-1].to_dict() | {"date": last, "volume": float(frame.volume.iloc[-1]) * 1.5,
        "is_live": True, "quote_time": "14:30:00", "amp": 2.}
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a: {
        "date": last, "quote": quote, "is_live": True, "prev_close": float(frame.close.iloc[-2])})
    for interval in ("周线", "月线"):
        cols = ["date", "open", "high", "low", "close", "volume"]
        extended = charts._resample_kline(frame.iloc[:-2], interval)[cols]
        monkeypatch.setattr(sync, "fetch_kline_history", lambda *a: extended)
        status, _, raw = _asgi_call(web.web_app, "GET", "/api/kline/sh.600519", urlencode({"end": last, "interval": interval}))
        payload = json.loads(raw)
        assert status == 200 and payload["history_source"] == "extended"
        for col in ("open", "high", "low", "close"):
            assert payload["bars"][-1][col] == round(extended[col].iloc[-1], 3)
        assert payload["bars"][-1]["volume"] == round(extended.volume.iloc[-1])
        assert payload["bars"][-1]["time"] == extended.date.iloc[-1].strftime("%Y-%m-%d")
        assert any("周期快照" in warning for warning in payload["data_warnings"])
        assert payload["ticker"]["quote_source"] == "本地日线"
        assert payload["ticker"]["volume_str"] == charts._fmt_volume(frame.volume.iloc[-1])
        assert not payload["ticker"]["is_live"]


@pytest.mark.parametrize("interval", ["周线", "月线"])
def test_period_only_history_never_reports_period_totals_as_daily_ticker(isolated_db, monkeypatch, interval):
    import json
    from urllib.parse import urlencode
    import web_server as web
    extended = pd.DataFrame([{"date": pd.Timestamp("2026-12-10"), "open": 10., "high": 12.,
        "low": 9., "close": 11., "volume": 10000.}])
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a: extended)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a: None)
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [])
    status, _, raw = _asgi_call(web.web_app, "GET", "/api/kline/sh.600519", urlencode({"end": "2026-12-10", "interval": interval}))
    payload = json.loads(raw)
    assert status == 200 and payload["history_source"] == "extended"
    assert payload["bars"][-1]["volume"] == 10000
    ticker = payload["ticker"]
    assert ticker["close"] == 11. and ticker["volume_str"] == "—" and ticker["amount"] is None
    assert all(ticker[key] is None for key in ("open", "high", "low", "pctChg", "amp", "limit_up", "limit_down"))
    assert "快照" in ticker["quote_source"] and not ticker["is_live"]


def test_web_server_security_hardening(isolated_db):
    import json
    import web_server

    # 1. 安全响应头检查
    st, hdrs, _ = _asgi_call(web_server.web_app, "GET", "/")
    assert st == 200
    assert hdrs.get("x-content-type-options") == "nosniff"
    assert hdrs.get("x-frame-options") == "DENY"
    assert "script-src 'self'" in hdrs.get("content-security-policy", "")

    # 2. 异源 / 跨站 CSRF 拦截，同源放行
    st, _, _ = _asgi_call(
        web_server.web_app, "POST", "/api/watchlist",
        json_body={"code": "sh.600519", "name": "贵州茅台"},
        extra_headers={"Origin": "https://evil.example"},
    )
    assert st == 403
    st, _, _ = _asgi_call(
        web_server.web_app, "POST", "/api/watchlist",
        json_body={"code": "sh.600519", "name": "贵州茅台"},
        extra_headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert st == 403
    st, _, _ = _asgi_call(
        web_server.web_app, "POST", "/api/watchlist",
        json_body={"code": "sh.600519", "name": "贵州茅台"},
        extra_headers={"Origin": "http://testserver"},
    )
    assert st == 200

    # 3. 股票代码注入 / 非法日期 / 畸形 JSON / NaN 数值全部返回 400 而非 500
    st, _, _ = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600519,day,,,999999")
    assert st == 400
    st, _, _ = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600519", "end=not-a-date")
    assert st == 400
    st, _, _ = _asgi_call(web_server.web_app, "POST", "/api/watchlist", json_body={"code": "../evil"})
    assert st == 400
    st, _, _ = _asgi_call(web_server.web_app, "POST", "/api/screen", raw_bytes=b"{broken json")
    assert st == 400
    st, _, _ = _asgi_call(
        web_server.web_app, "POST", "/api/screen",
        json_body={"strategies": ["海龟突破策略"], "min_change": "NaN"},
    )
    assert st == 400
    st, _, _ = _asgi_call(web_server.web_app, "POST", "/api/sync/config", json_body={"enabled": True, "sync_time": "99:99"})
    assert st == 400
    assert sync.fetch_kline_history("sh.600519,day,,,999", "日线") is None

    # 4. CSV 公式注入中和（= / + / - / @ 前加单引号）
    st, _, csv_bytes = _asgi_call(
        web_server.web_app, "POST", "/api/export",
        json_body={
            "format": "csv",
            "signals": [
                {"strategy": "=CMD|' /C calc'!A0", "code": "sh.600519", "name": "@SUM(1+1)", "reason": "+evil"},
            ],
        },
    )
    assert st == 200
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "'=CMD" in csv_text and "'@SUM" in csv_text and "'+evil" in csv_text

    # 5. Server酱 SendKey 路径注入校验
    with pytest.raises(ValueError):
        engine.push_wechat(pd.DataFrame([{"代码": "sh.600519", "名称": "A", "收盘": 10.0, "涨跌幅%": 1.0}]), "../../evil?x=1", ["测试"])


def test_intraday_minute_api_and_live_ticker_sync(isolated_db, monkeypatch):
    import json
    import web_server

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = datetime(2026, 12, 11, 10, 30, tzinfo=sync._CHINA_TZ)
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)
    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(web_server, "datetime", Clock)
    # 模拟本地库只存到前一天，而今日盘中腾讯分时已返回新价格 14.47
    df_local = _make_ohlcv(n=40, seed=5, start="2026-09-01", code="sh.600722")
    df_local["date"] = pd.bdate_range(end=pd.Timestamp(Clock.now(sync._CHINA_TZ).date()) - pd.Timedelta(days=1), periods=40)
    df_local.loc[df_local.index[-1], ["open", "high", "low", "close"]] = [13.0, 13.3, 12.9, 13.15]
    db._cache_write(df_local)
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600722", "code_name": "金牛化工"}]))
    web_server._get_universe_cached(force=True)

    today_compact = Clock.now().strftime("%Y%m%d")
    today_iso = Clock.now().strftime("%Y-%m-%d")
    qt_arr = [""] * 40
    qt_arr[1] = "金牛化工"
    qt_arr[3] = "14.47"
    qt_arr[4] = "13.15"
    qt_arr[5] = "13.00"
    qt_arr[30] = today_compact + "102624"
    qt_arr[32] = "10.04"
    qt_arr[33] = "14.47"
    qt_arr[34] = "12.88"
    qt_arr[37] = "145838"
    qt_arr[38] = "15.33"

    mock_payload = {
        "data": {
            "sh600722": {
                "data": {
                    "date": today_compact,
                    "data": [
                        "0930 13.00 1000 1300000.00",
                        "0931 14.00 2000 2700000.00",
                        "0932 14.47 3000 4147000.00",
                    ],
                },
                "qt": {"sh600722": qt_arr},
            }
        }
    }
    sync._INTRADAY_CACHE.clear()
    sync._INTRADAY_OFFLINE_UNTIL = 0.0
    monkeypatch.setattr(sync, "_https_json", lambda url, params, referer, timeout=12, retries=3: mock_payload)

    # 1. /api/intraday 返回完整分时点 + 精确 VWAP 均价 + 分时增量成交量
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/intraday/sh.600722")
    assert st == 200
    intra = json.loads(raw)
    assert intra["date"] == today_iso and intra["prev_close"] == 13.15
    assert len(intra["points"]) == 3
    assert intra["points"][1]["vol"] == 100000  # 2000-1000 手 = 100,000 股
    assert abs(intra["points"][1]["avg"] - 13.5) < 0.01  # 2700000 / 200000 = 13.50
    assert intra["ticker"]["close"] == 14.47 and intra["ticker"]["turn"] == 15.33
    assert intra["limit_up"] == 14.47 and intra["limit_down"] == 11.84

    # 2. /api/intraday 非法代码拦截
    st, _, _ = _asgi_call(web_server.web_app, "GET", "/api/intraday/bad_code")
    assert st == 400

    # 3. /api/kline 在今日看盘时：即使多年历史接口降级到本地缓存，顶部 ticker 与 K 线最后一根也同步到 14.47
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a, **k: None)
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600722", f"end={today_iso}")
    assert st == 200
    kl = json.loads(raw)
    assert kl["ticker"]["close"] == 14.47 and kl["ticker"]["date"] == today_iso
    assert kl["bars"][-1]["time"] == today_iso and kl["bars"][-1]["close"] == 14.47
    assert kl["bars"][-1]["open"] == 13.0 and kl["bars"][-1]["high"] == 14.47 and kl["bars"][-1]["low"] == 12.88

    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/intraday/sh.600722")
    assert st == 503 and "error" in json.loads(raw) and "points" not in json.loads(raw)


def test_kline_slow_optional_source_returns_verified_local_bars(isolated_db, monkeypatch):
    import asyncio
    import json
    import threading
    import time
    from starlette.requests import Request
    import web_server as web
    frame = _make_ohlcv(n=90)
    db._cache_write(frame)
    release = threading.Event()
    def blocked_source(*args):
        release.wait(3)
        return None
    monkeypatch.setattr(web, "_KLINE_SOURCE_TIMEOUT", .02)
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [("sh.600000", "测试")])
    monkeypatch.setattr(sync, "fetch_kline_history", blocked_source)
    last = frame.date.iloc[-1].strftime("%Y-%m-%d")
    async def run():
        scope = {"type": "http", "path_params": {"code": "sh.600000"},
                 "query_string": f"end={last}".encode(), "headers": []}
        started = time.monotonic()
        try:
            response = await web.api_kline(Request(scope))
            assert time.monotonic() - started < 1.5
            payload = json.loads(response.body)
            assert response.status_code == 200 and payload["history_source"] == "local"
            assert payload["bars"][-1]["close"] == round(frame.close.iloc[-1], 3)
            assert payload["data_warnings"] and "TimeoutError" in payload["data_warnings"][0]
        finally:
            release.set()
    asyncio.run(run())


def test_load_market_arrays_resilient_to_dirty_sqlite_and_zero_prices(isolated_db):
    df = _make_ohlcv(n=130, seed=19, code="sh.600123")
    db._cache_write(df)
    # 模拟异常脏数据：某行 turn/pctChg 存成空字符串 ""，以及某日复权价为 0.0
    with db.connect(timeout=30) as conn:
        conn.execute(
            "UPDATE daily SET turn = '', pctChg = '' WHERE code = 'sh.600123' AND date = ?",
            (df["date"].iloc[5].strftime("%Y-%m-%d"),),
        )
        conn.execute(
            "UPDATE daily SET close = 0.0, low = 0.0 WHERE code = 'sh.600123' AND date = ?",
            (df["date"].iloc[8].strftime("%Y-%m-%d"),),
        )
    engine._ARRAY_CACHE.clear()
    rows, newest, rev = db._cache_version()
    frames = engine.load_market_arrays("2025-01-01", "2027-01-01", rows, newest, rev)
    assert "sh.600123" in frames
    # 全 20 套策略扫描不应因空字符串或 0 价格抛出异常
    res, stats = engine.screen(
        [("sh.600123", "测试脏数据股")],
        frames,
        list(engine.STRATEGIES.keys()),
        min_change=-20.0,
        min_turn=0.0,
        max_turn=100.0,
        on_progress=lambda *a, **k: None,
    )
    assert stats["ready"] == 1

    # 校验 SQLite 临时区强制走内存且全市场查询不产生 TEMP B-TREE（避免 Windows %TEMP% 报错）
    with db.connect(timeout=30) as conn:
        assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2
        plan = " ".join(
            str(r)
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT code,date,open,high,low,close,volume,amount,turn,pctChg "
                "FROM daily WHERE +date BETWEEN ? AND ? AND close IS NOT NULL ORDER BY code,date",
                ("2025-01-01", "2027-01-01"),
            ).fetchall()
        )
        assert "TEMP B-TREE" not in plan.upper()


# ==================== 6. Audit fix regression tests ====================

def test_limit_down_strategy_works_with_default_min_change_and_dirty_watchlist(isolated_db, monkeypatch):
    import json
    import web_server

    # 1. 构造多头趋势中放量跌停标的，验证默认未填 min_change 时「上升趋势跌停反包」能正常命中
    df = _make_ohlcv(n=100, seed=31, trend=0.008, code="sh.600888")
    df["close"] = np.linspace(10.0, 20.0, 100)
    df["open"] = df["close"] * 0.995
    df["high"] = df["close"] * 1.01
    df["low"] = df["close"] * 0.99
    df["volume"] = 2e6
    df["pctChg"] = pd.Series(df["close"]).pct_change().mul(100.0).fillna(0.0)
    prev_c = float(df["close"].iloc[-2])
    df.iloc[-1, df.columns.get_loc("open")] = prev_c * 0.96
    df.iloc[-1, df.columns.get_loc("close")] = prev_c * 0.90  # 跌停 -10%
    df.iloc[-1, df.columns.get_loc("high")] = prev_c * 0.97
    df.iloc[-1, df.columns.get_loc("low")] = prev_c * 0.90
    df.iloc[-1, df.columns.get_loc("volume")] = 6e6  # 放量 3 倍
    df.iloc[-1, df.columns.get_loc("pctChg")] = -10.0
    db._cache_write(df)
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600888", "code_name": "测试反包股"}]))
    web_server._get_universe_cached(force=True)
    engine._ARRAY_CACHE.clear()

    first_day = df["date"].iloc[0].strftime("%Y-%m-%d")
    last_day = df["date"].iloc[-1].strftime("%Y-%m-%d")
    st, _, raw = _asgi_call(
        web_server.web_app,
        "POST",
        "/api/screen",
        json_body={
            "strategies": ["上升趋势跌停反包"],
            "start": first_day,
            "end": last_day,
            "min_change": None,
        },
    )
    assert st == 200
    scr = json.loads(raw)
    assert len(scr["signals"]) == 1 and scr["signals"][0]["code"] == "sh.600888"

    # 2. 自选池对应日线含脏空字符串 amount='' 时，/api/bootstrap 与 /api/watchlist 不应 500 崩溃
    db.watchlist_add("sh.600888", "测试反包股")
    with db.connect(timeout=30) as conn:
        conn.execute("UPDATE daily SET amount = '' WHERE code = 'sh.600888' AND date = ?", (last_day,))
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/watchlist")
    assert st == 200
    wl = json.loads(raw)["items"]
    assert len(wl) == 1 and wl[0]["amount_yi"] is None

    # 3. 当分时接口超时但 ext_frame 比本地库新时，顶部 ticker 必须与 ext_frame 对齐
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)
    ext_df = df[["date", "open", "high", "low", "close", "volume"]].copy()
    next_row = pd.DataFrame([{
        "date": df["date"].iloc[-1] + pd.Timedelta(days=1),
        "open": 18.2, "high": 19.5, "low": 18.0, "close": 19.2, "volume": 5e6,
    }])
    ext_df = pd.concat([ext_df, next_row], ignore_index=True)
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a, **k: ext_df)
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600888", "end=2099-12-31")
    assert st == 200
    kl = json.loads(raw)
    assert kl["ticker"]["close"] == 19.2 and kl["bars"][-1]["close"] == 19.2


def test_sync_history_http_day_key_and_autosync_failure_guard(isolated_db, monkeypatch):
    # 1. 未除权次新股仅返回 "day"（无 "qfqday"）时 _history_http 仍应正常解析
    monkeypatch.setattr(
        sync,
        "_https_json",
        lambda url, params, referer, timeout=12, retries=3: {
            "data": {"sh601091": {"day": [
                ["2026-11-24", "10.00", "10.50", "10.60", "9.90", "1200"],
                ["2026-11-25", "10.50", "11.00", "11.20", "10.40", "1500"],
            ]}}
        },
    )
    frame = sync._history_http("sh.601091", "2026-11-01", "2026-11-26", name="次新测试")
    assert len(frame) == 2 and float(frame.iloc[-1]["close"]) == 11.0

    # 2. sync_meta ON CONFLICT DO UPDATE 必须保留更早的 start_date 和更晚的 through_date
    with db.connect(timeout=30) as conn:
        conn.execute("INSERT INTO sync_meta(code,start_date,through_date) VALUES ('sh.601091','2025-11-01','2026-11-20')")
        conn.execute(
            "INSERT INTO sync_meta(code,start_date,through_date) VALUES ('sh.601091','2026-04-01','2026-11-25') "
            "ON CONFLICT(code) DO UPDATE SET "
            "start_date=MIN(sync_meta.start_date, excluded.start_date), "
            "through_date=MAX(sync_meta.through_date, excluded.through_date)"
        )
        row = conn.execute("SELECT start_date, through_date FROM sync_meta WHERE code='sh.601091'").fetchone()
    assert row == ("2025-11-01", "2026-11-25")

    # 3. 自动同步若存在失败标的，不得把 auto_sync_last_date 误标为今日已完成
    monkeypatch.setattr(sync, "_get_universe_for_sync", lambda day_str: ([("sh.601091", "次新测试")], day_str, "mock"))
    monkeypatch.setattr(
        sync,
        "update_cache",
        lambda *a, **k: {"updated": 0, "skipped": 0, "failed": 5, "effective_end": "2026-11-25", "source": "mock"},
    )
    mgr = sync.AutoSyncManager()
    mgr._execute_sync(trigger_label="测试")
    assert db._setting_get("auto_sync_last_date", "") == ""


def test_sh_index_quote_and_api(isolated_db, monkeypatch):
    import json
    import web_server

    parts = [""] * 40
    parts[1] = "上证指数"
    parts[3] = "3650.20"
    parts[4] = "3606.49"
    parts[5] = "3600.54"
    parts[30] = "20261203112500"
    parts[31] = "43.71"
    parts[32] = "1.21"
    parts[33] = "3653.84"
    parts[34] = "3592.51"
    parts[37] = "68185187"
    mock_body = f'v_sh000001="{"~".join(parts)}";'

    class _MockResp:
        text = mock_body
        encoding = "gbk"
        def raise_for_status(self): pass

    class _MockSession:
        def get(self, *a, **k): return _MockResp()

    sync._INDEX_CACHE.clear()
    sync._INDEX_OFFLINE_UNTIL = 0.0
    monkeypatch.setattr(sync, "_http_session", lambda: _MockSession())

    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/index")
    assert st == 200
    idx = json.loads(raw)
    assert idx["available"] is True and idx["name"] == "上证指数"
    assert idx["price"] == 3650.2 and idx["change"] == 43.71 and idx["pctChg"] == 1.21
    assert idx["amount_yi"] == 6818.52

    # 指数加入自选池时自动通过 fetch_index_quote 补齐点位与成交额
    db.watchlist_add("sh.000001", "上证指数")
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/watchlist")
    assert st == 200
    wl_idx = [x for x in json.loads(raw)["items"] if x["code"] == "sh.000001"]
    assert len(wl_idx) == 1 and wl_idx[0]["close"] == 3650.2 and wl_idx[0]["amount_yi"] == 6818.52
    db.watchlist_remove("sh.000001")

    # 离线兜底：返回 200 + available=False，前端静默隐藏不报错
    sync._INDEX_CACHE.clear()
    sync._INDEX_OFFLINE_UNTIL = 0.0
    monkeypatch.setattr(sync, "fetch_index_quote", lambda *a, **k: None)
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/index")
    assert st == 200 and json.loads(raw)["available"] is False


def test_intraday_radar_active_flow_limit_filter_dedupe_and_ledger(isolated_db, monkeypatch):
    import json
    import web_server

    radar = sync.IntradayRadar()
    # 默认必须关闭，不主动占后台资源
    snap0 = radar.snapshot()
    assert snap0["enabled"] is False and snap0["scope"] == "focus" and snap0["alerts"] == []

    # 精确涨停价缺失时按板块比例兜底
    assert sync._calc_limit_up("sz.300750", "宁德", {"prev_close": 100.0}) == 120.0
    assert sync._calc_limit_up("sh.600519", "茅台", {"prev_close": 100.0}) == 110.0
    assert sync._calc_limit_up("sh.600001", "*ST测试", {"prev_close": 100.0, "date": "2026-07-03"}) == 105.0
    assert sync._calc_limit_up("sh.600001", "*ST测试", {"prev_close": 100.0, "date": "2026-07-06"}) == 110.0

    now = datetime.now().replace(hour=10, minute=15, second=0, microsecond=0)
    day = now.strftime("%Y-%m-%d")

    def _mk(code, name, px, pct, amt_wan, outer, inner, ts, limit_up=8.77, vwap=7.9):
        return {code: {
            "date": day, "code": code, "name": name, "close": px, "pctChg": pct,
            "amount": amt_wan * 1e4, "volume": amt_wan * 1e4 / vwap,
            "outer_vol": outer, "inner_vol": inner, "limit_up": limit_up,
            "quote_ts": (now - timedelta(seconds={1: 85, 2: 65, 3: 35, 4: 15, 5: 0, 7: 0}[int(ts[-1])])).strftime("%Y%m%d%H%M%S"),
            "prev_close": px / (1 + pct / 100), "is_delisted": False,
        }}

    A = ("sz.002361", "神剑股份")
    # 前两个不同行情帧只建基线，不得误报
    assert radar._process_snapshots(_mk(*A, 8.00, 1.0, 5000, 10_000_000, 10_000_000, "t1"), 100.0, now) == []
    assert radar._process_snapshots(_mk(*A, 8.05, 1.6, 5300, 10_100_000, 10_150_000, "t2"), 120.0, now) == []

    # 第 3 帧：50 秒内 +2.7%、净增成交额 2100 万、主买占比 78% -> 急速拉升，并带距涨停与主动买入净额
    a3 = radar._process_snapshots(_mk(*A, 8.22, 3.7, 7100, 10_700_000, 10_200_000, "t3"), 150.0, now)
    assert len(a3) == 1 and a3[0]["tag"] == "急速拉升"
    assert a3[0]["abr"] >= 55 and a3[0]["buy_net_wan"] > 0 and a3[0]["dist_limit"] > 0

    # 行情时间戳未变化的重复帧必须丢弃，不污染窗口
    assert radar._process_snapshots(_mk(*A, 8.40, 5.0, 9000, 11_000_000, 10_200_000, "t3"), 155.0, now) == []
    assert len(radar._history["sz.002361"]) == 3

    # 3 分钟冷却期内同级别不再重复刷屏
    assert radar._process_snapshots(_mk(*A, 8.25, 4.1, 8600, 10_900_000, 10_250_000, "t4"), 170.0, now) == []

    # 升级为冲板扫货时穿透冷却立即推送，且距涨停精确
    a5 = radar._process_snapshots(_mk(*A, 8.68, 8.9, 10500, 11_500_000, 10_300_000, "t5"), 185.0, now)
    assert len(a5) == 1 and a5[0]["tag"] == "冲板扫货" and abs(a5[0]["dist_limit"] - 1.04) < 0.05

    # 被动抬价（主动卖盘占优）不得报警：价格与成交额都够，但主买占比仅 10%
    B = ("sz.002362", "被动抬价股")
    assert radar._process_snapshots(_mk(*B, 8.00, 1.0, 5000, 10_000_000, 10_000_000, "b1"), 100.0, now) == []
    assert radar._process_snapshots(_mk(*B, 8.05, 1.6, 5300, 10_010_000, 10_100_000, "b2"), 120.0, now) == []
    assert radar._process_snapshots(_mk(*B, 8.30, 4.2, 7500, 10_100_000, 10_900_000, "b3"), 150.0, now) == []

    # 已封板（价格达到精确涨停价）买不进，不得推送
    C = ("sz.002363", "已封板股")
    assert radar._process_snapshots(_mk(*C, 8.00, 1.0, 5000, 10_000_000, 10_000_000, "c1"), 100.0, now) == []
    assert radar._process_snapshots(_mk(*C, 8.30, 4.6, 6500, 10_500_000, 10_050_000, "c2"), 120.0, now) == []
    assert radar._process_snapshots(_mk(*C, 8.77, 10.0, 9500, 11_500_000, 10_100_000, "c3"), 150.0, now) == []

    # 复盘跟踪：A 的首条信号满 5 分钟后记录价格（此帧已封板，仅回填不再推送）
    now += timedelta(seconds=275)
    assert radar._process_snapshots(_mk(*A, 8.77, 10.0, 13000, 12_000_000, 10_400_000, "t7"), 460.0, now) == []
    stats = {s["tag"]: s for s in db.radar_log_stats(30)}
    assert stats["急速拉升"]["n"] == 1 and stats["急速拉升"]["p5"]["n"] == 1
    assert abs(stats["急速拉升"]["p5"]["avg"] - (8.77 / 8.22 - 1) * 100) < 0.05
    assert stats["冲板扫货"]["n"] == 1 and stats["冲板扫货"]["p5"]["n"] == 0

    # Web API：全量 / 增量 / 非法参数 / 复盘统计 / 配置 / 清空
    monkeypatch.setattr(sync, "_RADAR_SINGLETON", radar)
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/radar/status")
    full = json.loads(raw)
    assert st == 200 and len(full["alerts"]) == 2 and full["incremental"] is False
    first_id = min(a["id"] for a in full["alerts"])
    revision = full["alerts_revision"]
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/radar/status", f"since={first_id}&revision={revision}")
    inc = json.loads(raw)
    assert inc["incremental"] is True and len(inc["alerts"]) == 1 and inc["alerts"][0]["id"] > first_id
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/radar/status", f"since={first_id}&revision=old")
    assert st == 200 and not json.loads(raw)["incremental"] and len(json.loads(raw)["alerts"]) == 2
    st, _, _ = _asgi_call(web_server.web_app, "GET", "/api/radar/status", "since=abc")
    assert st == 400
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/radar/stats", "days=30")
    assert st == 200 and {s["tag"] for s in json.loads(raw)["stats"]} == {"急速拉升", "冲板扫货"}
    st, _, _ = _asgi_call(web_server.web_app, "POST", "/api/radar/config", json_body={"scope": "invalid"})
    assert st == 400
    st, _, raw = _asgi_call(
        web_server.web_app, "POST", "/api/radar/config",
        json_body={"enabled": False, "scope": "all", "min_delta_wan": 2000},
    )
    assert st == 200 and json.loads(raw)["radar"]["scope"] == "all" and json.loads(raw)["radar"]["min_delta_wan"] == 2000
    st, _, raw = _asgi_call(web_server.web_app, "POST", "/api/radar/clear")
    assert st == 200 and json.loads(raw)["radar"]["alerts"] == []


@pytest.mark.parametrize("scope", ["focus", "all"])
def test_intraday_radar_waits_for_ignition_without_accumulation_alerts(isolated_db, scope):
    radar = sync.IntradayRadar()
    radar.configure(scope=scope, min_delta_wan=500)
    now = datetime.now().replace(hour=10, minute=20, second=0, microsecond=0)
    day = now.strftime("%Y-%m-%d")

    def _mk(code, name, px, high, pct, amt_wan, outer, inner, ts, bid=1000, ask=1000):
        return {code: {
            "date": day, "code": code, "name": name, "close": px, "high": high, "pctChg": pct,
            "amount": amt_wan * 1e4, "volume": amt_wan * 1e4 / 9.95,
            "outer_vol": outer, "inner_vol": inner, "bid_vol": bid, "ask_vol": ask,
            "limit_up": 11.0, "quote_ts": (now - timedelta(seconds=(5 - int(ts[-1])) * 20)).strftime("%Y%m%d%H%M%S"),
            "prev_close": px / (1 + pct / 100), "is_delisted": False,
        }}

    # 买盘强但短时涨幅不足点火条件：盯盘与全市都不再生成蓄势信号。
    P = ("sz.002401", "观察测试")
    assert radar._process_snapshots(_mk(*P, 10.00, 10.05, 1.0, 5000, 1_000_000, 1_000_000, "p1"), 100.0, now) == []
    assert radar._process_snapshots(_mk(*P, 10.01, 10.05, 1.1, 5200, 1_150_000, 1_030_000, "p2"), 120.0, now) == []
    assert radar._process_snapshots(_mk(*P, 10.02, 10.05, 1.2, 5450, 1_350_000, 1_080_000, "p3"), 140.0, now) == []
    r4 = radar._process_snapshots(_mk(*P, 10.04, 10.05, 1.4, 5700, 1_560_000, 1_140_000, "p4"), 160.0, now)
    assert r4 == [] and not radar._alerts and not radar._tracking
    assert not radar._cooldown and not radar._day_hits
    assert db.radar_log_stats(30) == []

    # 真正拉升达到原有点火条件后，仍能正常触发、评分并写入统计。
    r5 = radar._process_snapshots(_mk(*P, 10.12, 10.12, 2.2, 6200, 1_960_000, 1_240_000, "p5"), 175.0, now)
    assert len(r5) == 1 and r5[0]["tag"] == "放量点火"
    assert radar._day_hits[P[0]]["count"] == 1 and r5[0]["rush_score"] > 0
    assert {s["tag"] for s in db.radar_log_stats(30)} == {"放量点火"}


def test_stock_profile_parse_cache_and_api(isolated_db, monkeypatch):
    import json
    import web_server

    sync._PROFILE_CACHE.clear()
    calls = {"n": 0}
    sample = {
        "ssbk": [
            {"BOARD_RANK": 1, "IS_PRECISE": "0", "BOARD_NAME": "食品饮料"},
            {"BOARD_RANK": 2, "IS_PRECISE": None, "BOARD_NAME": "白酒Ⅱ"},
            {"BOARD_RANK": 3, "IS_PRECISE": None, "BOARD_NAME": "白酒Ⅲ"},
            {"BOARD_RANK": 4, "IS_PRECISE": "0", "BOARD_NAME": "贵州板块"},
            {"BOARD_RANK": 5, "IS_PRECISE": "0", "BOARD_NAME": "沪股通"},
            {"BOARD_RANK": 6, "IS_PRECISE": "1", "BOARD_NAME": "超级品牌"},
            {"BOARD_RANK": 7, "IS_PRECISE": "1", "BOARD_NAME": "央国企改革"},
            {"BOARD_RANK": 8, "IS_PRECISE": "1", "BOARD_NAME": "东方财富热股"},
        ],
        "hxtc": [
            {"KEYWORD": "经营范围", "KEY_CLASSIF": "经营范围", "MAINPOINT_CONTENT": "跳过"},
            {"KEYWORD": "高端白酒", "KEY_CLASSIF": "主营业务", "MAINPOINT_CONTENT": "酱香型白酒核心产区龙头。" + "产能与渠道优势显著。" * 20},
            {"KEYWORD": "品牌护城河", "KEY_CLASSIF": "核心优势", "MAINPOINT_CONTENT": "要点二"},
            {"KEYWORD": "直营渠道", "KEY_CLASSIF": "核心优势", "MAINPOINT_CONTENT": "要点三"},
            {"KEYWORD": "系列酒", "KEY_CLASSIF": "主营业务", "MAINPOINT_CONTENT": "要点四"},
            {"KEYWORD": "海外拓展", "KEY_CLASSIF": "主营业务", "MAINPOINT_CONTENT": "要点五"},
        ],
    }

    def _fake_https(url, params, referer, timeout=5, retries=2):
        calls["n"] += 1
        assert params["code"] == "SH600519"
        return sample

    monkeypatch.setattr(sync, "_https_json", _fake_https)

    # 1. 首次请求解析准确：行业去除罗马数字重复、提取地域、只保留精准概念且过滤第三方词、提取主营亮点
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/profile/sh.600519")
    assert st == 200
    prof = json.loads(raw)
    assert prof["available"] is True
    assert prof["industries"] == ["食品饮料", "白酒"]
    assert prof["region"] == "贵州"
    assert prof["concepts"] == ["超级品牌", "央国企改革"]
    assert len(prof["themes"]) == 5 and prof["themes"][0]["title"] == "高端白酒"
    assert len(prof["themes"][0]["text"]) > 140 and not prof["themes"][0]["text"].endswith("…")
    assert calls["n"] == 1

    # 2. 清空内存缓存后依然命中 SQLite 7 天缓存，不重复发网络请求
    sync._PROFILE_CACHE.clear()
    st, _, raw2 = _asgi_call(web_server.web_app, "GET", "/api/profile/sh.600519")
    assert st == 200 and json.loads(raw2)["industries"] == ["食品饮料", "白酒"]
    assert calls["n"] == 1

    # 2b. detail=1 按需返回各概念入选理由
    sync._CONCEPT_REASON_CACHE.clear()
    reason_payload = {
        "result": {
            "data": [
                {"BOARD_NAME": "超级品牌", "IS_PRECISE": "1", "SELECTED_BOARD_REASON": "高端白酒核心品牌。"},
                {"BOARD_NAME": "央国企改革", "IS_PRECISE": "1", "SELECTED_BOARD_REASON": "贵州省国资委控股。"},
            ]
        }
    }
    monkeypatch.setattr(
        sync,
        "_https_json",
        lambda url, params, referer, timeout=5, retries=2: reason_payload if "datacenter.eastmoney.com" in url else sample,
    )
    st, _, raw_detail = _asgi_call(web_server.web_app, "GET", "/api/profile/sh.600519", query_string="detail=1")
    assert st == 200
    assert json.loads(raw_detail)["concept_reasons"] == {
        "超级品牌": "高端白酒核心品牌。",
        "央国企改革": "贵州省国资委控股。",
    }

    # 2c. 旧版 140 字截断缓存自动重拉完整题材
    sync._PROFILE_CACHE.clear()
    db.stock_profile_save(
        "sh.600519",
        {"industries": ["食品饮料"], "region": "贵州", "concepts": ["超级品牌"], "themes": [{"title": "旧", "text": "a" * 140 + "…"}]},
    )
    prof_refreshed = sync.fetch_stock_profile("sh.600519")
    assert len(prof_refreshed["themes"]) == 5 and not prof_refreshed["themes"][0]["text"].endswith("…")

    # 3. 指数与非法代码安全处理
    st, _, raw_idx = _asgi_call(web_server.web_app, "GET", "/api/profile/sh.000001")
    assert st == 200 and json.loads(raw_idx)["available"] is False
    st, _, _ = _asgi_call(web_server.web_app, "GET", "/api/profile/bad_code")
    assert st == 400

    # 4. 离线冷却保护：接口异常后 30 秒内快速返回 available=False，不反复阻塞网络
    sync._PROFILE_CACHE.clear()
    sync._PROFILE_OFFLINE_UNTIL = 0.0
    fail_calls = {"n": 0}

    def _boom(*a, **k):
        fail_calls["n"] += 1
        raise RuntimeError("offline")

    monkeypatch.setattr(sync, "_https_json", _boom)
    assert sync.fetch_stock_profile("sz.000001")["available"] is False
    assert sync.fetch_stock_profile("sz.000002")["available"] is False
    assert fail_calls["n"] == 1
    sync._PROFILE_OFFLINE_UNTIL = 0.0


def test_radar_day_rollover_and_pclose_write_throttle(isolated_db, monkeypatch):
    radar = sync.IntradayRadar()
    day1 = datetime(2026, 12, 1, 14, 51, 0)
    day2 = datetime(2026, 12, 2, 9, 35, 0)
    writes = []
    orig_update = db.radar_log_update

    def _spy_update(updates):
        writes.append(list(updates))
        return orig_update(updates)

    monkeypatch.setattr(db, "radar_log_update", _spy_update)

    def _mk(d_str, px, pct, amt_wan, outer, inner, ts):
        return {"sz.002501": {
            "date": d_str, "code": "sz.002501", "name": "节流测试", "close": px, "high": px, "pctChg": pct,
            "amount": amt_wan * 1e4, "volume": amt_wan * 1e4 / 9.9,
            "outer_vol": outer, "inner_vol": inner, "limit_up": 11.0,
            "quote_ts": ((day1 if d_str == "2026-12-01" else day2) - timedelta(seconds=(6 - int(ts[-1])) * 10)).strftime("%Y%m%d%H%M%S"),
            "prev_close": px / (1 + pct / 100), "is_delisted": False,
        }}

    # 尾盘 14:51 触发急速拉升
    radar._process_snapshots(_mk("2026-12-01", 10.0, 1.0, 5000, 1_000_000, 1_000_000, "t1"), 100.0, day1)
    radar._process_snapshots(_mk("2026-12-01", 10.05, 1.5, 5300, 1_100_000, 1_050_000, "t2"), 120.0, day1)
    a3 = radar._process_snapshots(_mk("2026-12-01", 10.22, 3.2, 7200, 1_750_000, 1_150_000, "t3"), 150.0, day1)
    assert len(a3) == 1 and len(radar._alerts) == 1

    # 14:51 后连续 3 帧（间隔 10 秒）仅首次落盘 pclose，其余被 60 秒节流缓冲在内存，休市 flush 补写最新价
    radar._process_snapshots(_mk("2026-12-01", 10.25, 3.5, 7400, 1_800_000, 1_180_000, "t4"), 160.0, day1)
    radar._process_snapshots(_mk("2026-12-01", 10.28, 3.8, 7600, 1_850_000, 1_200_000, "t5"), 170.0, day1)
    radar._process_snapshots(_mk("2026-12-01", 10.31, 4.1, 7800, 1_900_000, 1_220_000, "t6"), 180.0, day1)
    assert len(writes) == 1 and writes[0][0][2] == 10.25
    radar._flush_pending_pclose()
    assert len(writes) == 2 and writes[1][0][2] == 10.31

    # 跨交易日自动清零旧预警、历史窗口与冷却
    radar._process_snapshots(_mk("2026-12-02", 10.40, 0.9, 1000, 200_000, 150_000, "d2_1"), 5000.0, day2)
    assert len(radar._alerts) == 0 and len(radar._cooldown) == 0 and len(radar._history["sz.002501"]) == 1


def test_hot_ranks_dual_merge_and_api(isolated_db, monkeypatch):
    import json
    import web_server
    from datetime import datetime

    class HotClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)

    monkeypatch.setattr(sync, "datetime", HotClock)
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-12-11")

    assert sync._norm_ashare_code("000158") == "sz.000158"
    assert sync._norm_ashare_code("SH600410") == "sh.600410"
    assert sync._norm_ashare_code("688981") == "sh.688981"
    assert sync._norm_ashare_code("830001") is None  # 非沪深 A 股跳过

    sync._HOT_CACHE["ts"] = 0.0
    sync._HOT_CACHE["data"] = None
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda limit=50: [
        {"rank": 1, "code": "sz.000158", "name": "常山北明", "pctChg": 10.01, "rank_chg": 2,
         "hot_val": "115.8万", "concepts": ["华为概念", "信创"], "pop_tag": "持续上榜", "reason": "昇腾生态合作"},
        {"rank": 2, "code": "sh.600410", "name": "华胜天成", "pctChg": 7.02, "rank_chg": -1,
         "hot_val": "95.9万", "concepts": ["云计算"], "pop_tag": "", "reason": ""},
    ])
    monkeypatch.setattr(sync, "_fetch_em_hot", lambda limit=50: [
        {"rank": 1, "code": "sz.000158", "name": "sz.000158", "pctChg": None, "rank_chg": 0,
         "hot_val": "", "concepts": [], "pop_tag": "", "reason": ""},
        {"rank": 2, "code": "sz.002261", "name": "sz.002261", "pctChg": None, "rank_chg": 3,
         "hot_val": "", "concepts": [], "pop_tag": "", "reason": ""},
    ])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, progress=None, **kwargs: {
        "sz.000158": {"name": "常山北明", "date": "2026-12-11", "quote_ts": "20261211150000", "close": 22.00, "prev_close": 20.00, "pctChg": 10.0, "turn": 15.2, "amount": 3.5e9, "limit_up": 22.00},
        "sh.600410": {"name": "华胜天成", "date": "2026-12-11", "quote_ts": "20261211150000", "close": 11.20, "prev_close": 10.46, "pctChg": 7.07, "turn": 12.1, "amount": 1.8e9, "limit_up": 11.51},
        "sz.002261": {"name": "拓维信息", "date": "2026-12-11", "quote_ts": "20261211150000", "close": 30.80, "prev_close": 28.00, "pctChg": 10.0, "turn": 18.0, "amount": 4.2e9, "limit_up": 30.80},
    })

    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/hot", "force=1")
    assert st == 200
    data = json.loads(raw)
    assert data["sources"] == {"ths_ok": True, "em_ok": True}
    assert len(data["ths"]) == 2 and len(data["em"]) == 2
    assert len(data["dual"]) == 1 and data["dual"][0]["code"] == "sz.000158"
    assert data["dual"][0]["is_limit_up"] is True and data["dual"][0]["ths_rank"] == 1 and data["dual"][0]["em_rank"] == 1
    # 东财榜的共振股自动补全了同花顺的概念与名称
    assert data["em"][0]["name"] == "常山北明" and data["em"][0]["concepts"] == ["华为概念", "信创"]
    assert data["em"][1]["name"] == "拓维信息" and data["em"][1]["amount_yi"] == 42.0


def test_ifzq_mirror_failover_on_501(monkeypatch):
    seen = []

    def _fake(url, params, referer, timeout=6, retries=1):
        seen.append(url)
        if len(seen) == 1:
            raise RuntimeError("501 Server Error")
        return {"ok": True, "url": url}

    monkeypatch.setattr(sync, "_https_json", _fake)
    out = sync._ifzq_json("/appstock/app/minute/query", {"code": "sh603711"})
    assert out["ok"] is True and len(seen) == 2 and seen[0] != seen[1]


def test_radar_rush_score_accuracy_and_causal_hit_limit(isolated_db):
    # 1. 冲板指数准确性：贴板强主买高分 vs 水下远距低分、20cm 归一化、连发升级单调递增
    s_underwater, d_uw = sync._calc_rush_score(
        tag="急速拉升", dist_limit=16.3, is_20cm=False, is_st=False,
        abr_pct=89, buy_net_wan=1389, d_pct=1.6, min_delta_wan=1000, hit_count=1,
    )
    s_strong, d_st = sync._calc_rush_score(
        tag="冲板扫货", dist_limit=1.5, is_20cm=False, is_st=False,
        abr_pct=92, buy_net_wan=1500, d_pct=2.2, min_delta_wan=1000,
        hit_count=3, escalated=True, in_hot_dual=True, in_focus=True,
    )
    s_20cm, _ = sync._calc_rush_score(
        tag="急速拉升", dist_limit=4.4, is_20cm=True, is_st=False,
        abr_pct=75, buy_net_wan=800, d_pct=2.4, min_delta_wan=1000, hit_count=2,
    )
    s_10cm_same_dist, _ = sync._calc_rush_score(
        tag="急速拉升", dist_limit=4.4, is_20cm=False, is_st=False,
        abr_pct=75, buy_net_wan=800, d_pct=2.4, min_delta_wan=1000, hit_count=2,
    )
    assert 1 <= s_underwater < 50 and "距板0" in d_uw
    assert 85 <= s_strong <= 99 and "=" in d_st
    assert s_20cm > s_10cm_same_dist  # 同样距板 4.4%，20cm 股相对距离更近，分应更高
    score_args = dict(tag="急速拉升", dist_limit=4.4, is_20cm=False,
                      abr_pct=75, buy_net_wan=800, d_pct=2.4, min_delta_wan=1000, hit_count=2)
    assert sync._calc_rush_score(**score_args, is_st=True, trade_date="2026-07-06")[0] == s_10cm_same_dist
    assert sync._calc_rush_score(**score_args, is_st=True, trade_date="2026-07-03")[0] < s_10cm_same_dist

    # 2. 因果封板率准确性：触发前曾摸板(high==limit_up)不算；只有触发之后 price 真正触板才记 hit_limit=1
    radar = sync.IntradayRadar()
    now = datetime.now().replace(hour=14, minute=10, second=0, microsecond=0)
    day = now.strftime("%Y-%m-%d")

    def _mk(px, high, pct, amt_wan, outer, inner, ts):
        return {"sz.002601": {
            "date": day, "code": "sz.002601", "name": "封板测试", "close": px, "high": high, "pctChg": pct,
            "amount": amt_wan * 1e4, "volume": amt_wan * 1e4 / 9.9,
            "outer_vol": outer, "inner_vol": inner, "limit_up": 11.0,
            "quote_ts": (now - timedelta(seconds=(4 - int(ts[-1])) * 20)).strftime("%Y%m%d%H%M%S"),
            "prev_close": px / (1 + pct / 100), "is_delisted": False,
        }}

    radar._process_snapshots(_mk(10.00, 11.00, 0.0, 5000, 1_000_000, 1_000_000, "x1"), 100.0, now)
    radar._process_snapshots(_mk(10.06, 11.00, 0.6, 5300, 1_120_000, 1_030_000, "x2"), 120.0, now)
    a3 = radar._process_snapshots(_mk(10.25, 11.00, 2.5, 7200, 1_800_000, 1_100_000, "x3"), 150.0, now)
    assert len(a3) == 1 and 1 <= a3[0]["rush_score"] <= 99
    # 触发帧 high 虽然是 11.00（早盘曾摸板），但当前未封板 -> hit_limit 必须仍为 0
    stats0 = {s["tag"]: s for s in db.radar_log_stats(30)}
    assert stats0["急速拉升"]["limit_hits"] == 0 and stats0["急速拉升"]["limit_rate"] == 0.0

    # 触发之后下一帧价格真正封死 11.00 -> 记为真实封板 hit_limit=1
    radar._process_snapshots(_mk(11.00, 11.00, 10.0, 9500, 2_500_000, 1_150_000, "x4"), 180.0, now)
    stats1 = {s["tag"]: s for s in db.radar_log_stats(30)}
    assert stats1["急速拉升"]["limit_hits"] == 1 and stats1["急速拉升"]["limit_rate"] == 100.0


def test_radar_auto_all_persistence_and_autostart(isolated_db, monkeypatch):
    import json
    import web_server

    radar = sync.IntradayRadar()
    monkeypatch.setattr(sync, "_RADAR_SINGLETON", radar)
    # 屏蔽真实后台线程启动，仅验证配置持久化与重启恢复逻辑
    monkeypatch.setattr(sync.IntradayRadar, "_ensure_thread", lambda self: None)

    assert radar.snapshot()["auto_all"] is False
    st, _, raw = _asgi_call(
        web_server.web_app, "POST", "/api/radar/config",
        json_body={"auto_all": True, "min_delta_wan": 500},
    )
    assert st == 200
    snap = json.loads(raw)["radar"]
    assert snap["auto_all"] is True and snap["scope"] == "all" and snap["enabled"] is True and snap["min_delta_wan"] == 500

    # 模拟重启服务：新实例调用 apply_saved_autostart() 自动恢复为全市场 + 500万门槛
    fresh_radar = sync.IntradayRadar()
    restored = fresh_radar.apply_saved_autostart()
    assert restored["auto_all"] is True and restored["scope"] == "all" and restored["enabled"] is True and restored["min_delta_wan"] == 500

    # 关闭开盘自动开启后，下次重启保持默认关闭
    fresh_radar.configure(auto_all=False, enabled=False)
    fresh_radar2 = sync.IntradayRadar()
    restored2 = fresh_radar2.apply_saved_autostart()
    assert restored2["auto_all"] is False and restored2["enabled"] is False and restored2["min_delta_wan"] == 500


def test_call_auction_screener_accuracy_and_modes(isolated_db, monkeypatch):
    import json
    import web_server
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: "2026-12-01")
    class AuctionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 2, 9, 27, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", AuctionClock)

    # 准备两日历史日线（2026-12-01 为昨日，2026-12-02 模拟当日已同步但 prev_day_summary 必须严格取 < 2026-12-02 的昨日！）
    df_rows = [
        {"date": "2026-12-01", "code": "sz.002261", "open": 28.5, "high": 29.1, "low": 27.5, "close": 27.91, "volume": 5e7, "amount": 1.4e9, "turn": 10.0, "pctChg": -1.2, "isST": "0"},
        {"date": "2026-12-01", "code": "sh.600111", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.0, "volume": 2e7, "amount": 2.0e8, "turn": 5.0, "pctChg": 1.0, "isST": "0"},
        {"date": "2026-12-01", "code": "sz.002222", "open": 20.0, "high": 20.5, "low": 19.8, "close": 20.0, "volume": 1e7, "amount": 2.0e8, "turn": 4.0, "pctChg": 0.5, "isST": "0"},
        # 故意写入当日 2026-12-02 的更大数据，验证 prev_day_summary 绝不误拿当日当昨日
        {"date": "2026-12-02", "code": "sz.002261", "open": 29.5, "high": 30.7, "low": 29.2, "close": 30.7, "volume": 3e8, "amount": 9.0e9, "turn": 26.5, "pctChg": 10.0, "isST": "0"},
    ]
    db._cache_write(pd.DataFrame(df_rows).assign(turn_source="test"))
    db.cache_universe_save(pd.DataFrame([
        {"code": "sz.002261", "code_name": "拓维信息"},
        {"code": "sh.600111", "code_name": "一字封板股"},
        {"code": "sz.002222", "code_name": "缩量高开股"},
    ]))
    db.stock_profile_save("sz.002261", {"industries": ["计算机", "软件开发"], "region": "湖南", "concepts": ["华为昇腾"], "themes": []})
    sync._AUCTION_CACHE.clear()
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda force=False: {
        "available": True, "stale": False, "trade_date": "2026-12-02",
        "dual": [{"code": "sz.002261", "quote_date": "2026-12-02", "quote_status": "live"}], "ths": [], "em": []})

    # 1. 09:18 撮合前必须拒绝返回虚假榜单
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, progress=None: {
        "sz.002261": {"date": "2026-12-02", "name": "拓维信息", "open": 29.5, "close": 29.5, "prev_close": 27.91, "amount": 2.1e8, "limit_up": 30.7, "quote_ts": "20261202091800", "is_delisted": False},
    })
    pre = sync.scan_call_auction(force=True)
    assert pre["mode"] == "pre_match" and pre["items"] == []

    # 2. 09:26 实时竞价锁定：拓维信息(高开+5.70%、竞价2.1亿占昨额15%、昨日收阴 -> 弱转强)命中；一字板(11.0==涨停)和缩量高开(占比1%)严格排除
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, progress=None: {
        "sz.002261": {"date": "2026-12-02", "name": "拓维信息", "open": 29.5, "high": 29.5, "low": 29.5, "close": 29.5, "prev_close": 27.91, "pctChg": 5.7, "amount": 2.1e8, "limit_up": 30.7, "quote_ts": "20261202092600", "is_delisted": False},
        "sh.600111": {"date": "2026-12-02", "name": "一字封板股", "open": 11.0, "high": 11.0, "low": 11.0, "close": 11.0, "prev_close": 10.0, "pctChg": 10.0, "amount": 5.0e7, "limit_up": 11.0, "quote_ts": "20261202092600", "is_delisted": False},
        "sz.002222": {"date": "2026-12-02", "name": "缩量高开股", "open": 20.6, "high": 20.6, "low": 20.6, "close": 20.6, "prev_close": 20.0, "pctChg": 3.0, "amount": 2.0e6, "limit_up": 22.0, "quote_ts": "20261202092600", "is_delisted": False},
    })
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/auction", "min_amt=1500&min_ratio=5&force=1")
    assert st == 200
    res = json.loads(raw)
    assert res["mode"] == "live_auction" and res["prev_date"] == "2026-12-01"
    assert len(res["items"]) == 1
    top = res["items"][0]
    assert top["code"] == "sz.002261" and top["pattern"] == "弱转强"
    assert abs(top["auc_ratio"] - 15.0) < 0.05 and top["sector"] == "软件开发" and top["hot_dual"] is True
    assert res["filters"]["automatic"] is False
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/auction", "force=1")
    automatic = json.loads(raw)
    assert st == 200 and automatic["filters"] == dict(automatic=True, min_amt_wan=1000, min_ratio_pct=5.)
    assert [item["code"] for item in automatic["items"]] == [top["code"]]

    # 3. 复盘统计接口正常返回
    st, _, raw_s = _asgi_call(web_server.web_app, "GET", "/api/auction/stats", "days=30")
    assert st == 200 and json.loads(raw_s)["stats"][0]["pattern"] == "弱转强"


def test_intraday_auction_curve_0915_to_0925_accuracy(monkeypatch):
    class AuctionClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 2, 10, 0, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", AuctionClock)
    sync._CCA_CACHE.clear()
    sync._CCA_OFFLINE_UNTIL = 0.0
    sample = {
        "data": {
            "cp": 27910,
            "data": [
                {"t": 91500, "p": 30700, "v": 13718, "bs": 4},
                {"t": 92000, "p": 30700, "v": 35000, "bs": 4},
                {"t": 92457, "p": 29500, "v": 66320, "bs": 4},
                {"t": 92500, "p": 29500, "v": 74367, "bs": 2},
                {"t": 93000, "p": 29480, "v": 39527, "bs": 1},
            ],
        }
    }
    monkeypatch.setattr(sync, "_urllib_json", lambda url, params, referer, timeout=4.5: sample)
    pts = sync.fetch_intraday_auction_curve("sz.002261", trade_date="2026-12-02")
    assert len(pts) == 4 and pts[0]["time"] == "09:15:00" and pts[0]["sec"] == 0
    assert pts[-1]["time"] == "09:25:00" and pts[-1]["sec"] == 600
    assert pts[-1]["price"] == 29.5 and pts[-1]["vol"] == 7436700.0 and pts[-1]["amt"] == 219382650.0
    assert sync.fetch_intraday_auction_curve("sh.000001") == []

    # 逐笔竞价源断流时保留缺失，09:30首分钟不能冒充09:25撮合。
    sync._INTRADAY_CACHE.clear()
    sync._INTRADAY_OFFLINE_UNTIL = 0.0
    monkeypatch.setattr(sync, "fetch_intraday_auction_curve", lambda code, trade_date=None: [])
    qt = [""] * 50
    qt[3], qt[4], qt[5], qt[30] = "29.42", "27.91", "29.50", "20261202100000"
    monkeypatch.setattr(sync, "_ifzq_json", lambda path, params, timeout=4, retries=1: {
        "data": {"sz002261": {
            "data": {"date": "20261202", "data": ["0930 29.50 74367 219382650.00", "0931 29.42 370038 1087131700.89"]},
            "qt": {"sz002261": qt},
        }}
    })
    intra = sync.fetch_intraday_minute("sz.002261", include_auction=True)
    assert intra["auction_points"] == []
    assert intra["points"][0]["hhmm"] == "09:30" and intra["points"][0]["vol"] == 7436700.0


def test_market_leaders_and_mainline_sectors_accuracy(monkeypatch):
    import json
    import web_server
    sync._LEADERS_CACHE.clear()
    sync._ZT_DAY_CACHE.clear()
    sample = {
        "data": {
            "qdate": "20261203",
            "pool": [
                # 空间总龙（IT服务Ⅱ, 6连板, 换手充分）
                {"c": "000158", "m": 0, "n": "常山北明", "p": 22360, "zdp": 9.99, "amount": 61.19e8, "ltsz": 350e8, "hs": 17.25, "lbc": 6, "fbt": 92500, "lbt": 93336, "fund": 12.0e8, "zbc": 1, "hybk": "IT服务Ⅱ", "zttj": {"days": 12, "ct": 7}},
                # 同板块中军龙（成交45亿）
                {"c": "000034", "m": 0, "n": "神州数码", "p": 28790, "zdp": 10.01, "amount": 45.16e8, "ltsz": 160e8, "hs": 18.9, "lbc": 2, "fbt": 95212, "lbt": 100118, "fund": 5.2e8, "zbc": 2, "hybk": "IT服务Ⅱ", "zttj": {"days": 5, "ct": 4}},
                {"c": "002065", "m": 0, "n": "东华软件", "p": 7380, "zdp": 9.99, "amount": 5.4e8, "ltsz": 210e8, "hs": 2.6, "lbc": 2, "fbt": 93121, "lbt": 93121, "fund": 3.3e8, "zbc": 0, "hybk": "IT服务Ⅱ", "zttj": {"days": 5, "ct": 3}},
                # 化学制品主线（3家涨停：1只一字板 + 1只换手龙头 + 1只中军）
                {"c": "002226", "m": 0, "n": "江南化工", "p": 6100, "zdp": 10.0, "amount": 1.0e8, "ltsz": 150e8, "hs": 0.65, "lbc": 1, "fbt": 92500, "lbt": 92500, "fund": 12.2e8, "zbc": 0, "hybk": "化学制品", "zttj": {"days": 1, "ct": 1}},
                {"c": "600500", "m": 1, "n": "中化国际", "p": 4800, "zdp": 10.02, "amount": 2.5e8, "ltsz": 160e8, "hs": 3.8, "lbc": 1, "fbt": 93009, "lbt": 93009, "fund": 2.3e8, "zbc": 0, "hybk": "化学制品", "zttj": {"days": 1, "ct": 1}},
                {"c": "002407", "m": 0, "n": "多氟多", "p": 14500, "zdp": 10.0, "amount": 26.5e8, "ltsz": 140e8, "hs": 16.0, "lbc": 1, "fbt": 102448, "lbt": 102448, "fund": 13.2e8, "zbc": 0, "hybk": "化学制品", "zttj": {"days": 1, "ct": 1}},
                # 孤立首板（仅1家，绝不贴假龙头标签）
                {"c": "000564", "m": 0, "n": "供销大集", "p": 1420, "zdp": 10.08, "amount": 7.8e8, "ltsz": 200e8, "hs": 3.7, "lbc": 1, "fbt": 94730, "lbt": 104824, "fund": 3.3e8, "zbc": 2, "hybk": "一般零售", "zttj": {"days": 1, "ct": 1}},
            ],
        }
    }
    sample["rc"] = 0
    sample["data"]["tc"] = len(sample["data"]["pool"])
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **kw: ["20261203"])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {
        f"{'sh' if row['m'] else 'sz'}.{row['c']}": {
            "date": "2026-12-03", "quote_ts": "20261203150000", "close": row["p"] / 1000,
            "pctChg": row["zdp"], "limit_up": row["p"] / 1000,
            "prev_close": row["p"] / 1000 / (1 + row["zdp"] / 100),
        } for row in sample["data"]["pool"]
    })
    monkeypatch.setattr(sync, "_urllib_json", lambda url, params, referer, timeout=5.0: sample)
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda force=False: {"dual": [{"code": "sz.000158"}], "ths": [], "em": []})
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/leaders", "days=1&force=1")
    assert st == 200
    res = json.loads(raw)
    lmap = res["leader_map"]
    assert res["trade_date"] == "2026-12-03" and res["total_zt"] == 7 and res["max_lbc"] == 6
    rows = {row["code"]: row for row in res["items"]}
    # Historical close evidence can produce candidates, but never today's actionable map.
    assert lmap == {}
    assert rows["sz.000158"]["role"] == "连板高度候选" and rows["sz.000158"]["sector"] == "IT服务"
    assert sync._normalize_hybk("计算机设") == "计算机设备" and sync._normalize_hybk("自动化设") == "自动化设备"
    assert rows["sz.000034"]["role"] == ""  # The true maximum turnover already owns the height role.
    assert rows["sz.000034"]["amt_yi"] == 45.16
    assert rows["sz.002226"]["is_auction_sealed"] is True
    assert rows["sz.002226"]["is_one_word"] is False
    assert rows["sh.600500"]["role"] == ""
    assert rows["sz.002407"]["role"] == "行业容量候选"
    assert "sz.000564" not in lmap  # 孤立首板绝不虚标龙头


def test_radar_live_changes_stream_ingest_and_filters(isolated_db, monkeypatch):
    from datetime import datetime
    radar = sync.IntradayRadar()
    radar._scope = "all"
    radar._min_delta_wan = 1000
    radar._exclude_st = True
    rows = [
        {"tm": 110339, "c": "003007", "m": 0, "n": "直真科技", "t": 4, "i": "40.70,67000,40.70,0.10"},
        {"tm": 110334, "c": "688629", "m": 1, "n": "华丰科技", "t": 64, "i": "169163,147.05,0.032,24866980.99"},
        {"tm": 110334, "c": "300998", "m": 0, "n": "宁波方正", "t": 8193, "i": "145800,27.03,0.01,2000000.00"},  # <500万应过滤
        {"tm": 110330, "c": "000004", "m": 0, "n": "*ST国华", "t": 8201, "i": "0.04,10.0,0.03"},  # ST 应过滤
    ]
    for row in rows:
        row["date"] = "2026-12-03"
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {
        "sz.003007": {"date": "2026-12-03", "quote_ts": "20261203110400", "close": 40.7,
                      "prev_close": 37., "pctChg": 10., "limit_up": 40.7},
        "sh.688629": {"date": "2026-12-03", "quote_ts": "20261203110400", "close": 147.05,
                      "prev_close": 147.05 / 1.032, "pctChg": 3.2},
    })
    n1 = radar._ingest_live_changes(rows, 1000.0, datetime(2026, 12, 3, 11, 4, 0), set())
    assert n1 == 2
    tags = {a["code"]: (a["tag"], a["level"]) for a in radar._alerts}
    assert tags == {"sz.003007": ("冲板扫货", "high"), "sh.688629": ("放量点火", "low")}
    # 同批重复拉取应 100% 去重
    assert radar._ingest_live_changes(rows, 1002.5, datetime(2026, 12, 3, 11, 4, 3), set()) == 0


def test_radar_unknown_limit_is_excluded_from_hit_rate_denominator(isolated_db):
    from datetime import datetime
    day = datetime.now(sync._CHINA_TZ).date().isoformat()
    alerts = [{"uid": f"limit-{i}", "code": "sh.600001", "name": "测试股", "tag": "放量点火",
               "price": 10., "hit_limit": hit, "evidence_version": 1} for i, hit in enumerate((None, 0, 1))]
    db.radar_log_insert(day, alerts)
    data = db.radar_log_stats()[0]
    assert data["n"] == 3 and data["limit_samples"] == 2
    assert data["limit_hits"] == 1 and data["limit_rate"] == 50.


def test_radar_legacy_evidence_is_preserved_but_not_counted(isolated_db):
    day = datetime.now(sync._CHINA_TZ).date().isoformat()
    db.radar_log_insert(day, [{"uid": "legacy", "code": "sh.600001", "tag": "急速拉升",
                              "price": 10., "hit_limit": 1, "abr": 75, "rush_score": 88}])
    stats = db.radar_log_stats()[0]
    assert stats["n"] == 0 and stats["unverified_samples"] == 1
    assert stats["limit_rate"] is None and stats["p5"]["n"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*),MAX(abr),MAX(evidence_version) FROM radar_log").fetchone() == (1, 75., 0)


def test_intraday_orderbook_and_ticks_accuracy(isolated_db, monkeypatch):
    qt = [""] * 35
    qt[7], qt[8] = "195003", "179432"
    # 买1~买5 (qt[9..18]) 与 卖1~卖5 (qt[19..28])
    bids = [(8.38, 1874), (8.37, 226), (8.36, 460), (8.35, 1510), (8.34, 673)]
    asks = [(8.40, 471), (8.41, 274), (8.42, 763), (8.43, 981), (8.44, 2990)]
    for i, (p, v) in enumerate(bids):
        qt[9 + i * 2], qt[10 + i * 2] = str(p), str(v)
    for i, (p, v) in enumerate(asks):
        qt[19 + i * 2], qt[20 + i * 2] = str(p), str(v)
    ob = sync._parse_orderbook_from_qt(qt)
    assert ob is not None
    assert ob["asks"][0]["label"] == "卖5" and ob["asks"][0]["price"] == 8.44 and abs(ob["asks"][0]["amt_wan"] - 252.36) < 0.05
    assert ob["bids"][0]["label"] == "买1" and ob["bids"][0]["price"] == 8.38 and abs(ob["bids"][0]["amt_wan"] - 157.04) < 0.05
    assert ob["weibi"] < 0  # 卖盘略大于买盘

    sync._TICKS_CACHE.clear()
    monkeypatch.setattr(sync, "_urllib_json", lambda url, params, referer, timeout=3.0: {
        "data": {"data": [{"t": 113000, "p": 8390, "v": 132, "bs": 1}, {"t": 112957, "p": 8400, "v": 79, "bs": 2}]}
    })
    ticks = sync.fetch_intraday_ticks("sz.002361", limit=10)
    assert len(ticks) == 2 and ticks[0]["time"] == "11:30:00" and abs(ticks[0]["amt_wan"] - 11.07) < 0.02
    assert ticks[1]["bs"] == 2 and abs(ticks[1]["amt_wan"] - 6.64) < 0.02

    # 端到端校验 /api/intraday 路由必须正确透传 orderbook 与 ticks
    import json, web_server
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda code, include_auction=True: {
        "code": code, "name": "神剑股份", "date": "2026-12-03", "quote_time": "11:30:00",
        "is_live": True, "prev_close": 8.31, "limit_up": 9.14, "limit_down": 7.48,
        "quote": {"date": "2026-12-03", "open": 8.35, "high": 8.44, "low": 8.19, "close": 8.39, "pctChg": 0.96, "amp": 3.01, "turn": 3.94, "amount": 3.12e8, "volume": 37443500},
        "points": [{"hhmm": "09:30", "price": 8.35, "avg": 8.35, "vol": 100000, "pct": 0.48}],
        "auction_points": [], "orderbook": ob, "ticks": ticks,
    })
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/intraday/sz.002361")
    assert st == 200
    body = json.loads(raw)
    assert body["orderbook"]["bids"][0]["price"] == 8.38 and len(body["ticks"]) == 2

    # 校验 1 秒极速盘口接口 /api/orderbook/{code}
    monkeypatch.setattr(sync, "fetch_live_orderbook", lambda code: {
        "code": code, "quote_time": "14:18:36", "price": 8.39, "prev_close": 8.31, "pctChg": 0.96,
        "orderbook": ob, "ticks": ticks,
    })
    st_ob, _, raw_ob = _asgi_call(web_server.web_app, "GET", "/api/orderbook/sz.002361")
    assert st_ob == 200
    ob_body = json.loads(raw_ob)
    assert ob_body["available"] is True and ob_body["orderbook"]["bids"][0]["price"] == 8.38 and len(ob_body["ticks"]) == 2

    # 校验人气热榜缩略分时批量接口 POST /api/intraday/mini
    sync._MINI_INTRA_CACHE.clear()
    st_m, _, raw_m = _asgi_call(web_server.web_app, "POST", "/api/intraday/mini", json_body={"codes": ["sz.002361"]})
    assert st_m == 200
    m_body = json.loads(raw_m)
    assert m_body["items"]["sz.002361"]["prev_close"] == 8.31
    assert m_body["items"]["sz.002361"]["trade_date"] == "2026-12-03"


def test_mini_intraday_overnight_expiry(monkeypatch):
    import time
    sync._MINI_INTRA_CACHE.clear()
    # 模拟昨日收盘后写入的 finalized=True 缩略分时缓存，今日请求不得命中昨日旧线
    sync._MINI_INTRA_CACHE[("sz.002361", "2000-01-01")] = (
        time.monotonic(), True, {"prev_close": 1.0, "prices": [1.0, 1.1], "total_slots": 241, "pts_count": 2}
    )
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda code, include_auction=False: {
        "date": "2026-12-03", "prev_close": 8.88,
        "points": [{"hhmm": "09:30", "price": 8.95}, {"hhmm": "09:31", "price": 9.10}],
    })
    res = sync.fetch_intraday_mini_batch(["sz.002361"])
    assert res["sz.002361"]["prev_close"] == 8.88 and res["sz.002361"]["prices"][-1] == 9.10
    assert res["sz.002361"]["slots"] == [0, 1]


@pytest.mark.parametrize("minutes,slots", [
    (["09:30", "10:30", "14:59"], [0, 60, 239]),
    (["11:30", "13:00", "15:00"], [120, 120, 240]),
    (["09:31", "09:30"], None), (["09:30", "12:00"], None),
    (["09:30", "09:60"], None), (["09:30", None], None),
])
def test_mini_intraday_session_positions(monkeypatch, minutes, slots):
    sync._MINI_INTRA_CACHE.clear()
    calls = []
    def fetch(code, include_auction=True):
        calls.append((code, include_auction))
        return {"code": code, "date": "2026-12-03", "prev_close": 10.,
                "points": [{"hhmm": minute, "price": 10. + i / 100} for i, minute in enumerate(minutes)]}
    monkeypatch.setattr(sync, "fetch_intraday_minute", fetch)
    result = sync.fetch_intraday_mini_batch(["sz.002361", "sz.002361"])
    assert calls == [("sz.002361", False)]  # One lightweight request, no auction/tick extras.
    if slots is None:
        assert result == {}
    else:
        assert result["sz.002361"]["slots"] == slots
        assert len(result["sz.002361"]["prices"]) == len(slots)


def test_radar_focus_mode_and_cross_day_seen_reset(isolated_db, monkeypatch):
    radar = sync.IntradayRadar()
    radar.configure(scope="focus", focus_codes=[])
    db.watchlist_add("sz.002361", "神剑股份")
    targets = radar._resolve_targets()
    assert targets == ["sz.002361"]
    focus_set = set(targets)

    # focus 模式仅放行自选/盯盘股；即便只看 1 只且过滤其它全市场异动，也不能全市场漏放
    rows = [
        {"tm": 100500, "c": "600999", "m": 1, "n": "非盯盘股", "t": 4, "i": "12.00,50000,12.00,0.10"},
        {"tm": 100501, "c": "002361", "m": 0, "n": "神剑股份", "t": 8201, "i": "0.03,8.50,0.025"},
    ]
    d1 = datetime(2026, 12, 4, 10, 5, 2)
    current_day = ["2026-12-04"]
    for row in rows:
        row["date"] = current_day[0]
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {
        "sz.002361": {"date": current_day[0], "quote_ts": current_day[0].replace("-", "") + "100502",
                      "close": 8.5, "prev_close": 8.5 / 1.03, "pctChg": 3., "limit_up": 9.08},
    })
    n1 = radar._ingest_live_changes(rows, 100.0, d1, focus_set)
    assert n1 == 1 and len(radar._alerts) == 1 and radar._alerts[0]["code"] == "sz.002361"
    # 秒级异动流命中必须同步注册到 _tracking，确保 5/15/30m 复盘与封板率可追踪
    assert "sz.002361" in radar._track_by_code

    # 跨日唤醒后同 HHMMSS 时间戳不得被昨日 _seen_changes 误拦截，且昨日预警自动清空
    d2 = datetime(2026, 12, 7, 10, 5, 2)
    current_day[0] = rows[1]["date"] = "2026-12-07"
    n2 = radar._ingest_live_changes([rows[1]], 200.0, d2, focus_set)
    assert n2 == 1 and len(radar._alerts) == 1


def test_call_auction_flat_zero_pct_and_post_open_backfill(isolated_db, monkeypatch):
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: "2026-12-03")
    # 构造昨日收盘 10.0、成交 2 亿；今日高开 10.40（+4%）竞价抢筹 2000万（10%）
    df_prev = pd.DataFrame([
        {"date": "2026-12-03", "code": "sz.002361", "open": 9.8, "high": 10.1, "low": 9.7, "close": 10.0, "volume": 2e7, "amount": 2.0e8, "turn": 5.0, "pctChg": -1.0, "isST": "0"},
        {"date": "2026-12-03", "code": "sz.002362", "open": 20.0, "high": 20.5, "low": 19.8, "close": 20.0, "volume": 1e7, "amount": 4.0e7, "turn": 3.0, "pctChg": 0.5, "isST": "0"},
    ])
    db._cache_write(df_prev.assign(turn_source="test"))
    db.cache_universe_save(pd.DataFrame([
        {"code": "sz.002361", "code_name": "高开平收股"},
        {"code": "sz.002362", "code_name": "早盘掉队股"},
    ]))
    db.stock_profile_save("sz.002361", {"industries": ["化工", "塑料"], "region": "安徽", "concepts": [], "themes": []})
    # 只有来源可核验的09:25台账可用于盘后复盘；掉队股也必须回填其收盘表现。
    db.auction_log_save("2026-12-04", [{
        "code": "sz.002361", "name": "高开平收股", "open": 10.4, "prev_close": 10., "open_pct": 4.,
        "auc_amt_wan": 2000., "prev_amt_yi": 2., "auc_ratio": 10.,
        "pattern": "弱转强", "sector": "", "auc_score": 66, "close": 10.4, "pctChg": 4., "is_limit_up": False,
    }, {
        "code": "sz.002362", "name": "早盘掉队股", "open": 20.8, "prev_close": 20.0, "open_pct": 4.0,
        "auc_amt_wan": 2000.0, "prev_amt_yi": 2.0, "auc_ratio": 10.0,
        "pattern": "高开强攻", "sector": "", "auc_score": 66, "close": 20.8, "pctChg": 4.0, "is_limit_up": False,
    }], source="snapshot_0925")

    sync._AUCTION_CACHE.clear()
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda force=False: {"dual": [], "ths": [], "em": []})
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, progress=None: {
        "sz.002361": {"date": "2026-12-04", "name": "高开平收股", "open": 10.40, "close": 10.00, "prev_close": 10.00, "pctChg": 0.0, "amount": 3.0e8, "limit_up": 11.00, "quote_ts": "20261204150000", "is_delisted": False},
        # 掉队股在全市场快照里跌到了 -2%，但昨日成交额不足不会出现在候选 top_items 中
        "sz.002362": {"date": "2026-12-04", "name": "早盘掉队股", "open": 20.80, "close": 19.60, "prev_close": 20.00, "pctChg": -2.0, "amount": 5.0e7, "limit_up": 22.00, "quote_ts": "20261204150000", "is_delisted": False},
    })
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: pytest.fail("09:30 minute data cannot restore auction amount"))
    res = sync.scan_call_auction(min_amt_wan=1500, min_ratio_pct=5.0, force=True)
    assert len(res["items"]) == 1
    assert res["items"][0]["pctChg"] == 0.0  # 不可把 0.0% 错算成早盘 +4.0%
    with db.connect(timeout=30) as conn:
        row_lost = conn.execute("SELECT close_px, day_pct FROM auction_log WHERE day='2026-12-04' AND code='sz.002362'").fetchone()
    assert row_lost == (19.6, -2.0)


def test_update_cache_ex_div_full_range_and_sina_amount(isolated_db, monkeypatch):
    # 1. 构造 2026-01-01 起历史本地日线（除权前 20 元），同步窗口仅看最近几日（start='2026-11-20'）
    df = _make_ohlcv(n=6, start="2026-01-05", code="sh.600111")
    df["date"] = pd.to_datetime(["2026-01-05", "2026-01-06", "2026-01-07", "2026-11-20", "2026-11-23", "2026-11-24"])
    df[["open", "close"]] = 20.0
    df["pctChg"] = 0.0  # Synthetic flat prices must not retain the random series' returns.
    df["high"], df["low"] = 20.2, 19.8
    db._cache_write(df)

    seen_starts = []
    monkeypatch.setattr(sync, "_recent_trade_days", lambda end_str, now=None: ("2026-11-25", "2026-11-24"))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-11-25")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, progress=None, progress_range=None: {
        "sh.600111": {"date": "2026-11-25", "quote_ts": "20261125150000", "code": "sh.600111", "name": "除权测试", "open": 10.1, "high": 10.3, "low": 10.0, "close": 10.2, "prev_close": 10.0, "volume": 1e6, "amount": 1.02e7, "turn": 1.0, "pctChg": 2.0, "isST": "0"}
    })
    def _fake_em(code, f_start, f_end, name="", **kwargs):
        seen_starts.append(f_start)
        adjusted = df.copy()
        adjusted[["open", "close", "high", "low"]] /= 2
        last = adjusted.iloc[[-1]].assign(date=pd.Timestamp(f_end), open=10.1, close=10.2, high=10.3, low=10.,
                                          volume=1e6, amount=1.02e7, pctChg=2.)
        return pd.concat([adjusted, last], ignore_index=True)

    monkeypatch.setattr(sync, "_history_eastmoney", _fake_em)
    monkeypatch.setattr(sync, "_history_http", lambda *a, **k: pytest.fail("unexpected history retry"))
    monkeypatch.setattr(sync, "BAOSTOCK_AVAILABLE", False)
    result = sync.update_cache([("sh.600111", "除权测试")], "2026-11-20", "2026-11-25", None)
    assert result["updated"] == 1 and result["failed"] == 0
    assert seen_starts == ["2026-01-05"]  # 检测到除权后必须回补到本地最早日，不留断崖

    # 2. 新浪历史接口成交额必须按未复权原始价格×成交量计算
    class _FakeResp:
        def __init__(self, status_code, text):
            self.status_code = status_code
            self.text = text
        def raise_for_status(self): pass

    class _FakeSess:
        def get(self, url, **kwargs):
            if "qfq.js" in url:
                return _FakeResp(200, 'var x=({"data":[{"d":"2026-11-20","f":"2.0"}]});')
            return _FakeResp(200, 'var h=([{"day":"2026-11-18","open":"20.0","high":"20.0","low":"20.0","close":"20.0","volume":"100000"}]);')

    monkeypatch.setattr(sync, "_http_session", lambda: _FakeSess())
    sina_df = sync._history_sina("sh.600111", "2026-11-01", "2026-11-25", "除权测试")
    assert len(sina_df) == 1
    assert float(sina_df.iloc[0]["close"]) == 10.0
    assert pd.isna(sina_df.iloc[0]["amount"])


def test_multi_day_leaders_and_orderbook_live_resilience(monkeypatch):
    class LeaderClock(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)
    monkeypatch.setattr(sync, "datetime", LeaderClock)
    # 1. 多日主线（days=5）聚合验证
    sync._LEADERS_CACHE.clear()
    sync._ZT_DAY_CACHE.clear()
    pool_rows = [
        {"c": "000158", "m": 0, "n": "常山北明", "p": 24190, "zdp": 10.0, "amount": 40e8, "ltsz": 350e8, "hs": 15.0, "lbc": 4, "fbt": 93500, "lbt": 94000, "fund": 8e8, "zbc": 0, "hybk": "IT服务Ⅱ"},
        {"c": "600410", "m": 1, "n": "华胜天成", "p": 27500, "zdp": 10.0, "amount": 32e8, "ltsz": 280e8, "hs": 18.0, "lbc": 3, "fbt": 94500, "lbt": 95000, "fund": 4e8, "zbc": 0, "hybk": "IT服务Ⅱ"},
        {"c": "002261", "m": 0, "n": "拓维信息", "p": 32360, "zdp": 9.99, "amount": 25e8, "ltsz": 300e8, "hs": 12.0, "lbc": 2, "fbt": 100100, "lbt": 100100, "fund": 3e8, "zbc": 0, "hybk": "IT服务Ⅱ"},
    ]
    sessions = ["20261211", "20261210", "20261209", "20261208", "20261207"]
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **kw: sessions)
    monkeypatch.setattr(
        sync, "_urllib_json",
        lambda url, params, referer, timeout=5.0: {"rc": 0, "data": {
            "qdate": "20261211", "tc": len(pool_rows), "pool": pool_rows}},
    )
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda force=False: {"dual": [], "ths": [], "em": []})
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {
        "sz.000158": {"date": "2026-12-11", "quote_ts": "20261211150000", "close": 24.19,
                      "pctChg": 10., "limit_up": 24.19, "prev_close": 24.19 / 1.1},
    })
    res = sync.fetch_market_leaders(force=True, days=5)
    assert res["days"] == 5 and res["max_lbc"] == 4
    assert res["leader_map"]["sz.000158"]["role"] == "连板高度候选"
    assert res["items"][0]["live_price"] == 24.19

    # 相同 qdate 是数据集日期，不能将五个不同的已核验交易日合并成一天。
    sync._LEADERS_CACHE.clear()
    sync._ZT_DAY_CACHE.clear()
    monkeypatch.setattr(
        sync, "_urllib_json",
        lambda url, params, referer, timeout=5.0: {"rc": 0, "data": {
            "qdate": "20261211", "tc": len(pool_rows), "pool": pool_rows}},
    )
    res_dup = sync.fetch_market_leaders(force=True, days=5)
    assert res_dup["days"] == 5 and res_dup["items"][0]["zt_days"] == 5

    # 2. 当逐笔成交接口超时/报错时，fetch_live_orderbook 仍须秒返回有效五档盘口与完整极值字段
    sync._OB_CACHE.clear()
    qt_parts = [""] * 50
    qt_parts[1], qt_parts[3], qt_parts[4], qt_parts[5], qt_parts[6] = "神剑股份", "8.40", "8.30", "8.32", "12500"
    qt_parts[30], qt_parts[32], qt_parts[33], qt_parts[34], qt_parts[37], qt_parts[38] = "20261204101530", "1.20", "8.52", "8.25", "1050", "1.85"
    qt_parts[9], qt_parts[10], qt_parts[19], qt_parts[20] = "8.39", "100", "8.40", "200"

    class _MockQtResp:
        content = f'v_sz002361="{"~".join(qt_parts)}";'.encode("gbk")
        def raise_for_status(self): pass

    class _MockQtSess:
        def get(self, *a, **k): return _MockQtResp()

    monkeypatch.setattr(sync, "_http_session", lambda: _MockQtSess())
    monkeypatch.setattr(sync, "fetch_intraday_ticks", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("em timeout")))
    ob_res = sync.fetch_live_orderbook("sz.002361")
    assert ob_res is not None and ob_res["price"] == 8.4 and ob_res["orderbook"]["bids"][0]["price"] == 8.39 and ob_res["ticks"] == []
    assert ob_res["open"] == 8.32 and ob_res["high"] == 8.52 and ob_res["low"] == 8.25 and ob_res["turn"] == 1.85
    assert ob_res["amount"] == 10500000.0 and ob_res["volume"] == 1250000.0 and ob_res["amp"] == 3.25


# ==================== 7. Auto-drawing, Patterns & Chanlun tests ====================

def _make_series_df(closes, highs=None, lows=None, macd_hist=None, dif=None):
    n = len(closes)
    c = np.asarray(closes, dtype=np.float64)
    h = np.asarray(highs, dtype=np.float64) if highs is not None else c * 1.01
    l = np.asarray(lows, dtype=np.float64) if lows is not None else c * 0.99
    o = np.roll(c, 1)
    o[0] = c[0]
    df = pd.DataFrame({
        "date": pd.bdate_range("2025-01-02", periods=n),
        "open": o, "high": h, "low": l, "close": c,
        "volume": np.full(n, 1e6),
    })
    kdf = charts._resample_kline(df, "日线")
    if macd_hist is not None:
        kdf["macd_hist"] = np.asarray(macd_hist, dtype=np.float64)
    if dif is not None:
        kdf["dif"] = np.asarray(dif, dtype=np.float64)
    return kdf


def test_patterns_sr_trend_box_fib_accuracy():
    import patterns

    # 1. 箱体震荡 [10.0, 11.2] 持续 34 根后向上放量突破至 11.7 -> 识别箱体突破与等幅目标 ~12.4
    box_c = []
    for i in range(36):
        phase = i % 8
        vals = [10.1, 10.4, 10.8, 11.15, 11.0, 10.6, 10.2, 10.05]
        box_c.append(vals[phase])
    box_h = [v + 0.05 for v in box_c]
    box_l = [v - 0.05 for v in box_c]
    # 末尾 1 根突破箱体上沿
    box_c.append(11.70)
    box_h.append(11.80)
    box_l.append(11.25)
    res_box = patterns.analyze_kline(_make_series_df(box_c, box_h, box_l), "日线")
    assert res_box["box"] is not None
    assert res_box["box"]["status"] == "向上突破"
    assert abs(res_box["box"]["top"] - 11.2) < 0.15 and abs(res_box["box"]["bot"] - 10.0) < 0.15
    assert abs(res_box["box"]["target"] - (res_box["box"]["top"] + (res_box["box"]["top"] - res_box["box"]["bot"]))) < 0.05
    assert res_box["box"]["reached"] is False

    # 1b. 箱体突破已持续 7 根且达到目标位 -> 依然可画出原箱体平台并标记「突破达标」
    box_c2 = box_c[:-1] + [11.7, 11.9, 12.1, 12.3, 12.6, 12.8, 13.0]
    box_h2 = [v + 0.05 for v in box_c2]
    box_l2 = [v - 0.05 for v in box_c2]
    res_box2 = patterns.analyze_kline(_make_series_df(box_c2, box_h2, box_l2), "日线")
    assert res_box2["box"] is not None
    assert res_box2["box"]["status"] == "突破达标" and res_box2["box"]["reached"] is True
    assert abs(res_box2["box"]["top"] - 11.2) < 0.2 and abs(res_box2["box"]["bot"] - 10.0) < 0.2

    # 2. 清晰上升通道 + 斐波那契回撤 + 水平支撑阻力（单边上升趋势不应误判为横盘箱体）
    n = 70
    t = np.arange(n, dtype=np.float64)
    wave = np.sin(t * 2 * np.pi / 12.0) * 0.9
    tr_c = 10.0 + 0.14 * t + wave
    tr_h = tr_c + 0.25
    tr_l = tr_c - 0.25
    res_tr = patterns.analyze_kline(_make_series_df(tr_c, tr_h, tr_l), "日线")
    assert res_tr["box"] is None
    assert any(ln["kind"] == "up" for ln in res_tr["trendlines"])
    assert res_tr["channel"] is not None and res_tr["channel"]["kind"] == "up"
    assert res_tr["channel"]["high_proj"] > res_tr["channel"]["high_end"] > res_tr["channel"]["low_end"]
    assert res_tr["fib"] is not None and res_tr["fib"]["direction"] == "up"
    fib_map = {lv["label"]: lv["price"] for lv in res_tr["fib"]["levels"]}
    span = res_tr["fib"]["high_px"] - res_tr["fib"]["low_px"]
    assert abs(fib_map["61.8%"] - (res_tr["fib"]["high_px"] - 0.618 * span)) < 0.03
    assert abs(fib_map["161.8%"] - (res_tr["fib"]["low_px"] + 1.618 * span)) < 0.03
    assert any(lv["kind"] == "support" for lv in res_tr["sr"])

    # 3. 下跌波段斐波那契扩展位对称性（127.2% / 161.8% 向下扩展）
    dn_c = np.linspace(30.0, 20.0, 35)
    res_dn = patterns.analyze_kline(_make_series_df(dn_c, dn_c + 0.2, dn_c - 0.2), "日线")
    assert res_dn["fib"] is not None and res_dn["fib"]["direction"] == "down"
    dn_fib = {lv["label"]: lv["price"] for lv in res_dn["fib"]["levels"]}
    dn_span = res_dn["fib"]["high_px"] - res_dn["fib"]["low_px"]
    assert abs(dn_fib["127.2%"] - (res_dn["fib"]["high_px"] - 1.272 * dn_span)) < 0.03
    assert abs(dn_fib["161.8%"] - (res_dn["fib"]["high_px"] - 1.618 * dn_span)) < 0.03


def test_patterns_abc_double_and_head_shoulders_accuracy():
    import patterns

    def _interp(knots):
        out = []
        for (i0, p0), (i1, p1) in zip(knots, knots[1:]):
            seg = np.linspace(p0, p1, i1 - i0 + 1)
            out.extend(seg[:-1].tolist())
        out.append(knots[-1][1])
        return out

    # 1. 经典双底(W底)：15 -> 10.0 -> 12.6 -> 10.1 -> 13.1（突破颈线 12.6，目标 ~15.15）
    w_c = _interp([(0, 15.0), (10, 10.0), (20, 12.6), (30, 10.1), (36, 13.1)])
    res_w = patterns.analyze_kline(_make_series_df(w_c, [x * 1.005 for x in w_c], [x * 0.995 for x in w_c]), "日线")
    assert res_w["formations"] and res_w["formations"][0]["kind"] == "double_bottom"
    assert res_w["formations"][0]["status"] == "已突破颈线"
    assert 14.5 <= res_w["formations"][0]["target"] <= 15.8

    # 2. 经典头肩顶：10 -> 14.0(左肩) -> 12.0 -> 16.2(头) -> 12.0 -> 13.9(右肩) -> 11.4（跌破颈线 12.0，目标 ~7.8）
    hs_c = _interp([(0, 10.0), (8, 14.0), (16, 12.0), (24, 16.2), (32, 12.0), (40, 13.9), (46, 11.4)])
    res_hs = patterns.analyze_kline(_make_series_df(hs_c, [x * 1.004 for x in hs_c], [x * 0.996 for x in hs_c]), "日线")
    assert res_hs["formations"] and res_hs["formations"][0]["kind"] == "head_shoulders_top"
    assert res_hs["formations"][0]["status"] == "已跌破颈线"
    assert 7.0 <= res_hs["formations"][0]["target"] <= 8.6

    # 3. 看涨 ABC 回调波段：10.0(O) -> 15.0(A) -> 12.5(B, 回撤 0.5) -> 13.6（等幅 1:1 目标 ~17.5）
    abc_c = _interp([(0, 10.0), (12, 15.0), (22, 12.5), (27, 13.6)])
    res_abc = patterns.analyze_kline(_make_series_df(abc_c, [x * 1.004 for x in abc_c], [x * 0.996 for x in abc_c]), "日线")
    assert res_abc["abc"] is not None and res_abc["abc"]["direction"] == "up"
    assert abs(res_abc["abc"]["retracement"] - 0.5) < 0.08
    assert 17.0 <= res_abc["abc"]["target_100"] <= 18.0
    assert res_abc["abc"]["reached"] is False


def test_patterns_chanlun_containment_bi_zhongshu_and_signals():
    import patterns

    # 1. K 线包含关系处理精度：向上趋势中合并取 (max H, max L)，向下趋势取 (min H, min L)
    m_up = patterns._chan_merge_bars(
        np.array([10.0, 11.0, 10.8, 12.0]),
        np.array([9.0, 9.8, 10.0, 10.5]),
    )
    assert len(m_up) == 3 and m_up[1]["h"] == 11.0 and m_up[1]["l"] == 10.0
    m_dn = patterns._chan_merge_bars(
        np.array([12.0, 11.0, 10.8, 9.5]),
        np.array([11.0, 9.8, 10.0, 8.5]),
    )
    assert len(m_dn) == 3 and m_dn[1]["h"] == 10.8 and m_dn[1]["l"] == 9.8

    # 2. 构造标准严格笔 + 笔中枢 [11.0, 12.0] + 突破回踩 3 买 + 向下背驰 1 买 & 2 买
    def _interp(knots):
        out = []
        for (i0, p0), (i1, p1) in zip(knots, knots[1:]):
            seg = np.linspace(p0, p1, i1 - i0 + 1)
            out.extend(seg[:-1].tolist())
        out.append(knots[-1][1])
        return out

    # 场景 A：中枢 [11.0, 12.0] -> 向上突破至 14.0 -> 回踩 12.5 (> ZG 12.0) -> 再涨至 15.0 => 严格 3 买
    c_3b = _interp([
        (0, 12.0), (5, 10.0), (11, 12.0), (17, 11.0), (23, 12.2), (29, 10.8),
        (35, 14.0), (41, 12.6), (47, 15.2),
    ])
    kdf_3b = _make_series_df(c_3b, [x + 0.08 for x in c_3b], [x - 0.08 for x in c_3b])
    ch_3b = patterns.analyze_kline(kdf_3b, "日线")["chan"]
    assert len(ch_3b["bis"]) >= 6
    assert len(ch_3b["zhongshus"]) >= 1
    assert any(s["kind"] == "3B" for s in ch_3b["signals"])

    # 场景 B：顶分型(idx 2)强下跌进入中枢 -> 中枢震荡 -> 弱力度创新低背驰 (1买) -> 反弹后不创新低回踩 (2买)
    c_12b = _interp([
        (0, 19.0), (2, 20.0), (8, 15.0), (14, 17.0), (20, 15.2), (26, 16.8),
        (32, 13.8), (38, 15.8), (44, 14.4), (50, 16.5),
    ])
    n12 = len(c_12b)
    # 人工设定精确 MACD 柱与 DIF：进入下跌笔 [2..8] 绿柱面积大、离开笔 [26..32] 绿柱明显缩小 -> 标准底背驰
    hist_arr = np.zeros(n12)
    dif_arr = np.zeros(n12)
    hist_arr[3:9] = -2.0
    dif_arr[3:9] = -1.5
    hist_arr[27:33] = -0.4
    dif_arr[27:33] = -0.3
    kdf_12b = _make_series_df(c_12b, [x + 0.08 for x in c_12b], [x - 0.08 for x in c_12b], macd_hist=hist_arr, dif=dif_arr)
    ch_12b = patterns.analyze_kline(kdf_12b, "日线")["chan"]
    sig_kinds = {s["kind"] for s in ch_12b["signals"]}
    assert "1B" in sig_kinds and "2B" in sig_kinds

    # 3. 递归线段（标准特征序列）+ 高阶走势中枢（level=2）+ 线段级买卖点验证
    t6 = np.arange(600, dtype=np.float64)
    c6 = 20.0 + 4.0 * np.sin(t6 * 2 * np.pi / 150.0) + 1.8 * np.sin(t6 * 2 * np.pi / 22.0)
    kdf6 = _make_series_df(c6, c6 + 0.25, c6 - 0.25)
    ch6 = patterns.analyze_kline(kdf6, "日线")["chan"]
    conf_segs = [s for s in ch6["segments"] if not s["forming"]]
    assert len(conf_segs) >= 4
    for idx_s, s in enumerate(conf_segs):
        assert s["bi_count"] >= 3
        if idx_s > 0:
            assert s["dir"] == -conf_segs[idx_s - 1]["dir"]
            assert s["start_idx"] == conf_segs[idx_s - 1]["end_idx"]
    strict_tzs = [z for z in ch6["trend_zhongshus"] if z["level"] == 2 and not z["expanded"]]
    assert len(strict_tzs) >= 1 and strict_tzs[0]["zg"] > strict_tzs[0]["zd"]
    assert any(s.get("level") == 2 for s in ch6["signals"])


def test_patterns_triangle_flag_gap_triple_and_cup_accuracy():
    import patterns

    def _interp(knots):
        out = []
        for (i0, p0), (i1, p1) in zip(knots, knots[1:]):
            seg = np.linspace(p0, p1, i1 - i0 + 1)
            out.extend(seg[:-1].tolist())
        out.append(knots[-1][1])
        return out

    # 1. 上升三角形：上沿水平压制 15.0，下沿 12.0 -> 13.0 -> 14.0 抬高收敛，末尾向上突破 -> 目标 ~18.0
    tri_c = _interp([(0, 13.0), (5, 15.0), (11, 12.0), (17, 15.0), (23, 13.1), (29, 15.0), (35, 14.1), (39, 15.6)])
    res_tri = patterns.analyze_kline(_make_series_df(tri_c, [x + 0.08 for x in tri_c], [x - 0.08 for x in tri_c]), "日线")
    assert res_tri["triangle"] is not None
    assert res_tri["triangle"]["kind"] == "asc_triangle"
    assert res_tri["triangle"]["status"] == "向上突破"
    assert 17.4 <= res_tri["triangle"]["target"] <= 18.8
    assert res_tri["triangle"]["apex_hi_px"] >= res_tri["triangle"]["apex_lo_px"]

    # 1b. 延伸段大幅跌穿下沿后弹回的伪收敛不得再标为收敛整理，且未交汇的右侧延伸线保持各自真实斜率
    broken_c = _interp([(0, 10.2), (6, 10.6), (12, 8.4), (18, 9.8), (24, 8.1), (30, 9.1), (36, 6.2), (41, 7.6)])
    res_broken = patterns.analyze_kline(_make_series_df(broken_c, [x + 0.1 for x in broken_c], [x - 0.1 for x in broken_c]), "日线")
    assert res_broken["triangle"] is None or res_broken["triangle"]["status"] != "收敛整理"

    # 2. 牛旗整理：急涨旗杆 10.0 -> 14.0（+40%），随后 12 根温和向下平行回撤至 13.0，末尾向上突破
    fl_c = _interp([(0, 10.0), (3, 10.1), (11, 14.0), (14, 13.4), (16, 13.8), (19, 13.1), (21, 13.5), (23, 12.9), (24, 13.9)])
    res_fl = patterns.analyze_kline(_make_series_df(fl_c, [x + 0.12 for x in fl_c], [x - 0.12 for x in fl_c]), "日线")
    assert res_fl["flag"] is not None and res_fl["flag"]["kind"] == "bull_flag"
    assert 16.2 <= res_fl["flag"]["target"] <= 17.6

    # 3. 跳空缺口：完全回补的不输出；部分回补的精准扣减剩余区间；未回补的完整保留
    g_c = [10.0] * 10 + [11.0, 11.1, 10.5, 10.9, 11.2, 12.2, 12.5, 12.6, 12.7, 12.8]
    g_h = [10.1] * 10 + [11.2, 11.2, 10.9, 11.1, 11.3, 12.4, 12.6, 12.7, 12.8, 12.9]
    g_l = [9.9] * 10 + [10.8, 10.9, 10.4, 10.7, 11.0, 11.9, 12.3, 12.4, 12.5, 12.6]
    # bar 10 上跳空 [10.1, 10.8]，bar 12 最低 10.4 部分回补 -> 剩余 [10.1, 10.4]
    # bar 15 上跳空 [11.3, 11.9]，后续从未跌破 11.9 -> 完整保留 [11.3, 11.9]
    res_g = patterns.analyze_kline(_make_series_df(g_c, g_h, g_l), "日线")
    assert len(res_g["gaps"]) == 2
    g0, g1 = res_g["gaps"][0], res_g["gaps"][1]
    assert g0["kind"] == "up" and g0["partial"] is False and abs(g0["bot"] - 11.3) < 0.02 and abs(g0["top"] - 11.9) < 0.02
    assert g1["kind"] == "up" and g1["partial"] is True and abs(g1["bot"] - 10.1) < 0.02 and abs(g1["top"] - 10.4) < 0.02

    # 4. 三重底：三个相近低点 ~10.0 + 颈线 ~12.5 -> 突破目标 ~15.0
    tb_c = _interp([(0, 14.0), (8, 10.0), (15, 12.5), (22, 10.1), (29, 12.5), (36, 10.05), (42, 12.9)])
    res_tb = patterns.analyze_kline(_make_series_df(tb_c, [x * 1.004 for x in tb_c], [x * 0.996 for x in tb_c]), "日线")
    assert res_tb["formations"] and res_tb["formations"][0]["kind"] == "triple_bottom"
    assert 14.5 <= res_tb["formations"][0]["target"] <= 15.5

    # 5. 杯柄形态：左沿 20.0 -> 圆弧杯底 14.0（深度 30%）-> 右沿 19.9 -> 柄部回撤 18.6 -> 突破 20.4，目标 ~26.0
    cup_x = np.linspace(-1.0, 1.0, 41)
    cup_y = 14.0 + 6.0 * (cup_x ** 2)
    ch_c = [18.5, 19.2] + cup_y.tolist() + [19.4, 18.9, 18.6, 19.1, 19.7, 20.4]
    res_ch = patterns.analyze_kline(_make_series_df(ch_c, [x * 1.005 for x in ch_c], [x * 0.995 for x in ch_c]), "日线")
    assert res_ch["formations"] and res_ch["formations"][0]["kind"] == "cup_handle"
    assert res_ch["formations"][0]["status"] == "已突破杯口"
    assert 25.0 <= res_ch["formations"][0]["target"] <= 27.0


def test_kline_api_returns_analysis_across_intervals(isolated_db, monkeypatch):
    import json
    import web_server
    from urllib.parse import urlencode

    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)

    df = _make_ohlcv(n=260, seed=42, trend=0.002, code="sh.600519")
    db._cache_write(df)
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600519", "code_name": "贵州茅台"}]))
    web_server._get_universe_cached(force=True)

    st_b, _, raw_b = _asgi_call(web_server.web_app, "GET", "/api/bootstrap")
    assert st_b == 200
    boot = json.loads(raw_b)
    assert [x["key"] for x in boot["draw_layers"]] == [
        "sr", "trend", "box", "fib", "triangle", "pattern", "gap", "chan",
        "avwap", "pillar", "smc", "divergence", "vp",
    ]

    for iv in ("日线", "周线", "月线"):
        st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600519", urlencode({"interval": iv}))
        assert st == 200
        body = json.loads(raw)
        ana = body.get("analysis")
        assert isinstance(ana, dict)
        for k in ("sr", "trendlines", "channel", "box", "fib", "triangle", "flag", "gaps", "abc", "formations", "avwap", "pillars", "smc", "divergences", "vp", "chan", "volume", "summary"):
            assert k in ana
        assert "segments" in ana["chan"] and "trend_zhongshus" in ana["chan"]


def test_volume_confirmation_fundamentals_and_diagnosis_api(isolated_db, monkeypatch):
    import json
    import patterns
    import web_server
    from urllib.parse import urlencode

    # 1. 箱体放量突破 vs 缩量突破精确判定
    box_c = []
    for i in range(36):
        vals = [10.1, 10.4, 10.8, 11.15, 11.0, 10.6, 10.2, 10.05]
        box_c.append(vals[i % 8])
    box_c.append(11.75)
    box_h = [v + 0.05 for v in box_c]
    box_l = [v - 0.05 for v in box_c]
    kdf_hi_vol = _make_series_df(box_c, box_h, box_l)
    kdf_hi_vol.loc[kdf_hi_vol.index[-1], "volume"] = 2.4e6  # 2.4x 放量突破
    ana_hi = patterns.analyze_kline(kdf_hi_vol, "日线")
    assert ana_hi["box"]["vol_confirm"] == "放量" and ana_hi["box"]["vol_ratio"] >= 2.0

    kdf_lo_vol = _make_series_df(box_c, box_h, box_l)
    kdf_lo_vol.loc[kdf_lo_vol.index[-1], "volume"] = 0.55e6  # 0.55x 缩量突破
    ana_lo = patterns.analyze_kline(kdf_lo_vol, "日线")
    assert ana_lo["box"]["vol_confirm"] == "缩量" and ana_lo["box"]["vol_ratio"] <= 0.7

    # 2. 东财 F10 财报解析与 SQLite 持久化 + 金融股高负债豁免
    fin_good = sync._parse_stock_financials("sh.600519", {
        "data": [{
            "REPORT_DATE_NAME": "2026三季报", "REPORT_DATE": "2026-09-30",
            "TOTALOPERATEREVE": 1.3e11, "TOTALOPERATEREVETZ": 18.5,
            "PARENTNETPROFIT": 6.4e10, "PARENTNETPROFITTZ": 26.2,
            "KCFJCXSYJLR": 6.3e10, "KCFJCXSYJLRTZ": 25.0,
            "ROEJQ": 24.5, "XSMLL": 89.2, "XSJLL": 50.1, "ZCFZL": 12.0,
            "MGJYXJJE": 65.0, "EPSJB": 50.0, "BPS": 215.0,
        }]
    })
    assert fin_good["report_name"] == "2026三季报" and fin_good["ocf_to_eps"] == 1.3 and fin_good["loss_streak"] == 0
    db.stock_fundamentals_save("sh.600519", fin_good)
    assert db.stock_fundamentals_get("sh.600519")["roe"] == 24.5

    fin_bad = sync._parse_stock_financials("sz.000158", {
        "data": [
            {"REPORT_DATE_NAME": "2026三季报", "PARENTNETPROFIT": -1.5e8, "ROEJQ": -3.1, "XSMLL": 11.2, "ZCFZL": 78.5, "MGJYXJJE": -1.1, "EPSJB": -0.1},
            {"REPORT_DATE_NAME": "2026中报", "PARENTNETPROFIT": -1.2e8},
        ]
    })
    assert fin_bad["loss_streak"] == 2

    fin_bank = sync._parse_stock_financials("sh.600000", {
        "data": [{"REPORT_DATE_NAME": "2026三季报", "PARENTNETPROFIT": 4.0e10, "PARENTNETPROFITTZ": 5.0, "ROEJQ": 6.0, "XSMLL": None, "ZCFZL": 91.5, "MGJYXJJE": 8.0, "EPSJB": 1.1}]
    })
    assert fin_bank["is_financial"] is True

    # 3. 三维度综合诊断：蓝筹放量共振 vs 亏损股技术强基本面弱 vs 银行不误报高负债
    d_good = patterns.diagnose_stock(ana_hi, {"available": True, "valuation": {"pe_ttm": 21.5, "pb": 6.8, "total_mv": 19000.0}, "financial": fin_good}, {"industries": ["白酒"]}, {"close": 11.75, "pctChg": 5.2}, name="贵州茅台")
    assert d_good["scores"]["overall"] >= 72 and d_good["verdict"]["tone"] == "bull"

    d_bad = patterns.diagnose_stock(ana_hi, {"available": True, "valuation": {"pe_ttm": -120.0, "pb": 7.2, "total_mv": 380.0}, "financial": fin_bad}, {"industries": ["IT服务"]}, {"close": 11.75, "pctChg": 5.2}, name="常山北明")
    assert d_bad["scores"]["fundamental"] < 40 and d_bad["verdict"]["label"] == "技术强势·基本面偏弱"
    assert any(r["level"] == "high" for r in d_bad["risks"])

    d_bank = patterns.diagnose_stock(ana_hi, {"available": True, "valuation": {"pe_ttm": 6.2, "pb": 0.55}, "financial": fin_bank}, {"industries": ["银行"]}, {"close": 11.75, "pctChg": 1.0}, name="浦发银行")
    assert not any("资产负债率" in r["text"] for r in d_bank["risks"])

    # 4. /api/diagnosis 接口联调与离线安全降级
    monkeypatch.setattr(sync, "fetch_stock_fundamentals", lambda code, force=False: {"available": True, "valuation": {"pe_ttm": 22.0, "pb": 7.0, "total_mv": 19000.0, "float_mv": 19000.0}, "financial": fin_good})
    monkeypatch.setattr(sync, "fetch_stock_profile", lambda code, force=False: {"available": True, "industries": ["白酒"], "region": "贵州", "concepts": [], "themes": []})
    df = _make_ohlcv(n=200, seed=7, trend=0.002, code="sh.600519")
    db._cache_write(df)
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600519", "code_name": "贵州茅台"}]))
    web_server._get_universe_cached(force=True)

    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/diagnosis/sh.600519", urlencode({"interval": "日线"}))
    assert st == 200
    payload = json.loads(raw)
    assert payload["code"] == "sh.600519" and payload["scores"]["fundamental"] >= 70
    assert payload["fundamentals"]["financial"]["report_name"] == "2026三季报"
    st_bad, _, _ = _asgi_call(web_server.web_app, "GET", "/api/diagnosis/bad_code")
    assert st_bad == 400


def test_market_flow_parser_and_api(monkeypatch):
    import json
    import web_server
    from urllib.parse import urlencode

    rows = sync._parse_sector_rows([
        {"f12": "BK0438", "f14": "食品饮料", "f3": 2.21, "f62": 20.09e8, "f184": 4.04, "f66": 10.5e8, "f104": 92, "f105": 35, "f128": "会 稽 山", "f140": "601579", "f136": 9.99},
        {"f12": "BK0999", "f14": "白酒Ⅱ", "f3": 4.22, "f62": 16.18e8, "f184": 6.88, "f66": 8.0e8, "f104": 20, "f105": 0, "f128": "金徽酒", "f140": "603919", "f136": 10.0},
        {"f12": "BK1000", "f14": "白酒Ⅲ", "f3": 4.22, "f62": 16.18e8, "f184": 6.88, "f66": 8.0e8, "f104": 20, "f105": 0, "f128": "金徽酒", "f140": "603919", "f136": 10.0},
    ], "industry")
    assert len(rows) == 1
    assert rows[0]["name"] == "食品饮料" and rows[0]["net_yi"] == 20.09
    assert rows[0]["leader_name"] == "会稽山" and rows[0]["leader_code"] == "sh.601579"

    # 概念板块过滤元概念噪声（融资融券/昨日涨停等）
    c_rows = sync._parse_sector_rows([
        {"f12": "BK0596", "f14": "融资融券", "f3": 0.5, "f62": 50e8},
        {"f12": "BK0888", "f14": "固态电池", "f3": 3.2, "f62": 18.5e8, "f184": 5.1, "f104": 40, "f105": 8, "f128": "宁德时代", "f140": "300750", "f136": 4.2},
    ], "concept")
    assert len(c_rows) == 1 and c_rows[0]["name"] == "固态电池"

    # 个股资金模式解析
    s_rows = sync._parse_sector_rows([
        {"f12": "600519", "f14": "贵州茅台", "f2": 1520.5, "f3": 2.35, "f8": 0.42, "f62": 12.6e8, "f184": 9.8, "f66": 8.4e8, "f100": "酿酒行业"},
    ], "stock")
    assert len(s_rows) == 1 and s_rows[0]["code"] == "sh.600519" and s_rows[0]["sector"] == "酿酒行业" and s_rows[0]["net_yi"] == 12.6

    # 个股分时资金曲线（万元单位）解析
    parsed_sf = sync._parse_fflow_klines(["2026-12-07 09:31,15000000,-12000000,-3000000,5000000,10000000"], unit_div=1e4)
    assert parsed_sf["latest"]["t"] == "09:31" and parsed_sf["latest"]["main"] == 1500.0 and parsed_sf["latest"]["super"] == 1000.0

    monkeypatch.setattr(sync, "fetch_market_flow", lambda board="industry", sort_by="net", force=False: {
        "available": True, "board": board, "sort_by": sort_by, "updated_at": "15:00:00",
        "breadth": {"up": 1560, "down": 3593, "flat": 145},
        "market_flow": {"latest": {"t": "15:00", "main": -381.74, "super": -166.8, "big": -214.94, "retail": 350.84}, "points": []},
        "inflow": s_rows if board == "stock" else rows, "outflow": [], "heatmap": s_rows if board == "stock" else rows,
    })
    monkeypatch.setattr(sync, "fetch_stock_intraday_flow", lambda code, force=False, detail=False: {
        "available": True, "code": code, "name": "贵州茅台", "unit": "万",
        "latest": parsed_sf["latest"], "points": parsed_sf["points"],
        "dist": {"main_net": 1500.0, "main_pct": 8.18} if detail else None,
        "daily_points": [] if detail else [],
    })
    st, _, raw = _asgi_call(web_server.web_app, "GET", "/api/market/flow", urlencode({"board": "stock", "sort": "net"}))
    assert st == 200
    body = json.loads(raw)
    assert body["available"] is True and body["board"] == "stock" and body["inflow"][0]["code"] == "sh.600519"

    st_sf, _, raw_sf = _asgi_call(web_server.web_app, "GET", "/api/market/stock-flow/sh.600519")
    assert st_sf == 200
    sf_body = json.loads(raw_sf)
    assert sf_body["available"] is True and sf_body["unit"] == "万" and sf_body["latest"]["main"] == 1500.0
    st_bad, _, _ = _asgi_call(web_server.web_app, "GET", "/api/market/stock-flow/invalid")
    assert st_bad == 400
    monkeypatch.setattr(sync, "fetch_market_hotmap", lambda force=False: {
        "available": True, "sector_count": 1, "stock_count": 1,
        "sectors": [{"name": "白酒Ⅱ", "cap": 18000.0, "amt": 45.0, "net": 12.6, "stocks": [{"c": "sh.600519", "n": "贵州茅台", "p": 1520.5, "pct": 2.35, "cap": 18000.0, "amt": 45.0, "net": 12.6}]}],
    })
    st_hm, _, raw_hm = _asgi_call(web_server.web_app, "GET", "/api/market/hotmap")
    assert st_hm == 200 and json.loads(raw_hm)["sectors"][0]["name"] == "白酒Ⅱ"


def test_daily_turnover_keeps_verified_values_by_trade_date(isolated_db, monkeypatch):
    import json
    import web_server

    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a: None)
    rows = _make_ohlcv(n=3, start="2026-12-03", code="sh.600519")
    rows["turn"] = [0.36, 0.35, 0.36]
    rows.loc[rows.index[-1], "amount"] = np.nan  # Exercise the missing-amount fallback.
    rows["turn_source"] = [None, "东方财富", None]
    db._cache_write(rows)
    missing = rows.assign(turn=np.nan, turn_source=None)
    db._cache_write(missing)
    stored = db._cache_read("sh.600519", "2026-12-03", "2026-12-07")
    assert np.isnan(stored.turn.iloc[0]) and stored.turn.iloc[1] == 0.35
    assert stored.turn_source.iloc[1] == "东方财富"

    captured = {}

    def supplement(code, days, volumes):
        captured.update(days=days, volumes=volumes)
        return {"2026-12-04": (0.312, "同花顺", 8000.), "2026-12-07": (0.346, "同花顺", 6585975200.0)}

    monkeypatch.setattr(sync, "fetch_kline_daily_stats", supplement)
    status, _, raw = _asgi_call(web_server.web_app, "GET", "/api/kline/sh.600519", "end=2026-12-07")
    result = json.loads(raw)
    assert status == 200
    assert captured["days"] == {"2026-12-03", "2026-12-07"}
    assert captured["volumes"] == dict(zip(rows.date.dt.strftime("%Y-%m-%d"), rows.volume))
    assert [bar["turn"] for bar in result["bars"]] == [None, 0.35, 0.346]
    assert result["ticker"]["turn"] == 0.346 and result["ticker"]["turn_source"] == "同花顺"
    assert result["ticker"]["amount"] == 6585975200.0


def test_turnover_provider_parses_ths_and_checks_snapshot_date_and_volume(monkeypatch):
    response = type("Response", (), {
        "text": 'quotebridge_v6_line_hs_600519_00_last({"data":"20261204,10,11,9,10,802,8020,0.350;20261207,10,11,9,10,900,9000,0.346"})',
        "raise_for_status": lambda self: None,
    })()
    session = type("Session", (), {"get": lambda self, *a, **k: response})()
    monkeypatch.setattr(sync, "_http_session", lambda: session)
    monkeypatch.setattr(sync, "_em_turnover", lambda *a: {})
    monkeypatch.setattr(sync, "_em_turnover_quote", lambda *a: None)
    sync._ths_turnover.cache_clear()
    try:
        first, last = "2026-12-04", "2026-12-07"
        expected = {last: (0.346, "同花顺公开日线口径", 9000.0)}
        assert sync.fetch_kline_daily_stats("sh.600519", {last}) == expected
        assert sync.fetch_kline_daily_stats("sh.600519", {first, last}, {first: 803, last: 900}) == expected
        assert sync.fetch_kline_daily_stats("sh.600519", {first, last}, {first: 800}) == {
            first: (0.350, "同花顺公开日线口径", 8020.0)}
        assert not sync.fetch_kline_daily_stats("sh.600111", {last}, {last: 900})
        monkeypatch.setattr(sync, "_em_turnover", lambda *a: {last: (1.0, "东方财富", 2000, 20000.)})
        assert not sync.fetch_kline_daily_stats("sh.600519", {last}, {last: 1000})
    finally:
        sync._ths_turnover.cache_clear()

    today = datetime.now(sync._CHINA_TZ).date().isoformat()
    monkeypatch.setattr(sync, "_ths_turnover", lambda *a: {today: (0.289, "同花顺", 3616779, 5486641500.0)})
    monkeypatch.setattr(sync, "_em_turnover_quote", lambda *a: (today, 0.32, 4033500, 6113999599.0))
    assert sync.fetch_kline_daily_stats("sh.600519", {today}, 4033500)[today] == (0.32, "东方财富快照", 6113999599.0)
    assert not sync.fetch_kline_daily_stats("sh.600519", {today}, 2016750)


def test_sync_backfills_turnover_for_matching_session_only(isolated_db, monkeypatch):
    first, last = "2026-12-07", "2026-12-08"
    matched, mismatched = "sh.600519", "sh.600111"
    rows = pd.concat([_make_ohlcv(n=2, start=first, code=code) for code in (matched, mismatched)])
    db._cache_write(rows.assign(open=9.5, high=9.6, low=9.4, close=9.5, volume=10000, amount=np.nan,
                                turn=np.nan, turn_source=None))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (last, first))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {
        matched: {"code": matched, "close": 9.5, "date": last, "quote_ts": "20261208150000", "turn": 0.32, "volume": 10000, "amount": 95000},
        mismatched: {"code": mismatched, "close": 9.5, "date": last, "quote_ts": "20261208150000", "turn": 0.22, "volume": 9000, "amount": 90000},
    })

    result = sync.update_cache([(matched, ""), (mismatched, "")], first, last, None)
    assert result["updated"] == 1
    matched_daily = db._cache_read(matched, first, last)
    assert pd.isna(matched_daily.turn.iloc[0])
    assert matched_daily.turn.iloc[1] == 0.32 and matched_daily.amount.iloc[1] == 95000
    assert db._cache_read(mismatched, first, last).turn.isna().all()


@pytest.mark.parametrize("identity", [{}, {"code": "000722"}, {"code": "000721", "market": 1}])
def test_stock_day_flow_rejects_missing_or_conflicting_identity(monkeypatch, identity):
    data = {**identity, "klines": ["2025-01-02,10000,-10000,0,10000,0"]}
    monkeypatch.setattr(sync, "_https_json", lambda *a, **kw: {"data": data})
    assert sync._fetch_em_day_flow("0.000721", unit_div=1e4) is None


@pytest.mark.parametrize("market", [0, "0"])
def test_stock_day_flow_uses_matching_backup_after_wrong_market(monkeypatch, market):
    def fake_json(url, *args, **kwargs):
        primary = url.startswith("https://push2his.")
        net = 90000 if primary else 20000
        return {"data": {"code": "000721", "market": 1 if primary else market,
                         "klines": [f"2025-01-02,{net},-{net},0,{net},0"]}}

    monkeypatch.setattr(sync, "_https_json", fake_json)
    result = sync._fetch_em_day_flow("0.000721", unit_div=1e4)
    assert result["latest"]["main"] == 2.0


def test_day_flow_market_pair_does_not_require_single_stock_identity(monkeypatch):
    def fake_json(url, params, *args, **kwargs):
        if (params["secid"], params.get("secid2")) == ("1.000001", "0.399001"):
            return {"data": {"klines": ["2025-01-02,100000000,-100000000,0,100000000,0"]}}

    monkeypatch.setattr(sync, "_https_json", fake_json)
    result = sync._fetch_em_day_flow("1.000001", secid2="0.399001")
    assert result["latest"]["main"] == 1.0


def test_stock_flow_preserves_dates_and_does_not_reuse_previous_day(isolated_db, monkeypatch):
    from collections import OrderedDict
    from datetime import timedelta

    now = datetime(2026, 12, 10, 9, 32, 30, tzinfo=sync._CHINA_TZ)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(sync, "_fetch_ths_stock_funds", lambda *a: None)
    today = now.date().isoformat()
    yesterday = (now.date() - timedelta(days=1)).isoformat()
    dist = {"name": "贵州茅台", "date": today, "main_net": 1.5}
    calls = {"fail": False}

    def fake_json(url, *args, **kwargs):
        if url.endswith("/daykline/get"):
            return {"data": {"code": "600519", "klines": ["invalid,1,2,3,4,5", f"{yesterday},10000,-,0,10000,0"]}}
        if calls["fail"]:
            raise RuntimeError("test outage")
        return {"data": {"code": "600519", "klines": [f"{today} 09:32,10000,-,0,10000,0", f"{yesterday} 15:00,50000,0,0,0,50000"]}}

    monkeypatch.setattr(sync, "_SFLOW_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_https_json", fake_json)
    monkeypatch.setattr(sync, "_fetch_em_stock_dist", lambda *a: dist)
    live = sync.fetch_stock_intraday_flow("sh.600519", detail=True)
    assert live["trade_date"] == today and len(live["points"]) == 1
    assert live["latest"]["retail"] is None
    assert live["daily_points"][0]["date"] == yesterday
    assert live["intraday_status"] == "available"
    now = now.replace(hour=13, minute=0)
    live = sync.fetch_stock_intraday_flow("sh.600519", detail=True)
    assert live["intraday_status"] == "stale" and live["latest"]["t"] == "09:32"

    calls["fail"] = True
    cached = sync.fetch_stock_intraday_flow("sh.600519", force=True, detail=True)
    assert cached["intraday_status"] == "cached"
    elapsed, result, _ = sync._SFLOW_CACHE[("sh.600519", True)]
    sync._SFLOW_CACHE[("sh.600519", True)] = (elapsed, result, (now.date() - timedelta(days=1), 5))
    with db.connect() as conn:
        conn.execute("DELETE FROM stock_flow_snapshot")
    unavailable = sync.fetch_stock_intraday_flow("sh.600519", detail=True)
    assert unavailable["intraday_status"] == "unavailable" and unavailable["points"] == []
    assert unavailable["available"] and unavailable["dist"] == dist and unavailable["daily_points"]


def test_stock_flow_distribution_uses_complete_turnover_denominator(monkeypatch):
    # 东财个别备用节点返回 +/-100，完整流入分档合计才是相同口径的成交额。
    row = {"f12": "002361", "f13": 0, "f14": "神剑股份", "f124": 1796715240,
           "f62": 32955343, "f184": 100, "f64": 26735940, "f65": 14499153,
           "f66": 12236787, "f69": 100, "f70": 115429825, "f71": 94711269,
           "f72": 20718556, "f75": 100, "f76": 193937140, "f77": 189630059,
           "f78": 4307081, "f81": 100, "f82": 253526893, "f83": 290789312,
           "f84": -37262419, "f87": -100}
    def fake_json(url, params, *args, **kwargs):
        assert url.endswith("/ulist.np/get") and params["secids"] == "0.002361"
        return {"data": {"diff": [row]}}
    monkeypatch.setattr(sync, "_https_json", fake_json)
    dist = sync._fetch_em_stock_dist("0.002361", "push2")
    assert [dist[f"{key}_pct"] for key in ("main", "super", "big", "mid", "retail")] == [5.59, 2.08, 3.51, 0.73, -6.32]
    assert dist["main_net"] == 3295.5343
    row["f64"] = "-"
    assert sync._fetch_em_stock_dist("0.002361", "push2")["main_pct"] is None
    row["f12"] = "600519"
    assert sync._fetch_em_stock_dist("0.002361", "push2") is None


def test_audit_bug_regressions(isolated_db):
    import charts
    import patterns

    # 1. 连续一字板后次日放量突破：_fast_indicators_np 不得丢弃最新交易日
    n = 80
    o = np.full(n, 10.0)
    h = np.full(n, 10.5)
    l = np.full(n, 9.8)
    c = np.linspace(10.0, 15.0, n)
    h[70:79] = l[70:79] = o[70:79] = c[70:79] = 15.0
    o[79], h[79], l[79], c[79] = 15.1, 16.5, 15.0, 16.5
    v = np.full(n, 1e6)
    amt = c * v
    pct = np.zeros(n)
    pct[79] = 10.0
    feat = engine._fast_indicators_np(o, h, l, c, v, amt, pct)
    assert feat is not None and feat[3][-1] == 16.5

    # 2. 主板 ST 规则按实际交易日切换，历史信号不套现行规则。
    assert engine._limit_pct_threshold("sh.600001", "*ST测试", "2026-07-03") == 4.5
    assert engine._limit_pct_threshold("sh.600001", "*ST测试", "2026-07-06") == 9.5
    assert engine._limit_pct_threshold("sz.300001", "*ST创业") == 19.5

    # 3. 东财 "-" 占位符不得引发 int() ValueError
    dash_rows = sync._parse_sector_rows([
        {"f12": "BK0428", "f14": "电力行业", "f3": 1.2, "f62": 5e8, "f184": 2.1, "f104": "-", "f105": "-", "f128": "长江电力", "f140": "600900", "f136": 1.5}
    ], "industry")
    assert len(dash_rows) == 1 and dash_rows[0]["up_cnt"] is None and dash_rows[0]["down_cnt"] is None

    # 4. 前复权历史负价格与负 OBV 不得引发 ZeroDivisionError 或背离反转
    df_qfq = _make_ohlcv(n=120, seed=11, trend=0.005, code="sh.600519")
    df_qfq.loc[:20, ["open", "high", "low", "close"]] -= 15.0
    kdf = charts._resample_kline(df_qfq, "日线", already_resampled=False)
    ana = patterns.analyze_kline(kdf, interval="日线")
    assert isinstance(ana, dict) and "summary" in ana

    # 5. 非 cache_rev 配置写入不得清空 _STATUS_CACHE
    st0 = db.cache_status(force=True)
    assert db._STATUS_CACHE["data"] is not None
    db._setting_set("mflow_test_key", "1")
    assert db._STATUS_CACHE["data"] is not None and db._STATUS_CACHE["data"]["rows"] == st0["rows"]

    # 6. 持久化保护：当日东财真实分时资金曲线不得被降级日线容灾覆盖
    today_d = datetime.now().strftime("%Y-%m-%d")
    intraday_mf = {"period": "intraday", "latest": {"date": today_d, "t": "14:55", "main": -120.5}, "points": [{"t": "14:55", "main": -120.5}]}
    sync._mflow_save_persisted(("industry", "net"), {"trade_date": today_d, "market_flow": intraday_mf, "breadth": {"up": 2000, "down": 3000, "flat": 100}})
    _, sh1 = sync._mflow_load_persisted(("industry", "net"))
    daily_fb = {"period": "daily", "label": "沪深300ETF", "latest": {"date": today_d, "t": "12-07", "main": -5.5}, "points": [{"t": "12-07", "main": -5.5}]}
    sync._mflow_save_persisted(("industry", "net"), {"trade_date": today_d, "market_flow": daily_fb}, prev_shared=sh1)
    _, sh2 = sync._mflow_load_persisted(("industry", "net"))
    assert sh2["market_flow"]["period"] == "intraday" and sh2["market_flow"]["latest"]["main"] == -120.5


def test_patterns_avwap_pillar_smc_divergence_vp_precision():
    import math
    import patterns

    # 1. AVWAP：手算典型价加权均价，验证波段低点锚定误差 < 0.02 且零成交量不产生 NaN
    n = 40
    c = np.linspace(12.0, 10.0, 11).tolist() + np.linspace(10.2, 13.0, n - 11).tolist()
    h = [v + 0.15 for v in c]
    l = [v - 0.15 for v in c]
    l[10] = 9.50  # 明确波段最低点在 idx=10
    v = np.full(n, 1e6, dtype=np.float64)
    v[10] = 4e6
    v[15] = 0.0  # 停牌/零量保护
    df_av = pd.DataFrame({
        "date": pd.bdate_range("2025-01-02", periods=n),
        "open": c, "high": h, "low": l, "close": c, "volume": v,
    })
    kdf_av = charts._resample_kline(df_av, "日线")
    ana_av = patterns.analyze_kline(kdf_av, "日线")
    low_av = next((x for x in ana_av["avwap"] if x["kind"] == "low"), None)
    assert low_av is not None and low_av["anchor_idx"] == 10
    tp = (kdf_av["high"].to_numpy() + kdf_av["low"].to_numpy() + kdf_av["close"].to_numpy()) / 3.0
    vv = kdf_av["volume"].to_numpy()
    exp_vwap = float(np.sum(tp[10:] * vv[10:]) / np.sum(vv[10:]))
    assert abs(low_av["current_px"] - exp_vwap) < 0.02
    assert low_av["points"][0][0] == 10 and low_av["points"][-1][0] == n - 1

    # 2. 黄金柱 & 涨停柱：验证实顶/中轴/实底精确取值，且剔除一字板与未守底的伪倍量阳
    n2 = 40
    o2 = np.full(n2, 10.0)
    c2 = np.full(n2, 10.05)
    h2 = np.full(n2, 10.15)
    l2 = np.full(n2, 9.95)
    v2 = np.full(n2, 1.0e6)
    # idx=25 构造标准黄金柱（倍量阳 + 后3日缩量守底）
    o2[25], c2[25], h2[25], l2[25], v2[25] = 10.00, 10.70, 10.75, 9.98, 3.0e6
    for j, cj in [(26, 10.55), (27, 10.62), (28, 10.72)]:
        o2[j], c2[j], h2[j], l2[j], v2[j] = cj - 0.05, cj, cj + 0.08, cj - 0.10, 1.2e6
    for j in range(29, n2):
        o2[j], c2[j], h2[j], l2[j], v2[j] = 10.68, 10.74, 10.80, 10.60, 1.1e6
    # idx=12 构造一字涨停（无实体），不应选入涨停攻防柱
    o2[12], c2[12], h2[12], l2[12], v2[12] = 11.05, 11.05, 11.05, 11.05, 0.4e6
    df_pl = pd.DataFrame({"date": pd.bdate_range("2025-01-02", periods=n2), "open": o2, "high": h2, "low": l2, "close": c2, "volume": v2})
    ana_pl = patterns.analyze_kline(charts._resample_kline(df_pl, "日线"), "日线")
    assert ana_pl["pillars"]
    g0 = next((x for x in ana_pl["pillars"] if x["kind"] == "golden"), None)
    assert g0 is not None and g0["idx"] == 25
    assert g0["top"] == 10.7 and g0["bottom"] == 10.0 and g0["mid"] == 10.35 and g0["broken"] is False
    assert all(x["idx"] != 12 for x in ana_pl["pillars"])

    # 3. SMC：BOS/CHoCH 因果结构 + 未失效 OB + 未回补 FVG（已回补 FVG 必须剔除）
    pts = [10.0, 10.3, 10.6, 11.0, 11.4, 11.8, 11.5, 11.2, 10.9, 10.7, 10.5,
           10.8, 11.2, 11.6, 12.1, 12.5, 12.9, 12.6, 12.3, 12.0, 11.8, 11.5,
           11.9, 12.4, 13.1, 13.6, 14.0, 13.5, 13.0, 12.4, 11.6, 11.1, 10.6, 10.8, 11.0, 11.2]
    o3 = [pts[0]] + pts[:-1]
    c3 = list(pts)
    h3 = [max(o3[i], c3[i]) + 0.12 for i in range(len(pts))]
    l3 = [min(o3[i], c3[i]) - 0.12 for i in range(len(pts))]
    # 在末尾构造一个明确的看涨未回补 FVG：low[35] > high[33]
    o3[33], c3[33], h3[33], l3[33] = 10.7, 10.8, 10.85, 10.65
    o3[34], c3[34], h3[34], l3[34] = 10.9, 11.7, 11.75, 10.88
    o3[35], c3[35], h3[35], l3[35] = 11.7, 11.95, 12.05, 11.55
    df_smc = pd.DataFrame({
        "date": pd.bdate_range("2025-01-02", periods=len(pts)),
        "open": o3, "high": h3, "low": l3, "close": c3, "volume": np.full(len(pts), 1e6),
    })
    smc = patterns.analyze_kline(charts._resample_kline(df_smc, "日线"), "日线")["smc"]
    assert any(st["kind"] == "BOS" and st["dir"] == "bull" for st in smc["structures"])
    assert any(st["kind"] == "CHoCH" and st["dir"] == "bear" for st in smc["structures"])
    assert any(fv["dir"] == "bull" and abs(fv["low"] - 10.85) < 0.02 and abs(fv["high"] - 11.55) < 0.02 for fv in smc["fvgs"])
    # 若后续 K 线回踩跌破 FVG 下沿 10.85，则该 FVG 必须被判定已完全回补并剔除
    df_smc_filled = pd.concat([df_smc, pd.DataFrame([{
        "date": pd.Timestamp("2025-02-26"), "open": 11.5, "high": 11.6, "low": 10.75, "close": 10.9, "volume": 1e6,
    }])], ignore_index=True)
    smc_filled = patterns.analyze_kline(charts._resample_kline(df_smc_filled, "日线"), "日线")["smc"]
    assert not any(fv["dir"] == "bull" and abs(fv["low"] - 10.85) < 0.02 for fv in smc_filled["fvgs"])

    # 4. 顶/底背离连线：价格新高 + MACD 走低 + 缩量 => 量价+MACD顶背离；底背离与同向走高不误报
    n4 = 60
    c4 = np.full(n4, 10.0)
    for i in range(10, 27):
        c4[i] = 10.0 + 2.0 * (1.0 - abs(i - 18) / 8.0)
    for i in range(34, 51):
        c4[i] = 10.0 + 2.8 * (1.0 - abs(i - 42) / 8.0)
    dif4 = np.zeros(n4)
    hist4 = np.zeros(n4)
    dif4[16:21], hist4[16:21] = 0.65, 0.42
    dif4[40:45], hist4[40:45] = 0.30, 0.14
    kdf_div = _make_series_df(c4, c4 + 0.05, c4 - 0.05, macd_hist=hist4, dif=dif4)
    kdf_div.loc[17:19, "volume"] = 3.0e6
    kdf_div.loc[41:43, "volume"] = 1.4e6
    divs = patterns.analyze_kline(kdf_div, "日线")["divergences"]
    assert any(d["kind"] == "top" and d["idx1"] == 18 and d["idx2"] == 42 and d["vol_div"] is True for d in divs)

    # 底背离：价格创新低但负值 DIF/柱状线显著抬高
    c4b = np.full(n4, 15.0)
    for i in range(10, 27):
        c4b[i] = 15.0 - 2.0 * (1.0 - abs(i - 18) / 8.0)
    for i in range(34, 51):
        c4b[i] = 15.0 - 2.8 * (1.0 - abs(i - 42) / 8.0)
    dif4b = np.zeros(n4)
    hist4b = np.zeros(n4)
    dif4b[16:21], hist4b[16:21] = -0.68, -0.45
    dif4b[40:45], hist4b[40:45] = -0.26, -0.14
    kdf_bdiv = _make_series_df(c4b, c4b + 0.05, c4b - 0.05, macd_hist=hist4b, dif=dif4b)
    bdivs = patterns.analyze_kline(kdf_bdiv, "日线")["divergences"]
    assert any(d["kind"] == "bottom" and d["idx1"] == 18 and d["idx2"] == 42 for d in bdivs)

    # 非背离（DIF 同步创新高）不得误判顶背离
    dif_no = dif4.copy()
    hist_no = hist4.copy()
    dif_no[40:45], hist_no[40:45] = 0.90, 0.60
    kdf_nodiv = _make_series_df(c4, c4 + 0.05, c4 - 0.05, macd_hist=hist_no, dif=dif_no)
    assert not any(d["kind"] == "top" for d in patterns.analyze_kline(kdf_nodiv, "日线")["divergences"])

    # 5. Volume Profile (POC / 70% VAH-VAL)：80% 成交量集中在 [10.5, 10.7]
    n5 = 30
    c5 = np.linspace(9.2, 12.8, n5)
    h5 = c5 + 0.10
    l5 = c5 - 0.10
    v5 = np.full(n5, 1.0e5)
    for j in range(10, 16):
        c5[j], h5[j], l5[j], v5[j] = 10.60, 10.70, 10.50, 5.0e6
    df_vp = pd.DataFrame({"date": pd.bdate_range("2025-01-02", periods=n5), "open": c5 - 0.02, "high": h5, "low": l5, "close": c5, "volume": v5})
    vp = patterns.analyze_kline(charts._resample_kline(df_vp, "日线"), "日线")["vp"]
    assert vp is not None and len(vp["bins"]) == 36
    assert 10.45 <= vp["poc"] <= 10.75
    assert vp["p_min"] <= vp["val"] <= vp["poc"] <= vp["vah"] <= vp["p_max"]
    assert abs(sum(b[1] + b[2] for b in vp["bins"]) - vp["total_vol"]) / vp["total_vol"] < 0.01

    # 6. 500 根长序列（win_start > 0）全局索引越界与 NaN/Inf 递归巡检
    kdf_long = charts._resample_kline(_make_ohlcv(n=500, seed=77, trend=0.0015), "日线")
    ana_long = patterns.analyze_kline(kdf_long, "日线")
    idx_keys = {"idx", "idx1", "idx2", "anchor_idx", "start_idx", "end_idx"}

    def _walk(obj):
        if isinstance(obj, dict):
            for k, val in obj.items():
                if k in idx_keys and val is not None:
                    assert isinstance(val, int) and 0 <= val < len(kdf_long), f"{k}={val} out of [0, {len(kdf_long)})"
                elif k == "points" and isinstance(val, list):
                    for pt in val:
                        assert 0 <= pt[0] < len(kdf_long) and math.isfinite(pt[1])
                else:
                    _walk(val)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)
        elif isinstance(obj, float):
            assert math.isfinite(obj), f"Non-finite float {obj}"

    for layer_key in ("avwap", "pillars", "smc", "divergences", "vp"):
        _walk(ana_long[layer_key])
