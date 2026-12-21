"""Windows launcher: prepare dependencies, reuse our server, never kill a port owner."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
import webbrowser


ROOT = Path(__file__).resolve().parent


def source_revision():
    """Fingerprint runnable sources so a live process cannot masquerade as newly edited code."""
    paths = list(ROOT.glob("*.py")) + list((ROOT / "static").rglob("*")) + [ROOT / "requirements.txt"]
    digest = hashlib.sha256()
    for path in sorted(p for p in paths if p.is_file()):
        digest.update(path.relative_to(ROOT).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ensure_utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _setup_headless_logging():
    """Configure file logging and safe stdio when launched via pythonw.exe without a console."""
    import logging.config
    runtime = ROOT / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    logging.config.dictConfig({
        "version": 1, "disable_existing_loggers": False,
        "formatters": {"service": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
        "handlers": {"service": {
            "class": "logging.handlers.RotatingFileHandler", "formatter": "service",
            "filename": str(runtime / "launcher.log"), "maxBytes": 2_000_000, "backupCount": 2, "encoding": "utf-8",
        }},
        "loggers": {"uvicorn": {"handlers": ["service"], "level": "WARNING", "propagate": False},
                    "uvicorn.error": {"level": "WARNING"}, "uvicorn.access": {"level": "WARNING"}},
        "root": {"handlers": ["service"], "level": "WARNING"},
    })
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _show_error_dialog(message):
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(message), "KLineRadar 启动失败", 0x10)
    except Exception:
        pass


def prepare_environment():
    if sys.version_info < (3, 12):
        raise RuntimeError("请安装 Python 3.12 或 3.13，再重新创建 .venv。")
    requirements = ROOT / "requirements.txt"
    signature = hashlib.sha256(requirements.read_bytes() + sys.version.encode()).hexdigest()
    marker = Path(sys.prefix) / ".klineradar-requirements"
    if marker.is_file() and marker.read_text(encoding="utf-8") == signature:
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(requirements)], cwd=ROOT, check=True, creationflags=flags)
    subprocess.run([sys.executable, "-m", "pip", "check"], cwd=ROOT, check=True, creationflags=flags)
    marker.write_text(signature, encoding="utf-8")


def running_instance(port):
    """Return ours/other/none. Loopback health checks must not use environment proxies."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
    except OSError:
        return "none"
    try:
        opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as response:
            if getattr(response, "status", 200) != 200:
                return "other"
            body = json.loads(response.read(1024))
        return "ours" if body == {"app": "KLineRadar", "status": "ok"} else "other"
    except (HTTPError, URLError, OSError, ValueError):
        return "other"


def wait_for_instance(port, timeout=10):
    """A bound port can precede HTTP readiness during a concurrent startup."""
    deadline = time.monotonic() + timeout
    while True:
        status = running_instance(port)
        if status == "ours" or time.monotonic() >= deadline:
            return status
        time.sleep(.2)


def capabilities(port):
    try:
        opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
        with opener.open(f"http://127.0.0.1:{port}/api/capabilities", timeout=2) as response:
            value = json.loads(response.read(4096))
            return value if response.status == 200 and isinstance(value, dict) else {}
    except (HTTPError, URLError, OSError, ValueError):
        return {}


def _listening_pids(port):
    """Return PIDs currently listening on loopback/wildcard `port`."""
    if sys.platform != "win32":
        return []
    try:
        res = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    pat = re.compile(rf"^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0|\[::1\]|\[::\]):{port}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.I)
    pids = []
    for line in (res.stdout or "").splitlines():
        m = pat.match(line)
        if m:
            pid = int(m.group(1))
            if pid > 0 and pid != os.getpid() and pid not in pids:
                pids.append(pid)
    return pids


def _listening_pid(port):
    pids = _listening_pids(port)
    return pids[0] if pids else None


def _process_info(pid):
    """Fetch basic Win32 process identity including CreationDate for TOCTOU guard."""
    if sys.platform != "win32" or not pid or pid == os.getpid():
        return None
    try:
        ps = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        res = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command",
             f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' -ErrorAction SilentlyContinue; "
             "if ($p) { @{name=$p.Name; cmd=$p.CommandLine; exe=$p.ExecutablePath; created=[string]$p.CreationDate} | ConvertTo-Json -Compress }"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (res.stdout or "").strip().lstrip("\ufeff")
        if not raw:
            return None
        info = json.loads(raw)
        return info if isinstance(info, dict) else None
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
        return None


def _is_own_server_info(info):
    """Verify process metadata belongs to this exact KLineRadar workspace."""
    if not isinstance(info, dict):
        return False
    name = str(info.get("name") or "").lower()
    if name not in ("python.exe", "pythonw.exe"):
        return False
    cmd_raw = str(info.get("cmd") or "")
    exe = os.path.normcase(str(info.get("exe") or ""))
    cmd = os.path.normcase(cmd_raw)
    root_norm = os.path.normcase(str(ROOT.resolve())).rstrip("\\/")
    root_prefix = root_norm + os.sep
    # Require a path separator/quote/end boundary so C:\KLineRadar does not match C:\KLineRadar-backup.
    def _matches_root(text):
        return bool(re.search(rf'(?:^|["\'\s]){re.escape(root_norm)}(?:[\\/]|["\'\s]|$)', text))
    in_root = _matches_root(cmd) or exe.startswith(root_prefix)
    if not in_root:
        return False
    return bool(re.search(r'(?:^|["\'\s\\/])(?:launcher|resident|web_server)\.py(?:["\'\s]|$)', cmd))


def _is_own_server_pid(pid):
    """Verify `pid` is a Python process belonging to this exact KLineRadar workspace."""
    return _is_own_server_info(_process_info(pid))


def _stop_stale_own_server(port, timeout=6.0):
    """Stop ONLY a verified stale KLineRadar server from this workspace on `port`."""
    if running_instance(port) != "ours":
        return False
    targets = []
    for pid in _listening_pids(port):
        info = _process_info(pid)
        if _is_own_server_info(info):
            targets.append((pid, info.get("created")))
    if not targets:
        return False
    for pid, created in targets:
        # Re-check CreationDate right before killing to prevent PID-reuse termination.
        latest = _process_info(pid)
        if not latest or latest.get("created") != created or not _is_own_server_info(latest):
            continue
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T"],
                capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    soft_deadline = time.monotonic() + min(2.0, timeout * 0.4)
    while time.monotonic() < soft_deadline:
        if running_instance(port) == "none":
            return True
        time.sleep(0.15)
    for pid, created in targets:
        latest = _process_info(pid)
        if not latest or latest.get("created") != created or not _is_own_server_info(latest):
            continue
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if running_instance(port) == "none":
            return True
        time.sleep(0.15)
    return running_instance(port) == "none"


def main(argv=None):
    headless = sys.stdout is None or sys.stderr is None
    if headless:
        _setup_headless_logging()
    else:
        _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="KLineRadar 安全启动器")
    parser.add_argument("--port", type=int, default=8506)
    parser.add_argument("--prepare", action="store_true", help="首次或依赖变更时自动安装已锁定依赖")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--replace-stale", action="store_true", help="端口上运行的是本目录旧版 KLineRadar 时自动优雅替换并启动新版")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1–65535 之间")
    try:
        status = running_instance(args.port)
        if status == "other":
            status = wait_for_instance(args.port)
        if status == "other":
            raise RuntimeError(f"端口 {args.port} 已被其他程序占用，请先关闭该程序，再重新启动。")
        if status == "ours":
            caps = capabilities(args.port)
            if caps.get("build_revision") == source_revision():
                print(f"KLineRadar 已在 http://127.0.0.1:{args.port} 运行。")
                if not args.no_browser:
                    webbrowser.open(f"http://127.0.0.1:{args.port}")
                return 0
            if args.replace_stale and _stop_stale_own_server(args.port):
                print(f"检测到端口 {args.port} 正在运行旧版本，已自动关闭旧进程，正在启动最新版...")
            else:
                raise RuntimeError(
                    f"端口 {args.port} 仍在运行旧版本。请先关闭原程序，"
                    "再双击桌面的 start.bat 快捷方式，新版将使用同一个端口。"
                )
        if args.prepare:
            prepare_environment()
        from web_server import run_server
        run_kwargs = {"port": args.port, "open_browser": not args.no_browser}
        if headless:
            run_kwargs["log_config"] = None
        run_server(**run_kwargs)
        return 0
    except (RuntimeError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        msg = f"启动失败：{exc}"
        if headless:
            import logging
            logging.error(msg)
            _show_error_dialog(msg)
        else:
            print(msg, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
