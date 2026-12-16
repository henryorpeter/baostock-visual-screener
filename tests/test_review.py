"""复盘接口保留源精度/空值、拒绝错日和错股、缓存失败不伪造新结果。"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pandas as pd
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


@pytest.mark.parametrize("grouped", [False, True])
def test_theme_flat_or_grouped_stocks_keep_source_values_and_cache(monkeypatch, grouped):
    stock = {"code": "000001", "name": "测试", "price": None, "changePercent": 1.23456789}
    payload = {"id": "193", "name": "题材", "changePercent": 2.13,
               "categories": [{"name": "分类", "stocks": [stock], "children": []}] if grouped else None,
               "stocks": None if grouped else [stock]}
    class Response:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return deepcopy(payload)
    class Session:
        def get(self, *args, **kwargs): return Response()
    monkeypatch.setattr(review.sync, "_http_session", Session)
    result = review.fetch("theme", id="193")
    assert result["data"] == payload and result["cached"] is False
    assert review.fetch("theme", id="193")["cached"] is True
    stock["code"] = "invalid"
    with pytest.raises(review.SourceError, match="股票身份"):
        review._validate("theme", payload, {"id": "193"})
    stock["code"], stock["price"] = "000001", "1万"
    with pytest.raises(review.SourceError, match="数值类型"):
        review._validate("theme", payload, {"id": "193"})


@pytest.mark.parametrize("collections", [
    {}, {"categories": None, "stocks": None},
    {"categories": {}, "stocks": []}, {"categories": [], "stocks": {}},
    {"categories": False, "stocks": []}, {"categories": [], "stocks": "bad"},
])
def test_theme_missing_or_malformed_collections_still_fail(collections):
    with pytest.raises(review.SourceError, match="格式异常|缺少分类和成分股"):
        review._validate("theme", {"id": "193", **collections}, {"id": "193"})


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


@pytest.fixture
def seat_history_source(monkeypatch):
    seat = dict(seat_id="42", seat_name="国泰海通证券上海分公司", buy_amount=10000., sell_amount=3000., net_buy_amount=7000.)
    detail = dict(stock_code="002031", trade_date="2026-12-09", reason_groups=[{"seats": [seat]}], daily_k_lines=[])
    anchor = dict(OPERATEDEPT_CODE="10042", OPERATEDEPT_NAME="国泰海通证券股份有限公司上海分公司",
                  SECURITY_CODE="002031", TRADE_DATE="2026-12-09 00:00:00", ACT_BUY=10000.2, ACT_SELL=3000.2, NET_AMT=7000.)
    history = dict(anchor, SECURITY_CODE="600000", SECURITY_NAME_ABBR="浦发银行", TRADE_DATE="2026-12-08 00:00:00",
                   ACT_BUY=2000.25, ACT_SELL=3000.5, NET_AMT=-1000.25, EXPLANATION="连续三个交易日内涨幅偏离值达到20%")
    data = {"detail": detail, "anchor": [anchor], "history": [history], "calls": []}
    class Response:
        status_code = 200
        def __init__(self, value): self.value = value
        def raise_for_status(self): pass
        def json(self): return deepcopy(self.value)
    class Session:
        def get(self, url, **kwargs):
            data["calls"].append((url, kwargs))
            if url.startswith(review.BASE_URL): return Response(data["detail"])
            query = kwargs["params"]
            assert query["reportName"] == "RPT_OPERATEDEPT_TRADE_DETAILS"
            if query["pageSize"] == 100:
                assert query["filter"] == '(SECURITY_CODE="002031")(TRADE_DATE=\'2026-12-09\')'
                rows = data["anchor"]
            else:
                assert query["filter"] == '(OPERATEDEPT_CODE="10042")(TRADE_DATE<=\'2026-12-09\')(ACT_BUY>0)'
                rows = data["history"]
            return Response({"success": True, "result": {"count": len(rows), "pages": 1, "data": rows, **data.get("pagination", {})}})
    monkeypatch.setattr(review.sync, "_http_session", Session)
    return data


@pytest.mark.parametrize("pagination", [{"count": 2}, {"pages": 0}, {"count": True},
    {"count": 101, "pages": 2}, {"data": []}])
def test_seat_history_rejects_incomplete_pages(seat_history_source, pagination):
    seat_history_source["pagination"] = pagination
    with pytest.raises(review.SourceError, match="分页"):
        review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)
    assert len(seat_history_source["calls"]) == 2, "incomplete identity data must not request history"


def test_seat_history_matches_exact_disclosure_keeps_precision_and_caches(seat_history_source):
    first = review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)
    cached = review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)
    assert len(seat_history_source["calls"]) == 3 and cached["cached"] is True
    data = first["data"]
    assert data["department_code"] == "10042" and data["as_of"] == "2026-12-09"
    assert data["items"][0]["buy_amount"] == 2000.25
    assert data["items"][0]["net_buy_amount"] == -1000.25, "positive buying is retained even when net selling"
    assert "三个交易日" in data["items"][0]["reason"]
    assert "金额不累加" in data["notice"]


def test_seat_history_preserves_undisclosed_amounts_without_filling_zero(seat_history_source):
    seat_history_source["anchor"][0]["ACT_SELL"] = None
    seat_history_source["history"][0].update(ACT_SELL=None, NET_AMT=None)
    data = review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)["data"]
    assert data["items"][0]["buy_amount"] == 2000.25
    assert data["items"][0]["sell_amount"] is None and data["items"][0]["net_buy_amount"] is None
    assert "不补零" in data["notice"]


@pytest.mark.parametrize("change", [
    {"OPERATEDEPT_NAME": "国泰海通证券上海其他分公司"}, {"ACT_BUY": 10002},
    {"SECURITY_CODE": "600000"}, {"TRADE_DATE": "2026-12-08 00:00:00"},
    {"ACT_SELL": None, "NET_AMT": None},
])
def test_seat_history_never_guesses_identity(seat_history_source, change):
    seat_history_source["anchor"][0].update(change)
    with pytest.raises(review.SourceError):
        review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)
    assert len(seat_history_source["calls"]) == 2, "unverified identity must not request a department history"


def test_seat_history_rejects_ambiguous_identity_and_aggregate_channel(seat_history_source):
    seat_history_source["anchor"].append(dict(seat_history_source["anchor"][0], OPERATEDEPT_CODE="99999"))
    with pytest.raises(review.SourceError, match="唯一"):
        review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)
    review._slot.cache_clear()
    seat_history_source["detail"]["reason_groups"][0]["seats"][0]["seat_name"] = "机构专用"
    with pytest.raises(review.SourceError, match="汇总"):
        review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)


@pytest.mark.parametrize("change", [
    {"OPERATEDEPT_CODE": "99999"}, {"TRADE_DATE": "2026-12-10 00:00:00"},
    {"TRADE_DATE": "2026-12-06 00:00:00"}, {"SECURITY_CODE": "bad"},
    {"ACT_BUY": 0}, {"ACT_BUY": True}, {"ACT_SELL": -1}, {"ACT_BUY": None},
    {"NET_AMT": 1}, {"ACT_BUY": float("nan")}, {"EXPLANATION": ""},
])
def test_seat_history_rejects_mixed_seats_dates_and_invalid_amounts(seat_history_source, change):
    seat_history_source["history"][0].update(change)
    with pytest.raises(review.SourceError):
        review.fetch("dragon-seat", code="002031", date="2026-12-09", id="42", page=1)


def test_seat_history_endpoint_validates_identity_date_and_pagination(monkeypatch):
    calls = []
    monkeypatch.setattr(review, "fetch", lambda kind, **params: calls.append(params) or {"data": {}})
    def call(query):
        return asyncio.run(web.api_review(Request({"type": "http", "method": "GET", "path_params": {"kind": "dragon-seat"},
                                                   "query_string": query.encode(), "headers": []})))
    base = "code=002031&date=2026-12-09&id=42"
    for query in (base.replace("42", "x"), base.replace("002031", "bad"), base.replace("2026-12-09", "2099-12-09"),
                  base + "&page=0", base + "&page=10001", base + "&page=1.2"):
        assert call(query).status_code == 400
    assert calls == []
    assert call(base + "&page=2").status_code == 200
    assert calls == [{"code": "002031", "date": "2026-12-09", "id": "42", "page": 2}]


@pytest.fixture
def seat_stock_source(monkeypatch):
    identity = dict(seat_id="42", seat_name="测试营业部", department_code="10042", department_name="测试营业部", as_of="2026-12-09")
    monkeypatch.setattr(review, "_seat_identity", lambda code, date, id: identity)
    days = pd.bdate_range(end="2026-12-09", periods=1500)
    frame = pd.DataFrame(dict(date=days, code="sz.002031", open=10., high=12., low=9., close=11., volume=1000.))
    rows = [dict(OPERATEDEPT_CODE="10042", SECURITY_CODE="002031", SECURITY_NAME_ABBR="巨轮智能",
                 TRADE_DATE=day.strftime("%Y-%m-%d 00:00:00"), ACT_BUY=100., ACT_SELL=20., NET_AMT=80.,
                 EXPLANATION="日涨幅偏离值达到7%") for day in reversed(days[-501:])]
    rows[0].update(ACT_BUY=None, ACT_SELL=200.25, NET_AMT=None)
    rows[1].update(TRADE_DATE=rows[0]["TRADE_DATE"], EXPLANATION="连续三个交易日内涨幅偏离值达到20%")
    data = dict(rows=rows, frame=frame, queries=[], history_calls=[])
    def records(query, page=1, size=20):
        data["queries"].append((query, page, size))
        return dict(count=len(data["rows"]), pages=2, data=deepcopy(data["rows"][(page-1)*size:page*size]))
    def history(code, start, end, name="", *, adjustment="qfq"):
        data["history_calls"].append((code, start, end, name, adjustment))
        return data["frame"]
    monkeypatch.setattr(review, "_department_records", records)
    monkeypatch.setattr(review.sync, "_history_http", history)
    return data


def test_seat_stock_loads_all_pages_and_full_daily_history_including_sell_only(seat_stock_source):
    source = seat_stock_source
    first_day = source["frame"].iloc[0].date.strftime("%Y-%m-%d")
    missing_day = source["rows"][0]["TRADE_DATE"][:10]
    source["frame"] = source["frame"].iloc[:-1]
    result = review.fetch("dragon-seat-stock", code="002031", date="2026-12-09", id="42", stock="002031")
    d = result["data"]
    assert len(d["items"]) == 501 and len(d["daily_k_lines"]) == 1499
    assert d["first_date"] == first_day and d["missing_bar_dates"] == [missing_day]
    assert d["items"][0]["buy_amount"] is None and d["items"][0]["sell_amount"] == 200.25
    assert d["items"][0]["net_buy_amount"] is None
    assert d["items"][1]["period_label"] == "3日累计"
    assert len(source["queries"]) == 2 and [q[1] for q in source["queries"]] == [1, 2]
    assert all(q[0] == '(OPERATEDEPT_CODE="10042")(SECURITY_CODE="002031")(TRADE_DATE<=\'2026-12-09\')' for q in source["queries"])
    assert source["history_calls"] == [("sz.002031", "1990-01-01", "2026-12-09", "巨轮智能", "")]
    assert d["adjustment"] == "不复权"
    assert review.fetch("dragon-seat-stock", code="002031", date="2026-12-09", id="42", stock="002031")["cached"] is True
    assert "不是实际成交价" in d["notice"]


@pytest.mark.parametrize("change", [
    {"SECURITY_CODE": "600000"}, {"OPERATEDEPT_CODE": "99999"}, {"ACT_SELL": -1}, {"ACT_BUY": float("inf")},
    {"TRADE_DATE": "2026-12-10 00:00:00"}, {"ACT_BUY": 1, "ACT_SELL": 2, "NET_AMT": 10},
])
def test_seat_stock_rejects_unmatched_or_invalid_disclosures(seat_stock_source, change):
    seat_stock_source["rows"][0].update(change)
    with pytest.raises(review.SourceError):
        review._seat_stock("002031", "2026-12-09", "42", "002031")
    assert not seat_stock_source["history_calls"]


def test_seat_stock_rejects_partial_pagination_and_duplicate_records(seat_stock_source):
    seat_stock_source["rows"][2] = dict(seat_stock_source["rows"][0])
    with pytest.raises(review.SourceError, match="重复"):
        review._seat_stock("002031", "2026-12-09", "42", "002031")
    seat_stock_source["rows"].pop()
    with pytest.raises(review.SourceError, match="分页不完整"):
        review._seat_stock("002031", "2026-12-09", "42", "002031")


@pytest.mark.parametrize("column,value", [("code", "sh.600000"), ("high", 8), ("volume", float("nan")), ("date", pd.Timestamp("2026-12-10"))])
def test_seat_stock_rejects_invalid_daily_prices_or_dates(seat_stock_source, column, value):
    seat_stock_source["frame"].loc[0, column] = value
    with pytest.raises(review.SourceError, match="日线"):
        review._seat_stock("002031", "2026-12-09", "42", "002031")


def test_seat_stock_endpoint_validates_target_and_keeps_anchor_identity(monkeypatch):
    calls = []
    monkeypatch.setattr(review, "fetch", lambda kind, **params: calls.append((kind, params)) or {"data": {}})
    def call(query):
        return asyncio.run(web.api_review(Request({"type": "http", "method": "GET", "path_params": {"kind": "dragon-seat-stock"},
                                                   "query_string": query.encode(), "headers": []})))
    base = "code=002031&date=2026-12-09&id=42"
    for query in (base, base + "&stock=bad", base.replace("id=42", "id=x") + "&stock=600000"):
        assert call(query).status_code == 400
    assert calls == []
    assert call(base + "&stock=600000").status_code == 200
    assert calls == [("dragon-seat-stock", dict(code="002031", date="2026-12-09", id="42", stock="600000"))]
