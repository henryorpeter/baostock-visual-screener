import io
import json
import sys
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
    def unexpected(*args, **kwargs):
        raise AssertionError("must not spawn or stop a process on an occupied port")
    monkeypatch.setattr(launcher.subprocess, "run", unexpected)
    assert launcher.main(["--prepare", "--no-browser"]) == 1


def test_launcher_stale_server_keeps_requested_port(monkeypatch, capsys):
    ports = []
    def running(port):
        ports.append(port)
        return "ours"
    def unexpected(*args, **kwargs):
        raise AssertionError("stale server must require a restart on the same port")
    monkeypatch.setattr(launcher, "running_instance", running)
    monkeypatch.setattr(launcher, "capabilities", lambda port: {})
    monkeypatch.setattr(launcher, "prepare_environment", unexpected)
    monkeypatch.setattr(launcher.webbrowser, "open", unexpected)
    monkeypatch.setattr(launcher.subprocess, "run", unexpected)
    assert launcher.main(["--prepare"]) == 1
    assert ports == [8506]
    assert "端口 8506 仍在运行旧版本" in capsys.readouterr().err


def test_launcher_opens_and_starts_same_port(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "running_instance", lambda port: "ours")
    monkeypatch.setattr(launcher, "capabilities", lambda port: {"review_toolbox": 3})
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
