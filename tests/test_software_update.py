"""Release validation and settings without contacting GitHub or touching trading data."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest
import requests
from starlette.requests import Request

import db
import software_update as updates
import web_server as web


@pytest.fixture(autouse=True)
def isolated_update_state(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "settings.sqlite3")
    monkeypatch.setattr(updates, "_result", {})
    # A runner may have less than 60 seconds of uptime; zero is not an expired cache.
    monkeypatch.setattr(updates, "time", SimpleNamespace(monotonic=lambda: 10.))
    monkeypatch.setattr(updates, "_last_check", float("-inf"))
    monkeypatch.setattr(updates, "_install", {"state": "idle", "progress": 0, "message": "", "error": ""})


def release(tag="v2.2.0", **changes):
    return dict(tag_name=tag, html_url=updates.RELEASES_URL + "/tag/" + tag,
                draft=False, prerelease=False, assets=[], body="Release notes", **changes)


@pytest.mark.parametrize("tag,status", [("v2.2.0", "available"), ("v" + updates.VERSION, "current"), ("v2.1.0", "ahead")])
def test_version_comparison_is_numeric_and_does_not_offer_downgrades(tag, status):
    result = updates.parse_release(release(tag))
    assert result["status"] == status
    assert result["download_url"] == ""
    assert updates._version("v2.10.0") > updates._version("v2.9.9")


@pytest.mark.parametrize("change", [
    {"tag_name": "latest"}, {"draft": True}, {"prerelease": True},
    {"html_url": "https://evil.example/release"}, {"assets": None}, {"body": {}},
])
def test_untrusted_or_malformed_release_is_rejected(change):
    value = release()
    value.update(change)
    with pytest.raises(ValueError):
        updates.parse_release(value)


def test_only_matching_official_platform_package_is_downloadable(monkeypatch):
    monkeypatch.setattr(updates, "_package_name", lambda: "KLineRadar-Windows-x64.zip")
    value = release()
    asset = dict(name=updates._package_name(), state="uploaded", size=100,
        browser_download_url=f"https://github.com/{updates.REPOSITORY}/releases/download/v2.2.0/{updates._package_name()}")
    value["assets"] = [asset]
    assert updates.parse_release(value)["download_url"] == asset["browser_download_url"]
    asset["browser_download_url"] = "https://evil.example/installer.zip"
    assert updates.parse_release(value)["download_url"] == ""
    asset["size"] = True
    assert updates.parse_release(value)["download_url"] == ""


def response(code, value):
    class Response:
        status_code = code
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self):
            if code >= 400: raise requests.HTTPError("upstream error")
        def iter_content(self, size): yield json.dumps(value).encode()
    return Response()


def test_parallel_checks_are_cached_and_saved_switch_is_respected(monkeypatch):
    calls = []
    def get(url, **kwargs):
        calls.append(url)
        assert kwargs["timeout"] == (3, 8)
        return response(200, release())
    monkeypatch.setattr(updates.requests, "get", get)
    assert updates.save_config(False)["auto_check"] is False
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: updates.check(), range(4)))
    assert len(calls) == 1
    assert all(r["status"] == "available" and r["auto_check"] is False for r in results)


@pytest.mark.parametrize("code,status", [(404, "unpublished"), (403, "error"), (429, "error"), (500, "error")])
def test_network_failures_never_claim_up_to_date(monkeypatch, code, status):
    monkeypatch.setattr(updates.requests, "get", lambda *a, **kw: response(code, {}))
    assert updates.check()["status"] == status


def test_timeout_and_oversized_response_do_not_leave_stale_download(monkeypatch):
    monkeypatch.setattr(updates, "_result", {"status": "available", "download_url": "old"})
    def timeout(*a, **k): raise requests.Timeout()
    monkeypatch.setattr(updates.requests, "get", timeout)
    result = updates.check()
    assert result["status"] == "error" and not result.get("download_url")
    monkeypatch.setattr(updates, "_last_check", float("-inf"))
    monkeypatch.setattr(updates.requests, "get", lambda *a, **kw: response(200, "x" * 270000))
    assert updates.check()["status"] == "error"


@pytest.mark.parametrize("enabled,expected", [(True, 200), (False, 200), (1, 400), ("true", 400), (None, 400)])
def test_config_endpoint_rejects_non_boolean_values(enabled, expected):
    async def run():
        async def receive():
            return {"type": "http.request", "body": json.dumps({"auto_check": enabled}).encode(), "more_body": False}
        request = Request({"type": "http", "headers": [(b"content-type", b"application/json")]}, receive)
        result = await web.api_update_config(request)
        assert result.status_code == expected
        if expected == 200: assert json.loads(result.body)["auto_check"] is enabled
    asyncio.run(run())


def test_parse_release_captures_official_checksum_and_rejects_untrusted(monkeypatch):
    monkeypatch.setattr(updates, "_package_name", lambda: "KLineRadar-Windows-x64.zip")
    base = f"https://github.com/{updates.REPOSITORY}/releases/download/v2.2.0"
    value = release()
    value["assets"] = [
        dict(name="KLineRadar-Windows-x64.zip", state="uploaded", size=100, browser_download_url=f"{base}/KLineRadar-Windows-x64.zip"),
        dict(name="SHA256SUMS.txt", state="uploaded", size=94, browser_download_url=f"{base}/SHA256SUMS.txt"),
    ]
    parsed = updates.parse_release(value)
    assert parsed["checksum_url"] == f"{base}/SHA256SUMS.txt"
    value["assets"][1]["browser_download_url"] = "https://evil.example/SHA256SUMS.txt"
    assert updates.parse_release(value)["checksum_url"] == ""


def test_safe_extract_rejects_path_traversal(tmp_path):
    import zipfile
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    with pytest.raises(ValueError, match="路径"):
        updates._safe_extract_zip(bad_zip, tmp_path / "out")


def test_start_install_requires_packaged_windows_and_verified_checksum(monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "_can_self_update", lambda: False)
    with pytest.raises(ValueError, match="Windows 桌面版"):
        updates.start_install()

    monkeypatch.setattr(updates, "_can_self_update", lambda: True)
    monkeypatch.setattr(updates, "_result", {
        "status": "available",
        "latest_version": "2.2.0",
        "download_url": f"https://github.com/{updates.REPOSITORY}/releases/download/v2.2.0/KLineRadar-Windows-x64.zip",
        "checksum_url": "",
    })
    with pytest.raises(ValueError, match="SHA256"):
        updates.start_install()

    # Worker aborts on SHA-256 mismatch without spawning updater or touching app_dir
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    fake_exe = app_dir / "KLineRadar.exe"
    fake_exe.write_bytes(b"original")
    monkeypatch.setattr(updates, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(updates.sys, "executable", str(fake_exe))
    class FakeResp:
        def __init__(self, data, text=""):
            self._data = data
            self.text = text
            self.headers = {"Content-Length": str(len(data))}
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def raise_for_status(self): pass
        def iter_content(self, size): yield self._data
    def fake_get(url, **kw):
        if url.endswith("SHA256SUMS.txt"):
            return FakeResp(b"", "0" * 64 + "  KLineRadar-Windows-x64.zip\n")
        return FakeResp(b"corrupted-zip")
    monkeypatch.setattr(updates.requests, "get", fake_get)
    updates._install_worker(
        "2.2.0",
        f"https://github.com/{updates.REPOSITORY}/releases/download/v2.2.0/KLineRadar-Windows-x64.zip",
        f"https://github.com/{updates.REPOSITORY}/releases/download/v2.2.0/SHA256SUMS.txt",
        "KLineRadar-Windows-x64.zip",
    )
    assert updates.status()["install"]["state"] == "error"
    assert "SHA-256" in updates.status()["install"]["error"]
    assert fake_exe.read_bytes() == b"original"
