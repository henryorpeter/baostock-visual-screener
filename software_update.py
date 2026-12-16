"""Check official releases and apply verified in-place updates for packaged Windows builds."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile

import requests

from app_paths import DATA_DIR
import db

VERSION = "2.1.4"
REPOSITORY = "henryorpeter/baostock-visual-screener"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
_MAX_PACKAGE_BYTES = 250 * 1024 * 1024
_LOCK = threading.Lock()
_INSTALL_LOCK = threading.Lock()
_last_check = 0.
_result = {}
_install = {"state": "idle", "progress": 0, "message": "", "error": ""}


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
    checksum = ""
    assets = release.get("assets", [])
    if not isinstance(assets, list):
        raise ValueError("发布附件格式无效")
    package_name = _package_name()
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if name == package_name and package_name:
            expected = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{package_name}"
            if asset.get("browser_download_url") == expected and asset.get("state") == "uploaded" and type(asset.get("size")) is int and asset["size"] > 0:
                download = expected
        elif name == "SHA256SUMS.txt":
            expected = f"https://github.com/{REPOSITORY}/releases/download/{tag}/SHA256SUMS.txt"
            if asset.get("browser_download_url") == expected and asset.get("state") == "uploaded" and type(asset.get("size")) is int and 0 < asset["size"] <= 65536:
                checksum = expected
    body = release.get("body")
    if body is None:
        body = ""
    if not isinstance(body, str):
        raise ValueError("发布说明格式无效")
    return dict(status="available" if latest > current else "current" if latest == current else "ahead",
        latest_version=str(tag).removeprefix("v"), release_url=expected_page,
        download_url=download if latest > current else "",
        checksum_url=checksum if latest > current else "",
        notes=body[:12000])


def _can_self_update():
    return bool(getattr(sys, "frozen", False) and sys.platform == "win32")


def _set_install(**fields):
    with _INSTALL_LOCK:
        _install.update(fields)


def status():
    with _INSTALL_LOCK:
        install_state = dict(_install)
    return dict(_result, current_version=VERSION, releases_url=RELEASES_URL,
        auto_check=db._setting_get("software_auto_check", "1") == "1",
        package_name=_package_name(), packaged=bool(getattr(sys, "frozen", False)),
        can_self_update=_can_self_update(), install=install_state,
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


def _expected_sha256(checksum_text, package_name):
    for line in str(checksum_text or "").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1].lstrip("*") == package_name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise ValueError("未在 SHA256SUMS.txt 中找到匹配的安装包校验值")


def _safe_extract_zip(zip_path, dest_dir):
    root = Path(dest_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError("安装包包含不受支持的符号链接")
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts or (rel.drive):
                raise ValueError("安装包路径校验失败")
            target = (root / rel).resolve()
            if target != root and root not in target.parents:
                raise ValueError("安装包路径越界")
        zf.extractall(root)


def _ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _write_windows_updater_script(script_path, stage_app, app_dir, stage_root):
    script = f"""$ErrorActionPreference = 'SilentlyContinue'
$AppDir = {_ps_quote(app_dir)}
$StageDir = {_ps_quote(stage_app)}
$StageRoot = {_ps_quote(stage_root)}
$ExePath = Join-Path $AppDir 'KLineRadar.exe'
$Prefix = $AppDir.TrimEnd('\\') + '\\'

Start-Sleep -Milliseconds 1200
for ($i = 0; $i -lt 15; $i++) {{
    $procs = Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Prefix, [System.StringComparison]::OrdinalIgnoreCase) }}
    if (-not $procs) {{ break }}
    if ($i -ge 3) {{
        foreach ($p in $procs) {{ Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }}
    }}
    Start-Sleep -Milliseconds 500
}}

& robocopy $StageDir $AppDir /MIR /R:8 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -lt 8) {{
    $desktop = [Environment]::GetFolderPath('Desktop')
    if ($desktop -and (Test-Path $desktop)) {{
        $shell = New-Object -ComObject WScript.Shell
        Get-ChildItem $desktop -Filter '*.lnk' | ForEach-Object {{
            try {{
                $sc = $shell.CreateShortcut($_.FullName)
                if ($sc.TargetPath -and $sc.TargetPath.Equals($ExePath, [System.StringComparison]::OrdinalIgnoreCase)) {{
                    $sc.IconLocation = "$ExePath,0"
                    $sc.Save()
                }}
            }} catch {{}}
        }}
    }}
    Start-Process -FilePath 'ie4uinit.exe' -ArgumentList '-show' -WindowStyle Hidden -ErrorAction SilentlyContinue
    Start-Process -FilePath $ExePath -WorkingDirectory $AppDir
    Start-Sleep -Seconds 2
    Remove-Item -LiteralPath $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
}}
"""
    script_path.write_text(script, encoding="utf-8-sig")


def _install_worker(version, download_url, checksum_url, package_name):
    try:
        app_dir = Path(sys.executable).resolve().parent
        if not (app_dir / "KLineRadar.exe").is_file():
            raise ValueError("未定位到当前桌面程序目录，无法执行原地更新")
        stage_root = DATA_DIR / ".runtime" / "updates" / f"v{version}"
        if stage_root.exists():
            shutil.rmtree(stage_root, ignore_errors=True)
        stage_root.mkdir(parents=True, exist_ok=True)
        zip_path = stage_root / package_name

        _set_install(state="downloading", progress=5, message="正在下载安装包…", error="")
        with requests.get(download_url, headers={"User-Agent": "KLineRadar-updater"}, timeout=(5, 60), stream=True) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or 0)
            written = 0
            with zip_path.open("wb") as out:
                for chunk in resp.iter_content(65536):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > _MAX_PACKAGE_BYTES:
                        raise ValueError("安装包体积超过安全限制")
                    out.write(chunk)
                    if total > 0:
                        pct = min(84, 5 + int(written * 79 / total))
                        _set_install(progress=pct, message=f"正在下载安装包… {pct}%")

        _set_install(state="verifying", progress=86, message="正在校验 SHA-256 完整性…")
        with requests.get(checksum_url, headers={"User-Agent": "KLineRadar-updater"}, timeout=(5, 15)) as cresp:
            cresp.raise_for_status()
            expected = _expected_sha256(cresp.text, package_name)
        with zip_path.open("rb") as fh:
            actual = hashlib.file_digest(fh, "sha256").hexdigest().lower()
        if actual != expected:
            raise ValueError("安装包 SHA-256 校验不匹配，已中止更新")

        _set_install(state="extracting", progress=92, message="正在解压新版本…")
        extract_dir = stage_root / "extracted"
        _safe_extract_zip(zip_path, extract_dir)
        stage_app = extract_dir / "KLineRadar"
        if not (stage_app / "KLineRadar.exe").is_file():
            raise ValueError("安装包结构不完整，缺少 KLineRadar.exe")

        script_path = DATA_DIR / ".runtime" / "updates" / "apply_update.ps1"
        _write_windows_updater_script(script_path, stage_app, app_dir, stage_root)
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script_path)],
            cwd=str(DATA_DIR), close_fds=True, creationflags=flags,
        )
        _set_install(state="restarting", progress=100, message="正在覆盖当前程序并自动重启…", error="")
        threading.Timer(0.8, os._exit, args=(0,)).start()
    except Exception as exc:
        _set_install(state="error", progress=0, message="", error=str(exc) or "自动更新失败，请改用手动下载")


def start_install():
    if not _can_self_update():
        raise ValueError("仅打包后的 Windows 桌面版支持一键自动更新，请手动下载或拉取源码")
    info = status()
    if info.get("status") != "available" or not info.get("download_url"):
        raise ValueError("当前没有可自动安装的新版本，请先检查更新")
    if not info.get("checksum_url"):
        raise ValueError("该版本缺少官方 SHA256 校验文件，为确保安全请手动下载")
    prefix = f"https://github.com/{REPOSITORY}/releases/download/"
    if not str(info["download_url"]).startswith(prefix) or not str(info["checksum_url"]).startswith(prefix):
        raise ValueError("下载地址未通过官方仓库校验")
    with _INSTALL_LOCK:
        if _install.get("state") in ("downloading", "verifying", "extracting", "restarting"):
            return status()
        _install.update(state="downloading", progress=1, message="准备下载更新…", error="")
    threading.Thread(
        target=_install_worker,
        args=(info["latest_version"], info["download_url"], info["checksum_url"], info["package_name"]),
        daemon=True,
    ).start()
    return status()
