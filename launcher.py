"""Windows launcher: prepare dependencies, reuse our server, never kill a port owner."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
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


def capabilities(port):
    try:
        opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
        with opener.open(f"http://127.0.0.1:{port}/api/capabilities", timeout=2) as response:
            value = json.loads(response.read(4096))
            return value if response.status == 200 and isinstance(value, dict) else {}
    except (HTTPError, URLError, OSError, ValueError):
        return {}


def main(argv=None):
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="KLineRadar 安全启动器")
    parser.add_argument("--port", type=int, default=8506)
    parser.add_argument("--prepare", action="store_true", help="首次或依赖变更时自动安装已锁定依赖")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1–65535 之间")
    try:
        status = running_instance(args.port)
        if status == "other":
            raise RuntimeError(f"端口 {args.port} 已被其他程序占用，请先关闭该程序，再重新启动。")
        if status == "ours":
            caps = capabilities(args.port)
            if caps.get("build_revision") == source_revision():
                print(f"KLineRadar 已在 http://127.0.0.1:{args.port} 运行。")
                if not args.no_browser:
                    webbrowser.open(f"http://127.0.0.1:{args.port}")
                return 0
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
