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
