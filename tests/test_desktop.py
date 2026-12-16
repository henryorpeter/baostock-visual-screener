"""Desktop lifecycle checks never start a trader or touch the user's database."""
from types import SimpleNamespace

import pytest

import app_paths
import desktop
import resident


def test_existing_backend_is_reused_without_spawning(monkeypatch):
    monkeypatch.setattr(desktop, "running_instance", lambda port: "ours")
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **k: pytest.fail("duplicate backend"))
    desktop.ensure_server(8506)


def test_other_port_owner_is_never_opened_or_stopped(monkeypatch):
    monkeypatch.setattr(desktop, "running_instance", lambda port: "other")
    monkeypatch.setattr(desktop, "wait_for_instance", lambda port: "other")
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **k: pytest.fail("occupied port"))
    with pytest.raises(RuntimeError, match="其他程序"):
        desktop.ensure_server(8506)


def test_starting_backend_is_reused_without_spawning(monkeypatch):
    monkeypatch.setattr(desktop, "running_instance", lambda port: "other")
    monkeypatch.setattr(desktop, "wait_for_instance", lambda port: "ours")
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **k: pytest.fail("duplicate backend"))
    desktop.ensure_server(8506)


def test_spawn_waits_for_verified_health_and_detaches(monkeypatch, tmp_path):
    states = iter(("none", "none", "other", "ours"))
    monkeypatch.setattr(desktop, "DATA_DIR", tmp_path)
    monkeypatch.setattr(desktop, "running_instance", lambda port: next(states))
    monkeypatch.setattr(desktop.time, "sleep", lambda delay: None)
    calls = []
    def spawn(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(desktop.subprocess, "Popen", spawn)
    desktop.ensure_server(8506)
    command, options = calls[0]
    assert command[-3:] == ["--server", "--port", "8506"]
    assert options["cwd"] == tmp_path and options["stdin"] == desktop.subprocess.DEVNULL
    assert not options.get("shell")


def test_crashed_backend_reports_log_instead_of_opening_window(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "DATA_DIR", tmp_path)
    monkeypatch.setattr(desktop, "running_instance", lambda port: "none")
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **k: SimpleNamespace(poll=lambda: 1))
    with pytest.raises(RuntimeError, match="desktop-server.log"):
        desktop.ensure_server(8506)


def test_backend_failure_returns_error_without_unhandled_native_exception(monkeypatch, tmp_path, caplog):
    import logging
    import logging.handlers
    import web_server
    monkeypatch.setattr(desktop, "DATA_DIR", tmp_path)
    monkeypatch.setattr(logging.handlers, "RotatingFileHandler", lambda *a, **kw: logging.NullHandler())
    def fail(**kwargs):
        raise OSError(10048, "address already in use")
    monkeypatch.setattr(web_server, "run_server", fail)
    assert desktop.main(["--server", "--port", "8506"]) == 1
    assert "后台服务启动失败" in caplog.text and "10048" in caplog.text


def test_first_packaged_launch_creates_missing_profile_parents(monkeypatch, tmp_path):
    runtime = tmp_path / "new-user/KLineRadar/.runtime"
    monkeypatch.setattr(resident, "RUNTIME", runtime)
    config = resident._logging_config()
    assert runtime.is_dir()
    assert config["handlers"]["service"]["filename"] == str(runtime / "resident.log")


@pytest.mark.parametrize("width,height", [(800, 600), (1366, 768), (1920, 1080), (3840, 2160)])
def test_window_fits_display(width, height):
    geometry = desktop.window_geometry([SimpleNamespace(width=width, height=height)])
    assert geometry["min_size"][0] <= geometry["width"] < width
    assert geometry["min_size"][1] <= geometry["height"] < height


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_packaged_storage_and_resident_command_are_writable_and_stable(monkeypatch, tmp_path, platform):
    monkeypatch.setattr(app_paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_paths.sys, "platform", platform)
    monkeypatch.setattr(app_paths.sys, "executable", str(tmp_path / "Program Files/KLineRadar.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "profile"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "profile"))
    monkeypatch.setattr(app_paths.Path, "home", classmethod(lambda cls: tmp_path / "profile"))
    directory = app_paths.data_directory()
    assert directory.name == "KLineRadar" and directory.is_relative_to(tmp_path / "profile")
    assert desktop.server_command(8506) == [app_paths.sys.executable, "--server", "--port", "8506"]
    assert resident._resident_command() == [app_paths.sys.executable, "--resident"]
