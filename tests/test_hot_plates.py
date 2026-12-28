"""Tests for THS hot concept/industry plate fetching and /api/hot integration."""

import asyncio
import json

import sync
import web_server


PLATE_FETCHER = sync._fetch_ths_hot_plates


def _asgi_get(path, query_string=""):
    sent = {"done": False}
    out = {"status": 0, "body": bytearray()}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"].extend(msg.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "http", "path": path,
        "raw_path": path.encode("ascii"), "query_string": query_string.encode("utf-8"),
        "headers": [(b"host", b"127.0.0.1:8506")], "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8506),
    }
    asyncio.run(web_server.web_app(scope, receive, send))
    return out["status"], json.loads(out["body"].decode("utf-8"))


def test_fetch_ths_hot_plates_parses_concept_and_industry(monkeypatch):
    sample = {
        "data": {
            "plate_list": [
                {
                    "order": 1, "code": "885459", "name": "网络安全",
                    "rise_and_fall": 1.2345, "rate": "407559.5", "hot_rank_chg": 3,
                    "hot_tag": "连续21天上榜", "tag": "2家涨停",
                    "etf_name": "云计算ETF", "etf_product_id": "516510", "etf_rise_and_fall": 0.52,
                },
                {
                    "order": 2, "code": "881281", "name": "电池",
                    "rise_and_fall": 2.6134, "rate": "607022.5", "hot_rank_chg": -1,
                    "hot_tag": "连续13天上榜", "tag": "5家涨停",
                    "etf_name": "电池ETF", "etf_product_id": "159755", "etf_rise_and_fall": 2.11,
                },
            ]
        }
    }

    class _FakeResp:
        def raise_for_status(self): pass
        def json(self): return sample

    class _FakeSess:
        def get(self, url, **kwargs): return _FakeResp()

    monkeypatch.setattr(sync, "_http_session", lambda: _FakeSess())
    rows = PLATE_FETCHER("concept", limit=20)
    assert len(rows) == 2
    assert rows[0]["name"] == "网络安全" and rows[0]["rank"] == 1 and rows[0]["rank_chg"] == 3
    assert rows[0]["pctChg"] == 1.23 and rows[0]["hot_val"] == "40.8万"
    assert rows[0]["etf_code"] == "sh.516510" and rows[1]["etf_code"] == "sz.159755"
    assert PLATE_FETCHER("invalid") == []


def test_api_hot_exposes_plate_concept_and_industry(monkeypatch):
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda force=False: {
        "updated_at": "10:38:00", "trade_date": "2026-12-28", "available": True, "stale": False,
        "ths": [], "em": [], "dual": [],
        "plate_concept": [{"rank": 1, "code": "885459", "name": "网络安全", "pctChg": 1.2, "hot_val": "40.8万", "hot_stocks": []}],
        "plate_industry": [{"rank": 1, "code": "881281", "name": "电池", "pctChg": 2.6, "hot_val": "60.7万", "hot_stocks": []}],
        "sources": {"ths_ok": True, "em_ok": True}, "source_errors": {},
    })
    st, data = _asgi_get("/api/hot")
    assert st == 200
    assert data["plate_concept"][0]["name"] == "网络安全"
    assert data["plate_industry"][0]["name"] == "电池"


def test_fetch_hot_plate_stocks_ths_primary_and_sort_cache(monkeypatch):
    with sync._PLATE_STOCKS_LOCK:
        sync._PLATE_STOCKS_CACHE.clear()
    sync._news_fb_reset_state()
    calls = []
    payload = (
        'quotebridge_v2_blockrank_885459_199112_d100({'
        '"block":{"10":"4894.76","199112":"-0.438","name":"网络安全","subcodeCount":195},'
        '"items":['
        '{"5":"002212","55":"天融信","10":"9.32","199112":"10.035","1968584":"21.62","19":"2333845300","3475914":"10875034400","223":"300000000","224":"100000000","225":"50000000","226":"50000000"},'
        '{"5":"688152","55":"麒麟信安","10":"37.69","199112":"14.281","1968584":"11.77","19":"443946630","3475914":"3840538500","223":"70000000","224":"40000000","225":"40000000","226":"30000000"}'
        ']})'
    )

    class _Resp:
        status_code = 200
        text = payload

    class _Sess:
        def get(self, url, **kw):
            calls.append(url)
            return _Resp()

    monkeypatch.setattr(sync, "_http_session", lambda: _Sess())
    res_pct = sync.fetch_hot_plate_stocks("885459", name="网络安全", plate_type="concept", sort_by="pct", force=True)
    assert res_pct["available"] is True and res_pct["source"] == "同花顺板块"
    assert res_pct["total_count"] == 195 and res_pct["limit_up_count"] == 1
    assert res_pct["items"][0]["name"] == "麒麟信安" and res_pct["items"][1]["is_limit_up"] is True
    assert len(calls) == 1

    # Re-sorting hits memory cache with 0 extra HTTP requests
    res_amt = sync.fetch_hot_plate_stocks("885459", name="网络安全", plate_type="concept", sort_by="amount", force=False)
    assert res_amt["items"][0]["name"] == "天融信" and len(calls) == 1


def test_api_hot_plate_falls_back_to_eastmoney_on_ths_403(monkeypatch):
    with sync._PLATE_STOCKS_LOCK:
        sync._PLATE_STOCKS_CACHE.clear()
    sync._news_fb_reset_state()
    sync._EM_BOARD_DICT.update(ts=0.0, map={})

    class _Resp403:
        status_code = 403
        text = "forbidden"

    class _Sess:
        def get(self, url, **kw):
            return _Resp403()

    monkeypatch.setattr(sync, "_http_session", lambda: _Sess())

    def _fake_https(url, params, ref, **kw):
        fs = params.get("fs", "")
        if fs.startswith("m:90+t:2"):
            return {"data": {"diff": [{"f12": "BK0477", "f14": "酿酒行业"}]}}
        if fs.startswith("m:90+t:3"):
            return {"data": {"diff": []}}
        if fs.startswith("b:BK0477"):
            return {"data": {"total": 35, "diff": [{"f12": "600519", "f14": "贵州茅台", "f2": 1520.0, "f3": 2.35, "f6": 5200000000.0, "f8": 0.45, "f62": 320000000.0, "f21": 1900000000000.0}]}}
        return {}

    monkeypatch.setattr(sync, "_https_json", _fake_https)
    st, data = _asgi_get("/api/hot/plate", "code=881273&name=%E7%99%BD%E9%85%92&type=industry&sort=pct")
    assert st == 200 and data["available"] is True and data["source"] == "东方财富板块 · 兜底"
    assert data["total_count"] == 35 and data["items"][0]["code"] == "sh.600519"
    st_bad, _ = _asgi_get("/api/hot/plate", "code=bad")
    assert st_bad == 400
