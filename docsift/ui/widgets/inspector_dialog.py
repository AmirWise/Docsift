"""Inspector dialogs for Duplicate Files and Unreadable / Index Health."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from ... import shell
from ..._native import CORE
from ...i18n import tr
from ...storage import Database
from ...utils import human_size, shorten_home


class DuplicatesDialog(QDialog):
    """Lists exact duplicate documents detected by BLAKE/FNV content hash."""

    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self.deleted_any = False
        self.setWindowTitle(tr("duplicates_title"))
        self.resize(700, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        self.summary_lbl = QLabel(self)
        self.summary_lbl.setProperty("role", "heading")
        layout.addWidget(self.summary_lbl)

        self.list = QListWidget(self)
        layout.addWidget(self.list, 1)

        actions = QHBoxLayout()
        self.open_btn = QPushButton(tr("open"), self)
        self.reveal_btn = QPushButton(tr("show_in_folder"), self)
        self.delete_btn = QPushButton(tr("delete_file"), self)
        self.delete_btn.setProperty("danger", True)
        self.close_btn = QPushButton(tr("close"), self)
        self.close_btn.setProperty("primary", True)

        for b in (self.open_btn, self.reveal_btn, self.delete_btn, self.close_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)

        self.open_btn.clicked.connect(self._open_selected)
        self.reveal_btn.clicked.connect(self._reveal_selected)
        self.delete_btn.clicked.connect(self._delete_selected)
        self.close_btn.clicked.connect(self.accept)

        actions.addWidget(self.open_btn)
        actions.addWidget(self.reveal_btn)
        actions.addWidget(self.delete_btn)
        actions.addStretch(1)
        actions.addWidget(self.close_btn)
        layout.addLayout(actions)

        self._populate()

    def _populate(self) -> None:
        self.list.clear()
        groups = self.db.duplicate_groups(limit=150)
        if not groups:
            self.summary_lbl.setText(tr("duplicates_empty"))
            self.open_btn.setEnabled(False)
            self.reveal_btn.setEnabled(False)
            self.delete_btn.setEnabled(False)
            return

        wasted = sum(g.size * (len(g.docs) - 1) for g in groups)
        self.summary_lbl.setText(
            tr("duplicates_summary", groups=len(groups), wasted=human_size(wasted))
        )
        for idx, g in enumerate(groups, 1):
            header = QListWidgetItem(f"— Group #{idx} · {human_size(g.size)} × {len(g.docs)} —")
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(header)
            for doc in g.docs:
                item = QListWidgetItem(f"   {doc.name}   ({shorten_home(doc.path)})")
                item.setData(Qt.ItemDataRole.UserRole, doc)
                item.setToolTip(doc.path)
                self.list.addItem(item)

    def _selected_doc(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _open_selected(self) -> None:
        doc = self._selected_doc()
        if doc:
            shell.open_file(doc.path)

    def _reveal_selected(self) -> None:
        doc = self._selected_doc()
        if doc:
            shell.reveal_file(doc.path)

    def _delete_selected(self) -> None:
        doc = self._selected_doc()
        if not doc:
            return
        ans = QMessageBox.question(
            self,
            tr("confirm_delete_title"),
            tr("confirm_delete_text", path=doc.path),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            Path(doc.path).unlink(missing_ok=True)
            with self.db.transaction():
                self.db.delete_documents([doc.id])
            self.deleted_any = True
            self._populate()
        except OSError as exc:
            QMessageBox.warning(self, tr("error_prefix"), str(exc))


class FailedFilesDialog(QDialog):
    """Shows Index Health (DB size, Rust status) and any files that failed parsing."""

    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self.setWindowTitle(tr("failed_title"))
        self.resize(680, 440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        stats = db.stats()
        core_badge = tr("rust_accelerated") if CORE is not None else tr("python_fallback")
        health = QLabel(
            f"{core_badge}  ·  {tr('index_db_size')}: {human_size(stats.db_bytes)}  ·  "
            f"{tr('files_count', count=f'{stats.documents:,}')}",
            self,
        )
        health.setProperty("role", "badge-accent")
        layout.addWidget(health)

        failed = db.failed_documents(limit=300)
        self.subtitle = QLabel(
            tr("failed_empty") if not failed else f"{len(failed)} {tr('unreadable')}",
            self,
        )
        self.subtitle.setProperty("role", "muted")
        layout.addWidget(self.subtitle)

        self.list = QListWidget(self)
        for doc in failed:
            item = QListWidgetItem(f"{doc.name}  —  {doc.error}\n   {shorten_home(doc.path)}")
            item.setData(Qt.ItemDataRole.UserRole, doc)
            item.setToolTip(doc.path)
            self.list.addItem(item)
        layout.addWidget(self.list, 1)

        row = QHBoxLayout()
        reveal = QPushButton(tr("show_in_folder"), self)
        reveal.setEnabled(bool(failed))
        reveal.clicked.connect(self._reveal)
        close = QPushButton(tr("close"), self)
        close.setProperty("primary", True)
        close.clicked.connect(self.accept)
        row.addWidget(reveal)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)

    def _reveal(self) -> None:
        item = self.list.currentItem()
        if item:
            doc = item.data(Qt.ItemDataRole.UserRole)
            if doc:
                shell.reveal_file(doc.path)
