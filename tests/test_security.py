"""发布前后端安全回归：仅在本机 ASGI 内调用，不访问外部站点。"""
import asyncio
import base64
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import threading

import pytest
from starlette.requests import Request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import web_server as web


def _request(method="POST", path="/api/export", body=b"{}", headers=None, server="127.0.0.1", chunks=None, scheme="http"):
    raw_headers = [(b"host", b"localhost:8506"), (b"content-type", b"application/json")]
    if headers:
        raw_headers = [(k.encode(), v.encode()) for k, v in headers]
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": scheme,
             "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": raw_headers, "server": (server, 8506), "client": ("127.0.0.1", 1)}
    blocks = iter(chunks if chunks is not None else [body])
    done = asyncio.Event()
    async def receive():
        try:
            value = next(blocks)
            return {"type": "http.request", "body": value, "more_body": chunks is not None}
        except StopIteration:
            if chunks is not None:
                return {"type": "http.request", "body": b"", "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}
    return Request(scope, receive), done


def _call(method="GET", path="/", body=None, headers=None, server="127.0.0.1", scheme="http"):
    async def run():
        request, done = _request(method, path, json.dumps(body or {}).encode(), headers, server, scheme=scheme)
        messages = []
        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                done.set()
        await web.web_app(request.scope, request.receive, send)
        start = next(m for m in messages if m["type"] == "http.response.start")
        return start["status"], dict(start["headers"]), b"".join(m.get("body", b"") for m in messages)
    return asyncio.run(run())


def test_static_gzip_preserves_bytes_security_headers_and_conditional_requests():
    plain = [("host", "localhost:8506")]
    compressed = [*plain, ("accept-encoding", "gzip")]
    for url, filename in (("/", "index.html"), ("/static/app.js", "app.js"), ("/static/app.css", "app.css")):
        expected = (web.STATIC_DIR / filename).read_bytes()
        status, headers, body = _call(path=url, headers=compressed)
        assert status == 200 and headers[b"content-encoding"] == b"gzip"
        assert gzip.decompress(body) == expected and len(body) < len(expected) // 2
        assert b"Accept-Encoding" in headers[b"vary"] and headers[b"x-content-type-options"] == b"nosniff"
        if url == "/":
            assert headers[b"cache-control"] == b"no-cache"
        else:
            assert _call(path=url, headers=[*compressed, ("if-none-match", headers[b"etag"].decode())])[0] == 304
        status, headers, body = _call(path=url, headers=plain)
        assert status == 200 and b"content-encoding" not in headers and body == expected
    status, headers, body = _call(path="/static/app.js", headers=[*compressed, ("range", "bytes=0-99")])
    assert status == 206 and b"content-encoding" not in headers and len(body) == 100
    assert b"content-encoding" not in _call(path="/api/health", headers=compressed)[1]


def test_host_origin_and_csp_boundaries(monkeypatch):
    monkeypatch.setattr(web, "_ALLOWED_HOSTS", set())
    status, headers, _ = _call()
    assert status == 200
    csp = headers[b"content-security-policy"].decode()
    assert "script-src 'self';" in csp and "eastmoney.com" not in csp
    assert _call(headers=[("host", "attacker.example:8506")])[0] == 400
    assert _call(headers=[("host", "localhost:bad")])[0] == 400
    assert _call(headers=[("host", "@localhost:8506")])[0] == 400
    assert _call(headers=[("host", "localhost"), ("host", "localhost")])[0] == 400
    assert _call(headers=[("host", "192.168.1.8:8506")], server="192.168.1.8")[0] == 200
    monkeypatch.setattr(web, "_ALLOWED_HOSTS", web._parse_allowed_hosts("market.example, [::1]"))
    assert _call(headers=[("host", "market.example")])[0] == 200
    with pytest.raises(Exception, match="allowed-hosts"):
        web._parse_allowed_hosts("*.example")
    status, headers, _ = _call("POST", "/api/export", headers=[("host", "localhost:8506"), ("origin", "https://localhost:8506")])
    assert status == 403 and headers[b"x-content-type-options"] == b"nosniff"
    status, headers, _ = _call("GET", "/api/search", headers=[("host", "localhost:8506"), ("sec-fetch-site", "cross-site")])
    assert status == 403 and headers[b"cache-control"] == b"no-store"
    assert _call("GET", "/api/search", headers=[("host", "localhost:8506"), ("sec-fetch-site", "same-site")])[0] == 403
    assert _call("POST", "/api/export", headers=[("host", "localhost:8506"), ("sec-fetch-site", "none")])[0] == 403
    assert _call("GET", "/api/search", headers=[("host", "localhost:8506"), ("origin", "http://localhost:8506"), ("origin", "http://evil.test")])[0] == 400
    assert _call("GET", "/api/search", headers=[("host", "localhost:8506"), ("sec-fetch-site", "same-origin"), ("sec-fetch-site", "cross-site")])[0] == 400
    assert _call(headers=[("host", "localhost:0")])[0] == 400
    assert _call("POST", "/api/radar/clear", headers=[("host", "localhost:8506"), ("content-type", "text/plain")])[0] == 415
    assert _call("POST", "/api/export", headers=[("host", "localhost:8506"), ("origin", "http://localhost:8506"), ("content-type", "application/json")])[0] == 200
    st_empty, _, raw_empty = _call("POST", "/api/export", {"format": "csv", "signals": []})
    assert st_empty == 200 and raw_empty.decode("utf-8-sig").startswith("策略,代码,名称,")


def test_saved_remote_host_accepts_https_same_origin_only(monkeypatch, tmp_path):
    path = tmp_path / "allowed-hosts.txt"
    monkeypatch.setattr(web, "_ALLOWED_HOSTS_FILE", path)
    assert web._saved_allowed_hosts() == set()
    path.write_text("MARKET.example\n", encoding="utf-8")
    monkeypatch.setattr(web, "_ALLOWED_HOSTS", web._saved_allowed_hosts())
    headers = [("host", "market.example"), ("origin", "https://market.example"),
               ("sec-fetch-site", "same-origin"), ("content-type", "application/json")]
    assert _call("POST", "/api/export", {"signals": []}, headers=headers, scheme="https")[0] == 200
    assert _call("POST", "/api/export", headers=headers)[0] == 403
    headers[1] = ("origin", "https://attacker.example")
    assert _call("POST", "/api/export", headers=headers, scheme="https")[0] == 403
    assert _call(headers=[("host", "other.example")], scheme="https")[0] == 400
    for invalid in ("*", "https://market.example", "market.example:443", "market.example,*.example"):
        path.write_text(invalid, encoding="utf-8")
        with pytest.raises(Exception, match="allowed-hosts"):
            web._saved_allowed_hosts()


def test_remote_login_protects_pages_apis_and_preserves_launcher_probes(monkeypatch, tmp_path):
    path = tmp_path / "remote-auth.json"
    monkeypatch.setattr(web, "_REMOTE_AUTH_FILE", path)
    assert web._saved_remote_access() == (None, None)
    credentials = b"trader:generated-192-bit-token-for-test"
    path.write_text(json.dumps({"credential_sha256": hashlib.sha256(credentials).hexdigest()}), encoding="utf-8")
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", web._saved_remote_access()[0])
    status, headers, _ = _call()
    assert status == 303 and headers[b"location"] == b"/login" and b"www-authenticate" not in headers
    for target in ("/api/search", "/api/paper/state", "/api/access/session", "/api/radar/status", "/static/index.html"):
        status, headers, _ = _call(path=target)
        assert status == 401 and b"www-authenticate" not in headers and headers[b"cache-control"] == b"no-store"
    for target in ("/api/health", "/api/capabilities", "/login", "/static/login.js"):
        assert _call(path=target)[0] == 200
    # An expired page can still load its assets; account data stays protected.
    expired_cookie = [("host", "localhost:8506"), ("cookie", "kline_access=1700000000." + "0" * 64)]
    for method in ("GET", "HEAD"):
        for asset in ("app.css", "review-toolbox.css", "app.js", "access.js", "review-toolbox.js", "market-live.js"):
            status, asset_headers, body = _call(method, "/static/" + asset, headers=expired_cookie)
            assert status == 200 and b"application/json" not in asset_headers[b"content-type"]
            assert asset_headers[b"x-content-type-options"] == b"nosniff"
            if asset.endswith(".css"):
                assert asset_headers[b"content-type"].startswith(b"text/css")
            assert body == ((web.STATIC_DIR / asset).read_bytes() if method == "GET" else b"")
    assert _call(path="/api/access/session", headers=expired_cookie)[0] == 401
    for target in ("/static/../web_server.py", "/static/.runtime/remote-auth.json"):
        assert _call(path=target, headers=expired_cookie)[0] in (401, 404)
    assert _call("POST", "/static/app.js", headers=expired_cookie)[0] == 401
    headers = [("host", "localhost:8506"), ("authorization", "Basic " + base64.b64encode(credentials).decode())]
    assert _call(headers=headers)[0] == 200
    assert _call("POST", "/api/export", {"signals": []}, headers=headers)[0] == 200
    assert _call("POST", "/api/export", headers=headers + [("origin", "https://attacker.example")])[0] == 403
    assert _call(headers=headers + [("authorization", headers[1][1])])[0] == 400
    for invalid in ("Basic %%%", "Bearer token", "Basic " + "x" * 513, "Basic " + base64.b64encode(b"trader:wrong").decode()):
        assert _call(path="/api/search", headers=[("host", "localhost:8506"), ("authorization", invalid)])[0] == 401
    for invalid in ({}, [], {"credential_sha256": "x" * 64}):
        path.write_text(json.dumps(invalid), encoding="utf-8")
        with pytest.raises(ValueError, match="远程登录配置无效"):
            web._saved_remote_access()


def test_mobile_form_login_and_signed_cookie_boundaries(monkeypatch):
    digest = hashlib.sha256(b"trader:generated-192-bit-token-for-test").digest()
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", digest)
    monkeypatch.setattr(web, "_REMOTE_HTTPS_AUTHORITY", ("market.example", 443))
    monkeypatch.setattr(web, "_ALLOWED_HOSTS", {"market.example", "other.example"})
    now = 1800000000
    monkeypatch.setattr(web.time, "time", lambda: now)
    headers = [("host", "market.example"), ("origin", "https://market.example"),
               ("sec-fetch-site", "same-origin"), ("content-type", "application/json")]
    credentials = {"username": " trader ", "password": "\ngenerated-192-bit-token-for-test\n"}
    for wrong in ({}, {"username": 1, "password": []}, dict(credentials, password="wrong")):
        status, result_headers, _ = _call("POST", "/api/access/login", wrong, headers=headers)
        assert status == 401 and b"set-cookie" not in result_headers and b"www-authenticate" not in result_headers
    cross_site = [(k, "https://attacker.example" if k == "origin" else v) for k, v in headers]
    assert _call("POST", "/api/access/login", credentials, headers=cross_site)[0] == 403
    status, result_headers, raw = _call("POST", "/api/access/login", credentials, headers=headers)
    assert status == 200 and json.loads(raw) == {"ok": True}
    cookie_header = result_headers[b"set-cookie"].decode()
    assert all(flag in cookie_header for flag in ("HttpOnly", "SameSite=strict", "Secure", "Max-Age=43200", "Path=/"))
    assert "Domain=" not in cookie_header and "generated" not in cookie_header
    cookie = cookie_header.split(";", 1)[0]
    authenticated = headers + [("cookie", cookie)]
    assert _call(path="/api/access/session", headers=authenticated)[0] == 200
    assert _call("POST", "/api/export", {"signals": []}, headers=authenticated)[0] == 200
    assert _call("POST", "/api/export", headers=cross_site + [("cookie", cookie)])[0] == 403
    for host in ("other.example", "market.example:444"):
        assert _call(path="/api/access/session", headers=[("host", host), ("cookie", cookie)], scheme="https")[0] == 401
    for invalid in ("kline_access=bad", cookie[:-1] + ("0" if cookie[-1] != "0" else "1"), "kline_access=" + "x" * 10000):
        assert _call(path="/api/access/session", headers=[("host", "market.example"), ("cookie", invalid)])[0] == 401
    now += web._REMOTE_SESSION_SECONDS
    assert _call(path="/api/access/session", headers=authenticated)[0] == 401
    now -= web._REMOTE_SESSION_SECONDS
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", hashlib.sha256(b"rotated").digest())
    assert _call(path="/api/access/session", headers=authenticated)[0] == 401


def test_local_form_login_and_disabled_login(monkeypatch):
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", None)
    assert _call(path="/login")[0] == 303
    assert _call("POST", "/api/access/login")[0] == 404
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", hashlib.sha256(b"trader:generated-token").digest())
    status, headers, _ = _call("POST", "/api/access/login", {"username": "trader", "password": "generated-token"})
    assert status == 200 and b"Secure" not in headers[b"set-cookie"]
    cookie = headers[b"set-cookie"].decode().split(";", 1)[0]
    assert _call(path="/api/access/session", headers=[("host", "localhost:8506"), ("cookie", cookie)])[0] == 200
    assert _call("POST", "/api/access/login", {"password": "x" * 5000})[0] == 413


def test_https_tunnel_origin_is_limited_to_configured_authority_on_loopback(monkeypatch, tmp_path):
    path = tmp_path / "remote-auth.json"
    monkeypatch.setattr(web, "_REMOTE_AUTH_FILE", path)
    credentials = b"trader:generated-192-bit-token-for-test"
    config = {"credential_sha256": hashlib.sha256(credentials).hexdigest(), "public_origin": "https://market.example"}
    path.write_text(json.dumps(config), encoding="utf-8")
    digest, authority = web._saved_remote_access()
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", digest)
    monkeypatch.setattr(web, "_REMOTE_HTTPS_AUTHORITY", authority)
    monkeypatch.setattr(web, "_ALLOWED_HOSTS", {"market.example", "other.example"})
    headers = [("host", "market.example"), ("origin", "https://market.example"),
               ("authorization", "Basic " + base64.b64encode(credentials).decode()), ("sec-fetch-site", "same-origin")]
    assert _call("POST", "/api/export", {"signals": []}, headers=headers)[0] == 200
    assert _call("POST", "/api/export", headers=headers, server="192.168.1.8")[0] == 403
    headers[0] = ("host", "market.example:80")
    assert _call("POST", "/api/export", headers=headers)[0] == 403
    headers[0], headers[1] = ("host", "other.example"), ("origin", "https://other.example")
    assert _call("POST", "/api/export", headers=headers)[0] == 403
    headers[0], headers[1] = ("host", "market.example"), ("origin", "https://attacker.example")
    assert _call("POST", "/api/export", headers=headers)[0] == 403
    for invalid in ("http://market.example", "https://market.example/", "https://user@market.example", "https://*.example", "https://market.example:0", 123):
        config["public_origin"] = invalid
        path.write_text(json.dumps(config), encoding="utf-8")
        with pytest.raises(ValueError, match="远程访问地址必须"):
            web._saved_remote_access()


def test_chunked_body_limit_stops_reading_and_rejects_invalid_numbers():
    async def run():
        request, _ = _request(chunks=[b"{", b"x" * 16, b"must not be consumed"])
        _, error = await web._read_json_dict(request, max_bytes=8)
        assert error[1] == 413
        assert (await request.receive())["body"] == b"must not be consumed"
        for body in (b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}', b"[1,2]"):
            request, _ = _request(body=body)
            assert (await web._read_json_dict(request))[1][1] == 400
        request, _ = _request(headers=[("host", "localhost"), ("content-type", "text/plain")])
        assert (await web._read_json_dict(request))[1][1] == 415
        request, _ = _request(headers=[("host", "localhost"), ("content-length", "-1")])
        assert (await web._read_json_dict(request))[1][1] == 400
    asyncio.run(run())


def test_strict_dates_booleans_numbers_and_csv_export():
    assert not web._valid_date_str("0001-01-01") and not web._valid_date_str("2026-12-08junk")
    assert not web._valid_code("sh.٦٠٠٥١٩")
    for value in (True, 1.5, float("inf")):
        assert web._parse_bounded_int(value, 1, 1, 10, "days")[1]
    for endpoint, payload in (("/api/sync/config", {"enabled": "false"}), ("/api/radar/config", {"enabled": "false"})):
        assert _call("POST", endpoint, payload)[0] == 400
    status, _, content = _call("POST", "/api/export", {"signals": [{"name": "  =1+1", "reason": "\n@SUM(1)", "close": "=1+1", "pctChg": "NaN"}]})
    assert status == 200
    row = next(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    assert row["名称"].startswith("'") and row["信号说明"].startswith("'")
    assert row["收盘"] == "" and row["涨跌幅%"] == ""


def test_health_has_no_user_state_and_historical_diagnosis_avoids_future_data(monkeypatch):
    monkeypatch.setattr(web.db, "cache_status", lambda: (_ for _ in ()).throw(AssertionError("health reads database")))
    status, _, content = _call("GET", "/api/health")
    assert status == 200 and json.loads(content) == {"app": "KLineRadar", "status": "ok"}
    monkeypatch.setattr(web, "_cache_analysis_get", lambda *args: ("测试股票", {"date": "2020-01-03", "close": 10}, {}))
    monkeypatch.setattr(web.sync, "fetch_stock_fundamentals", lambda *args: (_ for _ in ()).throw(AssertionError("historical diagnosis fetched current fundamentals")))
    monkeypatch.setattr(web.sync, "fetch_stock_profile", lambda *args: {})
    async def run():
        request, _ = _request(method="GET", path="/api/diagnosis/sh.600519")
        request.scope["path_params"] = {"code": "sh.600519"}
        request.scope["query_string"] = b"end=2020-01-03"
        response = await web.api_diagnosis(request)
        payload = json.loads(response.body)
        assert payload["scores"]["fundamental"] is None
        assert payload["fundamentals"]["valuation"] is None and payload["fundamentals"]["financial"] is None
        assert payload["fundamental_status"] == "historical_unavailable" and payload["as_of"] == "2020-01-03"
        assert "未提供当时" in payload["points"]["fundamental"][0]
    asyncio.run(run())


def test_cancelled_screen_keeps_slot_until_worker_finishes(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    started, release = threading.Event(), threading.Event()
    def work(body):
        started.set()
        assert release.wait(5)
        return {"ok": True}, None
    monkeypatch.setattr(web, "_SCREEN_SEM", slots)
    monkeypatch.setattr(web, "_run_screen_core", work)
    async def run():
        request, _ = _request(path="/api/screen")
        task = asyncio.create_task(web.api_screen(request))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not slots.acquire(blocking=False)
        release.set()
        assert await asyncio.to_thread(slots.acquire, True, 3)
        slots.release()
    try:
        asyncio.run(run())
    finally:
        release.set()


def test_stream_final_result_survives_progress_burst(monkeypatch):
    def work(body, emit):
        for n in range(500):
            emit({"type": "progress", "pct": n % 100})
        return {"signals": [], "done": True}, None
    monkeypatch.setattr(web, "_SCREEN_SEM", threading.BoundedSemaphore(1))
    monkeypatch.setattr(web, "_run_screen_core", work)
    async def run():
        request, _ = _request(path="/api/screen/stream")
        response = await web.api_screen_stream(request)
        events = [json.loads(line) async for line in response.body_iterator]
        assert events[-1] == {"type": "result", "data": {"signals": [], "done": True}}
    asyncio.run(asyncio.wait_for(run(), timeout=5))


@pytest.mark.parametrize("path,handler", [("/api/paper/picks", web.api_paper_picks),
                                          ("/api/paper/backtest", web.api_paper_backtest)])
def test_cancelled_paper_task_keeps_slot_until_worker_finishes(monkeypatch, path, handler):
    slots = threading.BoundedSemaphore(1)
    started, release = threading.Event(), threading.Event()
    def work(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return {"items": []}
    monkeypatch.setattr(web, "_SCREEN_SEM", slots)
    monkeypatch.setattr(web, "_PAPER_BACKTEST_JOB", None, raising=False)
    monkeypatch.setattr(web.paper_trader, "get_config", lambda: dict(web.paper_trader.DEFAULT_CONFIG))
    monkeypatch.setattr(web.paper_trader, "run_backtest", work)
    class Manager:
        refresh_picks = staticmethod(work)
    monkeypatch.setattr(web.paper_trader, "get_manager", lambda: Manager())
    async def run():
        request, _ = _request(path=path)
        task = asyncio.create_task(handler(request))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not slots.acquire(blocking=False)
        release.set()
        assert await asyncio.to_thread(slots.acquire, True, 3)
        slots.release()
    try:
        asyncio.run(run())
    finally:
        release.set()


def test_backtest_waits_for_capacity_and_reuses_work_after_disconnect(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    assert slots.acquire(blocking=False)  # A scan already occupies the available capacity.
    started, release = threading.Event(), threading.Event()
    cfg = {"min_score": 55}
    calls = []

    def work(days, config):
        calls.append((days, config))
        started.set()
        assert release.wait(5)
        return {"metrics": {"days": days}}

    monkeypatch.setattr(web, "_SCREEN_SEM", slots)
    monkeypatch.setattr(web, "_PAPER_BACKTEST_JOB", None, raising=False)
    monkeypatch.setattr(web.paper_trader, "get_config", lambda: dict(cfg))
    monkeypatch.setattr(web.paper_trader, "run_backtest", work)

    async def request(days=60):
        req, _ = _request(path="/api/paper/backtest", body=json.dumps({"days": days}).encode())
        return await web.api_paper_backtest(req)

    async def run():
        first = asyncio.create_task(request())
        await asyncio.sleep(.05)
        assert not first.done(), "A busy scan must queue the replay instead of returning 429"
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        retries = [asyncio.create_task(request()) for _ in range(2)]
        await asyncio.sleep(.05)
        other_days = await request(90)
        assert other_days.status_code == 429
        assert "历史回放" in json.loads(other_days.body)["error"]
        cfg["min_score"] = 80
        other_config = await request()
        assert other_config.status_code == 429, "Changed settings must not receive an old job's result"
        slots.release()
        assert await asyncio.to_thread(started.wait, 3)
        assert not slots.acquire(blocking=False), "The existing concurrency limit must remain in force"
        assert calls == [(60, {"min_score": 55})], "Queued work must keep its submitted settings"
        release.set()
        results = await asyncio.gather(*retries)
        assert all(r.status_code == 200 and json.loads(r.body)["metrics"]["days"] == 60 for r in results)
        assert len(calls) == 1, "Retrying after a disconnect must not start duplicate calculations"
        assert slots.acquire(blocking=False)
        slots.release()

    try:
        asyncio.run(asyncio.wait_for(run(), 5))
    finally:
        release.set()


def test_failed_backtest_releases_capacity_and_allows_retry(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(web, "_SCREEN_SEM", slots)
    monkeypatch.setattr(web, "_PAPER_BACKTEST_JOB", None, raising=False)
    monkeypatch.setattr(web.paper_trader, "get_config", lambda: {})

    def fail(*args):
        raise ValueError("历史数据不完整")

    monkeypatch.setattr(web.paper_trader, "run_backtest", fail)

    async def run():
        req, _ = _request(path="/api/paper/backtest")
        response = await web.api_paper_backtest(req)
        assert response.status_code == 400 and json.loads(response.body)["error"] == "历史数据不完整"
        assert slots.acquire(blocking=False)
        slots.release()
        monkeypatch.setattr(web.paper_trader, "run_backtest", lambda *a: {"metrics": {"days": 60}})
        req, _ = _request(path="/api/paper/backtest")
        assert (await web.api_paper_backtest(req)).status_code == 200

    asyncio.run(run())


def test_web_only_page_has_no_desktop_assets_or_installer_routes():
    status, _, content = _call("GET", "/")
    assert status == 200
    assert b"desktop.js" not in content and b"desktop.css" not in content
    assert b"softwareUpdateTitle" not in content
    assert "设置".encode() in content and b"autoSyncTime" in content
    for path in ("/api/update/status", "/api/update/install", "/static/desktop.js", "/static/desktop.css"):
        assert _call("GET", path)[0] == 404, path


def test_audit_security_and_validation_regressions(monkeypatch):
    # Logout revokes existing cookie via epoch bump.
    digest = hashlib.sha256(b"trader:generated-192-bit-token-for-test").digest()
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", digest)
    st, hdrs, _ = _call("POST", "/api/access/login", {"username": "trader", "password": "generated-192-bit-token-for-test"})
    assert st == 200
    cookie = hdrs[b"set-cookie"].decode().split(";", 1)[0]
    auth_hdrs = [("host", "localhost:8506"), ("cookie", cookie), ("content-type", "application/json")]
    assert _call("GET", "/api/access/session", headers=auth_hdrs)[0] == 200
    assert _call("POST", "/api/access/logout", headers=auth_hdrs)[0] == 200
    assert _call("GET", "/api/access/session", headers=auth_hdrs)[0] == 401

    # Duplicate Content-Type rejected; forwarded /api/capabilities requires auth.
    assert _call("POST", "/api/radar/clear", headers=[("host", "localhost:8506"), ("content-type", "text/plain"), ("content-type", "application/json")])[0] == 400
    assert _call("GET", "/api/capabilities", headers=[("host", "localhost:8506"), ("x-forwarded-for", "1.2.3.4")])[0] == 401

    # Rate limiter prunes expired entries before eviction and keeps active blocked IP.
    monkeypatch.setattr(web, "_LOGIN_FAILS", {})
    for i in range(260):
        web._record_login_failure(f"10.0.0.{i}")
    assert len(web._LOGIN_FAILS) == 256 and "10.0.0.259" in web._LOGIN_FAILS

    # Position adjust rejects 1e400 (inf), bool price and fractional shares with 400 (not 500).
    monkeypatch.setattr(web, "_REMOTE_AUTH_DIGEST", None)
    assert _call("POST", "/api/paper/position/adjust", {"code": "sh.600519", "price": True, "shares": 100})[0] == 400
    assert _call("POST", "/api/paper/position/adjust", {"code": "sh.600519", "price": 10.0, "shares": 100.9})[0] == 400
    req, _ = _request("POST", "/api/paper/position/adjust", b'{"code":"sh.600519","price":10,"shares":1e400}')
    res = asyncio.run(web.api_paper_adjust_position(req))
    assert res.status_code == 400

    # Notify test rejects invalid serverchan token and unknown channel.
    assert _call("POST", "/api/paper/notify/test", {"notify_channel": "bad"})[0] == 400
    assert _call("POST", "/api/paper/notify/test", {"notify_channel": "serverchan", "notify_token": "bad/path?x=1"})[0] == 400
