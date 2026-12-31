"""Keep endpoint tests from starting schedulers that outlive their temporary databases."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
import sync
import board_trader
import paper_trader
import resident


@pytest.fixture(scope="session", autouse=True)
def sandbox_cache(tmp_path_factory):
    # Even code running after a per-test fixture tears down must not open the user's cache.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(db, "CACHE_DB", tmp_path_factory.mktemp("kline") / "fallback.sqlite3")
        access_dir = tmp_path_factory.mktemp("access")
        patch.setattr("web_server._ALLOWED_HOSTS_FILE", access_dir / "allowed-hosts.txt")
        patch.setattr("web_server._REMOTE_AUTH_FILE", access_dir / "remote-auth.json")
        yield


@pytest.fixture(autouse=True)
def no_background_schedulers(monkeypatch):
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda *a, **kw: None)
    monkeypatch.setattr(sync, "_hot_stock_profiles", lambda codes: {})
    monkeypatch.setattr(sync, "_fetch_ths_hot_plates", lambda *a, **kw: [])
    monkeypatch.setattr(sync, "_fetch_ths_stock_funds", lambda sym: None)
    def no_dividends(code):
        raise RuntimeError("offline")
    monkeypatch.setattr(sync, "fetch_ex_dividends", no_dividends)
    monkeypatch.setattr(paper_trader, "_CORPORATE_ACTIONS", {})
    monkeypatch.setattr(sync.AutoSyncManager, "start", lambda self: None)
    monkeypatch.setattr(sync.IntradayRadar, "_ensure_thread", lambda self: None)
    monkeypatch.setattr(paper_trader.PaperTradingManager, "ensure_background", lambda self: None)
    monkeypatch.setattr(board_trader.IndependentDeskTrader, "ensure_background", lambda self: None)
    # Unit/API tests never install native jobs or affect the user's startup settings.
    monkeypatch.setattr(resident, "status", lambda **kw: {"supported": True, "installed": True, "enabled": True})
    monkeypatch.setattr(resident, "set_enabled", lambda enabled: {"installed": True, "enabled": enabled})
