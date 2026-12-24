"""Modern color palettes and QSS styling for Docsift."""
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
    warning: str
    success: str
    scroll: str


DARK = Palette(
    name="dark",
    bg="#0d1017", surface="#141821", surface_alt="#1c222e", border="#2f394c", hover="#252c3b",
    text="#f8fafc", text_muted="#a9b7cc",
    accent="#3b82f6", accent_hover="#60a5fa", accent_soft="#1c2f4f", accent_strong="#93c5fd",
    accent_text="#ffffff", highlight_bg="#854d0e", highlight_fg="#fef08a",
    danger="#f87171", warning="#fbbf24", success="#34d399", scroll="#3d4961",
)

LIGHT = Palette(
    name="light",
    bg="#eef1f6", surface="#ffffff", surface_alt="#f8fafc", border="#cbd5e1", hover="#e2e8f0",
    text="#0f172a", text_muted="#475569",
    accent="#2563eb", accent_hover="#1d4ed8", accent_soft="#dbeafe", accent_strong="#1d4ed8",
    accent_text="#ffffff", highlight_bg="#fef08a", highlight_fg="#713f12",
    danger="#dc2626", warning="#d97706", success="#059669", scroll="#94a3b8",
)

NORD = Palette(
    name="nord",
    bg="#141923", surface="#1b2230", surface_alt="#232c3e", border="#36435e", hover="#2c374e",
    text="#f1f5f9", text_muted="#a6b5cc",
    accent="#38bdf8", accent_hover="#7dd3fc", accent_soft="#1a344c", accent_strong="#bae6fd",
    accent_text="#082032", highlight_bg="#854d0e", highlight_fg="#fef08a",
    danger="#f87171", warning="#fbbf24", success="#34d399", scroll="#475778",
)

PAPER = Palette(
    name="paper",
    bg="#f2ede4", surface="#fcfaf6", surface_alt="#f5f0e6", border="#d6ccc0", hover="#e8dfd2",
    text="#1c1917", text_muted="#57534e",
    accent="#0d9488", accent_hover="#0f766e", accent_soft="#dff5f2", accent_strong="#0f766e",
    accent_text="#ffffff", highlight_bg="#fde68a", highlight_fg="#713f12",
    danger="#dc2626", warning="#d97706", success="#059669", scroll="#b8ae9f",
)

EMERALD = Palette(
    name="emerald",
    bg="#0a1410", surface="#101f19", surface_alt="#182d25", border="#2a473b", hover="#203b30",
    text="#f0fdf4", text_muted="#9ec5b6",
    accent="#10b981", accent_hover="#34d399", accent_soft="#14382a", accent_strong="#6ee7b7",
    accent_text="#042419", highlight_bg="#065f46", highlight_fg="#a7f3d0",
    danger="#f87171", warning="#fbbf24", success="#34d399", scroll="#375c4d",
)

VIOLET = Palette(
    name="violet",
    bg="#0d0c18", surface="#151326", surface_alt="#1f1c38", border="#363059", hover="#29254a",
    text="#f5f3ff", text_muted="#b2a9d6",
    accent="#8b5cf6", accent_hover="#a78bfa", accent_soft="#281f4d", accent_strong="#c4b5fd",
    accent_text="#ffffff", highlight_bg="#5b21b6", highlight_fg="#ede9fe",
    danger="#fb7185", warning="#fbbf24", success="#34d399", scroll="#473f73",
)

CRIMSON = Palette(
    name="crimson",
    bg="#140c10", surface="#1d1217", surface_alt="#291a21", border="#492e3a", hover="#36222b",
    text="#fff1f2", text_muted="#cfa4b2",
    accent="#f43f5e", accent_hover="#fb7185", accent_soft="#401725", accent_strong="#fda4af",
    accent_text="#ffffff", highlight_bg="#9f1239", highlight_fg="#ffe4e6",
    danger="#fb7185", warning="#fbbf24", success="#34d399", scroll="#5e3c4b",
)

AMBER = Palette(
    name="amber",
    bg="#13100a", surface="#1d180f", surface_alt="#292216", border="#4a3e28", hover="#362c1c",
    text="#fffbeb", text_muted="#ccc0a3",
    accent="#f59e0b", accent_hover="#fbbf24", accent_soft="#3d2c12", accent_strong="#fde68a",
    accent_text="#1f1404", highlight_bg="#78350f", highlight_fg="#fef3c7",
    danger="#f87171", warning="#fbbf24", success="#34d399", scroll="#5e4f34",
)

PALETTES = {
    "dark": DARK,
    "light": LIGHT,
    "nord": NORD,
    "paper": PAPER,
    "emerald": EMERALD,
    "violet": VIOLET,
    "crimson": CRIMSON,
    "amber": AMBER,
}

_TYPE_COLOURS = {
    ".pdf": "#ef4444",
    ".docx": "#3b82f6",
    ".odt": "#0284c7",
    ".epub": "#a855f7",
    ".txt": "#06b6d4",
    ".text": "#06b6d4",
    ".rtf": "#06b6d4",
    ".log": "#64748b",
    ".md": "#8b5cf6",
    ".markdown": "#8b5cf6",
    ".xlsx": "#10b981",
    ".csv": "#10b981",
    ".tsv": "#10b981",
    ".pptx": "#f97316",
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
_font_family: str = "Vazirmatn"
_font_size: int = 10
_accent_override: str = ""
_density: str = "comfortable"


def current() -> Palette:
    return _current


def palette_named(name: str, accent_override: str = "") -> Palette:
    base = PALETTES.get(name, DARK)
    return with_accent(base, accent_override)


def with_accent(base: Palette, hex_color: str) -> Palette:
    """Apply an optional custom accent hex color harmoniously onto any palette."""
    if not hex_color:
        return base
    c = QColor(hex_color)
    if not c.isValid():
        return base
    is_light_bg = QColor(base.bg).lightness() > 140
    hover_c = c.darker(115) if is_light_bg else c.lighter(120)
    surf_c = QColor(base.surface)
    # Mix surface + accent for crisp soft pill background
    soft_r = int(surf_c.red() * 0.82 + c.red() * 0.18)
    soft_g = int(surf_c.green() * 0.82 + c.green() * 0.18)
    soft_b = int(surf_c.blue() * 0.82 + c.blue() * 0.18)
    soft_hex = f"#{soft_r:02x}{soft_g:02x}{soft_b:02x}"
    strong_c = c.darker(135) if is_light_bg else c.lighter(138)
    luma = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
    accent_text = "#0f172a" if luma > 165 else "#ffffff"
    return Palette(
        name=base.name,
        bg=base.bg,
        surface=base.surface,
        surface_alt=base.surface_alt,
        border=base.border,
        hover=base.hover,
        text=base.text,
        text_muted=base.text_muted,
        accent=c.name(),
        accent_hover=hover_c.name(),
        accent_soft=soft_hex,
        accent_strong=strong_c.name(),
        accent_text=accent_text,
        highlight_bg=base.highlight_bg,
        highlight_fg=base.highlight_fg,
        danger=base.danger,
        warning=base.warning,
        success=base.success,
        scroll=base.scroll,
    )


def type_color(ext: str) -> str:
    return _TYPE_COLOURS.get(ext.lower(), "#7a8394")


def apply(
    app: QApplication,
    name: str,
    font_family: str = "",
    font_size: int = 10,
    accent_color: str = "",
    density: str = "comfortable",
) -> None:
    global _current, _font_family, _font_size, _accent_override, _density
    _font_family = font_family
    _font_size = font_size
    _accent_override = accent_color or ""
    _density = density if density in ("compact", "comfortable", "spacious") else "comfortable"
    _current = palette_named(name, _accent_override)

    font = QFont(font_family) if font_family else QFont(app.font())
    font.setPointSize(font_size)
    app.setFont(font)

    app.setPalette(_qpalette(_current))
    app.setStyleSheet(stylesheet(_current, font_family, font_size, _density))


def switch(app: QApplication, name: str, accent_color: str | None = None) -> None:
    eff_accent = _accent_override if accent_color is None else accent_color
    apply(app, name, _font_family, _font_size, eff_accent, _density)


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
    border-radius: 10px;
}
QFrame[card="true"] > QWidget { background: transparent; }
QFrame#topToolbar {
    background: $surface;
    border: none;
    border-bottom: 1px solid $border;
}
QFrame#searchFrame {
    background: $surface;
    border: 1px solid $border;
    border-radius: 10px;
}
QFrame#searchFrame:focus-within {
    border: 1.5px solid $accent;
}
QFrame#sidebarCard {
    background: $surface;
    border: 1px solid $border;
    border-radius: 10px;
}
QFrame#modePill {
    background: $surface_alt;
    border: 1px solid $border;
    border-radius: 9px;
}
QFrame[role="divider"] { background: $border; border: none; max-height: 1px; min-height: 1px; }

QLabel { background: transparent; border: none; }
QLabel[role="muted"] { color: $text_muted; }
QLabel[role="brand"] { font-size: ${size_xl}pt; font-weight: 700; letter-spacing: -0.3px; }
QLabel[role="title"] { font-size: ${size_lg}pt; font-weight: 600; }
QLabel[role="heading"] { font-size: ${size_md}pt; font-weight: 600; }
QLabel[role="section"] {
    font-size: ${size_sm}pt; font-weight: 700; color: $text_muted;
    text-transform: uppercase; letter-spacing: 0.6px; padding: 4px 6px 2px 6px;
}
QLabel[role="empty-title"] { font-size: ${size_lg}pt; font-weight: 600; }
QLabel[role="empty-glyph"] {
    font-size: ${size_glyph}pt; color: $accent; background: $accent_soft;
    border-radius: 32px; min-width: 64px; max-width: 64px; min-height: 64px; max-height: 64px;
}
QLabel[role="pill"] {
    background: $surface_alt; color: $text_muted; border: 1px solid $border;
    border-radius: 8px; padding: 2px 8px; font-size: ${size_sm}pt;
}
QLabel[role="badge-accent"] {
    background: $accent_soft; color: $accent_strong; border: 1px solid $border;
    border-radius: 8px; padding: 2px 8px; font-size: ${size_sm}pt; font-weight: 600;
}

QLineEdit {
    background: $surface_alt; border: 1px solid $border; border-radius: 10px;
    padding: 7px 10px; selection-background-color: $accent; selection-color: $accent_text;
}
QLineEdit:focus { border: 1px solid $accent; }
QLineEdit#searchField {
    background: transparent; font-size: ${size_search}pt; padding: 10px 6px;
    border: none; border-radius: 0px;
}

QPushButton {
    background: $surface_alt; color: $text; border: 1px solid $border;
    border-radius: 8px; padding: 5px 12px; font-weight: 500;
}
QPushButton:hover { background: $hover; border-color: $accent; }
QPushButton:pressed { background: $border; }
QPushButton:disabled { color: $text_muted; border-color: $border; opacity: 0.6; }
QPushButton[primary="true"] { background: $accent; color: $accent_text; border: none; font-weight: 600; }
QPushButton[primary="true"]:hover { background: $accent_hover; }
QPushButton[primary="true"]:disabled { background: $accent_soft; color: $text_muted; }
QPushButton[success="true"] { background: $success; color: #052e16; border: none; font-weight: 700; }
QPushButton[success="true"]:hover { opacity: 0.9; }
QPushButton[danger="true"] { color: $danger; border-color: $danger; background: transparent; }
QPushButton[danger="true"]:hover { background: $hover; }
QPushButton[checked_edit="true"] { background: $accent_soft; color: $accent_strong; border: 1.5px solid $accent; font-weight: 600; }
QPushButton[flat="true"] { background: transparent; border: none; color: $accent; padding: 4px 8px; }
QPushButton[flat="true"]:hover { background: $accent_soft; border-radius: 7px; }
QPushButton[nav="true"] {
    background: transparent; border: none; border-radius: 8px;
    padding: 6px 10px; text-align: left; font-weight: 500; color: $text;
}
QPushButton[nav="true"]:hover { background: $hover; }
QPushButton[nav="true"]:checked { background: $accent_soft; color: $accent_strong; font-weight: 600; }

QToolButton {
    background: transparent; color: $text; border: 1px solid transparent;
    border-radius: 8px; padding: 5px 8px;
}
QToolButton:hover { background: $hover; }
QToolButton::menu-indicator { image: none; width: 0; }
QToolButton[chip="true"] {
    background: $surface_alt; color: $text_muted; border: 1px solid $border;
    border-radius: 13px; padding: 4px 11px; font-size: ${size_sm}pt;
}
QToolButton[chip="true"]:hover { color: $text; background: $hover; }
QToolButton[chip="true"]:checked {
    background: $accent_soft; border-color: $accent; color: $accent_strong; font-weight: 600;
}
QToolButton[mode="true"] {
    background: $surface_alt; color: $text_muted; border: 1px solid $border;
    border-radius: 7px; padding: 4px 8px; font-size: ${size_sm}pt; font-weight: 600;
}
QToolButton[mode="true"]:hover { color: $text; background: $hover; }
QToolButton[mode="true"]:checked {
    background: $accent_soft; border-color: $accent; color: $accent_strong;
}
QToolButton[icon="true"] {
    background: $surface_alt; border: 1px solid $border; border-radius: 9px;
    padding: 5px 9px; font-size: ${size_md}pt;
}
QToolButton[icon="true"]:hover { background: $hover; border-color: $accent; }

QComboBox {
    background: $surface_alt; border: 1px solid $border; border-radius: 9px;
    padding: 4px 24px 4px 10px; min-height: 20px;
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

QPlainTextEdit, QTextBrowser, QTextEdit {
    background: $surface_alt; border: 1px solid $border; border-radius: 10px; padding: 10px;
    selection-background-color: $accent; selection-color: $accent_text;
}

QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 2px 2px 0; }
QScrollBar::handle:vertical { background: $scroll; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: $text_muted; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 0 2px 2px 2px; }
QScrollBar::handle:horizontal { background: $scroll; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: $text_muted; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QSplitter::handle { background: transparent; }
QSplitter::handle:horizontal { width: 10px; }

QProgressBar {
    background: $surface_alt; border: none; border-radius: 4px;
    max-height: 6px; min-height: 6px; text-align: center; color: transparent;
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

QTabWidget::pane { border: 1px solid $border; border-radius: 10px; background: $surface; padding: 6px; }
QTabBar::tab {
    background: $surface_alt; color: $text_muted; border: 1px solid $border;
    border-radius: 8px; padding: 6px 14px; margin-right: 4px;
}
QTabBar::tab:selected { background: $accent_soft; color: $accent_strong; border-color: $accent; font-weight: 600; }

QGroupBox {
    border: 1px solid $border; border-radius: 10px; margin-top: 12px; padding: 12px 8px 6px 8px;
}
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: $text_muted; }

QDialogButtonBox QPushButton { min-width: 80px; }
QMessageBox QLabel { padding: 4px; }

QTableView {
    background: $surface;
    alternate-background-color: $surface_alt;
    color: $text;
    gridline-color: $border;
    border: 1px solid $border;
    border-radius: 12px;
    selection-background-color: $accent_soft;
    selection-color: $text;
}
QTableView::item { padding: ${cell_pad_v}px ${cell_pad_h}px; }
QHeaderView::section {
    background: $surface_alt;
    color: $text_muted;
    border: none;
    border-right: 1px solid $border;
    border-bottom: 1.5px solid $border;
    padding: ${hdr_pad_v}px 10px;
    font-weight: 700;
}
QTableCornerButton::section {
    background: $surface_alt;
    border: none;
    border-right: 1px solid $border;
    border-bottom: 1.5px solid $border;
}
QToolButton[segment="true"] {
    background: transparent;
    color: $text_muted;
    border: none;
    border-radius: 8px;
    padding: 5px 14px;
    font-weight: 600;
}
QToolButton[segment="true"]:hover { color: $text; background: $hover; }
QToolButton[segment="true"]:checked {
    background: $accent;
    color: $accent_text;
}
""")


def stylesheet(
    p: Palette,
    font_family: str,
    font_size: int,
    density: str = "comfortable",
) -> str:
    font_rule = f'font-family: "{font_family}";' if font_family else ""
    cell_pad_v, cell_pad_h, hdr_pad_v = {
        "compact": (2, 7, 4),
        "comfortable": (5, 9, 7),
        "spacious": (8, 12, 9),
    }.get(density, (5, 9, 7))
    return _QSS.substitute(
        **asdict(p),
        font_rule=font_rule,
        size_sm=max(font_size - 1, 8),
        size_md=font_size + 1,
        size_lg=font_size + 3,
        size_xl=font_size + 5,
        size_search=font_size + 3,
        size_glyph=font_size + 14,
        cell_pad_v=cell_pad_v,
        cell_pad_h=cell_pad_h,
        hdr_pad_v=hdr_pad_v,
    )
