"""API integration checks with no live accounts, writes or upstream requests."""
import asyncio
import json
from pathlib import Path
import sys

import pandas as pd
import pytest
from starlette.requests import Request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import web_server as web


def test_manual_order_endpoints_clean_text_and_return_manager_result(monkeypatch):
    calls = []

    class Manager:
        def manual_buy(self, *args):
            calls.append(("buy", args))
            return True, "accepted"

        def manual_sell(self, *args):
            calls.append(("sell", args))
            return True, "accepted"

        def get_state(self, live):
            return {"positions": [], "metrics": {"cash": 10000}}

    monkeypatch.setattr(web.paper_trader, "get_manager", Manager)

    async def run():
        for handler, payload in (
            (web.api_paper_buy, {"code": "sh.600519", "name": " 名称\x00\n ", "strategy": 123,
                                 "reason": "x" * 250, "draw_note": {"bad": "type"}}),
            (web.api_paper_sell, {"code": "sh.600519", "reason": " 手动\r\n卖出 "}),
        ):
            async def receive():
                return {"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}
            request = Request({"type": "http", "headers": [(b"content-type", b"application/json")]}, receive)
            response = await handler(request)
            assert response.status_code == 200 and json.loads(response.body)["ok"]
    asyncio.run(run())
    assert calls[0][1][:4] == ("sh.600519", "名称", "精选好票", "x" * 200)
    assert calls[0][1][-1] == ""
    assert calls[1] == ("sell", ("sh.600519", "手动卖出"))


def test_auto_switch_native_failure_is_reported_without_starting_a_worker(monkeypatch):
    class Manager:
        def configure(self, patch):
            assert patch == {"enabled": True}
            raise RuntimeError("系统拒绝创建常驻任务")

        def wake(self):
            pytest.fail("failed native setup must not start a worker")

    monkeypatch.setattr(web.paper_trader, "get_manager", Manager)
    async def run():
        async def receive():
            return {"type": "http.request", "body": b'{"enabled":true}', "more_body": False}
        request = Request({"type": "http", "headers": [(b"content-type", b"application/json")]}, receive)
        response = await web.api_paper_config(request)
        assert response.status_code == 503
        assert json.loads(response.body)["error"] == "系统拒绝创建常驻任务"
    asyncio.run(run())


@pytest.mark.parametrize("payload", [
    {"tail_nextday_enabled": 1}, {"tail_nextday_enabled": "true"},
    {"tail_buy_start": "15:00"}, {"tail_buy_start": "14:55", "tail_buy_end": "14:45"},
    {"tail_exit_time": "12:00"}, {"tail_profit_activate_pct": True},
    {"tail_profit_drawdown_pct": 0}, {"tail_profit_activate_pct": "NaN"},
    {"tail_strategies": []}, {"tail_strategies": "海龟突破策略"},
    {"tail_strategies": ["不存在"]}, {"tail_strategies": [True]},
])
def test_tail_strategy_api_rejects_bad_config_without_saving_or_waking(monkeypatch, payload):
    monkeypatch.setattr(web.paper_trader, "get_config", lambda: dict(web.paper_trader.DEFAULT_CONFIG))
    monkeypatch.setattr(web.paper_trader.db, "_setting_set", lambda *a: pytest.fail("invalid strategy saved"))
    monkeypatch.setattr(web.paper_trader.PaperTradingManager, "wake", lambda self: pytest.fail("invalid strategy woke trader"))
    monkeypatch.setattr(web.paper_trader, "get_manager", web.paper_trader.PaperTradingManager)
    async def run():
        async def receive():
            return {"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}
        request = Request({"type": "http", "headers": [(b"content-type", b"application/json")]}, receive)
        response = await web.api_paper_config(request)
        assert response.status_code == 400
    asyncio.run(run())


def test_chart_live_join_requires_adjustment_continuity_and_valid_ohlc():
    history = pd.DataFrame([
        {"date": pd.Timestamp("2026-12-10"), "open": 10., "high": 10.2,
         "low": 9.8, "close": 10., "volume": 1000.},
    ])
    quote = {"date": "2026-12-11", "open": 10., "high": 10.8, "low": 9.9, "close": 10.5, "volume": 500.}
    info = {"quote": quote, "prev_close": 10.}
    assert not web._live_kline_error(history, None, "日线", info)
    joined = web._merge_live_bar_into_kline(history, quote, "日线", False)
    assert len(joined) == 2 and joined.iloc[-1].close == 10.5
    assert "口径不一致" in web._live_kline_error(history, None, "日线", {**info, "prev_close": 5.})
    malformed = {**quote, "high": 9.}
    assert "高低价" in web._live_kline_error(history, None, "日线", {**info, "quote": malformed})
    pd.testing.assert_frame_equal(web._merge_live_bar_into_kline(history, malformed, "日线", False), history)
    assert web._live_kline_error(history, None, "日线", {**info, "quote": {**quote, "date": "bad"}})


@pytest.mark.parametrize("interval", ["周线", "月线"])
@pytest.mark.parametrize("day", ["2026-12-10", "2026-12-11", "2026-12-14"])
def test_period_snapshot_never_infers_daily_volume_or_replaces_period_prices(interval, day):
    history = pd.DataFrame([{"date": pd.Timestamp("2026-12-10"), "open": 10., "high": 12.,
        "low": 9., "close": 11., "volume": 10000.}])
    quote = {"date": day, "open": 11., "high": 11.8, "low": 10.9, "close": 11.5, "volume": 3000.}
    for _ in range(2):
        joined = web._merge_live_bar_into_kline(history, quote, interval, True)
        pd.testing.assert_frame_equal(joined, history)


@pytest.mark.parametrize("interval", ["周线", "月线"])
def test_daily_quote_replacement_then_period_resample_preserves_volume(interval):
    history = pd.DataFrame([
        {"date": pd.Timestamp("2026-12-07"), "open": 10., "high": 10.2, "low": 9.8, "close": 10.1, "volume": 1000.},
        {"date": pd.Timestamp("2026-12-08"), "open": 10.1, "high": 10.4, "low": 10., "close": 10.3, "volume": 2000.},
    ])
    quote = {"date": "2026-12-08", "open": 10.1, "high": 10.8, "low": 10., "close": 10.5, "volume": 2500.}
    for _ in range(2):
        history = web._merge_live_bar_into_kline(history, quote, interval, False)
    result = web.charts._resample_kline(history, interval)
    assert len(result) == 1 and result.iloc[0].volume == 3500.
    assert result.iloc[0].open == 10. and result.iloc[0].close == 10.5


@pytest.mark.parametrize("day,upper,lower", [("2026-07-03", 1.21, 1.09), ("2026-07-06", 1.27, 1.04), ("2026-07-07", None, None)])
def test_historical_kline_st_limit_uses_session_rule_and_exchange_cent_rounding(monkeypatch, day, upper, lower):
    history = pd.DataFrame({
        "date": pd.bdate_range(end=day, periods=6), "open": 1.15, "high": 1.15,
        "low": 1.15, "close": 1.15, "volume": 1000., "amount": 1150., "turn": 1., "turn_source": "测试",
    })
    if upper is None:
        history = history.tail(1)
    monkeypatch.setattr(web.db, "_cache_version", lambda: (len(history), day, 0))
    monkeypatch.setattr(web.db, "_cache_read", lambda *a: history.copy())
    monkeypatch.setattr(web, "_verified_daily_close", lambda *a: None)
    monkeypatch.setattr(web.db, "watchlist_load", lambda: [])
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [("sh.600001", "ST测试")])
    monkeypatch.setattr(web.sync, "fetch_kline_history", lambda *a: None)
    monkeypatch.setattr(web.sync, "fetch_kline_daily_stats", lambda *a: {})
    monkeypatch.setattr(web.sync, "fetch_intraday_minute", lambda *a: pytest.fail("historical request fetched live quote"))
    monkeypatch.setattr(web, "_ANALYSIS_CACHE", {})
    request = Request({"type": "http", "headers": [], "path_params": {"code": "sh.600001"},
                       "query_string": f"end={day}".encode()})
    response = asyncio.run(web.api_kline(request))
    assert response.status_code == 200
    ticker = json.loads(response.body)["ticker"]
    assert ticker["date"] == day and ticker["is_live"] is False
    assert (ticker["limit_up"], ticker["limit_down"]) == (upper, lower)
    if upper is None:
        assert ticker["pctChg"] is None and ticker["amp"] is None


@pytest.mark.parametrize("prior,close,up,down,pct", [(7.041, 7.04, 7.74, 6.34, 0.), (13.541, 13.82, 14.89, 12.19, 2.07)])
def test_closed_quote_and_adjusted_series_use_their_own_basis(monkeypatch, prior, close, up, down, pct):
    from contextlib import nullcontext
    day, code = "2026-12-11", "sh.600001"
    frame = pd.DataFrame({"date": pd.bdate_range(end=day, periods=2), "volume": [10000., 20000.],
                          "turn_source": [None, None], "turn": [None, None],
                          **{k: [prior, close] for k in ("open", "high", "low", "close")}})
    proof = dict(frame.iloc[-1], prev_close=round(prior, 2), limit_up=up, limit_down=down, pctChg=pct)
    monkeypatch.setattr(web.db, "connect", lambda: nullcontext(None))
    monkeypatch.setattr(web.db, "_cache_version", lambda: (2, day, 1))
    monkeypatch.setattr(web.db, "_cache_read", lambda *a: frame.copy())
    monkeypatch.setattr(web.db, "watchlist_load", lambda: [])
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [(code, "测试")])
    monkeypatch.setattr(web, "_today", lambda: pd.Timestamp("2026-12-12").date())
    monkeypatch.setattr(web.sync, "fetch_kline_history", lambda *a: None)
    monkeypatch.setattr(web.sync, "fetch_kline_daily_stats", lambda *a: {})
    monkeypatch.setattr(web.sync, "_board_close_proofs", lambda *a: {code: proof})
    monkeypatch.setattr(web, "_ANALYSIS_CACHE", {})
    request = Request({"type": "http", "headers": [], "path_params": {"code": code}, "query_string": b"end=2026-12-11"})
    data = json.loads(asyncio.run(web.api_kline(request)).body)
    ticker = data["ticker"]
    assert data["bars"][0]["close"] == prior and ticker["change_basis"] == "quote"
    assert (ticker["pctChg"], ticker["limit_up"], ticker["limit_down"]) == (pct, up, down)
    proof["volume"] = 1000.
    ticker = json.loads(asyncio.run(web.api_kline(request)).body)["ticker"]
    assert ticker["change_basis"] == "adjusted" and ticker["limit_up"] is None
    assert ticker["pctChg"] == round((close / prior - 1) * 100, 2)


@pytest.mark.parametrize("count,quote_day,unlimited,upper", [
    (4, None, False, None), (6, "2026-12-11", True, None), (6, "2026-12-10", False, 12.),
])
def test_kline_never_invents_ipo_limits_or_replaces_exact_amount(monkeypatch, count, quote_day, unlimited, upper):
    code, day = "sz.301661", "2026-12-11"
    frame = pd.DataFrame({"date": pd.bdate_range(end=day, periods=count), "volume": 10000.,
                          "amount": 100001.48, "turn": 1., "turn_source": "已核验",
                          "open": 10., "high": 11., "low": 9., "close": 10.})
    quote = dict(frame.iloc[-1], date=quote_day, amount=100000., no_price_limit=True)
    info = {"date": quote_day, "quote": quote} if quote_day else None
    monkeypatch.setattr(web, "_today", lambda: pd.Timestamp("2026-12-12").date())
    monkeypatch.setattr(web.db, "_cache_version", lambda: (count, day, 1))
    monkeypatch.setattr(web.db, "_cache_read", lambda *a: frame.copy())
    monkeypatch.setattr(web, "_verified_daily_close", lambda *a: None)
    monkeypatch.setattr(web.db, "watchlist_load", lambda: [])
    monkeypatch.setattr(web, "_get_universe_cached", lambda: [(code, "测试")])
    monkeypatch.setattr(web.sync, "fetch_intraday_minute", lambda *a: info)
    monkeypatch.setattr(web.sync, "fetch_kline_history", lambda *a: None)
    monkeypatch.setattr(web.sync, "fetch_kline_daily_stats", lambda *a: {day: (1., "同花顺", 100001.)})
    monkeypatch.setattr(web, "_ANALYSIS_CACHE", {})
    req = Request({"type": "http", "headers": [], "path_params": {"code": code}, "query_string": b""})
    ticker = json.loads(asyncio.run(web.api_kline(req)).body)["ticker"]
    assert ticker["no_price_limit"] is unlimited and ticker["limit_up"] == upper
    assert ticker["amount"] == 100001.48


@pytest.fixture
def distribution_db(tmp_path, monkeypatch):
    monkeypatch.setattr(web.db, "CACHE_DB", tmp_path / "distribution.sqlite3")
    monkeypatch.setattr(web.db, "_CACHE_INIT_PATH", None)
    web.db._init_cache()
    web.db._invalidate_status_cache()

    class SyncState:
        running = False

        def snapshot(self, local_status):
            return {"running": self.running}

    state = SyncState()
    monkeypatch.setattr(web.sync, "get_sync_manager_singleton", lambda: state)
    monkeypatch.setattr(web.sync, "fetch_index_quote", lambda *a: pytest.fail("network request"))
    yield state
    web.db._invalidate_status_cache()


def test_distribution_bins_raw_pct_and_excludes_ineligible_quotes(distribution_db, monkeypatch):
    day = "2026-12-11"
    now = pd.Timestamp("2026-12-11 15:15", tz=web.sync._CHINA_TZ)
    monkeypatch.setattr(web, "datetime", type("Clock", (), {"now": staticmethod(lambda tz: now)}))
    changes = [-8, -7, -6.9999, -5, -4.9999, -3, -2.9999, -1, -0.9999, -0.0001,
               0, 0.0001, 0.9999, 1, 2.9999, 3, 4.9999, 5, 6.9999, 7, 120]
    rows = [(f"sh.{600000+i}", 10, 100, pct) for i, pct in enumerate(changes)]
    rows += [("sh.000001", 10, 100, 1), ("sz.399001", 10, 100, -1),
             ("sz.000001", 0, 100, 1), ("sz.000002", 10, 0, 1), ("sz.000003", 10, -1, 1),
             ("sz.000004", 10, 100, None), ("sz.000005", 10, 100, "bad"),
             ("sz.000006", 10, 100, float("inf")), ("sz.000007", 10, 100, -100),
             ("sz.000008", "bad", 100, 1), ("sz.000009", 10, float("inf"), 1)]
    with web.db.connect() as conn:
        conn.executemany("INSERT INTO stock_names VALUES (?, 'test')", [(r[0],) for r in rows])
        conn.executemany("INSERT INTO daily(date,code,close,volume,pctChg) VALUES (?,?,?,?,?)",
                         [(day, *r) for r in rows] + [(day, "sz.300001", 10, 100, 1)])
    for api in (web.api_bootstrap, web.api_sync_status):
        status = json.loads(asyncio.run(api(None)).body)["status"]
        assert status["distribution"] == {"trade_date": day, "bins": [2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2]}
        assert status["newest"] == day and status["newest_named"] == len(rows)
    distribution_db.running = True
    assert json.loads(asyncio.run(web.api_sync_status(None)).body)["status"]["distribution"] is None


def test_distribution_uses_one_closed_session_and_no_future_or_weekend_rows(distribution_db, monkeypatch):
    now = pd.Timestamp("2026-12-11 12:00", tz=web.sync._CHINA_TZ)
    monkeypatch.setattr(web, "datetime", type("Clock", (), {"now": staticmethod(lambda tz: now)}))

    def status():
        return json.loads(asyncio.run(web.api_sync_status(None)).body)["status"]

    assert status()["distribution"] is None
    with web.db.connect() as conn:
        conn.execute("INSERT INTO stock_names VALUES ('sz.000001', 'test')")
        conn.executemany("INSERT INTO daily(date,code,close,volume,pctChg) VALUES (?, 'sz.000001', 10, 100, ?)",
                         [("2026-12-10", -7), ("2026-12-11", 7), ("2026-12-12", 0), ("2026-12-14", 0)])
    web.db._setting_set("cache_rev", "2")
    assert status()["distribution"] == {"trade_date": "2026-12-10", "bins": [1] + [0] * 10}
    now = pd.Timestamp("2026-12-12 16:00", tz=web.sync._CHINA_TZ)
    assert status()["distribution"] == {"trade_date": "2026-12-11", "bins": [0] * 10 + [1]}
    assert status()["newest"] == "2026-12-14"
