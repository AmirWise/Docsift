from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from ...i18n import tr
from ...settings import Settings
from ...utils import shorten_home


class SettingsDialog(QDialog):
    """Combined settings dialog: general preferences (language, theme, behavior) and folders to index."""

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("settings_dialog_title"))
        self.setModal(True)
        self.resize(580, 560)
        self._roots = list(settings.roots)
        self.run_update = False
        self.language_changed = False
        self.theme_changed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        self.tabs = QTabWidget(self)

        # -- General Tab --
        general_widget = QWidget(self)
        general_layout = QVBoxLayout(general_widget)
        general_layout.setContentsMargins(12, 12, 12, 12)
        general_layout.setSpacing(16)

        gen_group = QGroupBox(tr("tab_general"), general_widget)
        gen_form = QFormLayout(gen_group)
        gen_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        gen_form.setHorizontalSpacing(16)
        gen_form.setVerticalSpacing(12)

        self.lang_combo = QComboBox(gen_group)
        self.lang_combo.addItem("English", "en")
        self.lang_combo.addItem("فارسی (Persian)", "fa")
        current_lang_idx = self.lang_combo.findData(settings.language)
        if current_lang_idx >= 0:
            self.lang_combo.setCurrentIndex(current_lang_idx)

        self.theme_combo = QComboBox(gen_group)
        self.theme_combo.addItem(tr("theme_dark"), "dark")
        self.theme_combo.addItem(tr("theme_light"), "light")
        self.theme_combo.addItem(tr("theme_nord"), "nord")
        self.theme_combo.addItem(tr("theme_paper"), "paper")
        current_theme_idx = self.theme_combo.findData(settings.theme)
        if current_theme_idx >= 0:
            self.theme_combo.setCurrentIndex(current_theme_idx)

        gen_form.addRow(tr("language"), self.lang_combo)
        gen_form.addRow(tr("theme"), self.theme_combo)

        # Behavior options
        options_group = QGroupBox(tr("options_heading"), general_widget)
        opt_form = QFormLayout(options_group)
        opt_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        opt_form.setHorizontalSpacing(16)
        opt_form.setVerticalSpacing(10)

        self.excluded = QLineEdit(", ".join(settings.excluded_dirs), options_group)
        self.excluded.setToolTip(tr("skip_folders_tooltip"))
        self.max_size = QSpinBox(options_group)
        self.max_size.setRange(1, 2000)
        self.max_size.setSuffix(" MB")
        self.max_size.setValue(settings.max_file_size_mb)
        self.fuzzy = QCheckBox(tr("fuzzy_checkbox"), options_group)
        self.fuzzy.setChecked(settings.fuzzy_search)
        self.on_launch = QCheckBox(tr("on_launch_checkbox"), options_group)
        self.on_launch.setChecked(settings.update_on_launch)
        self.auto_watch = QCheckBox(tr("auto_watch_checkbox"), options_group)
        self.auto_watch.setChecked(settings.auto_watch)

        opt_form.addRow(tr("skip_folders_named"), self.excluded)
        opt_form.addRow(tr("skip_files_larger"), self.max_size)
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
        self.language_changed = (new_lang != settings.language)
        self.theme_changed = (new_theme != settings.theme)
        settings.language = new_lang
        settings.rtl = (new_lang == "fa")
        settings.theme = new_theme
        settings.roots = list(self._roots)
        settings.excluded_dirs = [p.strip() for p in self.excluded.text().split(",") if p.strip()]
        settings.max_file_size_mb = self.max_size.value()
        settings.fuzzy_search = self.fuzzy.isChecked()
        settings.update_on_launch = self.on_launch.isChecked()
        settings.auto_watch = self.auto_watch.isChecked()

    # -- internals -----------------------------------------------------------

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
