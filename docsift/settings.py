from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import paths

log = logging.getLogger(__name__)

DEFAULT_EXCLUDES = [
    ".git", ".hg", ".svn",
    "node_modules", "__pycache__", ".venv", "venv", ".tox",
    ".idea", ".vscode", "target", "dist", "build",
    "$RECYCLE.BIN", "System Volume Information",
]

VALID_THEMES = ("dark", "light", "nord", "paper", "emerald", "violet", "crimson", "amber")
VALID_DENSITIES = ("compact", "comfortable", "spacious")


@dataclass
class Settings:
    roots: list[str] = field(default_factory=list)
    theme: str = "dark"                      # "dark", "light", "nord", "paper", "emerald", "violet", "crimson", "amber"
    accent_color: str = ""                   # optional custom hex override (e.g. "#10b981")
    font_family: str = "Vazirmatn"           # default Vazirmatn; any bundled or system font family
    font_size: int = 10
    row_density: str = "comfortable"         # "compact", "comfortable", or "spacious"
    max_file_size_mb: int = 0                # 0 = Unlimited (no file size limit)
    max_text_chars: int = 2_000_000          # per document
    excluded_dirs: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))
    fuzzy_search: bool = True
    update_on_launch: bool = True
    auto_watch: bool = True                  # auto-sync modified folders in background
    show_sidebar: bool = True
    bigdata_paths: list[str] = field(default_factory=list)
    bigdata_max_results: int = 5000          # 0 = Unlimited
    results_limit: int = 200
    history_limit: int = 30
    worker_threads: int = 0                  # 0 = pick automatically
    window_geometry: str = ""
    splitter_sizes: list[int] = field(default_factory=list)
    rtl: bool = False                        # Right-to-left text direction for Persian/Arabic
    language: str = "en"                     # Language code: "en" or "fa"

    # -- persistence ---------------------------------------------------------

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or paths.settings_path()
        settings = cls()
        try:
            data = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            return settings
        except (OSError, ValueError) as exc:
            log.warning("Could not read %s (%s); using defaults", path, exc)
            return settings

        known = {f.name for f in fields(cls)}
        for key, value in data.items():
            if key in known:
                setattr(settings, key, value)
        settings.roots = [r for r in settings.roots if isinstance(r, str)]
        settings.bigdata_paths = [p for p in settings.bigdata_paths if isinstance(p, str)]
        if settings.theme not in VALID_THEMES:
            settings.theme = "dark"
        if settings.row_density not in VALID_DENSITIES:
            settings.row_density = "comfortable"
        if not settings.font_family:
            settings.font_family = "Vazirmatn"
        if settings.language not in ("en", "fa"):
            settings.language = "en"
        return settings

    def save(self, path: Path | None = None) -> None:
        path = path or paths.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), "utf-8")
        os.replace(tmp, path)

    # -- helpers -------------------------------------------------------------

    def add_root(self, folder: str | Path) -> bool:
        resolved = str(Path(folder).expanduser().resolve())
        if resolved in self.roots:
            return False
        self.roots.append(resolved)
        return True

    def remove_root(self, folder: str) -> None:
        self.roots = [r for r in self.roots if r != folder]

    @property
    def max_file_bytes(self) -> int:
        return 0 if self.max_file_size_mb <= 0 else self.max_file_size_mb * 1024 * 1024
