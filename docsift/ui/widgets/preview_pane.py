"""Fast preview pane powered by QPlainTextEdit + lazy QSyntaxHighlighter + Rust span matching."""
from __future__ import annotations

import csv
import html
import io
import re

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QKeySequence, QShortcut, QSyntaxHighlighter, QTextCharFormat, QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QSizePolicy, QStackedWidget, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from ..._native import CORE
from ...i18n import tr
from ...models import Document
from ...utils import format_date, human_size, shorten_home
from .. import icons, theme

PREVIEW_CHAR_LIMIT = 450_000
MAX_HIGHLIGHTS = 1200


class _LazyMatchHighlighter(QSyntaxHighlighter):
    """Highlights search matches per visible block on-demand without slowing file load."""

    def __init__(self, document) -> None:
        super().__init__(document)
        self._spans_by_block: dict[int, list[tuple[int, int]]] = {}
        self._fmt = QTextCharFormat()
        self._update_colors()

    def _update_colors(self) -> None:
        pal = theme.current()
        self._fmt.setBackground(QColor(pal.highlight_bg))
        self._fmt.setForeground(QColor(pal.highlight_fg))
        self._fmt.setFontWeight(QFont.Weight.DemiBold)

    def set_spans(self, spans: list[tuple[int, int]], text: str) -> None:
        self._update_colors()
        self._spans_by_block.clear()
        if not spans or not text:
            self.rehighlight()
            return

        # Map global char spans into per-line (block_number -> [(local_start, length), ...])
        line_starts: list[int] = [0]
        for idx, ch in enumerate(text):
            if ch == "\n":
                line_starts.append(idx + 1)

        import bisect
        num_lines = len(line_starts)
        for s, e in spans:
            b_idx = bisect.bisect_right(line_starts, s) - 1
            while b_idx < num_lines:
                ls = line_starts[b_idx]
                le = (line_starts[b_idx + 1] - 1) if b_idx + 1 < num_lines else len(text)
                if ls >= e:
                    break
                local_s = max(0, s - ls)
                local_e = min(le - ls, e - ls)
                if local_e > local_s:
                    self._spans_by_block.setdefault(b_idx, []).append((local_s, local_e - local_s))
                b_idx += 1

        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        block_num = self.currentBlock().blockNumber()
        entries = self._spans_by_block.get(block_num)
        if not entries:
            return
        for start, length in entries:
            self.setFormat(start, length, self._fmt)


def _csv_to_html(body: str, pal: theme.Palette) -> str:
    reader = csv.reader(io.StringIO(body[:80_000]))
    rows = []
    for i, row in enumerate(reader):
        if i >= 200:
            break
        rows.append(row)
    if not rows:
        return f"<pre>{html.escape(body)}</pre>"
    out = [
        f'<style>table{{border-collapse:collapse;width:100%;font-size:12px;}}'
        f'th,td{{border:1px solid {pal.border};padding:5px 8px;text-align:left;}}'
        f'th{{background:{pal.surface_alt};font-weight:600;}}</style><table>'
    ]
    for r_i, row in enumerate(rows):
        tag = "th" if r_i == 0 else "td"
        cells = "".join(f"<{tag}>{html.escape(c)}</{tag}>" for c in row)
        out.append(f"<tr>{cells}</tr>")
    out.append("</table>")
    return "".join(out)


class PreviewPane(QFrame):
    open_requested = Signal(object)      # Document
    reveal_requested = Signal(object)
    similar_requested = Signal(object)
    pin_toggled = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self._doc: Document | None = None
        self._body_text: str = ""
        self._patterns: list[re.Pattern] = []
        self._term_specs: list[tuple[str, bool, bool]] = []
        self._case_sensitive = False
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
        ph_layout.setSpacing(10)
        self.hint_icon = QLabel(placeholder)
        self.hint_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint = QLabel(tr("select_to_preview"), placeholder)
        self.hint.setProperty("role", "muted")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ph_layout.addWidget(self.hint_icon)
        ph_layout.addWidget(self.hint)
        self._stack.addWidget(placeholder)

        # content
        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)

        # Title row + Pin button + View mode switcher
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.title = QLabel(content)
        self.title.setProperty("role", "title")
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.pin_button = QToolButton(content)
        self.pin_button.setProperty("icon", True)
        self.pin_button.setIconSize(QSize(15, 15))
        self.pin_button.setToolTip(tr("pin_tooltip"))
        self.pin_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_button.clicked.connect(lambda: self._emit(self.pin_toggled))

        self.view_text_btn = QToolButton(content)
        self.view_text_btn.setText(tr("view_text"))
        self.view_text_btn.setCheckable(True)
        self.view_text_btn.setChecked(True)
        self.view_text_btn.setProperty("mode", True)
        self.view_text_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.view_rendered_btn = QToolButton(content)
        self.view_rendered_btn.setText(tr("view_rendered"))
        self.view_rendered_btn.setCheckable(True)
        self.view_rendered_btn.setProperty("mode", True)
        self.view_rendered_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.view_text_btn.clicked.connect(lambda: self._set_view_mode(False))
        self.view_rendered_btn.clicked.connect(lambda: self._set_view_mode(True))

        title_row.addWidget(self.title, 1)
        title_row.addWidget(self.view_text_btn)
        title_row.addWidget(self.view_rendered_btn)
        title_row.addWidget(self.pin_button)

        self.path = QLabel(content)
        self.path.setProperty("role", "muted")
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        self._pills: list[QLabel] = []
        for _ in range(5):
            pill = QLabel(content)
            pill.setProperty("role", "pill")
            meta_row.addWidget(pill)
            self._pills.append(pill)
        meta_row.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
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

        # Body stack: fast QPlainTextEdit + optional rendered QTextBrowser
        self.body_stack = QStackedWidget(content)
        self.body_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.body = QPlainTextEdit(content)
        self.body.setObjectName("previewBody")
        self.body.setReadOnly(True)
        self.body.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self._highlighter = _LazyMatchHighlighter(self.body.document())

        self.rendered = QTextBrowser(content)
        self.rendered.setOpenExternalLinks(True)

        self.body_stack.addWidget(self.body)
        self.body_stack.addWidget(self.rendered)

        # In-preview quick find + match nav bar
        nav = QHBoxLayout()
        nav.setSpacing(6)
        self.in_find = QLineEdit(content)
        self.in_find.setPlaceholderText(tr("in_file_find_placeholder"))
        self.in_find.setClearButtonEnabled(True)
        self.in_find.setMaximumWidth(200)
        self.in_find.textChanged.connect(self._on_in_find_changed)
        self.in_find.returnPressed.connect(lambda: self.step_match(1))

        self.prev_button = QToolButton(content)
        self.prev_button.setProperty("icon", True)
        self.prev_button.setIconSize(QSize(14, 14))
        self.prev_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_button.setToolTip(tr("match_prev_tooltip"))

        self.next_button = QToolButton(content)
        self.next_button.setProperty("icon", True)
        self.next_button.setIconSize(QSize(14, 14))
        self.next_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_button.setToolTip(tr("match_next_tooltip"))

        self.position_label = QLabel(content)
        self.position_label.setProperty("role", "muted")
        self.match_summary = QLabel(content)
        self.match_summary.setProperty("role", "muted")
        self.match_summary.setWordWrap(True)

        nav.addWidget(self.in_find)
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

        layout.addLayout(title_row)
        layout.addWidget(self.path)
        layout.addLayout(meta_row)
        layout.addLayout(buttons)
        layout.addWidget(self.body_stack, 1)
        layout.addLayout(nav)
        layout.addWidget(self.truncated)
        self._stack.addWidget(content)

        QShortcut(QKeySequence("F3"), self, activated=lambda: self.step_match(1))
        QShortcut(QKeySequence("Shift+F3"), self, activated=lambda: self.step_match(-1))
        QShortcut(QKeySequence("Ctrl+="), self, activated=lambda: self.body.zoomIn(1))
        QShortcut(QKeySequence("Ctrl++"), self, activated=lambda: self.body.zoomIn(1))
        QShortcut(QKeySequence("Ctrl+-"), self, activated=lambda: self.body.zoomOut(1))

        self.refresh_theme()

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
        self.view_text_btn.setText(tr("view_text"))
        self.view_rendered_btn.setText(tr("view_rendered"))
        self.pin_button.setToolTip(tr("pin_tooltip"))
        self.in_find.setPlaceholderText(tr("in_file_find_placeholder"))
        if self._doc is not None:
            self._update_pills(self._doc)
            self._update_nav_labels()

    # -- api -----------------------------------------------------------------

    def clear(self) -> None:
        self._doc = None
        self._body_text = ""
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

    def update_pin_state(self, doc_id: int, pinned: bool) -> None:
        if self._doc is not None and self._doc.id == doc_id:
            self._doc.pinned = pinned
            self._update_pin_icon()

    def _update_pin_icon(self) -> None:
        pal = theme.current()
        if self._doc and self._doc.pinned:
            self.pin_button.setIcon(icons.icon("star_filled", pal.warning, 16))
        else:
            self.pin_button.setIcon(icons.icon("star", pal.text_muted, 16))

    def _update_pills(self, doc: Document) -> None:
        mins = max(1, round(doc.word_count / 220)) if doc.word_count else 0
        values = [
            doc.type_label or "DOC",
            human_size(doc.size),
            f"{tr('modified')} {format_date(doc.mtime)}",
            f"{doc.word_count:,} {tr('words')}" if doc.word_count else tr("no_text"),
            tr("min_read", min=mins) if mins else "",
        ]
        for pill, value in zip(self._pills, values):
            pill.setText(value)
            pill.setVisible(bool(value))

    def _set_view_mode(self, rendered: bool) -> None:
        self.view_text_btn.setChecked(not rendered)
        self.view_rendered_btn.setChecked(rendered)
        if rendered and self._doc is not None:
            ext = self._doc.ext.lower()
            pal = theme.current()
            if ext in (".md", ".markdown"):
                self.rendered.setMarkdown(self._body_text[:120_000])
            elif ext in (".csv", ".tsv"):
                self.rendered.setHtml(_csv_to_html(self._body_text, pal))
            else:
                self.rendered.setPlainText(self._body_text[:120_000])
            self.body_stack.setCurrentWidget(self.rendered)
        else:
            self.body_stack.setCurrentWidget(self.body)

    def show_document(self, doc: Document, body: str, patterns: list[str],
                      file_hits: int = 0, folder_hits: int = 0, total_hits: int = 0,
                      term_specs: list[tuple[str, bool, bool]] | None = None,
                      case_sensitive: bool = False) -> None:
        self._doc = doc
        self._case_sensitive = case_sensitive
        self._term_specs = term_specs or []
        flags = 0 if case_sensitive else re.IGNORECASE
        self._patterns = [re.compile(p, flags) for p in patterns if p]
        self._file_hits = file_hits
        self._folder_hits = folder_hits
        self._total_hits = total_hits

        self.title.setText(doc.title if doc.title and doc.title != doc.name else doc.name)
        self.path.setText(shorten_home(doc.path))
        self._update_pills(doc)
        self._update_pin_icon()

        can_render = doc.ext.lower() in (".md", ".markdown", ".csv", ".tsv")
        self.view_text_btn.setVisible(can_render)
        self.view_rendered_btn.setVisible(can_render)
        self._set_view_mode(False)

        truncated = len(body) > PREVIEW_CHAR_LIMIT
        shown = body[:PREVIEW_CHAR_LIMIT] if truncated else body
        self._body_text = shown
        self.body.setPlainText(shown)
        self.truncated.setVisible(truncated)

        self.in_find.blockSignals(True)
        self.in_find.clear()
        self.in_find.blockSignals(False)

        self._collect_spans()
        self._current = 0
        self._apply_highlights(scroll=bool(self._spans))
        self._update_nav_labels()
        self._stack.setCurrentIndex(1)

    def step_match(self, direction: int) -> None:
        if not self._spans:
            return
        self._current = (self._current + direction) % len(self._spans)
        self._apply_active_cursor(scroll=True)
        self._update_nav_labels()

    def refresh_theme(self) -> None:
        pal = theme.current()
        self.hint_icon.setPixmap(icons.pixmap("file", pal.text_muted, 40))
        self.prev_button.setIcon(icons.icon("chevron_up", pal.text, 14))
        self.next_button.setIcon(icons.icon("chevron_down", pal.text, 14))
        self._update_pin_icon()
        if self._doc is not None:
            self._apply_highlights(scroll=False)

    # -- internals -----------------------------------------------------------

    def _emit(self, signal) -> None:
        if self._doc is not None:
            signal.emit(self._doc)

    def _on_in_find_changed(self, text: str) -> None:
        if self._doc is None:
            return
        if text.strip():
            specs = [(text.strip(), True, False)]
            self._collect_spans(override_specs=specs)
        else:
            self._collect_spans()
        self._current = 0
        self._apply_highlights(scroll=bool(self._spans))
        self._update_nav_labels()

    def _collect_spans(self, override_specs: list[tuple[str, bool, bool]] | None = None) -> None:
        text = self._body_text
        if not text:
            self._spans = []
            return

        specs = override_specs if override_specs is not None else self._term_specs
        if CORE is not None and specs:
            self._spans = CORE.find_spans(text, specs, MAX_HIGHLIGHTS, self._case_sensitive)
            return

        found: list[tuple[int, int]] = []
        if override_specs is not None:
            pats = [re.compile(re.escape(override_specs[0][0]), re.IGNORECASE)]
        else:
            pats = self._patterns

        for pattern in pats:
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
        eff_file_hits = max(self._file_hits, len(self._spans)) if self._spans else self._file_hits
        self.match_summary.setText(tr(
            "matches_summary",
            file=tr("hits_count", count=eff_file_hits),
            folder=tr("hits_count", count=self._folder_hits),
            total=tr("hits_count", count=self._total_hits),
        ))
        has = bool(self._spans)
        self.prev_button.setEnabled(has)
        self.next_button.setEnabled(has)

    def _apply_highlights(self, scroll: bool = True) -> None:
        self._highlighter.set_spans(self._spans, self._body_text)
        self._apply_active_cursor(scroll=scroll)
        self._update_nav_labels()

    def _apply_active_cursor(self, scroll: bool = True) -> None:
        if not self._spans:
            self.body.setExtraSelections([])
            return
        pal = theme.current()
        active_fmt = QTextCharFormat()
        active_fmt.setBackground(QColor(pal.accent))
        active_fmt.setForeground(QColor(pal.accent_text))
        active_fmt.setFontWeight(QFont.Weight.Bold)

        start, end = self._spans[self._current]
        document = self.body.document()
        cursor = QTextCursor(document)
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)

        sel = QPlainTextEdit.ExtraSelection()
        sel.cursor = cursor
        sel.format = active_fmt
        self.body.setExtraSelections([sel])

        if scroll:
            nav_cur = QTextCursor(document)
            nav_cur.setPosition(start)
            self.body.setTextCursor(nav_cur)
            self.body.centerCursor()
