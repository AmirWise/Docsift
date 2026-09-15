"""Load fonts dropped into the project's fonts/ folder.

Any .ttf/.otf in that directory is registered with Qt at startup. The family
that ends up being used is, in order:
  1. `font_family` in settings.json, if set
  2. the first family loaded from fonts/
  3. the system default
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtGui import QFontDatabase

log = logging.getLogger(__name__)

FONT_SUFFIXES = {".ttf", ".otf"}


def load_project_fonts(directory: Path) -> list[str]:
    families: list[str] = []
    if not directory.is_dir():
        return families
    for file in sorted(directory.iterdir()):
        if file.suffix.lower() not in FONT_SUFFIXES:
            continue
        font_id = QFontDatabase.addApplicationFont(str(file))
        if font_id == -1:
            log.warning("could not load font %s", file.name)
            continue
        for family in QFontDatabase.applicationFontFamilies(font_id):
            if family not in families:
                families.append(family)
    if families:
        log.info("loaded fonts: %s", ", ".join(families))
    return families


def pick_family(preferred: str, loaded: list[str]) -> str:
    if preferred:
        return preferred
    return loaded[0] if loaded else ""
