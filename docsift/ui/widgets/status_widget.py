from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QPushButton, QWidget

from ..._native import CORE
from ...i18n import tr
from ...models import IndexProgress, IndexRunSummary, IndexStats
from ...utils import human_size, relative_time


def _phase_label(phase: str) -> str:
    key_map = {
        "scanning": "scanning_folders",
        "indexing": "indexing",
        "removing": "removing_deleted",
        "optimizing": "optimizing_index",
        "done": "done",
    }
    key = key_map.get(phase)
    return tr(key) if key else phase.title()


class StatusWidget(QWidget):
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(10)

        self.engine_badge = QLabel(
            f"⚡ {tr('rust_accelerated')}" if CORE is not None else tr("python_fallback"),
            self,
        )
        self.engine_badge.setProperty("role", "badge-accent" if CORE is not None else "pill")

        self.stats_label = QLabel(self)
        self.stats_label.setProperty("role", "muted")

        self.phase_label = QLabel(self)
        self.phase_label.setProperty("role", "muted")

        self.bar = QProgressBar(self)
        self.bar.setFixedWidth(200)
        self.bar.setTextVisible(False)

        self.cancel_button = QPushButton(tr("cancel"), self)
        self.cancel_button.setProperty("flat", True)
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self.cancel_requested)

        layout.addWidget(self.engine_badge)
        layout.addWidget(self.stats_label, 1)
        layout.addWidget(self.phase_label)
        layout.addWidget(self.bar)
        layout.addWidget(self.cancel_button)

        self._stats_text = ""
        self._last_stats: IndexStats | None = None
        self._revert = QTimer(self)
        self._revert.setSingleShot(True)
        self._revert.timeout.connect(lambda: self.stats_label.setText(self._stats_text))
        self.set_busy(False)

    def retranslate_ui(self) -> None:
        self.engine_badge.setText(
            f"⚡ {tr('rust_accelerated')}" if CORE is not None else tr("python_fallback")
        )
        self.cancel_button.setText(tr("cancel"))
        if self._last_stats is not None:
            self.set_stats(self._last_stats)

    def set_busy(self, busy: bool) -> None:
        for w in (self.phase_label, self.bar, self.cancel_button):
            w.setVisible(busy)

    def set_stats(self, stats: IndexStats) -> None:
        self._last_stats = stats
        if stats.documents == 0:
            text = tr("index_empty")
        else:
            parts = [tr("files_count", count=f"{stats.documents:,}"), human_size(stats.total_bytes)]
            if stats.db_bytes:
                parts.append(f"DB {human_size(stats.db_bytes)}")
            if stats.by_ext:
                top = ", ".join(f"{n:,} {ext.lstrip('.')}" for ext, n in list(stats.by_ext.items())[:4])
                parts.append(top)
            if stats.failed:
                parts.append(f"{stats.failed} {tr('unreadable')}")
            if stats.last_indexed:
                parts.append(f"{tr('updated')} {relative_time(stats.last_indexed)}")
            text = "  ·  ".join(parts)
        self._stats_text = text
        if not self._revert.isActive():
            self.stats_label.setText(text)

    def set_progress(self, p: IndexProgress) -> None:
        self.set_busy(p.phase != "done")
        label = _phase_label(p.phase)
        if p.phase == "scanning":
            self.phase_label.setText(f"{label}… {p.done:,}" if p.done else f"{label}…")
            self.bar.setRange(0, 0)
        elif p.total:
            self.phase_label.setText(f"{label} {p.done:,} / {p.total:,}")
            self.bar.setRange(0, p.total)
            self.bar.setValue(p.done)
        else:
            self.phase_label.setText(f"{label}…")
            self.bar.setRange(0, 0)
        if p.current:
            self.phase_label.setToolTip(p.current)

    def show_summary(self, summary: IndexRunSummary) -> None:
        self.set_busy(False)
        if summary.cancelled:
            message = tr("indexing_cancelled")
        elif summary.changed == 0 and summary.failed == 0:
            message = tr("index_up_to_date", elapsed=f"{summary.elapsed:.1f}")
        else:
            bits = []
            if summary.added:
                bits.append(f"{summary.added:,} {tr('added')}")
            if summary.updated:
                bits.append(f"{summary.updated:,} {tr('updated')}")
            if summary.removed:
                bits.append(f"{summary.removed:,} {tr('removed')}")
            if summary.failed:
                bits.append(f"{summary.failed:,} {tr('unreadable')}")
            message = tr("indexed_summary", summary=", ".join(bits), elapsed=f"{summary.elapsed:.1f}")
        self.stats_label.setText(message)
        self._revert.start(6000)

    def show_error(self, message: str) -> None:
        self.set_busy(False)
        self.stats_label.setText(tr("indexing_failed", message=message))
        self._revert.start(10000)
