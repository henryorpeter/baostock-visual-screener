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


@pytest.mark.parametrize("day,upper,lower", [("2026-07-03", 1.21, 1.09), ("2026-07-06", 1.27, 1.04)])
def test_historical_kline_st_limit_uses_session_rule_and_exchange_cent_rounding(monkeypatch, day, upper, lower):
    history = pd.DataFrame({
        "date": pd.bdate_range(end=day, periods=2), "open": [1.15, 1.15], "high": [1.15, 1.15],
        "low": [1.15, 1.15], "close": [1.15, 1.15], "volume": [1000., 1000.],
        "amount": [1150., 1150.], "turn": [1., 1.], "turn_source": ["测试", "测试"],
    })
    monkeypatch.setattr(web.db, "_cache_read", lambda *a: history.copy())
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
