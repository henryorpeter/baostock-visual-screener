"""Tests for high-performance public news fallback (multi-tier routing, cooldown circuit breaker, single-flight dedup, and /api/news fallback)."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

import hithink
import sync
import web_server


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


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_flash_fallback_tiers_cooldown_and_singleflight(monkeypatch):
    sync._news_fb_reset_state()
    calls = []
    gate = threading.Event()

    class _Sess:
        def get(self, url, params=None, headers=None, timeout=3.0):
            calls.append(url)
            if "10jqka.com.cn" in url:
                raise OSError("ths timeout")
            if "eastmoney.com" in url:
                gate.wait(timeout=1.0)
                return _FakeResp({
                    "data": {
                        "fastNewsList": [{
                            "code": "202612280001", "title": "央行公开市场净投放",
                            "summary": "央行今日开展逆回购操作。", "showTime": "2026-12-28 11:40:00",
                            "titleColor": 3, "url": "https://finance.eastmoney.com/a/202612280001.html",
                        }],
                    }
                })
            raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(sync, "_http_session", lambda: _Sess())

    # Single-flight: 4 concurrent callers trigger only 1 THS failure + 1 EastMoney fetch
    def _release():
        time.sleep(0.05)
        gate.set()

    t = threading.Thread(target=_release)
    t.start()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: sync.fetch_news_flash_fallback(tag_id=21103, force=True), range(4)))
    t.join()

    assert all(r["available"] and r["fallback"] for r in results)
    assert results[0]["source"] == "东方财富7×24 · 兜底"
    assert results[0]["items"][0]["important"] is True
    assert results[0]["items"][0]["title"] == "央行公开市场净投放"
    assert len(calls) == 2  # 1 failed THS + 1 successful EM across all 4 concurrent callers

    # Next call within TTL hits cache with 0 network calls
    cached = sync.fetch_news_flash_fallback(tag_id=21103, force=False)
    assert cached["items"][0]["id"] == "202612280001"
    assert len(calls) == 2

    # Expire cache manually: THS is still cooled down so EM is hit directly (0 wasted wait on THS)
    with sync._NEWS_FB_LOCK:
        sync._NEWS_FB_CACHE.clear()
    res2 = sync.fetch_news_flash_fallback(tag_id=21103, force=True)
    assert res2["available"] and len(calls) == 3 and "eastmoney.com" in calls[-1]
    sync._news_fb_reset_state()


def test_api_news_flash_and_stock_auto_fallback_when_hithink_unavailable(monkeypatch):
    sync._news_fb_reset_state()
    monkeypatch.setattr(hithink, "fetch_news_flash", lambda **kw: {"available": False, "reason": "当日额度已用尽", "items": []})
    monkeypatch.setattr(hithink, "fetch_stock_news_bundle", lambda *a, **kw: {"available": False, "reason": "当日额度已用尽", "news": [], "notices": []})

    class _Sess:
        def get(self, url, params=None, headers=None, timeout=3.0):
            if "10jqka.com.cn" in url:
                return _FakeResp({
                    "data": {
                        "list": [{
                            "id": "9001", "seq": "683322999", "title": "贵州茅台发布公告",
                            "digest": "贵州茅台公告，中期分红实施。", "ctime": 1798429256,
                            "url": "https://news.10jqka.com.cn/20261228/c683322999.shtml",
                            "tags": [{"id": "21103", "name": "A股"}],
                            "stock": [{"name": "贵州茅台", "stockCode": "600519"}],
                            "import": "2",
                        }],
                    }
                })
            if "np-anotice-stock.eastmoney.com" in url:
                return _FakeResp({
                    "data": {
                        "list": [{
                            "art_code": "AN202612111832628858",
                            "title": "贵州茅台2026年中期权益分派实施公告",
                            "notice_date": "2026-12-12 00:00:00",
                        }],
                    }
                })
            raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(sync, "_http_session", lambda: _Sess())

    st_f, pf = _asgi_get("/api/news/flash", "tag_id=21103&seq=0")
    assert st_f == 200 and pf["available"] is True and pf["fallback"] is True
    assert pf["source"] == "同花顺公开快讯 · 兜底"
    assert pf["items"][0]["important"] is True
    assert pf["items"][0]["mentions"] == [{"symbol": "600519", "name": "贵州茅台"}]

    # Stock news fallback reuses cached flash mentions (0 extra call) + fetches EastMoney notices
    st_s, ps = _asgi_get("/api/news/stock", "code=sh.600519")
    assert st_s == 200 and ps["available"] is True and ps["fallback"] is True
    assert len(ps["notices"]) == 1 and "权益分派" in ps["notices"][0]["title"]
    assert ps["notices"][0]["url"] == "https://data.eastmoney.com/notices/detail/600519/AN202612111832628858.html"
    assert len(ps["news"]) == 1 and ps["news"][0]["title"] == "贵州茅台发布公告"
    sync._news_fb_reset_state()