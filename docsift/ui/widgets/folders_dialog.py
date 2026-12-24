from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from ... import paths
from ...i18n import tr
from ...settings import Settings, VALID_DENSITIES, VALID_THEMES
from ...utils import shorten_home
from .. import fonts as ui_fonts
from .. import theme as ui_theme


def _swatch_icon(bg_hex: str, accent_hex: str) -> QIcon:
    pix = QPixmap(16, 16)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(bg_hex))
    p.setPen(QColor(accent_hex))
    p.drawRoundedRect(1, 1, 14, 14, 4, 4)
    p.setBrush(QColor(accent_hex))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(5, 5, 6, 6)
    p.end()
    return QIcon(pix)


class SettingsDialog(QDialog):
    """Combined settings dialog: appearance (themes, accent, fonts), behavior, and folders."""

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("settings_dialog_title"))
        self.setModal(True)
        self.resize(620, 650)
        self._roots = list(settings.roots)
        self._accent_color = settings.accent_color or ""
        self.run_update = False
        self.language_changed = False
        self.theme_changed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        self.tabs = QTabWidget(self)

        # -- General & Appearance Tab --
        general_widget = QWidget(self)
        general_layout = QVBoxLayout(general_widget)
        general_layout.setContentsMargins(12, 12, 12, 12)
        general_layout.setSpacing(14)

        gen_group = QGroupBox(tr("tab_general"), general_widget)
        gen_form = QFormLayout(gen_group)
        gen_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        gen_form.setHorizontalSpacing(16)
        gen_form.setVerticalSpacing(11)

        self.lang_combo = QComboBox(gen_group)
        self.lang_combo.addItem("English", "en")
        self.lang_combo.addItem("فارسی (Persian)", "fa")
        current_lang_idx = self.lang_combo.findData(settings.language)
        if current_lang_idx >= 0:
            self.lang_combo.setCurrentIndex(current_lang_idx)

        self.theme_combo = QComboBox(gen_group)
        for key in VALID_THEMES:
            pal = ui_theme.PALETTES[key]
            self.theme_combo.addItem(_swatch_icon(pal.bg, pal.accent), tr(f"theme_{key}"), key)
        current_theme_idx = self.theme_combo.findData(settings.theme)
        if current_theme_idx >= 0:
            self.theme_combo.setCurrentIndex(current_theme_idx)

        # Custom accent picker row
        accent_row = QHBoxLayout()
        accent_row.setSpacing(8)
        self.accent_preview = QLabel(gen_group)
        self.accent_preview.setFixedSize(22, 22)
        self.accent_pick_btn = QPushButton(tr("accent_pick"), gen_group)
        self.accent_pick_btn.clicked.connect(self._pick_accent)
        self.accent_reset_btn = QPushButton(tr("accent_reset"), gen_group)
        self.accent_reset_btn.setProperty("flat", True)
        self.accent_reset_btn.clicked.connect(self._reset_accent)
        accent_row.addWidget(self.accent_preview)
        accent_row.addWidget(self.accent_pick_btn)
        accent_row.addWidget(self.accent_reset_btn)
        accent_row.addStretch(1)
        self._refresh_accent_preview()
        self.theme_combo.currentIndexChanged.connect(lambda: self._refresh_accent_preview())

        # Font selector (bundled fonts first with Vazirmatn default, then system fonts)
        self.font_combo = QComboBox(gen_group)
        self.font_combo.setEditable(False)
        bundled_loaded = ui_fonts.clean_font_families(ui_fonts.load_project_fonts(paths.fonts_dir()))
        preferred_order = ["Vazirmatn", "Sahel", "Inter", "JetBrains Mono"]
        ordered_bundled = [f for f in preferred_order if f in bundled_loaded] + [
            f for f in bundled_loaded if f not in preferred_order
        ]
        all_sys = [f for f in QFontDatabase.families() if not f.startswith("@")]
        seen_fonts: set[str] = set()
        for f in ordered_bundled + all_sys:
            if f not in seen_fonts:
                seen_fonts.add(f)
                tag = f"{f}  ★" if f == "Vazirmatn" else f
                self.font_combo.addItem(tag, f)
        target_font = settings.font_family or "Vazirmatn"
        f_idx = self.font_combo.findData(target_font)
        if f_idx >= 0:
            self.font_combo.setCurrentIndex(f_idx)

        self.font_size_spin = QSpinBox(gen_group)
        self.font_size_spin.setRange(8, 18)
        self.font_size_spin.setSuffix(" pt")
        self.font_size_spin.setValue(int(settings.font_size))

        self.density_combo = QComboBox(gen_group)
        for d in VALID_DENSITIES:
            self.density_combo.addItem(tr(f"density_{d}"), d)
        d_idx = self.density_combo.findData(settings.row_density)
        if d_idx >= 0:
            self.density_combo.setCurrentIndex(d_idx)

        gen_form.addRow(tr("language"), self.lang_combo)
        gen_form.addRow(tr("theme"), self.theme_combo)
        gen_form.addRow(tr("accent_color"), accent_row)
        gen_form.addRow(tr("font_family"), self.font_combo)
        gen_form.addRow(tr("font_size"), self.font_size_spin)
        gen_form.addRow(tr("row_density"), self.density_combo)

        # Behavior options
        options_group = QGroupBox(tr("options_heading"), general_widget)
        opt_form = QFormLayout(options_group)
        opt_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        opt_form.setHorizontalSpacing(16)
        opt_form.setVerticalSpacing(10)

        self.excluded = QLineEdit(", ".join(settings.excluded_dirs), options_group)
        self.excluded.setToolTip(tr("skip_folders_tooltip"))
        self.max_size = QSpinBox(options_group)
        self.max_size.setRange(0, 1_000_000)
        self.max_size.setSpecialValueText(tr("unlimited"))
        self.max_size.setSuffix(" MB")
        self.max_size.setValue(max(0, int(settings.max_file_size_mb)))

        self.bd_max_results = QSpinBox(options_group)
        self.bd_max_results.setRange(0, 500_000)
        self.bd_max_results.setSingleStep(500)
        self.bd_max_results.setSpecialValueText(tr("unlimited"))
        self.bd_max_results.setValue(max(0, int(settings.bigdata_max_results)))

        self.fuzzy = QCheckBox(tr("fuzzy_checkbox"), options_group)
        self.fuzzy.setChecked(settings.fuzzy_search)
        self.on_launch = QCheckBox(tr("on_launch_checkbox"), options_group)
        self.on_launch.setChecked(settings.update_on_launch)
        self.auto_watch = QCheckBox(tr("auto_watch_checkbox"), options_group)
        self.auto_watch.setChecked(settings.auto_watch)

        opt_form.addRow(tr("skip_folders_named"), self.excluded)
        opt_form.addRow(tr("skip_files_larger"), self.max_size)
        opt_form.addRow(tr("bd_limit_setting"), self.bd_max_results)
        opt_form.addRow("", self.fuzzy)
        opt_form.addRow("", self.on_launch)
        opt_form.addRow("", self.auto_watch)

        general_layout.addWidget(gen_group)
        general_layout.addWidget(options_group)
        general_layout.addStretch(1)

        # -- Folders Tab --
        folders_widget = QWidget(self)
        folders_layout = QVBoxLayout(folders_widget)
        folders_layout.setContentsMargins(12, 12, 12, 12)
        folders_layout.setSpacing(10)

        heading = QLabel(tr("folders_heading"), folders_widget)
        heading.setProperty("role", "heading")
        hint = QLabel(tr("folders_hint"), folders_widget)
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)

        self.list = QListWidget(folders_widget)
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self._fill_list()

        row = QHBoxLayout()
        add = QPushButton(tr("add_folder_btn"), folders_widget)
        add.clicked.connect(self._add)
        self.remove = QPushButton(tr("remove_folder_btn"), folders_widget)
        self.remove.clicked.connect(self._remove)
        self.remove.setEnabled(False)
        self.list.itemSelectionChanged.connect(lambda: self.remove.setEnabled(bool(self.list.selectedItems())))
        row.addWidget(add)
        row.addWidget(self.remove)
        row.addStretch(1)

        folders_layout.addWidget(heading)
        folders_layout.addWidget(hint)
        folders_layout.addWidget(self.list, 1)
        folders_layout.addLayout(row)

        self.tabs.addTab(general_widget, tr("tab_general"))
        self.tabs.addTab(folders_widget, tr("tab_folders"))

        buttons = QHBoxLayout()
        cancel = QPushButton(tr("cancel"), self)
        cancel.clicked.connect(self.reject)
        save = QPushButton(tr("save"), self)
        save.clicked.connect(self.accept)
        save_update = QPushButton(tr("save_and_update"), self)
        save_update.setProperty("primary", True)
        save_update.clicked.connect(self._accept_and_update)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        buttons.addWidget(save_update)

        layout.addWidget(self.tabs, 1)
        layout.addLayout(buttons)

    # -- api -----------------------------------------------------------------

    def apply_to(self, settings: Settings) -> None:
        new_lang = self.lang_combo.currentData()
        new_theme = self.theme_combo.currentData()
        new_font = self.font_combo.currentData() or "Vazirmatn"
        new_size = self.font_size_spin.value()
        new_density = self.density_combo.currentData() or "comfortable"

        self.language_changed = (new_lang != settings.language)
        self.theme_changed = (
            new_theme != settings.theme
            or self._accent_color != settings.accent_color
            or new_font != settings.font_family
            or new_size != settings.font_size
            or new_density != settings.row_density
        )
        settings.language = new_lang
        settings.rtl = (new_lang == "fa")
        settings.theme = new_theme
        settings.accent_color = self._accent_color
        settings.font_family = new_font
        settings.font_size = new_size
        settings.row_density = new_density
        settings.roots = list(self._roots)
        settings.excluded_dirs = [p.strip() for p in self.excluded.text().split(",") if p.strip()]
        settings.max_file_size_mb = self.max_size.value()
        settings.bigdata_max_results = self.bd_max_results.value()
        settings.fuzzy_search = self.fuzzy.isChecked()
        settings.update_on_launch = self.on_launch.isChecked()
        settings.auto_watch = self.auto_watch.isChecked()

    # -- internals -----------------------------------------------------------

    def _refresh_accent_preview(self) -> None:
        theme_key = self.theme_combo.currentData() or "dark"
        base_pal = ui_theme.PALETTES.get(theme_key, ui_theme.DARK)
        color = self._accent_color or base_pal.accent
        self.accent_preview.setStyleSheet(
            f"background: {color}; border-radius: 6px; border: 1px solid {base_pal.border};"
        )
        self.accent_reset_btn.setVisible(bool(self._accent_color))

    def _pick_accent(self) -> None:
        theme_key = self.theme_combo.currentData() or "dark"
        base_pal = ui_theme.PALETTES.get(theme_key, ui_theme.DARK)
        init = QColor(self._accent_color or base_pal.accent)
        chosen = QColorDialog.getColor(init, self, tr("accent_color"))
        if chosen.isValid():
            self._accent_color = chosen.name()
            self._refresh_accent_preview()
        self.theme_combo.currentIndexChanged.connect(lambda: self._refresh_accent_preview())

    def _reset_accent(self) -> None:
        self._accent_color = ""
        self._refresh_accent_preview()
        self.theme_combo.currentIndexChanged.connect(lambda: self._refresh_accent_preview())

    def _fill_list(self) -> None:
        self.list.clear()
        for root in self._roots:
            item = QListWidgetItem(shorten_home(root))
            item.setData(Qt.ItemDataRole.UserRole, root)
            item.setToolTip(root)
            if not Path(root).is_dir():
                item.setText(f"{shorten_home(root)}  ({tr('missing')})")
            self.list.addItem(item)

    def _add(self) -> None:
        start = self._roots[-1] if self._roots else str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, tr("choose_folder_title"), start)
        if not folder:
            return
        resolved = str(Path(folder).resolve())
        if resolved not in self._roots:
            self._roots.append(resolved)
            self._fill_list()

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            root = item.data(Qt.ItemDataRole.UserRole)
            self._roots = [r for r in self._roots if r != root]
        self._fill_list()

    def _accept_and_update(self) -> None:
        self.run_update = True
        self.accept()


FoldersDialog = SettingsDialog
