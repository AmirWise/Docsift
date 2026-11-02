"""Colours and the application stylesheet.

Everything visual that isn't a custom-painted widget is driven from here, so
tweaking the look means editing a palette or the QSS template below.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from string import Template

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Palette:
    name: str
    bg: str
    surface: str
    surface_alt: str
    border: str
    hover: str
    text: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_soft: str
    accent_strong: str
    accent_text: str
    highlight_bg: str
    highlight_fg: str
    danger: str
    scroll: str


DARK = Palette(
    name="dark",
    bg="#0f1117", surface="#161922", surface_alt="#1e2230", border="#2a3142", hover="#242a3a",
    text="#f1f5f9", text_muted="#94a3b8",
    accent="#3b82f6", accent_hover="#60a5fa", accent_soft="#1e293b", accent_strong="#93c5fd",
    accent_text="#ffffff", highlight_bg="#713f12", highlight_fg="#fef08a",
    danger="#ef4444", scroll="#334155",
)

LIGHT = Palette(
    name="light",
    bg="#f8fafc", surface="#ffffff", surface_alt="#f1f5f9", border="#e2e8f0", hover="#e2e8f0",
    text="#0f172a", text_muted="#64748b",
    accent="#2563eb", accent_hover="#1d4ed8", accent_soft="#eff6ff", accent_strong="#1e40af",
    accent_text="#ffffff", highlight_bg="#fef08a", highlight_fg="#713f12",
    danger="#dc2626", scroll="#cbd5e1",
)

_TYPE_COLOURS = {
    # Documents
    ".pdf": "#ef4444",
    ".docx": "#3b82f6",
    ".odt": "#0284c7",
    ".epub": "#a855f7",
    # Text & Notes
    ".txt": "#06b6d4",
    ".text": "#06b6d4",
    ".rtf": "#06b6d4",
    ".log": "#64748b",
    ".md": "#8b5cf6",
    ".markdown": "#8b5cf6",
    # Sheets & Data
    ".xlsx": "#10b981",
    ".csv": "#10b981",
    ".tsv": "#10b981",
    # Presentations
    ".pptx": "#f97316",
    # Code & Scripts
    ".py": "#eab308",
    ".js": "#f59e0b",
    ".jsx": "#f59e0b",
    ".ts": "#3b82f6",
    ".tsx": "#3b82f6",
    ".html": "#ea580c",
    ".htm": "#ea580c",
    ".css": "#06b6d4",
    ".sql": "#ec4899",
    ".sh": "#22c55e",
    ".bat": "#22c55e",
    ".ps1": "#22c55e",
    # Config & Markup
    ".json": "#14b8a6",
    ".yaml": "#14b8a6",
    ".yml": "#14b8a6",
    ".toml": "#14b8a6",
    ".xml": "#f43f5e",
    ".ini": "#64748b",
    ".cfg": "#64748b",
    ".env": "#64748b",
    ".tex": "#8b5cf6",
}


_current: Palette = DARK
_font_family: str = ""
_font_size: int = 10


def current() -> Palette:
    return _current


def palette_named(name: str) -> Palette:
    return LIGHT if name == "light" else DARK


def type_color(ext: str) -> str:
    return _TYPE_COLOURS.get(ext.lower(), "#7a8394")


def apply(app: QApplication, name: str, font_family: str = "", font_size: int = 10) -> None:
    global _current, _font_family, _font_size
    _current = palette_named(name)
    _font_family = font_family
    _font_size = font_size

    font = QFont(font_family) if font_family else QFont(app.font())
    font.setPointSize(font_size)
    app.setFont(font)

    app.setPalette(_qpalette(_current))
    app.setStyleSheet(stylesheet(_current, font_family, font_size))


def switch(app: QApplication, name: str) -> None:
    apply(app, name, _font_family, _font_size)


def _qpalette(p: Palette) -> QPalette:
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: p.bg,
        QPalette.ColorRole.WindowText: p.text,
        QPalette.ColorRole.Base: p.surface,
        QPalette.ColorRole.AlternateBase: p.surface_alt,
        QPalette.ColorRole.Text: p.text,
        QPalette.ColorRole.Button: p.surface_alt,
        QPalette.ColorRole.ButtonText: p.text,
        QPalette.ColorRole.Highlight: p.accent,
        QPalette.ColorRole.HighlightedText: p.accent_text,
        QPalette.ColorRole.ToolTipBase: p.surface,
        QPalette.ColorRole.ToolTipText: p.text,
        QPalette.ColorRole.PlaceholderText: p.text_muted,
        QPalette.ColorRole.Link: p.accent,
    }
    for role, colour in roles.items():
        pal.setColor(role, QColor(colour))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(p.text_muted))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(p.text_muted))
    return pal


_QSS = Template("""
QWidget {
    background: $bg;
    color: $text;
    $font_rule
}
QMainWindow, QDialog, QMessageBox { background: $bg; }
QFrame[card="true"] {
    background: $surface;
    border: 1px solid $border;
    border-radius: 14px;
}
QFrame[card="true"] > QWidget { background: transparent; }
QFrame[role="divider"] { background: $border; border: none; max-height: 1px; min-height: 1px; }

QLabel { background: transparent; border: none; }
QLabel[role="muted"] { color: $text_muted; }
QLabel[role="brand"] { font-size: ${size_xl}pt; font-weight: 700; }
QLabel[role="title"] { font-size: ${size_lg}pt; font-weight: 600; }
QLabel[role="heading"] { font-size: ${size_md}pt; font-weight: 600; }
QLabel[role="empty-title"] { font-size: ${size_lg}pt; font-weight: 600; }
QLabel[role="empty-glyph"] {
    font-size: ${size_glyph}pt; color: $accent; background: $accent_soft;
    border-radius: 32px; min-width: 64px; max-width: 64px; min-height: 64px; max-height: 64px;
}
QLabel[role="pill"] {
    background: $surface_alt; color: $text_muted; border: 1px solid $border;
    border-radius: 9px; padding: 2px 8px;
}

QLineEdit {
    background: $surface_alt; border: 1px solid $border; border-radius: 10px;
    padding: 7px 10px; selection-background-color: $accent; selection-color: $accent_text;
}
QLineEdit:focus { border: 1px solid $accent; }
QLineEdit#searchField {
    background: $surface; font-size: ${size_search}pt; padding: 12px 16px;
    border: 1px solid $border; border-radius: 16px;
}
QLineEdit#searchField:focus { border: 2px solid $accent; padding: 11px 15px; }

QPushButton {
    background: $surface_alt; color: $text; border: 1px solid $border;
    border-radius: 9px; padding: 7px 14px;
}
QPushButton:hover { background: $hover; }
QPushButton:pressed { background: $border; }
QPushButton:disabled { color: $text_muted; }
QPushButton[primary="true"] { background: $accent; color: $accent_text; border: none; font-weight: 600; }
QPushButton[primary="true"]:hover { background: $accent_hover; }
QPushButton[primary="true"]:disabled { background: $accent_soft; color: $text_muted; }
QPushButton[danger="true"] { color: $danger; }
QPushButton[flat="true"] { background: transparent; border: none; color: $accent; padding: 4px 8px; }
QPushButton[flat="true"]:hover { background: $accent_soft; }

QToolButton {
    background: transparent; color: $text; border: 1px solid transparent;
    border-radius: 9px; padding: 6px 10px;
}
QToolButton:hover { background: $hover; }
QToolButton::menu-indicator { image: none; width: 0; }
QToolButton[chip="true"] {
    background: $surface_alt; color: $text_muted; border: 1px solid $border;
    border-radius: 14px; padding: 4px 12px;
}
QToolButton[chip="true"]:hover { color: $text; background: $hover; }
QToolButton[chip="true"]:checked {
    background: $accent_soft; border-color: $accent; color: $accent_strong; font-weight: 600;
}
QToolButton[icon="true"] {
    background: $surface_alt; border: 1px solid $border; border-radius: 9px;
    padding: 5px 9px; font-size: ${size_md}pt;
}

QComboBox {
    background: $surface_alt; border: 1px solid $border; border-radius: 9px;
    padding: 5px 26px 5px 10px; min-height: 18px;
}
QComboBox:hover { background: $hover; }
QComboBox:on { border-color: $accent; }
QComboBox::drop-down { border: none; width: 22px; subcontrol-origin: padding; subcontrol-position: center right; }
QComboBox::down-arrow {
    image: none; width: 0; height: 0; margin-right: 8px;
    border-left: 4px solid transparent; border-right: 4px solid transparent; border-top: 5px solid $text_muted;
}
QComboBox QAbstractItemView {
    background: $surface; border: 1px solid $border; border-radius: 10px; padding: 4px;
    outline: none; selection-background-color: $accent_soft; selection-color: $text;
}
QComboBox QAbstractItemView::item { padding: 6px 8px; border-radius: 6px; min-height: 22px; }

QListView { background: transparent; border: none; outline: none; }
QListView::item { border: none; }
QListWidget { background: $surface_alt; border: 1px solid $border; border-radius: 10px; padding: 4px; }
QListWidget::item { padding: 7px 8px; border-radius: 6px; color: $text; }
QListWidget::item:hover { background: $hover; }
QListWidget::item:selected { background: $accent_soft; color: $text; }

QTextEdit, QPlainTextEdit {
    background: $surface_alt; border: 1px solid $border; border-radius: 10px; padding: 10px;
    selection-background-color: $accent; selection-color: $accent_text;
}
QTextEdit#previewBody { line-height: 150%; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 2px 2px 0; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: $text_muted; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 0 2px 2px 2px; }
QScrollBar::handle:horizontal { background: $scroll; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: $text_muted; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QSplitter::handle { background: transparent; }
QSplitter::handle:horizontal { width: 12px; }

QProgressBar {
    background: $surface_alt; border: none; border-radius: 4px;
    max-height: 8px; min-height: 8px; text-align: center; color: transparent;
}
QProgressBar::chunk { background: $accent; border-radius: 4px; }

QMenu { background: $surface; border: 1px solid $border; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 6px 24px 6px 12px; border-radius: 6px; }
QMenu::item:selected { background: $accent_soft; color: $text; }
QMenu::item:disabled { color: $text_muted; }
QMenu::separator { height: 1px; background: $border; margin: 4px 6px; }

QToolTip {
    background: $surface; color: $text; border: 1px solid $border; border-radius: 6px; padding: 5px 8px;
}

QCheckBox { spacing: 8px; background: transparent; }
QCheckBox::indicator {
    width: 16px; height: 16px; border-radius: 5px; border: 1px solid $border; background: $surface_alt;
}
QCheckBox::indicator:hover { border-color: $accent; }
QCheckBox::indicator:checked { background: $accent; border-color: $accent; }

QSpinBox {
    background: $surface_alt; border: 1px solid $border; border-radius: 8px; padding: 5px 8px;
}
QSpinBox:focus { border-color: $accent; }
QSpinBox::up-button, QSpinBox::down-button { width: 0; border: none; }

QGroupBox {
    border: 1px solid $border; border-radius: 10px; margin-top: 12px; padding: 12px 8px 6px 8px;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: $text_muted; }

QDialogButtonBox QPushButton { min-width: 80px; }
QMessageBox QLabel { padding: 4px; }
""")


def stylesheet(p: Palette, font_family: str, font_size: int) -> str:
    font_rule = f'font-family: "{font_family}";' if font_family else ""
    return _QSS.substitute(
        **asdict(p),
        font_rule=font_rule,
        size_md=font_size + 1,
        size_lg=font_size + 4,
        size_xl=font_size + 5,
        size_search=font_size + 4,
        size_glyph=font_size + 14,
    )
