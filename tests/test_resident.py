"""Native job definitions and lifecycle, isolated from the user's actual OS jobs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import base64
import json
from pathlib import Path
import plistlib
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

import pytest

import paper_trader as pt
import resident
import web_server as web

REAL_STATUS = resident.status
REAL_SET_ENABLED = resident.set_enabled
REAL_ENSURE_BACKGROUND = pt.PaperTradingManager.ensure_background


@pytest.fixture
def tmp_path():
    # Match the existing suite's writable per-project temporary directory.
    parent = Path(__file__).resolve().parents[1] / ".pytest_tmp"
    parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as folder:
        yield Path(folder)


def test_windows_task_uses_current_environment_and_no_shell(tmp_path, monkeypatch):
    root = tmp_path / "选股 terminal & %"
    root.mkdir()
    python = root / "Python environment" / "python.exe"
    python.parent.mkdir()
    python.with_name("pythonw.exe").touch()
    monkeypatch.setattr(resident, "ROOT", root)
    monkeypatch.setattr(resident.sys, "executable", str(python))
    monkeypatch.setattr(resident.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    calls = []
    def run(args, **kw):
        calls.append((args, kw))
        payload = json.loads(kw["input"])
        assert payload["root"] == str(root)
        assert payload["python"] == str(python.with_name("pythonw.exe"))
        assert payload["arguments"] == subprocess.list2cmdline(["-X", "utf8", "-B", str(root / "resident.py")])
        script = base64.b64decode(args[-1]).decode("utf-16-le")
        for required in ("MultipleInstances = 2", "ExecutionTimeLimit = 'PT0S'", "LogonType = 3",
                         "DisallowStartIfOnBatteries = $false", "StopIfGoingOnBatteries = $false",
                         "Repetition.Interval = 'PT1M'", "$d.Triggers.Create(9)"):
            assert required in script
        assert "Stop(" not in script and "DeleteTask" not in script
        assert kw["creationflags"] == 0x08000000 and not kw.get("shell")
        return SimpleNamespace(returncode=0, stdout='{"installed":true,"enabled":true}')
    monkeypatch.setattr(resident.subprocess, "run", run)
    assert resident._task("enable")["enabled"] is True and len(calls) == 1
    monkeypatch.setattr(resident.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError):
        resident._task("enable")


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_native_unix_jobs_portable_paths_pause_preserves_server(tmp_path, monkeypatch, platform):
    root = tmp_path / "选股 terminal $HOME % 路径"
    root.mkdir()
    monkeypatch.setattr(resident, "ROOT", root)
    monkeypatch.setattr(resident.sys, "platform", platform)
    monkeypatch.setattr(resident.sys, "executable", str(root / "venv with space/bin/python"))
    monkeypatch.setattr(resident.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(resident.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(resident.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "用户 config"))
    calls, state = [], {"enabled": True}
    def run(args, **kwargs):
        calls.append(args)
        if "disable" in args:
            state["enabled"] = False
        if "print-disabled" in args:
            label = "com.klineradar." + resident.TASK_NAME.lower()
            return SimpleNamespace(returncode=0, stdout=f'"{label}" => {str(not state["enabled"]).lower()}')
        if "is-enabled" in args:
            return SimpleNamespace(returncode=0 if state["enabled"] else 1, stdout="")
        return SimpleNamespace(returncode=0, stdout="")
    monkeypatch.setattr(resident, "_run", run)
    assert resident._native("enable")["enabled"]
    assert not resident._native("disable")["enabled"]
    assert not any("bootout" in c or ("stop" in c and any(a.endswith(".service") for a in c)) for c in calls)
    if platform == "darwin":
        path, = (tmp_path / "Library/LaunchAgents").glob("*.plist")
        data = plistlib.loads(path.read_bytes())
        assert data["ProgramArguments"][-1] == str(root / "resident.py")
        assert data["WorkingDirectory"] == str(root) and data["StartInterval"] == 60
        assert data["RunAtLoad"] and not data.get("KeepAlive")
    else:
        directory = tmp_path / "用户 config/systemd/user"
        path, = directory.glob("*.service")
        assert "Restart=on-failure" in path.read_text(encoding="utf-8")
        assert "$$HOME %%" in path.read_text(encoding="utf-8")
        assert not any(a == "enable" and c[-1].endswith(".service") for c in calls for a in c)
    # Never overwrite a same-named job whose contents no longer match this installation.
    path.write_bytes(b"not this program")
    with pytest.raises(RuntimeError):
        resident._native("enable")


def test_service_status_is_cached_and_failures_never_report_success(monkeypatch):
    calls = []
    monkeypatch.setattr(resident, "_STATUS_CACHE", (0., None))
    monkeypatch.setattr(resident, "_native", lambda op: calls.append(op) or {"installed": True, "enabled": True})
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(s["enabled"] for s in pool.map(lambda _: REAL_STATUS(), range(8)))
    assert calls == ["status"]
    monkeypatch.setattr(resident, "_native", lambda op: {"installed": True, "enabled": op != "disable"})
    assert REAL_SET_ENABLED(False)["enabled"] is False
    assert REAL_STATUS()["enabled"] is False
    def fail(op):
        raise RuntimeError("native service unavailable")
    monkeypatch.setattr(resident, "_native", fail)
    with pytest.raises(RuntimeError):
        REAL_SET_ENABLED(True)
    assert REAL_STATUS()["error"] == "native service unavailable"
    with pytest.raises(ValueError):
        REAL_SET_ENABLED(1)


@pytest.mark.parametrize("cached", [None, {"installed": True, "enabled": False}])
def test_quote_status_never_waits_for_native_probe_and_refreshes_once(monkeypatch, cached):
    monkeypatch.setattr(resident, "status", REAL_STATUS)
    entered, release = threading.Event(), threading.Event()
    refresh_lock = threading.Lock()
    calls = []
    monkeypatch.setattr(resident, "_STATUS_CACHE", (-100., cached))
    monkeypatch.setattr(resident, "_STATUS_REFRESH_LOCK", refresh_lock)
    def probe(op):
        calls.append(op)
        entered.set()
        assert release.wait(10)
        return {"installed": True, "enabled": True}
    monkeypatch.setattr(resident, "_native", probe)
    try:
        with ThreadPoolExecutor(1) as pool:
            request = pool.submit(REAL_STATUS, background=True)
            assert entered.wait(3)
            value = request.result(timeout=2)
        assert value["pending"] and value["enabled"] == (cached or {}).get("enabled")
        assert all(REAL_STATUS(background=True)["pending"] for _ in range(8))
        assert calls == ["status"]
    finally:
        release.set()
        assert refresh_lock.acquire(timeout=3)
        refresh_lock.release()
    assert REAL_STATUS(background=True) == {"installed": True, "enabled": True, "pending": False}


def test_auto_switch_registers_before_enable_and_pauses_before_native_failure(monkeypatch):
    cfg = {"enabled": False}
    calls = []
    monkeypatch.setattr(pt, "get_config", lambda: dict(cfg))
    def save(patch):
        calls.append(("save", patch["enabled"]))
        cfg.update(patch)
        return dict(cfg)
    monkeypatch.setattr(pt, "save_config", save)
    def native(enabled):
        calls.append(("native", enabled))
        raise RuntimeError("denied")
    monkeypatch.setattr(resident, "set_enabled", native)
    manager = pt.PaperTradingManager()
    with pytest.raises(RuntimeError):
        manager.configure({"enabled": True})
    assert cfg["enabled"] is False and calls == [("native", True)]
    cfg["enabled"] = True
    calls.clear()
    with pytest.raises(RuntimeError):
        manager.configure({"enabled": False})
    assert cfg["enabled"] is False and calls == [("save", False), ("native", False)]
    # A queued automatic cycle must re-read the switch before touching the ledger.
    monkeypatch.setattr(pt.db, "paper_account_get", lambda *a, **kw: pytest.fail("paused cycle touched account"))
    assert manager.run_cycle()["actions"] == []


def test_background_thread_is_unique_and_recovers_from_configuration_read_error(monkeypatch):
    manager = pt.PaperTradingManager()
    started = []
    monkeypatch.setattr(pt, "get_config", lambda: {"enabled": True})
    class Thread:
        def __init__(self, **kw):
            started.append(kw)
        def start(self):
            pass
        def is_alive(self):
            return True
    monkeypatch.setattr(pt.threading, "Thread", Thread)
    REAL_ENSURE_BACKGROUND(manager)
    REAL_ENSURE_BACKGROUND(manager)
    assert len(started) == 1 and started[0]["daemon"]
    reads = []
    def config():
        reads.append(1)
        if len(reads) == 1:
            raise sqlite3.OperationalError("temporary lock")
        manager._stop.set()
        return {"enabled": False}
    monkeypatch.setattr(pt, "get_config", config)
    monkeypatch.setattr(manager._wake, "wait", lambda **kw: None)
    manager._loop()
    assert len(reads) == 2 and "temporary lock" in manager._last_run_msg


@pytest.mark.parametrize("status", ["ours", "other", "none"])
def test_occupied_port_never_starts_a_second_trader(monkeypatch, status):
    def unexpected(*args, **kwargs):
        pytest.fail("occupied port started background work")
    monkeypatch.setattr(web.db, "_init_cache", unexpected)
    monkeypatch.setattr(web.sync, "get_sync_manager_singleton", unexpected)
    monkeypatch.setattr(web.sync, "get_radar_singleton", unexpected)
    monkeypatch.setattr(web.paper_trader, "get_manager", unexpected)
    monkeypatch.setattr(web, "wait_for_instance", lambda port: status)
    opened = []
    monkeypatch.setattr(web.webbrowser, "open", opened.append)
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        if status == "ours":
            web.run_server(port=port, open_browser=True)
            assert opened == [f"http://127.0.0.1:{port}"]
        else:
            with pytest.raises(RuntimeError, match="端口.*未能确认"):
                web.run_server(port=port, open_browser=True)
            assert opened == []


@pytest.mark.parametrize("other_switch", ["enabled", "tail_nextday_enabled"])
def test_pausing_one_mode_preserves_the_other_native_job(monkeypatch, other_switch):
    cfg = {"enabled": True, "tail_nextday_enabled": True}
    calls = []
    monkeypatch.setattr(pt, "get_config", lambda: dict(cfg))
    def save(patch):
        cfg.update(patch)
        return dict(cfg)
    monkeypatch.setattr(pt, "save_config", save)
    monkeypatch.setattr(resident, "set_enabled", lambda enabled: calls.append(enabled))
    manager = pt.PaperTradingManager()
    switch = "tail_nextday_enabled" if other_switch == "enabled" else "enabled"
    manager.configure({switch: False})
    assert cfg[other_switch] is True and calls == []
    manager.configure({other_switch: False})
    assert calls == [False]
    manager.configure({switch: True})
    assert cfg[switch] is True and calls == [False, True]


def test_tail_alone_starts_background_worker(monkeypatch):
    monkeypatch.setattr(pt, "get_config", lambda: {"enabled": False, "tail_nextday_enabled": True})
    started = []
    class Thread:
        def __init__(self, **kw):
            started.append(kw)
        def start(self):
            pass
        def is_alive(self):
            return True
    monkeypatch.setattr(pt.threading, "Thread", Thread)
    manager = pt.PaperTradingManager()
    REAL_ENSURE_BACKGROUND(manager)
    REAL_ENSURE_BACKGROUND(manager)
    assert len(started) == 1


def test_resident_probe_does_not_boot_disabled_or_duplicate_backend(tmp_path, monkeypatch):
    root = tmp_path / "independent path"
    root.mkdir()
    monkeypatch.setattr(resident, "ROOT", root)
    monkeypatch.setattr(resident, "RUNTIME", root / ".runtime")
    database = root / "stock_cache.sqlite3"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("CREATE TABLE app_settings(key TEXT PRIMARY KEY,value TEXT)")
        conn.execute("INSERT INTO app_settings VALUES ('paper_config',?)", (json.dumps({"enabled": False}),))
    monkeypatch.setattr(resident, "_logging_config", lambda: {"version": 1, "disable_existing_loggers": False})
    import logging.config
    monkeypatch.setattr(logging.config, "dictConfig", lambda config: None)
    monkeypatch.setattr(web, "run_server", lambda **kw: pytest.fail("duplicate backend"))
    assert resident.main() == 0
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE app_settings SET value=?", (json.dumps({"enabled": True}),))
    import launcher
    monkeypatch.setattr(launcher, "running_instance", lambda port: "ours")
    assert resident.main() == 0
    monkeypatch.setattr(launcher, "running_instance", lambda port: "other")
    monkeypatch.setattr(launcher, "wait_for_instance", lambda port: "other")
    assert resident.main() == 1


@pytest.mark.parametrize("ordinary,tail,expected", [(False, False, False), (True, False, True),
                         (False, True, True), (True, True, True), ("true", 1, False)])
def test_native_recovery_checks_both_persisted_switches(tmp_path, monkeypatch, ordinary, tail, expected):
    monkeypatch.setattr(resident, "ROOT", tmp_path)
    with closing(sqlite3.connect(tmp_path / "stock_cache.sqlite3")) as conn, conn:
        conn.execute("CREATE TABLE app_settings(key TEXT PRIMARY KEY,value TEXT)")
        conn.execute("INSERT INTO app_settings VALUES ('paper_config',?)",
                     (json.dumps({"enabled": ordinary, "tail_nextday_enabled": tail}),))
    assert resident._auto_enabled() is expected
