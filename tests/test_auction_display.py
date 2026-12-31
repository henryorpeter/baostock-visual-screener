"""Auction quotes are usable before minutes exist, without forging trades/dates."""
import asyncio
from copy import deepcopy
from datetime import datetime
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

import review
import sync
import web_server as web


@pytest.fixture
def auction(monkeypatch):
    now = datetime(2026, 12, 18, 9, 24, 30, tzinfo=sync._CHINA_TZ)
    monkeypatch.setattr(sync, "_quote_now", lambda: now)
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **kw: pytest.fail("pre-open cannot require minute data"))
    quote = dict(code="sz.000001", name="测试股", price=10.1, prev_close=10., pctChg=1.,
                 date="2026-12-18", quote_ts="20261218092420", quote_time="09:24:20", orderbook={"bids": []})
    monkeypatch.setattr(sync, "fetch_live_orderbook", lambda code: dict(quote, code=code))
    monkeypatch.setattr(sync, "fetch_index_quote", lambda code: dict(quote, code=code))
    monkeypatch.setattr(sync, "fetch_intraday_auction_curve", lambda *a: [])
    review._slot.cache_clear()
    yield now, quote
    review._slot.cache_clear()


def test_auction_quote_and_api_do_not_need_minutes(auction, monkeypatch):
    now, quote = auction
    packet = sync.fetch_intraday_minute(quote["code"])
    assert packet["phase"] == "auction" and packet["data_status"] == "available"
    assert packet["date"] == now.date().isoformat() and packet["points"] == []
    assert packet["quote"]["close"] == 10.1 and packet["quote"]["amount"] is None
    point, = packet["auction_points"]
    assert point["observed_quote"] and point["price"] == 10.1
    assert point["time"] == "09:24:20" and point["vol"] is point["amt"] is None
    monkeypatch.setattr(web.db, "watchlist_load", lambda: [])
    request = Request({"type": "http", "path_params": {"code": quote["code"]}})
    response = asyncio.run(web.api_intraday(request))
    body = json.loads(response.body)
    assert response.status_code == 200 and body["phase"] == "auction"
    assert body["ticker"]["close"] == 10.1 and body["ticker"]["amount"] is None


@pytest.mark.parametrize("stamp", ["20261217150000", "20261218092000", "20261218092500", "broken"])
def test_auction_waiting_is_normal_but_never_relabels_wrong_quotes(auction, stamp):
    _, quote = auction
    quote.update(quote_ts=stamp)
    result = sync.fetch_intraday_minute("sz.000001")
    assert result["data_status"] == "waiting" and result["is_live"]
    assert result["quote"]["close"] is None and result["auction_points"] == []


def test_real_auction_curve_survives_missing_minute_and_snapshot(auction, monkeypatch):
    monkeypatch.setattr(sync, "fetch_live_orderbook", lambda *a: None)
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-12-18")
    points = [dict(time="09:24:00", sec=540, price=10.2, prev_close=10., vol=200, amt=2040)]
    monkeypatch.setattr(sync, "fetch_intraday_auction_curve", lambda *a: points)
    result = sync.fetch_intraday_minute("sz.000001")
    assert result["auction_points"] == points and result["data_status"] == "available"
    assert result["prev_close"] == 10. and result["points"] == []


def test_opening_waits_for_first_minute_then_switches_immediately(auction, monkeypatch):
    now, quote = auction
    monkeypatch.setattr(sync, "_quote_now", lambda: now.replace(minute=30, second=2))
    quote.update(quote_ts="20261218092500", quote_time="09:25:00")
    monkeypatch.setattr(sync, "_fetch_continuous_intraday", lambda *a: None)
    waiting = sync.fetch_intraday_minute(quote["code"])
    assert waiting["phase"] == "auction" and waiting["auction_points"][0]["time"] == "09:25:00"
    opened = {"date": "2026-12-18", "points": [{"hhmm": "09:30", "price": 10.2}]}
    monkeypatch.setattr(sync, "_fetch_continuous_intraday", lambda *a: opened)
    assert sync.fetch_intraday_minute(quote["code"]) is opened
    monkeypatch.setattr(sync, "_fetch_continuous_intraday", lambda *a: {**opened, "date": "2026-12-17"})
    assert sync.fetch_intraday_minute(quote["code"])["phase"] == "auction", "yesterday's curve cannot stop opening refreshes"
    monkeypatch.setattr(sync, "_fetch_continuous_intraday", lambda *a: None)
    monkeypatch.setattr(sync, "_quote_now", lambda: now.replace(minute=31))
    assert sync.fetch_intraday_minute(quote["code"]) is None, "a real trading-session outage must remain visible"


@pytest.mark.parametrize("failure", ["old_date", "offline", "not_published", "none"])
def test_market_live_auction_preserves_records_and_current_quote(auction, monkeypatch, failure):
    now, _ = auction
    payload = {"trade_date": now.date().isoformat(), "intraday_points": [], "live_items": [
        {"published_at": "2026-12-18T09:20:00+08:00", "comment": "竞价观察", "related_stocks": []}]}
    if failure == "old_date":
        payload.update(trade_date="2026-12-17", live_items=[])
    calls = []
    def get(url, **kw):
        calls.append(kw["params"])
        if failure == "offline":
            raise OSError("offline")
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: deepcopy(payload))
    monkeypatch.setattr(sync, "_http_session", lambda: SimpleNamespace(get=get))
    if failure == "not_published":
        payload["live_items"] = []
    result = review.fetch("live")
    data = result["data"]
    assert data["trade_date"] == "2026-12-18" and data["phase"] == "auction"
    assert data["auction_quote"]["quote"]["close"] == 10.1
    assert len(data["live_items"]) == int(failure == "none")
    assert data["intraday_points"] == [] and calls == [{"trade_date": "2026-12-18"}]
    assert review.fetch("live")["cached"]
    # The 09:30 boundary must bypass even a brand-new auction cache.
    monkeypatch.setattr(sync, "_quote_now", lambda: now.replace(hour=9, minute=30))
    if failure == "offline":
        with pytest.raises(review.SourceError):
            review.fetch("live")
    else:
        assert "phase" not in review.fetch("live")["data"]
    assert len(calls) == 2


def test_hot_auction_quotes_display_without_becoming_strategy_signals(auction, monkeypatch):
    now, quote = auction
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-12-18")
    monkeypatch.setattr(sync, "_fetch_ths_hot", lambda *a: [{"rank": 1, "code": quote["code"]}])
    monkeypatch.setattr(sync, "_fetch_em_hot", lambda *a: [])
    monkeypatch.setattr(sync, "_hot_stock_profiles", lambda *a: {})
    snap = {**quote, "close": quote["price"]}
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **k: {quote["code"]: snap})
    result = sync._refresh_hot_ranks()
    assert result["available"] and not result["stale"]
    row, = result["ths"]
    assert row["quote_status"] == "auction" and row["price"] == 10.1
    assert sync._verified_hot_code_sets(result, now.date().isoformat()) == (set(), set())
    assert sync._snapshot_quote_metadata(snap, now.date().isoformat())["quote_status"] == "stale"
