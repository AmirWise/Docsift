from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QToolButton, QWidget

from ...i18n import tr
from ...models import SearchFilters, SortOrder
from ...parsers import FILE_TYPES

DAY = 86400
KB, MB = 1024, 1024 * 1024


def _modified_options() -> list[tuple[str, str, int | None]]:
    return [
        ("any_time", tr("any_time"), None),
        ("past_24_hours", tr("past_24_hours"), DAY),
        ("past_week", tr("past_week"), 7 * DAY),
        ("past_month", tr("past_month"), 30 * DAY),
        ("past_year", tr("past_year"), 365 * DAY),
    ]


def _size_options() -> list[tuple[str, str, int | None, int | None]]:
    return [
        ("any_size", tr("any_size"), None, None),
        ("under_100_kb", tr("under_100_kb"), None, 100 * KB),
        ("100_kb_1_mb", tr("100_kb_1_mb"), 100 * KB, MB),
        ("1_10_mb", tr("1_10_mb"), MB, 10 * MB),
        ("over_10_mb", tr("over_10_mb"), 10 * MB, None),
    ]


def _sort_options() -> list[tuple[str, str, SortOrder]]:
    return [
        ("relevance", tr("relevance"), SortOrder.RELEVANCE),
        ("most_hits", tr("most_hits"), SortOrder.HITS),
        ("last_modified", tr("last_modified"), SortOrder.MODIFIED),
        ("name", tr("name"), SortOrder.NAME),
        ("size", tr("size"), SortOrder.SIZE),
    ]


_CHIP_KEYS = {
    "Text": "file_type_text",
    "Markdown": "file_type_markdown",
    "PDF": "file_type_pdf",
    "Word & Docs": "file_type_word",
    "Sheets & Data": "file_type_sheets",
    "Slides": "file_type_slides",
    "Code & Config": "file_type_code",
}


class FilterBar(QWidget):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(6)

        self._chips: list[tuple[QToolButton, tuple[str, ...]]] = []
        self._chip_types: list[tuple[QToolButton, object]] = []
        for file_type in FILE_TYPES:
            chip = QToolButton(self)
            key = _CHIP_KEYS.get(file_type.label)
            chip.setText(tr(key) if key else file_type.label)
            chip.setCheckable(True)
            chip.setProperty("chip", True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(", ".join(file_type.extensions))
            chip.toggled.connect(self._emit)
            layout.addWidget(chip)
            self._chips.append((chip, file_type.extensions))
            self._chip_types.append((chip, file_type))

        layout.addSpacing(4)

        self.folder_label = QLabel(tr("folder"), self)
        self.folder_label.setProperty("role", "muted")
        layout.addWidget(self.folder_label)
        self.folder = QComboBox(self)
        self.folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.folder.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.folder.addItem(tr("all_folders"), None)
        layout.addWidget(self.folder)

        self.modified_label = QLabel(tr("modified"), self)
        self.modified_label.setProperty("role", "muted")
        layout.addWidget(self.modified_label)
        self.modified = QComboBox(self)
        self.modified.setCursor(Qt.CursorShape.PointingHandCursor)
        self.modified.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for _key, label, seconds in _modified_options():
            self.modified.addItem(label, seconds)
        layout.addWidget(self.modified)

        self.size_label = QLabel(tr("size"), self)
        self.size_label.setProperty("role", "muted")
        layout.addWidget(self.size_label)
        self.size = QComboBox(self)
        self.size.setCursor(Qt.CursorShape.PointingHandCursor)
        self.size.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for _key, label, lo, hi in _size_options():
            self.size.addItem(label, (lo, hi))
        layout.addWidget(self.size)

        layout.addStretch(1)

        self.reset_button = QPushButton(tr("reset_filters"), self)
        self.reset_button.setProperty("flat", True)
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.clicked.connect(self.reset)
        self.reset_button.setVisible(False)
        layout.addWidget(self.reset_button)

        self.sort_label = QLabel(tr("sort_by"), self)
        self.sort_label.setProperty("role", "muted")
        layout.addWidget(self.sort_label)
        self.sort = QComboBox(self)
        self.sort.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sort.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        for _key, label, order in _sort_options():
            self.sort.addItem(label, order)
        layout.addWidget(self.sort)

        self._pinned_only = False

        for combo in (self.folder, self.modified, self.size, self.sort):
            combo.currentIndexChanged.connect(self._emit)

    def retranslate_ui(self) -> None:
        for chip, file_type in self._chip_types:
            key = _CHIP_KEYS.get(file_type.label)
            chip.setText(tr(key) if key else file_type.label)

        self.folder_label.setText(tr("folder"))
        self.modified_label.setText(tr("modified"))
        self.size_label.setText(tr("size"))
        self.sort_label.setText(tr("sort_by"))
        self.reset_button.setText(tr("reset_filters"))

        if self.folder.count() > 0:
            self.folder.setItemText(0, tr("all_folders"))

        for combo, options_fn in (
            (self.modified, lambda: [(lbl, sec) for _, lbl, sec in _modified_options()]),
            (self.size, lambda: [(lbl, (lo, hi)) for _, lbl, lo, hi in _size_options()]),
            (self.sort, lambda: [(lbl, order) for _, lbl, order in _sort_options()]),
        ):
            cur = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for lbl, data in options_fn():
                combo.addItem(lbl, data)
            idx = combo.findData(cur)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    # -- api -----------------------------------------------------------------

    def set_roots(self, roots: list[str]) -> None:
        current = self.folder.currentData()
        self.folder.blockSignals(True)
        self.folder.clear()
        self.folder.addItem(tr("all_folders"), None)
        for root in roots:
            self.folder.addItem(Path(root).name or root, root)
            self.folder.setItemData(self.folder.count() - 1, root, Qt.ItemDataRole.ToolTipRole)
        idx = self.folder.findData(current)
        self.folder.setCurrentIndex(idx if idx >= 0 else 0)
        self.folder.blockSignals(False)

    def set_root_filter(self, root: str | None) -> None:
        self.folder.blockSignals(True)
        if root is None:
            self.folder.setCurrentIndex(0)
        else:
            idx = self.folder.findData(root)
            self.folder.setCurrentIndex(idx if idx >= 0 else 0)
        self.folder.blockSignals(False)
        self._emit()

    def set_type_filter(self, extensions: tuple[str, ...] | None) -> None:
        for chip, exts in self._chips:
            chip.blockSignals(True)
            chip.setChecked(extensions is not None and exts == extensions)
            chip.blockSignals(False)
        self._emit()

    def set_modified_seconds(self, seconds: int | None) -> None:
        self.modified.blockSignals(True)
        idx = self.modified.findData(seconds)
        self.modified.setCurrentIndex(idx if idx >= 0 else 0)
        self.modified.blockSignals(False)
        self._emit()

    def set_pinned_only(self, pinned: bool) -> None:
        self._pinned_only = pinned
        self._emit()

    def filters(self, limit: int) -> SearchFilters:
        exts = {e for chip, extensions in self._chips if chip.isChecked() for e in extensions}
        seconds = self.modified.currentData()
        lo, hi = self.size.currentData() or (None, None)
        return SearchFilters(
            extensions=exts or None,
            root=self.folder.currentData(),
            modified_after=(time.time() - seconds) if seconds else None,
            min_size=lo,
            max_size=hi,
            sort=self.sort.currentData() or SortOrder.RELEVANCE,
            limit=limit,
            pinned_only=self._pinned_only,
        )

    def serialize_state(self) -> str:
        return json.dumps({
            "chips": [i for i, (chip, _) in enumerate(self._chips) if chip.isChecked()],
            "root": self.folder.currentData(),
            "modified": self.modified.currentData(),
            "size": self.size.currentIndex(),
            "sort": self.sort.currentIndex(),
            "pinned": self._pinned_only,
        })

    def restore_state(self, state_json: str) -> None:
        try:
            data = json.loads(state_json or "{}")
        except ValueError:
            return
        widgets = [self.folder, self.modified, self.size, self.sort] + [c for c, _ in self._chips]
        for w in widgets:
            w.blockSignals(True)
        chips_idx = set(data.get("chips", []))
        for i, (chip, _) in enumerate(self._chips):
            chip.setChecked(i in chips_idx)
        r_idx = self.folder.findData(data.get("root"))
        self.folder.setCurrentIndex(r_idx if r_idx >= 0 else 0)
        m_idx = self.modified.findData(data.get("modified"))
        self.modified.setCurrentIndex(m_idx if m_idx >= 0 else 0)
        self.size.setCurrentIndex(int(data.get("size", 0)))
        self.sort.setCurrentIndex(int(data.get("sort", 0)))
        self._pinned_only = bool(data.get("pinned", False))
        for w in widgets:
            w.blockSignals(False)
        self._emit()

    def is_active(self) -> bool:
        return self.filters(1).is_active()

    def reset(self) -> None:
        widgets = [self.folder, self.modified, self.size] + [c for c, _ in self._chips]
        for w in widgets:
            w.blockSignals(True)
        for chip, _ in self._chips:
            chip.setChecked(False)
        for combo in (self.folder, self.modified, self.size):
            combo.setCurrentIndex(0)
        self._pinned_only = False
        for w in widgets:
            w.blockSignals(False)
        self._emit()

    def _emit(self, *_args) -> None:
        self.reset_button.setVisible(self.is_active())
        self.changed.emit()
