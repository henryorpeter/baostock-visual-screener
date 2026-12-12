"""复盘接口保留源精度/空值、拒绝错日和错股、缓存失败不伪造新结果。"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest
from starlette.requests import Request

import review
import web_server as web


@pytest.fixture(autouse=True)
def clear_review_cache():
    review._slot.cache_clear()
    yield
    review._slot.cache_clear()


def test_source_precision_cache_and_failure(monkeypatch):
    payload = {"items": [{"id": "42", "name": "题材", "changePercent": 1.23456789,
                          "hot": None, "stockCount": 0}]}
    calls = []
    class Response:
        status_code = 200
        def raise_for_status(self):
            pass
        def json(self):
            return deepcopy(payload)
    class Session:
        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()
    monkeypatch.setattr(review.sync, "_http_session", Session)
    first = review.fetch("themes")
    cached = review.fetch("themes")
    assert first["data"] == payload and first["cached"] is False
    assert cached["cached"] is True and cached["fetched_at"] == first["fetched_at"]
    assert len(calls) == 1 and calls[0][0] == review.BASE_URL + "/public/theme-library"
    assert first["data"]["items"][0]["hot"] is None
    review._slot("themes", ())["ts"] -= 301
    def offline():
        raise OSError("offline")
    monkeypatch.setattr(review.sync, "_http_session", offline)
    with pytest.raises(review.SourceError, match="暂不可用"):
        review.fetch("themes")


def test_wrong_day_identity_nonfinite_and_chart_integrity():
    day = (datetime.now(review.sync._CHINA_TZ).date() - timedelta(days=1)).isoformat()
    live = {"trade_date": day, "intraday_points": [], "live_items": []}
    assert review._validate("live", live, {"date": day}) is live
    with pytest.raises(review.SourceError, match="不一致"):
        review._validate("live", live, {"date": "2020-01-01"})
    live["trade_date"] = "2099-01-01"
    with pytest.raises(review.SourceError, match="未来"):
        review._validate("live", live, {})
    live["trade_date"] = day
    live["intraday_points"] = [{"minute_time": "09:30:00", "index_value": 3000}, {"minute_time": "09:30:00", "index_value": 3001}]
    with pytest.raises(review.SourceError, match="乱序或重复"):
        review._validate("live", live, {})
    with pytest.raises(review.SourceError, match="不匹配"):
        review._validate("theme", {"id": "43", "categories": []}, {"id": "42"})
    with pytest.raises(review.SourceError, match="无效数值"):
        review._validate("themes", {"items": [], "bad": float("nan")}, {})
    with pytest.raises(review.SourceError, match="数值类型"):
        review._validate("themes", {"items": [{"id": "1", "name": "题材", "hot": "1万"}]}, {})
    detail = {"stock_code": "000555", "trade_date": day, "reason_groups": [], "daily_k_lines": []}
    with pytest.raises(review.SourceError, match="股票代码不匹配"):
        review._validate("dragon-detail", detail, {"code": "000001", "date": day})
    detail["daily_k_lines"] = [{"trade_date": day, "open_price": 12, "high_price": 10, "low_price": 9, "close_price": 10}]
    with pytest.raises(review.SourceError, match="价格关系"):
        review._validate("dragon-detail", detail, {"code": "000555", "date": day})
    restricted = {"stock": {"stock_id": 781}, "empty_reason": "unauthenticated", "trade_date": None}
    assert review._validate("abnormal-detail", restricted, {"id": "781"})["empty_reason"] == "unauthenticated"


@pytest.mark.parametrize("amount_key,seat_level", [
    ("buy_total", False), ("sell_total", False),
    ("buy_amount", True), ("sell_amount", True),
])
def test_dragon_detail_rejects_negative_gross_amounts_but_preserves_negative_net(amount_key, seat_level):
    day = (datetime.now(review.sync._CHINA_TZ).date() - timedelta(days=1)).isoformat()
    group = {"buy_total": 1., "sell_total": 2., "net_buy_total": -1.,
             "seats": [{"buy_amount": 1., "sell_amount": 2., "net_buy_amount": -1.}]}
    detail = {"stock_code": "000555", "trade_date": day, "reason_groups": [group], "daily_k_lines": []}
    assert review._validate("dragon-detail", detail, {"code": "000555", "date": day}) is detail
    (group["seats"][0] if seat_level else group)[amount_key] = -1.
    with pytest.raises(review.SourceError, match="买卖金额不能为负"):
        review._validate("dragon-detail", detail, {"code": "000555", "date": day})


@pytest.mark.parametrize("invalid_day", ["2099-01-01", "2026-1-01"])
def test_dragon_detail_rejects_future_or_noncanonical_kline_dates(invalid_day):
    day = (datetime.now(review.sync._CHINA_TZ).date() - timedelta(days=1)).isoformat()
    detail = {"stock_code": "000555", "trade_date": day, "reason_groups": [],
              "daily_k_lines": [{"trade_date": invalid_day, "open_price": 10., "close_price": 10.,
                                 "high_price": 10., "low_price": 10.}]}
    with pytest.raises(review.SourceError, match="K线日期"):
        review._validate("dragon-detail", detail, {"code": "000555", "date": day})
    with pytest.raises(review.SourceError, match="有效交易日期"):
        review._validate("dragon", {"trade_date": "2026-1-01", "stocks": []}, {})


def test_historical_dragon_detail_keeps_only_bars_through_the_ranking_date():
    days = ["2026-01-05", "2026-01-06", "2026-01-07"]
    bars = [dict(trade_date=day, open_price=10, high_price=11, low_price=9, close_price=10,
                 volume=volume) for day, volume in zip(days, [None, 1234, 9876])]
    detail = dict(stock_code="000555", trade_date=days[1], reason_groups=[], daily_k_lines=bars)
    params = dict(code="000555", date=days[1])
    result = review._validate("dragon-detail", detail, params)
    assert result["daily_k_lines"] == bars[:2]
    assert len(detail["daily_k_lines"]) == 3
    for invalid in (-1, True, "1万"):
        bars[1]["volume"] = invalid
        with pytest.raises(review.SourceError, match="成交量|数值类型"):
            review._validate("dragon-detail", detail, params)


def test_endpoint_only_accepts_fixed_readonly_queries(monkeypatch):
    calls = []
    def fetch(kind, **params):
        calls.append((kind, params))
        return {"data": {"stocks": []}, "source": review.SOURCE}
    monkeypatch.setattr(review, "fetch", fetch)
    def call(kind, query=b""):
        request = Request({"type": "http", "method": "GET", "path_params": {"kind": kind}, "query_string": query, "headers": []})
        return asyncio.run(web.api_review(request))
    for kind, query in [("theme", b"id=../../"), ("abnormal-detail", b"id=http://evil"),
                        ("dragon-detail", b"code=000555&date=2099-01-01"), ("live", b"date=bad")]:
        assert call(kind, query).status_code == 400
    assert call("http://evil").status_code == 404
    assert not calls
    assert call("dragon-detail", b"code=000555&date=2026-01-01").status_code == 200
    assert calls == [("dragon-detail", {"code": "000555", "date": "2026-01-01"})]
    assert any(getattr(route, "path", None) == "/api/review/{kind}" for route in web.routes)
    def unavailable(*args, **kwargs):
        raise review.SourceError("上游异常")
    monkeypatch.setattr(review, "fetch", unavailable)
    response = call("live")
    assert response.status_code == 502 and json.loads(response.body)["error"] == "上游异常"


def test_local_calculation_no_remote_membership_endpoint(monkeypatch):
    import abnormal
    def forbidden(*args, **kwargs):
        raise AssertionError("local calculator must not use a remote membership endpoint")
    monkeypatch.setattr(review.sync, "_http_session", forbidden)
    monkeypatch.setattr(abnormal, "fetch", lambda kind, **params: {"data": {"engine": "local", "code": params.get("code")}})
    assert review.fetch("abnormal")["data"]["engine"] == "local"
    assert review.fetch("abnormal-detail", code="000555")["data"]["code"] == "000555"
    def invalid(*args, **kwargs):
        raise ValueError("指数假设无效")
    monkeypatch.setattr(abnormal, "fetch", invalid)
    request = Request({"type": "http", "method": "GET", "path_params": {"kind": "abnormal-detail"},
                       "query_string": b"code=000555&index_change=NaN", "headers": []})
    response = asyncio.run(web.api_review(request))
    assert response.status_code == 400 and "指数假设" in json.loads(response.body)["error"]
