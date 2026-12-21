import io
import json
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
from contextlib import nullcontext

import launcher


def test_launcher_only_reuses_identified_app(monkeypatch):
    monkeypatch.setattr(launcher.socket, "create_connection", lambda *a, **k: nullcontext())
    payload = {"app": "KLineRadar", "status": "ok"}
    class Opener:
        def __init__(self, status=200):
            self._status = status
        def open(self, *args, **kwargs):
            buf = io.BytesIO(json.dumps(payload).encode())
            buf.status = self._status
            return buf
    monkeypatch.setattr(launcher, "build_opener", lambda *args: Opener(200))
    assert launcher.running_instance(8506) == "ours"
    monkeypatch.setattr(launcher, "build_opener", lambda *args: Opener(302))
    assert launcher.running_instance(8506) == "other"
    monkeypatch.setattr(launcher, "build_opener", lambda *args: Opener(200))
    payload["app"] = "Unrelated service"
    assert launcher.running_instance(8506) == "other"
    def closed(*args, **kwargs):
        raise ConnectionRefusedError()
    monkeypatch.setattr(launcher.socket, "create_connection", closed)
    assert launcher.running_instance(8506) == "none"


def test_launcher_busy_port_does_not_install_or_stop_other_process(monkeypatch):
    monkeypatch.setattr(launcher, "running_instance", lambda port: "other")
    monkeypatch.setattr(launcher, "wait_for_instance", lambda port: "other")
    def unexpected(*args, **kwargs):
        raise AssertionError("must not spawn or stop a process on an occupied port")
    monkeypatch.setattr(launcher.subprocess, "run", unexpected)
    assert launcher.main(["--prepare", "--no-browser"]) == 1


def test_wait_for_instance_retries_starting_server_but_is_bounded(monkeypatch):
    states = iter(("other", "none", "ours"))
    delays = []
    monkeypatch.setattr(launcher, "running_instance", lambda port: next(states))
    monkeypatch.setattr(launcher.time, "sleep", delays.append)
    assert launcher.wait_for_instance(8506) == "ours"
    assert delays == [.2, .2]
    monkeypatch.setattr(launcher, "running_instance", lambda port: "other")
    assert launcher.wait_for_instance(8506, timeout=0) == "other"


def test_launcher_stale_server_keeps_requested_port(monkeypatch, capsys):
    ports = []
    def running(port):
        ports.append(port)
        return "ours"
    def unexpected(*args, **kwargs):
        raise AssertionError("stale server must require a restart on the same port")
    monkeypatch.setattr(launcher, "running_instance", running)
    monkeypatch.setattr(launcher, "prepare_environment", unexpected)
    monkeypatch.setattr(launcher.webbrowser, "open", unexpected)
    monkeypatch.setattr(launcher.subprocess, "run", unexpected)
    for caps in ({}, {"review_toolbox": 3, "paper_risk": "donchian-atr-risk-v1", "board_desk": "board-observer-v1"},
                 {"review_toolbox": 3, "paper_risk": "donchian-atr-risk-v1", "paper_validation": "advisory", "board_desk": "board-observer-v1"},
                 {"review_toolbox": 3, "paper_risk": "donchian-atr-risk-v1", "paper_validation": "advisory", "paper_account_lock": False, "board_desk": "board-observer-v1"},
                 {"review_toolbox": 3, "paper_risk": "donchian-atr-risk-v1", "paper_validation": "advisory", "paper_account_lock": False, "paper_market_filter": False, "board_desk": "board-observer-v1"},
                 {"review_toolbox": 3, "paper_risk": "donchian-atr-risk-v1", "paper_validation": "advisory", "paper_account_lock": False, "paper_market_filter": False, "paper_fundamental_filter": False, "board_desk": "board-observer-v1"}):
        monkeypatch.setattr(launcher, "capabilities", lambda port: caps)
        assert launcher.main(["--prepare"]) == 1
    assert ports == [8506] * 6
    assert "端口 8506 仍在运行旧版本" in capsys.readouterr().err


def test_launcher_opens_and_starts_same_port(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "running_instance", lambda port: "ours")
    monkeypatch.setattr(launcher, "capabilities", lambda port: {"build_revision": launcher.source_revision()})
    monkeypatch.setattr(launcher, "prepare_environment", lambda: calls.append("prepare"))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.append(url))
    assert launcher.main([]) == 0
    assert calls == ["http://127.0.0.1:8506"]
    calls.clear()
    assert launcher.main(["--prepare", "--no-browser"]) == 0
    assert calls == []
    monkeypatch.setattr(launcher, "running_instance", lambda port: "none")
    monkeypatch.setitem(sys.modules, "web_server", SimpleNamespace(run_server=lambda **kw: calls.append(kw)))
    assert launcher.main(["--prepare"]) == 0
    assert calls == ["prepare", {"port": 8506, "open_browser": True}]


def test_source_revision_detects_python_and_frontend_changes(monkeypatch):
    parent = Path(__file__).resolve().parent.parent / ".pytest_tmp"
    parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as folder:
        task_root = Path(folder)
        (task_root / "static").mkdir()
        (task_root / "requirements.txt").write_text("", encoding="utf-8")
        source = task_root / "web_server.py"
        source.write_text("old", encoding="utf-8")
        frontend = task_root / "static" / "app.js"
        frontend.write_text("old", encoding="utf-8")
        monkeypatch.setattr(launcher, "ROOT", task_root)
        original = launcher.source_revision()
        source.write_text("new", encoding="utf-8")
        changed = launcher.source_revision()
        assert changed != original
        frontend.write_text("new", encoding="utf-8")
        assert launcher.source_revision() != changed
        # Trading/cache writes cannot make the launcher reject an unchanged server.
        before = launcher.source_revision()
        (task_root / "stock_cache.sqlite3").write_bytes(b"dynamic")
        assert launcher.source_revision() == before


def test_launcher_replace_stale_restarts_only_verified_own_server(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(launcher, "running_instance", lambda port: "ours")
    monkeypatch.setattr(launcher, "capabilities", lambda port: {"build_revision": "old-rev"})
    monkeypatch.setattr(launcher, "_stop_stale_own_server", lambda port: calls.append(("stop", port)) or True)
    monkeypatch.setattr(launcher, "prepare_environment", lambda: calls.append("prepare"))
    monkeypatch.setitem(sys.modules, "web_server", SimpleNamespace(run_server=lambda **kw: calls.append(("run", kw))))
    assert launcher.main(["--prepare", "--replace-stale", "--no-browser"]) == 0
    assert calls == [("stop", 8506), "prepare", ("run", {"port": 8506, "open_browser": False})]
    assert "已自动关闭旧进程" in capsys.readouterr().out

    # If stale process cannot be verified as our workspace server, refuse safely without launching.
    calls.clear()
    monkeypatch.setattr(launcher, "_stop_stale_own_server", lambda port: False)
    assert launcher.main(["--prepare", "--replace-stale", "--no-browser"]) == 1
    assert calls == []
    assert "端口 8506 仍在运行旧版本" in capsys.readouterr().err

    # Unrelated service on port must never trigger _stop_stale_own_server.
    monkeypatch.setattr(launcher, "running_instance", lambda port: "other")
    monkeypatch.setattr(launcher, "wait_for_instance", lambda port: "other")
    monkeypatch.setattr(launcher, "_stop_stale_own_server", lambda port: (_ for _ in ()).throw(AssertionError("must not touch other")))
    assert launcher.main(["--prepare", "--replace-stale", "--no-browser"]) == 1


def test_is_own_server_info_rejects_sibling_prefix_and_unrelated_script():
    root = str(launcher.ROOT.resolve())
    assert launcher._is_own_server_info({"name": "python.exe", "cmd": f'"{root}\\.venv\\Scripts\\python.exe" launcher.py', "exe": f"{root}\\.venv\\Scripts\\python.exe"})
    assert launcher._is_own_server_info({"name": "pythonw.exe", "cmd": f'"{root}\\.venv\\Scripts\\pythonw.exe" "{root}\\launcher.py" --port 8506', "exe": r"C:\Python313\pythonw.exe"})
    assert not launcher._is_own_server_info({"name": "python.exe", "cmd": f'"{root}-backup\\.venv\\Scripts\\python.exe" launcher.py', "exe": f"{root}-backup\\.venv\\Scripts\\python.exe"})
    assert not launcher._is_own_server_info({"name": "python.exe", "cmd": f'"{root}\\.venv\\Scripts\\python.exe" other_web_server.py', "exe": f"{root}\\.venv\\Scripts\\python.exe"})


def test_listening_pids_handles_timeout(monkeypatch):
    import subprocess
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("netstat", 5)))
    assert launcher._listening_pids(8506) == []


def test_launcher_headless_passes_null_log_config_and_dialogs_on_error(monkeypatch):
    calls, dialogs = [], []
    monkeypatch.setattr(launcher.sys, "stdout", None)
    monkeypatch.setattr(launcher.sys, "stderr", None)
    monkeypatch.setattr(launcher, "_setup_headless_logging", lambda: calls.append("headless_log"))
    monkeypatch.setattr(launcher, "_show_error_dialog", dialogs.append)
    monkeypatch.setattr(launcher, "running_instance", lambda port: "none")
    monkeypatch.setitem(sys.modules, "web_server", SimpleNamespace(run_server=lambda **kw: calls.append(kw)))
    assert launcher.main(["--no-browser"]) == 0
    assert calls == ["headless_log", {"port": 8506, "open_browser": False, "log_config": None}]
    assert dialogs == []

    monkeypatch.setattr(launcher, "running_instance", lambda port: "other")
    monkeypatch.setattr(launcher, "wait_for_instance", lambda port: "other")
    assert launcher.main(["--no-browser"]) == 1
    assert len(dialogs) == 1 and "已被其他程序占用" in dialogs[0]
