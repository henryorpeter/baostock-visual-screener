"""Keep packaged resources separate from the user's writable trading data."""
import os
from pathlib import Path
import sys


RESOURCE_DIR = Path(__file__).resolve().parent


def data_directory():
    if not getattr(sys, "frozen", False):
        return RESOURCE_DIR
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        configured = os.environ.get("XDG_DATA_HOME", "")
        base = Path(configured) if Path(configured).is_absolute() else Path.home() / ".local/share"
    return base / "KLineRadar"


DATA_DIR = data_directory()
