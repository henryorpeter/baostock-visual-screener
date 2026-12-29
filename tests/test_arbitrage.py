import asyncio
from datetime import date
import json

import arbitrage
import web_server


def _asgi_get(path):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path.split("?", 1)[0],
        "raw_path": path.split("?", 1)[0].encode("utf-8"),
        "query_string": (path.split("?", 1)[1] if "?" in path else "").encode("utf-8"),
        "headers": [(b"host", b"127.0.0.1:8506")],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8506),
    }
    status_code = 500
    body = bytearray()

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        nonlocal status_code
        if msg["type"] == "http.response.start":
            status_code = msg["status"]
        elif msg["type"] == "http.response.body":
            body.extend(msg.get("body", b""))

    asyncio.run(web_server.web_app(scope, receive, send))
    return status_code, json.loads(body.decode("utf-8"))


def test_tail_buy_scoring_filters_and_ranks():
    snaps = {
        # 优质标准尾盘标的：涨幅 +3.8%，站稳 VWAP，收在高位，放量外盘占优
        "sz.002361": {
            "date": "2026-12-29", "code": "sz.002361", "name": "神剑股份",
            "open": 10.05, "high": 10.42, "low": 9.98, "close": 10.38, "prev_close": 10.00,
            "volume": 30_000_000, "amount": 306_000_000, "turn": 6.5, "pctChg": 3.80,
            "isST": "0", "is_delisted": False, "limit_up": 11.00,
            "outer_vol": 18_000_000, "inner_vol": 12_000_000, "float_market_cap": 48e8, "quote_ts": "20261229144500",
        },
        # 已涨停封死 -> 必须剔除
        "sz.002212": {
            "date": "2026-12-29", "code": "sz.002212", "name": "天融信",
            "open": 10.10, "high": 11.00, "low": 10.05, "close": 11.00, "prev_close": 10.00,
            "volume": 50_000_000, "amount": 530_000_000, "turn": 8.0, "pctChg": 10.00,
            "isST": "0", "is_delisted": False, "limit_up": 11.00,
            "outer_vol": 35_000_000, "inner_vol": 15_000_000, "float_market_cap": 80e8, "quote_ts": "20261229144500",
        },
        # 长上影冲高回落（收位仅 30%）-> 必须剔除
        "sh.600198": {
            "date": "2026-12-29", "code": "sh.600198", "name": "大唐电信",
            "open": 10.10, "high": 10.90, "low": 10.00, "close": 10.27, "prev_close": 10.00,
            "volume": 40_000_000, "amount": 420_000_000, "turn": 7.0, "pctChg": 2.70,
            "isST": "0", "is_delisted": False, "limit_up": 11.00,
            "outer_vol": 21_000_000, "inner_vol": 19_000_000, "float_market_cap": 60e8, "quote_ts": "20261229144500",
        },
        # ST 股 -> 必须剔除
        "sz.000001": {
            "date": "2026-12-29", "code": "sz.000001", "name": "*ST测试",
            "open": 10.05, "high": 10.40, "low": 10.00, "close": 10.38, "prev_close": 10.00,
            "volume": 30_000_000, "amount": 306_000_000, "turn": 6.5, "pctChg": 3.80,
            "isST": "1", "is_delisted": False, "limit_up": 10.50,
            "outer_vol": 18_000_000, "inner_vol": 12_000_000, "float_market_cap": 48e8, "quote_ts": "20261229144500",
        },
    }
    hist = {"sz.002361": {"ma5": 10.10, "ma20": 9.80, "high20": 10.45, "avg_vol5": 20_000_000, "days": 20}}
    items, scanned = arbitrage._score_tail_candidates(snaps, hist, mode="standard")
    assert scanned == 3
    assert [it["code"] for it in items] == ["sz.002361"]
    top = items[0]
    assert top["vwap_bias_pct"] > 0 and top["close_pos_pct"] >= 90
    assert top["vol_ratio"] == 1.5 and top["outer_ratio"] == 60.0 and top["score"] >= 75


def test_limit_catchup_group_prioritizes_elastic_unsealed():
    snaps = {
        # 已涨停龙头 -> 不得出现在补涨列表
        "sz.002212": {
            "close": 11.00, "pctChg": 10.0, "turn": 12.0, "amount": 8e8, "volume": 7.5e7,
            "limit_up": 11.00, "isST": "0", "is_delisted": False, "name": "龙头股",
        },
        # 20cm 小盘补涨弹性股 -> 应排第一
        "sz.300888": {
            "close": 21.60, "pctChg": 8.0, "turn": 9.2, "amount": 4.2e8, "volume": 2.0e7,
            "limit_up": 24.00, "isST": "0", "is_delisted": False, "name": "弹性20cm",
            "outer_vol": 1.2e7, "inner_vol": 0.8e7, "float_market_cap": 45e8,
        },
        # 主板低位跟随股
        "sh.600500": {
            "close": 10.30, "pctChg": 3.0, "turn": 4.0, "amount": 2.1e8, "volume": 2.05e7,
            "limit_up": 11.00, "isST": "0", "is_delisted": False, "name": "主板跟涨",
            "outer_vol": 1.1e7, "inner_vol": 0.95e7, "float_market_cap": 110e8,
        },
    }
    res = arbitrage._score_catchup_group(
        "AI安全", [{"code": "sz.002212"}], {"sz.002212", "sz.300888", "sh.600500"}, snaps, {"sz.002212"}
    )
    assert [r["code"] for r in res] == ["sz.300888", "sh.600500"]
    assert res[0]["is_20cm"] is True and res[0]["dist_limit_pct"] > 10.0


def test_cbond_rankings_exact_math_and_zombie_filter():
    catalog = [
        {
            "bond_code": "sz.123001", "bond_num": "123001", "bond_name": "联动转债",
            "stock_code": "sz.300001", "stock_num": "300001", "stock_name": "联动正股",
            "convert_price": 10.0, "remain_yi": 2.5, "listing_date": "2024-01-01", "expire_date": "2030-01-01",
        },
        {
            "bond_code": "sh.113002", "bond_num": "113002", "bond_name": "双低转债",
            "stock_code": "sh.600002", "stock_num": "600002", "stock_name": "双低正股",
            "convert_price": 20.0, "remain_yi": 6.0, "listing_date": "2024-01-01", "expire_date": "2029-06-01",
        },
        {
            "bond_code": "sh.113998", "bond_num": "113998", "bond_name": "风险转债",
            "stock_code": "sh.600998", "stock_num": "600998", "stock_name": "*ST风险",
            "convert_price": 10.0, "remain_yi": 1.0, "listing_date": "2021-01-01", "expire_date": "2028-01-01",
        },
        {
            "bond_code": "sh.113999", "bond_num": "113999", "bond_name": "旧日期僵尸债",
            "stock_code": "sh.600999", "stock_num": "600999", "stock_name": "旧正股",
            "convert_price": 10.0, "remain_yi": 1.0, "listing_date": "2021-01-01", "expire_date": "2028-01-01",
        },
    ]
    bond_snaps = {
        "sz.123001": {"code": "sz.123001", "name": "联动转债", "date": "2026-12-29", "price": 135.0, "prev_close": 130.0, "pctChg": 3.85, "amt_yi": 3.2, "turn": 95.0},
        "sh.113002": {"code": "sh.113002", "name": "双低转债", "date": "2026-12-29", "price": 112.0, "prev_close": 111.5, "pctChg": 0.45, "amt_yi": 0.4, "turn": 3.5},
        "sh.113998": {"code": "sh.113998", "name": "风险转债", "date": "2026-12-29", "price": 45.0, "prev_close": 42.0, "pctChg": 7.14, "amt_yi": 0.8, "turn": 40.0},
        "sh.113999": {"code": "sh.113999", "name": "旧日期僵尸债", "date": "2026-10-15", "price": 100.0, "prev_close": 100.0, "pctChg": 0.0, "amt_yi": 0.5, "turn": 0.1},
    }
    stock_snaps = {
        "sz.300001": {"close": 12.0, "pctChg": 20.0, "limit_up": 12.0, "amount": 8e8, "name": "联动正股", "is_delisted": False},
        "sh.600002": {"close": 20.0, "pctChg": 0.5, "limit_up": 22.0, "amount": 2e8, "name": "双低正股", "is_delisted": False},
        "sh.600998": {"close": 1.2, "pctChg": 20.0, "limit_up": 1.2, "amount": 1e8, "name": "*ST风险", "is_delisted": False},
        "sh.600999": {"close": 10.0, "pctChg": 0.0, "limit_up": 11.0, "amount": 1e8, "name": "旧正股", "is_delisted": False},
    }
    built = arbitrage._build_cbond_rankings(catalog, bond_snaps, stock_snaps, date(2026, 12, 29))
    assert built["summary"]["total_active"] == 3  # 僵尸债已过滤，风险债在总池中标记但剔除推荐榜
    assert built["summary"]["stock_zt_cnt"] == 2
    assert all(r["bond_num"] != "113998" for r in built["linkage"])
    assert all(r["bond_num"] != "113998" for r in built["double_low"])
    top_link = built["linkage"][0]
    assert top_link["bond_num"] == "123001"
    assert top_link["convert_value"] == 120.0
    assert top_link["premium_rt"] == 12.5
    assert top_link["double_low"] == 147.5
    assert top_link["lag_pct"] == 16.15
    assert top_link["signal"] == "正股涨停·T+0联动"
    assert built["double_low"][0]["bond_num"] == "113002"
    assert built["double_low"][0]["double_low"] == 124.0


def test_arbitrage_api_routes(monkeypatch):
    monkeypatch.setattr(arbitrage, "fetch_tail_buy_radar", lambda **kw: {"available": True, "mode": kw["mode"], "items": []})
    monkeypatch.setattr(arbitrage, "fetch_limit_catchup", lambda **kw: {"available": True, "groups": [], "top_picks": []})
    monkeypatch.setattr(arbitrage, "fetch_cbond_arbitrage", lambda **kw: {"available": True, "linkage": [], "double_low": [], "active": []})
    monkeypatch.setattr(web_server, "_REMOTE_AUTH_DIGEST", None)

    st1, d1 = _asgi_get("/api/arbitrage/tail-buy?mode=relaxed&exclude_kcb=1")
    st2, d2 = _asgi_get("/api/arbitrage/catchup")
    st3, d3 = _asgi_get("/api/arbitrage/cbond")
    assert st1 == 200 and d1["available"] is True and d1["mode"] == "relaxed"
    assert st2 == 200 and d2["available"] is True
    assert st3 == 200 and d3["available"] is True
