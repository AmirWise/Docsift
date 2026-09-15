"""Small bits of OS integration: open a file, reveal it in the file manager."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

log = logging.getLogger(__name__)


def open_file(path: str | Path) -> bool:
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def reveal_file(path: str | Path) -> bool:
    path = Path(path)
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"])
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
            return True
        if _dbus_show_items(path):
            return True
    except OSError as exc:
        log.warning("reveal failed for %s: %s", path, exc)
    # Fallback: at least open the containing folder.
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


def _dbus_show_items(path: Path) -> bool:
    """Ask the desktop's file manager to highlight the file (freedesktop spec)."""
    cmd = [
        "dbus-send", "--session", "--print-reply",
        "--dest=org.freedesktop.FileManager1",
        "/org/freedesktop/FileManager1",
        "org.freedesktop.FileManager1.ShowItems",
        f"array:string:{path.as_uri()}",
        "string:",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
