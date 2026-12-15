"""Check official releases only; checking never replaces files or stops trading."""
from datetime import datetime, timezone
import json
import platform
import re
import sys
import threading
import time

import requests

import db

VERSION = "2.1.1"
REPOSITORY = "henryorpeter/baostock-visual-screener"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
_LOCK = threading.Lock()
_last_check = 0.
_result = {}


def _version(value):
    match = re.fullmatch(r"v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})", str(value))
    if not match:
        raise ValueError("发布版本号格式不受支持")
    return tuple(map(int, match.groups()))


def _package_name():
    machine = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    system = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}.get(sys.platform)
    return f"KLineRadar-{system}-{arch}.zip" if system and arch else ""


def parse_release(release):
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("未取得有效的正式发布版本")
    tag = release.get("tag_name")
    latest = _version(tag)
    expected_page = f"{RELEASES_URL}/tag/{tag}"
    if release.get("html_url") != expected_page:
        raise ValueError("发布地址未通过官方仓库校验")
    current = _version(VERSION)
    download = ""
    assets = release.get("assets", [])
    if not isinstance(assets, list):
        raise ValueError("发布附件格式无效")
    package_name = _package_name()
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("name") != package_name or not package_name:
            continue
        expected = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{package_name}"
        if asset.get("browser_download_url") == expected and asset.get("state") == "uploaded" and type(asset.get("size")) is int and asset["size"] > 0:
            download = expected
            break
    body = release.get("body")
    if body is None:
        body = ""
    if not isinstance(body, str):
        raise ValueError("发布说明格式无效")
    return dict(status="available" if latest > current else "current" if latest == current else "ahead",
        latest_version=str(tag).removeprefix("v"), release_url=expected_page,
        download_url=download if latest > current else "", notes=body[:12000])


def status():
    return dict(_result, current_version=VERSION, releases_url=RELEASES_URL,
        auto_check=db._setting_get("software_auto_check", "1") == "1",
        package_name=_package_name(), packaged=bool(getattr(sys, "frozen", False)),
        status=_result.get("status", "unchecked"))


def save_config(enabled):
    if type(enabled) is not bool:
        raise ValueError("自动检查状态必须是布尔值")
    db._setting_set("software_auto_check", "1" if enabled else "0")
    return status()


def check():
    global _last_check, _result
    with _LOCK:
        if _result and time.monotonic() - _last_check < 60:
            return status()
        result = {}
        try:
            with requests.get(API_URL, headers={"Accept": "application/vnd.github+json", "User-Agent": "KLineRadar-update-check"},
                              timeout=(3, 8), stream=True) as response:
                if response.status_code == 404:
                    result = {"status": "unpublished"}
                elif response.status_code in (403, 429):
                    result = {"status": "error", "error": "更新服务暂时限流，请稍后再试"}
                else:
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_content(16384):
                        content.extend(chunk)
                        if len(content) > 256 * 1024:
                            raise ValueError("更新信息超过大小限制")
                    result = parse_release(json.loads(content))
        except requests.RequestException:
            result = {"status": "error", "error": "无法连接更新服务器，请检查网络后重试"}
        except (ValueError, TypeError, KeyError):
            result = {"status": "error", "error": "更新信息校验失败，请稍后重试"}
        _result = dict(result, checked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        _last_check = time.monotonic()
        return status()
