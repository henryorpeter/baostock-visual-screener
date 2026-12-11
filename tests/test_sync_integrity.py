"""Regression checks for dated quotes and a single adjusted history basis."""
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
import shutil
import uuid

import pandas as pd
import pytest

import db
import sync


CODE = "sh.600001"


@pytest.fixture
def cache_db(monkeypatch):
    folder = Path(__file__).resolve().parents[1] / ".pytest_tmp" / uuid.uuid4().hex
    folder.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", folder / "sync.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    monkeypatch.setattr(sync, "_baostock_allowed", lambda: False)
    try:
        yield
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "datetime", Clock)


def bars(days, price):
    return pd.DataFrame({"date": pd.to_datetime(days), "code": CODE, "open": price,
        "high": price + .1, "low": price - .1, "close": price, "volume": 10000.,
        "amount": price * 10000., "turn": 1., "pctChg": 0., "isST": "0", "turn_source": "test"})


def test_incremental_backfill_refreshes_existing_adjusted_history(cache_db, monkeypatch):
    first, last, end = "2026-01-05", "2026-12-09", "2026-12-11"
    db._cache_write(bars([first, last], 20.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, "2026-12-10"))
    starts = []
    def history(code, start, end, **kwargs):
        starts.append(start)
        return bars([first, last, end] if start == first else [last, end], 10.)
    monkeypatch.setattr(sync, "_history_eastmoney", history)
    result = sync.update_cache([(CODE, "test")], "2026-12-01", end, None)
    assert starts == ["2026-12-02", first] and result["ex_div"] == 1
    assert db._cache_read(CODE, first, end).close.tolist() == [10., 10., 10.]


def test_incomplete_adjustment_refresh_preserves_the_entire_original_cache(cache_db, monkeypatch):
    db._cache_write(bars(["2026-01-05", "2026-12-09"], 20.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: ("2026-12-11", "2026-12-10"))
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: bars(["2026-12-09", "2026-12-11"], 10.))
    result = sync.update_cache([(CODE, "test")], "2026-12-01", "2026-12-11", None)
    assert result["failed"] == 1 and result["updated"] == 0
    assert db._cache_read(CODE, "2026-01-01", "2026-12-11").close.tolist() == [20., 20.]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sync_meta").fetchone()[0] == 0


def test_empty_history_cannot_mark_a_stock_range_complete(cache_db, monkeypatch):
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: ("2026-12-11", "2026-12-10"))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {})
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **kw: bars([], 10.))

    def offline(*a, **kw):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(sync, "_history_http", offline)
    monkeypatch.setattr(sync, "_history_sina", offline)
    result = sync.update_cache([(CODE, "测试股")], "2026-12-01", "2026-12-11", None)
    assert result["failed"] == 1 and result["updated"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sync_meta").fetchone()[0] == 0


@pytest.mark.parametrize("stamp", ["20261211145959", "", "20261211259999"])
def test_unclosed_stock_snapshot_cannot_be_persisted_as_final(cache_db, clock, monkeypatch, stamp):
    first, last, end = "2026-12-01", "2026-12-10", "2026-12-11"
    db._cache_write(bars([first, last], 10.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: end)
    snap = dict(bars([end], 10.).iloc[0], date=end, name="test", prev_close=10., quote_ts=stamp)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: bars([last, end], 10.01))
    result = sync.update_cache([(CODE, "test")], first, end, None)
    assert result["snapshot_updated"] == 0 and result["backfill_updated"] == 1
    assert db._cache_read(CODE, end, end).close.iloc[0] == 10.01


def quote(stamp="20261211150000"):
    qt = [""] * 50
    for index, value in {1: "test", 2: "600001", 3: "10.5", 4: "10", 5: "10",
            30: stamp, 32: "5", 33: "10.6", 34: "9.9", 37: "10.5", 38: "1"}.items():
        qt[index] = value
    return qt


def test_orderbook_carries_verified_date_and_rejects_future_time(clock, monkeypatch):
    monkeypatch.setattr(sync, "_OB_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "fetch_intraday_ticks", lambda *a: [])
    qt = quote()
    class Response:
        content = b""
        def raise_for_status(self):
            pass
    class Session:
        def get(self, *a, **k):
            response = Response()
            response.content = ('v_sh600001="' + "~".join(qt) + '";').encode("gbk")
            return response
    monkeypatch.setattr(sync, "_http_session", Session)
    result = sync.fetch_live_orderbook(CODE)
    assert result["date"] == "2026-12-11" and result["quote_ts"] == "20261211150000"
    sync._OB_CACHE.clear()
    qt[30] = "20261211160001"
    assert sync.fetch_live_orderbook(CODE) is None


@pytest.mark.parametrize("case", ["valid", "missing_date", "wrong_date", "no_previous_close",
    "future_quote", "repeated_minute", "reversed_minute", "decreasing_volume", "missing_amount"])
def test_minute_data_rejects_missing_dates_and_inconsistent_sequences(clock, monkeypatch, case):
    monkeypatch.setattr(sync, "_INTRADAY_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_INTRADAY_OFFLINE_UNTIL", 0.)
    qt = quote()
    minute = {"date": "20261211", "data": ["0930 10 100 100000", "0931 10.5 200 205000"]}
    if case == "missing_date":
        minute.pop("date")
    elif case == "wrong_date":
        minute["date"] = "20261210"
    elif case == "no_previous_close":
        qt[4] = ""
    elif case == "future_quote":
        qt[30] = "20261211160001"
    elif case == "repeated_minute":
        minute["data"].append(minute["data"][-1])
    elif case == "reversed_minute":
        minute["data"].reverse()
    elif case == "decreasing_volume":
        minute["data"][1] = "0931 10.5 50 50000"
    elif case == "missing_amount":
        minute["data"] = ["0930 10 100", "0931 10.5 200"]
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {"data": {"sh600001": {"data": minute, "qt": {"sh600001": qt}}}})
    result = sync.fetch_intraday_minute(CODE, include_auction=False)
    if case in ("valid", "missing_amount"):
        assert result["date"] == "2026-12-11" and result["quote_ts"] == qt[30]
        assert result["points"][1]["vol"] == 10000.
        if case == "missing_amount":
            assert all(point["avg"] is None for point in result["points"])
    else:
        assert result is None


def test_latest_tick_endpoint_is_never_relabelled_as_historical_auction(clock, monkeypatch):
    monkeypatch.setattr(sync, "_CCA_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_CCA_OFFLINE_UNTIL", 0.)
    monkeypatch.setattr(sync, "_urllib_json", lambda *a, **k: pytest.fail("latest-only endpoint cannot fetch history"))
    assert sync.fetch_intraday_auction_curve(CODE, "2026-12-10") == []


def test_snapshot_detected_split_requires_complete_existing_range(cache_db, clock, monkeypatch):
    first, last, end = "2026-01-05", "2026-12-10", "2026-12-11"
    db._cache_write(bars([first, last], 20.))
    monkeypatch.setattr(sync, "_recent_trade_days", lambda *a: (end, last))
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: end)
    snap = dict(bars([end], 10.).iloc[0], date=end, name="test", prev_close=10., quote_ts="20261211150000")
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    monkeypatch.setattr(sync, "_history_eastmoney", lambda *a, **k: bars([last, end], 10.))
    result = sync.update_cache([(CODE, "test")], "2026-12-01", end, None)
    assert result["failed"] == 1 and result["updated"] == 0
    assert db._cache_read(CODE, first, end).close.tolist() == [20., 20.]


@pytest.mark.parametrize("stamp", ["20261211092600", "20261211150000"])
def test_after_open_auction_never_reconstructs_amount_from_minute_or_old_quote(cache_db, clock, monkeypatch, stamp):
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: "2026-12-10")
    db._cache_write(bars(["2026-12-10"], 10.).assign(volume=1e7, amount=1e8))
    db.cache_universe_save(pd.DataFrame([{"code": CODE, "code_name": "测试股"}]))
    snap = {"date": "2026-12-11", "name": "测试股", "open": 10.5, "close": 10.5,
        "prev_close": 10., "pctChg": 5., "amount": 20e6, "limit_up": 11., "quote_ts": stamp}
    monkeypatch.setattr(sync, "_AUCTION_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda *a, **k: {})
    monkeypatch.setattr(sync, "fetch_auction_amount", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_tencent_auction_amount", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: pytest.fail("minute prices cannot prove auction amount"))
    result = sync.scan_call_auction(force=True)
    assert result["items"] == [] and result["source_missing"] and result["auction_source"] == "unavailable"
    assert not db.auction_log_day_codes("2026-12-11")


@pytest.mark.parametrize("expected_prev", ["2026-12-10", ""])
def test_auction_rejects_missing_or_unverified_previous_session(cache_db, clock, monkeypatch, expected_prev):
    db._cache_write(bars(["2026-12-09"], 10.).assign(volume=1e7, amount=1e8))
    db.cache_universe_save(pd.DataFrame([{"code": CODE, "code_name": "test"}]))
    snap = {"date": "2026-12-11", "name": "test", "open": 10.5, "close": 10.5,
        "prev_close": 10., "pctChg": 5., "amount": 20e6, "limit_up": 11., "quote_ts": "20261211150000"}
    monkeypatch.setattr(sync, "_AUCTION_CACHE", OrderedDict())
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {CODE: snap})
    monkeypatch.setattr(sync, "_live_history_day", lambda *a: expected_prev)
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda *a, **k: pytest.fail("no candidate calculations before session alignment"))
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: pytest.fail("minute prices cannot prove auction amount"))
    result = sync.scan_call_auction(force=True)
    assert result["mode"] == "no_history" and result["items"] == []
    assert result["prev_date"] == "2026-12-09" and result["expected_prev_date"] == expected_prev
    assert not db.auction_log_day_codes("2026-12-11")
