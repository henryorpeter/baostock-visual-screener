import io
import json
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
