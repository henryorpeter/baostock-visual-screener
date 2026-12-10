"""Keep endpoint tests from starting schedulers that outlive their temporary databases."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sync
import paper_trader


@pytest.fixture(autouse=True)
def no_background_schedulers(monkeypatch):
    monkeypatch.setattr(sync.AutoSyncManager, "start", lambda self: None)
    monkeypatch.setattr(sync.IntradayRadar, "_ensure_thread", lambda self: None)
    monkeypatch.setattr(paper_trader.PaperTradingManager, "ensure_background", lambda self: None)
