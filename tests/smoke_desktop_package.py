"""Run the built backend with a disposable profile, never a user's trading data."""
import json
from contextlib import closing
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launcher import ROOT, source_revision
from software_update import VERSION


def main():
    executable = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="klineradar-package-") as folder:
        profile = Path(folder)
        data = profile / ("Library/Application Support/KLineRadar" if sys.platform == "darwin" else "KLineRadar")
        data.mkdir(parents=True)
        with closing(sqlite3.connect(data / "stock_cache.sqlite3")) as conn:
            conn.execute("CREATE TABLE app_settings(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO app_settings VALUES ('auto_sync_enabled', '0')")
            conn.commit()
        environment = dict(os.environ, LOCALAPPDATA=folder, XDG_DATA_HOME=folder, HOME=folder)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        with (profile / "process.log").open("wb") as log:
            process = subprocess.Popen([str(executable), "--server", "--port", str(port)],
                env=environment, cwd=profile, stdout=log, stderr=log)
        try:
            opener = build_opener(ProxyHandler({}))
            deadline = time.monotonic() + 60
            while True:
                try:
                    with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=2) as response:
                        assert json.load(response) == {"app": "KLineRadar", "status": "ok"}
                    break
                except OSError:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError((profile / "process.log").read_text(errors="replace"))
                    time.sleep(.2)
            for path in ("/?desktop=1", "/api/capabilities", "/api/update/status"):
                with opener.open(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
                    assert response.status == 200, path
                    content = response.read()
                    assert content, path
                    if path == "/api/capabilities":
                        assert json.loads(content)["build_revision"] == source_revision(), "package sources differ"
                    elif path == "/api/update/status":
                        assert json.loads(content)["current_version"] == VERSION, "package version differs"
            for name in ("desktop.js", "desktop.css", "app.js", "app.css", "review-toolbox.js", "review-toolbox.css"):
                with opener.open(f"http://127.0.0.1:{port}/static/{name}", timeout=5) as response:
                    assert response.read() == (ROOT / "static" / name).read_bytes(), name
            assert (data / ".runtime/resident.log").exists()
            print("Packaged backend: fresh profile, health, exact UI assets, version and source revision passed")
        finally:
            process.terminate()
            process.wait(timeout=15)


if __name__ == "__main__":
    main()
