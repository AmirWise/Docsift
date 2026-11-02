from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from ...i18n import tr
from ...models import Document
from ...utils import format_date, human_size, shorten_home
from .. import theme

PREVIEW_CHAR_LIMIT = 400_000
MAX_HIGHLIGHTS = 800


class PreviewPane(QFrame):
    open_requested = Signal(object)      # Document
    reveal_requested = Signal(object)
    similar_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self._doc: Document | None = None
        self._patterns: list[re.Pattern] = []
        self._spans: list[tuple[int, int]] = []
        self._current = 0
        self._file_hits = 0
        self._folder_hits = 0
        self._total_hits = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack)

        # placeholder
        placeholder = QWidget(self)
        ph_layout = QVBoxLayout(placeholder)
        ph_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint = QLabel(tr("select_to_preview"), placeholder)
        self.hint.setProperty("role", "muted")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ph_layout.addWidget(self.hint)
        self._stack.addWidget(placeholder)

        # content
        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)

        self.title = QLabel(content)
        self.title.setProperty("role", "title")
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.path = QLabel(content)
        self.path.setProperty("role", "muted")
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        self._pills: list[QLabel] = []
        for _ in range(4):
            pill = QLabel(content)
            pill.setProperty("role", "pill")
            meta_row.addWidget(pill)
            self._pills.append(pill)
        meta_row.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.open_button = QPushButton(tr("open"), content)
        self.open_button.setProperty("primary", True)
        self.open_button.setToolTip(tr("open_tooltip"))
        self.reveal_button = QPushButton(tr("show_in_folder"), content)
        self.copy_path_button = QPushButton(tr("copy_path"), content)
        self.copy_path_button.setToolTip(tr("copy_path_tooltip"))
        self.copy_text_button = QPushButton(tr("copy_text"), content)
        self.copy_text_button.setToolTip(tr("copy_text_tooltip"))
        self.similar_button = QPushButton(tr("find_similar"), content)
        self.similar_button.setToolTip(tr("find_similar_tooltip"))
        for b in (self.open_button, self.reveal_button, self.copy_path_button, self.copy_text_button, self.similar_button):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            buttons.addWidget(b)
        buttons.addStretch(1)
        self.open_button.clicked.connect(lambda: self._emit(self.open_requested))
        self.reveal_button.clicked.connect(lambda: self._emit(self.reveal_requested))
        self.copy_path_button.clicked.connect(self._copy_path)
        self.copy_text_button.clicked.connect(self._copy_text)
        self.similar_button.clicked.connect(lambda: self._emit(self.similar_requested))

        self.body = QTextEdit(content)
        self.body.setObjectName("previewBody")
        self.body.setReadOnly(True)
        self.body.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        nav = QHBoxLayout()
        nav.setSpacing(6)
        self.prev_button = QPushButton("▲", content)
        self.prev_button.setProperty("flat", True)
        self.prev_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_button.setToolTip(tr("match_prev_tooltip"))
        self.next_button = QPushButton("▼", content)
        self.next_button.setProperty("flat", True)
        self.next_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_button.setToolTip(tr("match_next_tooltip"))
        self.position_label = QLabel(content)
        self.position_label.setProperty("role", "muted")
        self.match_summary = QLabel(content)
        self.match_summary.setProperty("role", "muted")
        self.match_summary.setWordWrap(True)
        nav.addWidget(self.prev_button)
        nav.addWidget(self.next_button)
        nav.addWidget(self.position_label)
        nav.addStretch(1)
        nav.addWidget(self.match_summary)
        self.prev_button.clicked.connect(lambda: self.step_match(-1))
        self.next_button.clicked.connect(lambda: self.step_match(1))

        self.truncated = QLabel(tr("preview_truncated"), content)
        self.truncated.setProperty("role", "muted")
        self.truncated.setVisible(False)

        layout.addWidget(self.title)
        layout.addWidget(self.path)
        layout.addLayout(meta_row)
        layout.addLayout(buttons)
        layout.addWidget(self.body, 1)
        layout.addLayout(nav)
        layout.addWidget(self.truncated)
        self._stack.addWidget(content)

        QShortcut(QKeySequence("F3"), self, activated=lambda: self.step_match(1))
        QShortcut(QKeySequence("Shift+F3"), self, activated=lambda: self.step_match(-1))
        QShortcut(QKeySequence("Ctrl+="), self, activated=lambda: self.body.zoomIn(1))
        QShortcut(QKeySequence("Ctrl++"), self, activated=lambda: self.body.zoomIn(1))
        QShortcut(QKeySequence("Ctrl+-"), self, activated=lambda: self.body.zoomOut(1))

    def _copy_path(self) -> None:
        if self._doc is not None:
            QApplication.clipboard().setText(self._doc.path)

    def _copy_text(self) -> None:
        cursor = self.body.textCursor()
        text = cursor.selectedText() if cursor.hasSelection() else self.body.toPlainText()
        if text:
            QApplication.clipboard().setText(text)

    def retranslate_ui(self) -> None:
        self.hint.setText(tr("select_to_preview"))
        self.open_button.setText(tr("open"))
        self.open_button.setToolTip(tr("open_tooltip"))
        self.reveal_button.setText(tr("show_in_folder"))
        self.copy_path_button.setText(tr("copy_path"))
        self.copy_path_button.setToolTip(tr("copy_path_tooltip"))
        self.copy_text_button.setText(tr("copy_text"))
        self.copy_text_button.setToolTip(tr("copy_text_tooltip"))
        self.similar_button.setText(tr("find_similar"))
        self.similar_button.setToolTip(tr("find_similar_tooltip"))
        self.prev_button.setToolTip(tr("match_prev_tooltip"))
        self.next_button.setToolTip(tr("match_next_tooltip"))
        self.truncated.setText(tr("preview_truncated"))
        if self._doc is not None:
            self._update_pills(self._doc)
            self._update_nav_labels()

    # -- api -----------------------------------------------------------------

    def clear(self) -> None:
        self._doc = None
        self._spans = []
        self._current = 0
        self._file_hits = 0
        self._folder_hits = 0
        self._total_hits = 0
        self._stack.setCurrentIndex(0)

    def document(self) -> Document | None:
        return self._doc

    def match_count(self) -> int:
        return len(self._spans)

    def match_index(self) -> int:
        return self._current if self._spans else 0

    def _update_pills(self, doc: Document) -> None:
        values = [
            doc.type_label,
            human_size(doc.size),
            f"{tr('modified')} {format_date(doc.mtime)}",
            f"{doc.word_count:,} {tr('words')}" if doc.word_count else tr("no_text"),
        ]
        for pill, value in zip(self._pills, values):
            pill.setText(value)

    def show_document(self, doc: Document, body: str, patterns: list[str],
                      file_hits: int = 0, folder_hits: int = 0, total_hits: int = 0) -> None:
        self._doc = doc
        self._patterns = [re.compile(p, re.IGNORECASE) for p in patterns if p]
        self._file_hits = file_hits
        self._folder_hits = folder_hits
        self._total_hits = total_hits

        self.title.setText(doc.title if doc.title and doc.title != doc.name else doc.name)
        self.path.setText(shorten_home(doc.path))
        self._update_pills(doc)

        truncated = len(body) > PREVIEW_CHAR_LIMIT
        self.body.setPlainText(body[:PREVIEW_CHAR_LIMIT] if truncated else body)
        self.truncated.setVisible(truncated)
        self._collect_spans()
        self._current = 0 if self._spans else 0
        self._apply_highlights(scroll=bool(self._spans))
        self._update_nav_labels()
        self._stack.setCurrentIndex(1)

    def step_match(self, direction: int) -> None:
        if not self._spans:
            return
        self._current = (self._current + direction) % len(self._spans)
        self._apply_highlights(scroll=True)

    def refresh_theme(self) -> None:
        if self._doc is not None:
            self._apply_highlights(scroll=False)

    # -- internals -----------------------------------------------------------

    def _emit(self, signal) -> None:
        if self._doc is not None:
            signal.emit(self._doc)

    def _collect_spans(self) -> None:
        text = self.body.toPlainText()
        found: list[tuple[int, int]] = []
        for pattern in self._patterns:
            for match in pattern.finditer(text):
                found.append((match.start(), match.end()))
                if len(found) >= MAX_HIGHLIGHTS:
                    break
            if len(found) >= MAX_HIGHLIGHTS:
                break
        found.sort()
        deduped: list[tuple[int, int]] = []
        for span in found:
            if deduped and span[0] < deduped[-1][1]:
                if span[1] > deduped[-1][1]:
                    deduped[-1] = (deduped[-1][0], span[1])
            else:
                deduped.append(span)
        self._spans = deduped

    def _update_nav_labels(self) -> None:
        if self._doc is None:
            return
        if self._spans:
            self.position_label.setText(tr("matches_position", current=self._current + 1, total=len(self._spans)))
        else:
            self.position_label.setText("")
        self.match_summary.setText(tr(
            "matches_summary",
            file=tr("hits_count", count=self._file_hits),
            folder=tr("hits_count", count=self._folder_hits),
            total=tr("hits_count", count=self._total_hits),
        ))
        has = bool(self._spans)
        self.prev_button.setEnabled(has)
        self.next_button.setEnabled(has)

    def _apply_highlights(self, scroll: bool = True) -> None:
        pal = theme.current()
        fmt = QTextCharFormat()
        fmt.setBackground(QColor(pal.highlight_bg))
        fmt.setForeground(QColor(pal.highlight_fg))
        active_fmt = QTextCharFormat()
        active_fmt.setBackground(QColor(pal.accent))
        active_fmt.setForeground(QColor(pal.accent_text))

        document = self.body.document()
        selections = []
        for i, (start, end) in enumerate(self._spans):
            cursor = QTextCursor(document)
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            selection = QTextEdit.ExtraSelection()
            selection.cursor = cursor
            selection.format = active_fmt if i == self._current else fmt
            selections.append(selection)
        self.body.setExtraSelections(selections)
        self._update_nav_labels()

        if not scroll or not self._spans:
            return
        start, _end = self._spans[self._current]
        cursor = QTextCursor(document)
        cursor.setPosition(start)
        self.body.setTextCursor(cursor)
        self.body.ensureCursorVisible()
        bar = self.body.verticalScrollBar()
        offset = self.body.cursorRect(cursor).top() - self.body.viewport().height() // 3
        bar.setValue(bar.value() + offset)
