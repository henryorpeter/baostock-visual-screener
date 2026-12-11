"""Keep endpoint tests from starting schedulers that outlive their temporary databases."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sync
import paper_trader
import resident


@pytest.fixture(autouse=True)
def no_background_schedulers(monkeypatch):
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda *a, **kw: None)
    monkeypatch.setattr(sync.AutoSyncManager, "start", lambda self: None)
    monkeypatch.setattr(sync.IntradayRadar, "_ensure_thread", lambda self: None)
    monkeypatch.setattr(paper_trader.PaperTradingManager, "ensure_background", lambda self: None)
    # Unit/API tests never install native jobs or affect the user's startup settings.
    monkeypatch.setattr(resident, "status", lambda **kw: {"supported": True, "installed": True, "enabled": True})
    monkeypatch.setattr(resident, "set_enabled", lambda enabled: {"installed": True, "enabled": enabled})
