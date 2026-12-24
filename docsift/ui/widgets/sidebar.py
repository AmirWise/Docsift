"""Collapsible left navigation sidebar: Library views, Folders, File Types, and Saved Searches."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QToolButton, QVBoxLayout, QWidget,
)

from ...i18n import tr
from ...models import IndexStats, SavedSearch
from ...parsers import FILE_TYPES
from .. import icons, theme

_CHIP_KEYS = {
    "Text": "file_type_text",
    "Markdown": "file_type_markdown",
    "PDF": "file_type_pdf",
    "Word & Docs": "file_type_word",
    "Sheets & Data": "file_type_sheets",
    "Slides": "file_type_slides",
    "Code & Config": "file_type_code",
}


class Sidebar(QFrame):
    view_selected = Signal(str)           # "all" | "pinned" | "recent"
    duplicates_requested = Signal()
    failed_requested = Signal()
    folder_selected = Signal(object)      # str | None
    type_selected = Signal(object)        # tuple[str, ...] | None
    saved_search_selected = Signal(object)  # SavedSearch
    saved_search_deleted = Signal(int)    # search_id

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebarCard")
        self.setFixedWidth(225)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 10, 6, 10)
        outer.setSpacing(6)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget(scroll)
        self._layout = QVBoxLayout(container)
        self._layout.setContentsMargins(4, 2, 4, 2)
        self._layout.setSpacing(4)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)

        # -- Library section --
        self.lbl_views = QLabel(tr("sidebar_views"), container)
        self.lbl_views.setProperty("role", "section")
        self._layout.addWidget(self.lbl_views)

        self.btn_all = self._make_nav_btn(tr("view_all"), checked=True)
        self.btn_pinned = self._make_nav_btn(tr("view_pinned"))
        self.btn_recent = self._make_nav_btn(tr("view_recent"))
        self.btn_all.clicked.connect(lambda: self.view_selected.emit("all"))
        self.btn_pinned.clicked.connect(lambda: self.view_selected.emit("pinned"))
        self.btn_recent.clicked.connect(lambda: self.view_selected.emit("recent"))

        self.btn_duplicates = self._make_action_btn(tr("view_duplicates"))
        self.btn_duplicates.clicked.connect(self.duplicates_requested)
        self.btn_failed = self._make_action_btn(tr("view_failed"))
        self.btn_failed.clicked.connect(self.failed_requested)

        for b in (self.btn_all, self.btn_pinned, self.btn_recent, self.btn_duplicates, self.btn_failed):
            self._layout.addWidget(b)

        # -- Folders section --
        self._layout.addSpacing(8)
        self.lbl_folders = QLabel(tr("sidebar_folders"), container)
        self.lbl_folders.setProperty("role", "section")
        self._layout.addWidget(self.lbl_folders)
        self._folders_box = QVBoxLayout()
        self._folders_box.setSpacing(2)
        self._layout.addLayout(self._folders_box)

        # -- File types section --
        self._layout.addSpacing(8)
        self.lbl_types = QLabel(tr("sidebar_file_types"), container)
        self.lbl_types.setProperty("role", "section")
        self._layout.addWidget(self.lbl_types)
        self._types_box = QVBoxLayout()
        self._types_box.setSpacing(2)
        self._layout.addLayout(self._types_box)

        # -- Saved searches section --
        self._layout.addSpacing(8)
        self.lbl_saved = QLabel(tr("sidebar_saved"), container)
        self.lbl_saved.setProperty("role", "section")
        self._layout.addWidget(self.lbl_saved)
        self._saved_box = QVBoxLayout()
        self._saved_box.setSpacing(2)
        self._layout.addLayout(self._saved_box)

        self._layout.addStretch(1)
        scroll.setWidget(container)
        outer.addWidget(scroll)

        self._last_stats: IndexStats | None = None
        self._saved_items: list[SavedSearch] = []
        self.refresh_theme()

    def _make_nav_btn(self, text: str, checked: bool = False) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setProperty("nav", True)
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._nav_group.addButton(btn)
        return btn

    def _make_action_btn(self, text: str) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setProperty("nav", True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    def refresh_theme(self) -> None:
        pal = theme.current()
        self.btn_all.setIcon(icons.icon("file", pal.accent, 14))
        self.btn_pinned.setIcon(icons.icon("star_filled", pal.warning, 14))
        self.btn_recent.setIcon(icons.icon("clock", pal.text_muted, 14))
        self.btn_duplicates.setIcon(icons.icon("duplicates", pal.text_muted, 14))
        self.btn_failed.setIcon(icons.icon("alert", pal.text_muted, 14))
        if self._last_stats is not None:
            self.update_stats(self._last_stats)

    def retranslate_ui(self) -> None:
        self.lbl_views.setText(tr("sidebar_views"))
        self.lbl_folders.setText(tr("sidebar_folders"))
        self.lbl_types.setText(tr("sidebar_file_types"))
        self.lbl_saved.setText(tr("sidebar_saved"))
        self.btn_all.setText(tr("view_all"))
        self.btn_recent.setText(tr("view_recent"))
        if self._last_stats is not None:
            self.update_stats(self._last_stats)
        else:
            self.btn_pinned.setText(tr("view_pinned"))
            self.btn_duplicates.setText(tr("view_duplicates"))
            self.btn_failed.setText(tr("view_failed"))

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                while item.layout().count():
                    sub = item.layout().takeAt(0).widget()
                    if sub is not None:
                        sub.deleteLater()

    def select_all_view(self) -> None:
        self.btn_all.setChecked(True)

    def update_stats(self, stats: IndexStats) -> None:
        self._last_stats = stats
        pal = theme.current()

        self.btn_all.setText(f"{tr('view_all')}  ({stats.documents:,})")
        self.btn_pinned.setText(
            f"{tr('view_pinned')}  ({stats.pinned})" if stats.pinned else tr("view_pinned")
        )
        self.btn_duplicates.setText(
            f"{tr('view_duplicates')}  ({stats.duplicates})" if stats.duplicates else tr("view_duplicates")
        )
        self.btn_failed.setText(
            f"{tr('view_failed')}  ({stats.failed})" if stats.failed else tr("view_failed")
        )

        # Folders
        self._clear_layout(self._folders_box)
        all_f = QPushButton(tr("all_folders"), self)
        all_f.setProperty("nav", True)
        all_f.setIcon(icons.icon("folder", pal.text_muted, 13))
        all_f.setCursor(Qt.CursorShape.PointingHandCursor)
        all_f.clicked.connect(lambda: self.folder_selected.emit(None))
        self._folders_box.addWidget(all_f)

        for root in stats.roots:
            name = Path(root).name or root
            btn = QPushButton(name, self)
            btn.setProperty("nav", True)
            btn.setToolTip(root)
            btn.setIcon(icons.icon("folder", pal.accent, 13))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, r=root: self.folder_selected.emit(r))
            self._folders_box.addWidget(btn)

        # File types with counts
        self._clear_layout(self._types_box)
        for ft in FILE_TYPES:
            cnt = sum(stats.by_ext.get(ext, 0) for ext in ft.extensions)
            if cnt == 0:
                continue
            key = _CHIP_KEYS.get(ft.label)
            label = tr(key) if key else ft.label
            btn = QPushButton(f"{label}  ({cnt:,})", self)
            btn.setProperty("nav", True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, exts=ft.extensions: self.type_selected.emit(exts))
            self._types_box.addWidget(btn)

    def set_saved_searches(self, items: list[SavedSearch]) -> None:
        self._saved_items = items
        self._clear_layout(self._saved_box)
        self.lbl_saved.setVisible(bool(items))
        pal = theme.current()
        for item in items:
            row = QHBoxLayout()
            row.setSpacing(2)
            btn = QPushButton(item.name, self)
            btn.setProperty("nav", True)
            btn.setIcon(icons.icon("bookmark", pal.accent, 13))
            btn.setToolTip(item.query or "(filters)")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, s=item: self.saved_search_selected.emit(s))

            del_btn = QToolButton(self)
            del_btn.setText("×")
            del_btn.setToolTip(tr("delete_saved"))
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.clicked.connect(lambda _=False, sid=item.id: self.saved_search_deleted.emit(sid))

            row.addWidget(btn, 1)
            row.addWidget(del_btn)
            self._saved_box.addLayout(row)
