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
    if getattr(sys, "frozen", False):
        return (ROOT / "build-revision.txt").read_text(encoding="utf-8").strip()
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


def prepare_environment():
    if sys.version_info < (3, 12):
        raise RuntimeError("请安装 Python 3.12 或 3.13，再重新创建 .venv。")
    requirements = ROOT / "requirements.txt"
    signature = hashlib.sha256(requirements.read_bytes() + sys.version.encode()).hexdigest()
    marker = Path(sys.prefix) / ".klineradar-requirements"
    if marker.is_file() and marker.read_text(encoding="utf-8") == signature:
        return
    subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(requirements)], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "-m", "pip", "check"], cwd=ROOT, check=True)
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


def _listening_pid(port):
    """Return the PID currently listening on loopback/wildcard `port`, or None."""
    if sys.platform != "win32":
        return None
    try:
        res = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=5,
        )
    except OSError:
        return None
    pat = re.compile(rf"^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0|\[::1\]|\[::\]):{port}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.I)
    for line in (res.stdout or "").splitlines():
        m = pat.match(line)
        if m:
            pid = int(m.group(1))
            if pid > 0 and pid != os.getpid():
                return pid
    return None


def _is_own_server_pid(pid):
    """Verify `pid` is a Python process belonging to this exact KLineRadar workspace."""
    if sys.platform != "win32" or not pid or pid == os.getpid():
        return False
    try:
        ps = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe")
        res = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command",
             f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' -ErrorAction SilentlyContinue; "
             "if ($p) { @{name=$p.Name; cmd=$p.CommandLine; exe=$p.ExecutablePath} | ConvertTo-Json -Compress }"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (res.stdout or "").strip().lstrip("\ufeff")
        if not raw:
            return False
        info = json.loads(raw)
    except (OSError, ValueError, TypeError):
        return False
    name = str(info.get("name") or "").lower()
    if name not in ("python.exe", "pythonw.exe"):
        return False
    cmd = os.path.normcase(str(info.get("cmd") or ""))
    exe = os.path.normcase(str(info.get("exe") or ""))
    root_norm = os.path.normcase(str(ROOT))
    if root_norm not in cmd and root_norm not in exe:
        return False
    return any(script in cmd for script in ("launcher.py", "resident.py", "web_server.py"))


def _stop_stale_own_server(port, timeout=6.0):
    """Stop ONLY a verified stale KLineRadar server from this workspace on `port`."""
    if running_instance(port) != "ours":
        return False
    pid = _listening_pid(port)
    if not pid or not _is_own_server_pid(pid):
        return False
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if running_instance(port) == "none":
            return True
        time.sleep(0.15)
    return running_instance(port) == "none"


def main(argv=None):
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
        run_server(port=args.port, open_browser=not args.no_browser)
        return 0
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
