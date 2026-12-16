"""Native desktop window; reuse the server and never interrupt background trading."""
import argparse
import logging
from pathlib import Path
import subprocess
import sys
import time

from app_paths import DATA_DIR, RESOURCE_DIR
from launcher import running_instance, wait_for_instance


def server_command(port):
    entry = [] if getattr(sys, "frozen", False) else [str(RESOURCE_DIR / "desktop.py")]
    return [sys.executable, *entry, "--server", "--port", str(port)]


def ensure_server(port, timeout=90):
    status = running_instance(port)
    if status == "ours":
        return
    if status == "other":
        if wait_for_instance(port) == "ours":
            return
        raise RuntimeError(f"端口 {port} 被其他程序占用，未启动第二个服务。")
    runtime = DATA_DIR / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime / "desktop-server.log").open("ab") as log:
        process = subprocess.Popen(server_command(port), cwd=DATA_DIR, stdin=subprocess.DEVNULL,
            stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = running_instance(port)
        if status == "ours":
            return
        if process.poll() is not None:
            if status == "other":
                raise RuntimeError(f"端口 {port} 被其他程序占用，未连接该程序。")
            raise RuntimeError(f"后台服务启动失败，请查看 {runtime / 'desktop-server.log'}")
        time.sleep(.2)
    raise RuntimeError("后台服务启动超时，请查看 desktop-server.log 后重试。")


def window_geometry(screens):
    screen = next((s for s in screens if getattr(s, "is_primary", False)), screens[0] if screens else None)
    width, height = (screen.width, screen.height) if screen else (1440, 900)
    width, height = min(1600, int(width * .94)), min(1000, int(height * .88))
    return dict(width=width, height=height, min_size=(min(800, width), min(500, height)))


def main(argv=None):
    parser = argparse.ArgumentParser(description="KLineRadar 桌面交易终端")
    parser.add_argument("--port", type=int, default=8506)
    parser.add_argument("--server", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--resident", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1–65535 之间")
    runtime = DATA_DIR / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    logging.basicConfig(level=logging.WARNING, handlers=[RotatingFileHandler(
        runtime / "desktop.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")])
    if args.resident:
        import resident
        return resident.main()
    if args.server:
        try:
            import resident
            from web_server import run_server
            run_server(port=args.port, log_config=resident._logging_config())
            return 0
        except Exception:
            logging.exception("后台服务启动失败")
            return 1
    import webview
    try:
        logging.warning("Initializing desktop renderer")
        webview.settings["ALLOW_DOWNLOADS"] = True
        # Initialize the platform renderer before starting any trading service.
        geometry = window_geometry(webview.screens)
        logging.warning("Desktop renderer ready; checking backend")
        ensure_server(args.port)
        logging.warning("Backend ready; opening desktop window")
        webview.create_window("KLineRadar · 交易终端", f"http://127.0.0.1:{args.port}/?desktop=1",
            **geometry, background_color="#0d0f12", text_select=True, zoomable=True)
        storage = DATA_DIR / ".runtime/desktop-profile"
        storage.mkdir(parents=True, exist_ok=True)
        webview.start(private_mode=False, storage_path=str(storage), debug=False,
            icon=str(RESOURCE_DIR / "assets/desktop.ico") if sys.platform == "win32" else None)
        return 0
    except Exception as exc:
        logging.exception("桌面终端启动失败")
        import html
        webview.create_window("KLineRadar · 启动提示", html=(
            '<meta charset="utf-8"><body style="background:#0d0f12;color:#eee;font:16px sans-serif;padding:32px">'
            '<h2>暂时无法启动交易终端</h2><p>' + html.escape(str(exc)) + '</p></body>'), width=680, height=320)
        webview.start(debug=False)
        return 1


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
