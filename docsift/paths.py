"""Where things live on disk.

Two env vars are honoured, mostly for development and tests:

    DOCSIFT_HOME   - directory for the index database and settings.json
    DOCSIFT_FONTS  - directory to load custom fonts from (default: <repo>/fonts)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import APP_NAME


def project_root() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def fonts_dir() -> Path:
    override = os.environ.get("DOCSIFT_FONTS")
    if override:
        return Path(override).expanduser()
    return project_root() / "fonts"


def assets_dir() -> Path:
    """Directory for app icons and other static assets (default: <repo>/assets)."""
    return project_root() / "assets"


def data_dir() -> Path:
    override = os.environ.get("DOCSIFT_HOME")
    if override:
        base = Path(override).expanduser()
    elif sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        base = Path(local) / APP_NAME
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        base = Path(xdg) / APP_NAME.lower()
    base.mkdir(parents=True, exist_ok=True)
    return base


def db_path() -> Path:
    return data_dir() / "index.sqlite3"


def settings_path() -> Path:
    return data_dir() / "settings.json"
