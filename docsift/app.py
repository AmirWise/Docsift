from __future__ import annotations

import logging
import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_NAME, __version__, paths
from .settings import Settings
from .ui import theme
from .ui.fonts import load_project_fonts, pick_family


def _setup_logging() -> None:
    level = os.environ.get("DOCSIFT_LOG", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # pypdf is chatty about malformed files; that's expected in real folders.
    logging.getLogger("pypdf").setLevel(logging.ERROR)


def main(argv: list[str] | None = None) -> int:
    _setup_logging()

    QApplication.setApplicationName(APP_NAME)
    QApplication.setOrganizationName(APP_NAME)
    QApplication.setApplicationVersion(__version__)
    app = QApplication(argv if argv is not None else sys.argv)
    app.setStyle("Fusion")  # same base look everywhere; the stylesheet does the rest
    app.setAttribute(Qt.ApplicationAttribute.AA_DontShowIconsInMenus, True)

    settings = Settings.load()
    loaded = load_project_fonts(paths.fonts_dir())
    family = pick_family(settings.font_family, loaded)
    theme.apply(
        app,
        settings.theme,
        family,
        settings.font_size,
        accent_color=settings.accent_color,
        density=settings.row_density,
    )

    # Import late so a missing FTS5 build reports a friendly error instead of a traceback.
    try:
        from .ui.main_window import MainWindow
        window = MainWindow(settings)
    except RuntimeError as exc:
        QMessageBox.critical(None, APP_NAME, str(exc))
        return 1

    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
