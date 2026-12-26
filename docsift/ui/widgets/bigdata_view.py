"""Big Data / Multi-GB Database Explorer powered by Rust `docsift_core`."""
from __future__ import annotations

import csv
import io
import json
import time
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QAction, QColor, QContextMenuEvent, QFont, QFontMetrics, QKeyEvent, QKeySequence, QPainter,
    QShortcut, QTextCharFormat, QTextLayout, QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox,
    QProgressBar, QPushButton, QSplitter, QStackedWidget, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QTableView, QTableWidget, QTableWidgetItem, QToolButton,
    QVBoxLayout, QWidget,
)

from ...bigdata import (
    BIGDATA_EXTENSIONS, BigFileMeta, BigSearchHit, BigSearchResponse,
    big_index_progress, build_all_indexes, cancel_big_index, cancel_big_search,
    export_decoded_file, open_big_file, open_big_files_batch, poll_big_search,
    prepare_and_open_batch, read_big_rows, save_big_edits, search_big_files,
)
from ...i18n import tr
from ...utils import human_size
from .. import icons, theme

PAGE_SIZE = 256
MAX_CACHED_PAGES = 16


class DbEditBuffer:
    """Tracks staged inline database cell edits with full Undo / Redo support."""

    def __init__(self) -> None:
        self.enabled: bool = False
        self.pending: dict[tuple[str, int], list[str]] = {}
        self.orig: dict[tuple[str, int], list[str]] = {}
        self.undo_stack: list[tuple[str, int, int, str, str]] = []
        self.redo_stack: list[tuple[str, int, int, str, str]] = []

    def clear(self) -> None:
        self.pending.clear()
        self.orig.clear()
        self.undo_stack.clear()
        self.redo_stack.clear()

    def row_cells(self, path: str, row_num: int, fallback: list[str]) -> list[str]:
        return self.pending.get((path, row_num), fallback)

    def is_cell_dirty(self, path: str, row_num: int, col_idx: int) -> bool:
        key = (path, row_num)
        if key not in self.pending or key not in self.orig:
            return False
        p = self.pending[key]
        o = self.orig[key]
        pv = p[col_idx] if col_idx < len(p) else ""
        ov = o[col_idx] if col_idx < len(o) else ""
        return pv != ov

    def record_edit(
        self, path: str, row_num: int, base_cells: list[str], col_idx: int, new_val: str
    ) -> bool:
        key = (path, row_num)
        if key not in self.orig:
            self.orig[key] = list(base_cells)
        cur = self.pending.setdefault(key, list(base_cells))
        if col_idx >= len(cur):
            cur.extend([""] * (col_idx - len(cur) + 1))
        if col_idx >= len(self.orig[key]):
            self.orig[key].extend([""] * (col_idx - len(self.orig[key]) + 1))
        old_val = cur[col_idx]
        if old_val == new_val:
            return False
        cur[col_idx] = new_val
        if cur == self.orig[key]:
            self.pending.pop(key, None)
        self.undo_stack.append((path, row_num, col_idx, old_val, new_val))
        self.redo_stack.clear()
        return True

    def undo(self) -> tuple[str, int, int] | None:
        if not self.undo_stack:
            return None
        path, row_num, col_idx, old_val, new_val = self.undo_stack.pop()
        self.redo_stack.append((path, row_num, col_idx, old_val, new_val))
        self._apply_raw(path, row_num, col_idx, old_val)
        return (path, row_num, col_idx)

    def redo(self) -> tuple[str, int, int] | None:
        if not self.redo_stack:
            return None
        path, row_num, col_idx, old_val, new_val = self.redo_stack.pop()
        self.undo_stack.append((path, row_num, col_idx, old_val, new_val))
        self._apply_raw(path, row_num, col_idx, new_val)
        return (path, row_num, col_idx)

    def _apply_raw(self, path: str, row_num: int, col_idx: int, val: str) -> None:
        key = (path, row_num)
        cur = self.pending.get(key)
        if cur is None:
            orig = self.orig.get(key)
            if orig is None:
                return
            cur = list(orig)
            self.pending[key] = cur
        if col_idx < len(cur):
            cur[col_idx] = val
        if key in self.orig and cur == self.orig[key]:
            self.pending.pop(key, None)

    @property
    def dirty_rows(self) -> int:
        return len(self.pending)


class BigTableModel(QAbstractTableModel):
    """Virtual sliding-window table model for multi-GB CSV/TSV/JSONL/Log files in constant RAM."""

    edited = Signal()

    def __init__(self, edit_buf: DbEditBuffer, parent=None) -> None:
        super().__init__(parent)
        self._edit_buf = edit_buf
        self._meta: BigFileMeta | None = None
        self._pages: OrderedDict[int, list[list[str]]] = OrderedDict()

    def set_meta(self, meta: BigFileMeta | None) -> None:
        self.beginResetModel()
        self._meta = meta
        self._pages.clear()
        self.endResetModel()

    def update_row_count(self, meta: BigFileMeta) -> None:
        self.beginResetModel()
        self._meta = meta
        self._pages.clear()
        self.endResetModel()

    def meta(self) -> BigFileMeta | None:
        return self._meta

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._meta is None:
            return 0
        return min(self._meta.total_rows, 2_000_000_000)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or self._meta is None:
            return 0
        return len(self._meta.headers)

    def _get_page(self, page_idx: int) -> list[list[str]]:
        if page_idx in self._pages:
            self._pages.move_to_end(page_idx)
            return self._pages[page_idx]
        if self._meta is None:
            return []
        try:
            rows = read_big_rows(self._meta.path, page_idx * PAGE_SIZE, PAGE_SIZE)
            parsed = [cells for _rnum, cells in rows]
        except Exception:
            parsed = []
        self._pages[page_idx] = parsed
        while len(self._pages) > MAX_CACHED_PAGES:
            self._pages.popitem(last=False)
        return parsed

    def _raw_row_cells(self, row: int) -> list[str]:
        page = self._get_page(row // PAGE_SIZE)
        local = row % PAGE_SIZE
        return page[local] if 0 <= local < len(page) else []

    def row_cells(self, row: int) -> list[str]:
        raw = self._raw_row_cells(row)
        if self._meta is None:
            return raw
        return self._edit_buf.row_cells(self._meta.path, row, raw)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        base = super().flags(index)
        if index.isValid() and self._edit_buf.enabled and self._meta is not None:
            return base | Qt.ItemFlag.ItemIsEditable
        return base

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self._meta is None:
            return None
        col = index.column()
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.EditRole):
            cells = self.row_cells(index.row())
            return cells[col] if col < len(cells) else ""
        if role == Qt.ItemDataRole.BackgroundRole:
            if self._edit_buf.is_cell_dirty(self._meta.path, index.row(), col):
                return QColor(theme.current().accent_soft)
        return None

    def setData(self, index: QModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if (
            not index.isValid()
            or role != Qt.ItemDataRole.EditRole
            or not self._edit_buf.enabled
            or self._meta is None
        ):
            return False
        raw = self._raw_row_cells(index.row())
        if not raw and len(self._meta.headers) > 0:
            raw = [""] * len(self._meta.headers)
        changed = self._edit_buf.record_edit(
            self._meta.path, index.row(), raw, index.column(), str(value)
        )
        if changed:
            self.dataChanged.emit(index, index)
            self.edited.emit()
        return changed

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole or self._meta is None:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return self._meta.headers[section] if section < len(self._meta.headers) else f"Col {section + 1}"
        return f"{section + 1:,}"


class BigSearchModel(QAbstractTableModel):
    """Table model displaying parallel search hits across one or many massive database files."""

    edited = Signal()

    def __init__(self, edit_buf: DbEditBuffer, parent=None) -> None:
        super().__init__(parent)
        self._edit_buf = edit_buf
        self._hits: list[BigSearchHit] = []
        self._headers: list[str] = []
        self._multi_file = False

    def set_results(self, hits: list[BigSearchHit], headers: list[str], multi_file: bool) -> None:
        self.beginResetModel()
        self._hits = hits
        self._headers = headers
        self._multi_file = multi_file
        self.endResetModel()

    def append_hits(self, new_hits: list[BigSearchHit], headers: list[str], multi_file: bool) -> None:
        if not new_hits:
            return
        if not self._headers:
            self.set_results(list(new_hits), headers, multi_file)
            return
        first = len(self._hits)
        last = first + len(new_hits) - 1
        self.beginInsertRows(QModelIndex(), first, last)
        self._hits.extend(new_hits)
        self.endInsertRows()

    def clear(self) -> None:
        self.set_results([], [], False)

    def hit_at(self, row: int) -> BigSearchHit | None:
        return self._hits[row] if 0 <= row < len(self._hits) else None

    def headers(self) -> list[str]:
        return self._headers

    def _data_col(self, col: int) -> int:
        prefix = 2 if self._multi_file else 1
        return col - prefix

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._hits)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() or not self._headers:
            return 0
        prefix = 2 if self._multi_file else 1
        return prefix + len(self._headers)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        base = super().flags(index)
        if index.isValid() and self._edit_buf.enabled and self._data_col(index.column()) >= 0:
            return base | Qt.ItemFlag.ItemIsEditable
        return base

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        hit = self._hits[index.row()]
        col = index.column()
        cidx = self._data_col(col)
        if role == Qt.ItemDataRole.BackgroundRole:
            if cidx >= 0 and self._edit_buf.is_cell_dirty(hit.file_path, hit.row_number, cidx):
                return QColor(theme.current().accent_soft)
            return None
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.EditRole):
            return None
        if self._multi_file:
            if col == 0:
                return hit.file_name
            if col == 1:
                return f"{hit.row_number + 1:,}"
        else:
            if col == 0:
                return f"{hit.row_number + 1:,}"
        cells = self._edit_buf.row_cells(hit.file_path, hit.row_number, hit.cells)
        return cells[cidx] if 0 <= cidx < len(cells) else ""

    def setData(self, index: QModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        cidx = self._data_col(index.column())
        if not index.isValid() or role != Qt.ItemDataRole.EditRole or not self._edit_buf.enabled or cidx < 0:
            return False
        hit = self._hits[index.row()]
        changed = self._edit_buf.record_edit(hit.file_path, hit.row_number, hit.cells, cidx, str(value))
        if changed:
            self.dataChanged.emit(index, index)
            self.edited.emit()
        return changed

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Vertical:
            return f"{section + 1:,}"
        if self._multi_file:
            if section == 0:
                return "File"
            if section == 1:
                return "Row #"
            idx = section - 2
        else:
            if section == 0:
                return "Row #"
            idx = section - 1
        return self._headers[idx] if idx < len(self._headers) else ""


_HL_TRANS = str.maketrans({
    "ي": "ی", "ى": "ی", "ئ": "ی",
    "ك": "ک", "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ۀ": "ه",
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
    "\u200c": " ",
})


def _fold_hl(text: str, case_sensitive: bool) -> str:
    s = text.translate(_HL_TRANS)
    return s if case_sensitive else s.lower()


def _extract_highlight_terms(query: str, case_sensitive: bool) -> list[str]:
    terms: list[str] = []
    for tok in query.replace('"', " ").split():
        if tok in ("OR", "AND") or tok.startswith("-"):
            continue
        for sep in (":", "=", ">", "<"):
            if sep in tok:
                tok = tok.split(sep, 1)[1]
                break
        folded = _fold_hl(tok.strip(), case_sensitive)
        if len(folded) >= 2 and folded not in terms:
            terms.append(folded)
    return terms


class _CellHighlightDelegate(QStyledItemDelegate):
    """Highlights query matches directly inside visible search result cells at 60fps."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._terms: list[str] = []
        self._case_sensitive = False

    def set_query(self, query: str, case_sensitive: bool) -> None:
        self._case_sensitive = case_sensitive
        self._terms = _extract_highlight_terms(query, case_sensitive)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        if not self._terms:
            super().paint(painter, option, index)
            return
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if not text:
            super().paint(painter, option, index)
            return

        folded = _fold_hl(text, self._case_sensitive)
        spans: list[tuple[int, int]] = []
        if len(folded) == len(text):
            for t in self._terms:
                pos = 0
                while True:
                    idx = folded.find(t, pos)
                    if idx == -1:
                        break
                    spans.append((idx, len(t)))
                    pos = idx + len(t)
        if not spans:
            super().paint(painter, option, index)
            return

        pal = theme.current()
        painter.save()
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        layout = QTextLayout(text, opt.font)
        topt = QTextOption(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        topt.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(topt)

        hl_fmt = QTextCharFormat()
        hl_fmt.setBackground(QColor(pal.highlight_bg))
        hl_fmt.setForeground(QColor(pal.highlight_fg))
        hl_fmt.setFontWeight(QFont.Weight.Bold)
        ranges = []
        for s, length in spans:
            r = QTextLayout.FormatRange()
            r.start = s
            r.length = length
            r.format = hl_fmt
            ranges.append(r)
        layout.setFormats(ranges)
        layout.beginLayout()
        line = layout.createLine()
        if line.isValid():
            line.setLineWidth(max(100, text_rect.width()))
        layout.endLayout()

        y_off = text_rect.top() + max(0.0, (text_rect.height() - QFontMetrics(opt.font).height()) / 2.0)
        painter.setClipRect(text_rect)
        painter.setPen(QColor(pal.text))
        layout.draw(painter, QPointF(text_rect.left() + 2, y_off))
        painter.restore()


class _BigBatchOpenWorker(QThread):
    completed = Signal(object, object)  # (list[BigFileMeta], list[tuple[str, str]])
    failed = Signal(str)

    def __init__(self, paths: list[str], already_loaded: set[str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.paths = paths
        self.already_loaded = already_loaded or set()

    def run(self) -> None:
        try:
            metas, errors = prepare_and_open_batch(self.paths, already_loaded_orig=self.already_loaded)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(metas, errors)


class _BigIndexWorker(QThread):
    completed = Signal(object)  # BigFileMeta
    failed = Signal(str)

    def __init__(self, path: str, build_bloom: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.path = path
        self.build_bloom = build_bloom

    def run(self) -> None:
        try:
            meta = open_big_file(self.path, build_full=True, build_bloom=self.build_bloom)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(meta)


class _BigBuildAllWorker(QThread):
    completed = Signal(object)  # list[BigFileMeta]
    failed = Signal(str)

    def __init__(self, paths: list[str], build_bloom: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.paths = paths
        self.build_bloom = build_bloom

    def run(self) -> None:
        try:
            metas = build_all_indexes(self.paths, build_bloom=self.build_bloom)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(metas)


class _BigSearchWorker(QThread):
    completed = Signal(object)  # BigSearchResponse
    failed = Signal(str)

    def __init__(
        self, paths: list[str], query: str, col: str,
        case: bool, whole: bool, regex: bool, max_results: int, parent=None,
    ) -> None:
        super().__init__(parent)
        self.paths = paths
        self.query = query
        self.col = col
        self.case = case
        self.whole = whole
        self.regex = regex
        self.max_results = max_results

    def run(self) -> None:
        try:
            resp = search_big_files(
                self.paths, self.query, col_filter=self.col,
                case_sensitive=self.case, whole_word=self.whole,
                regex_mode=self.regex, max_results=self.max_results,
            )
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.completed.emit(resp)


class _DataTableView(QTableView):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setWordWrap(False)
        self.verticalHeader().setDefaultSectionSize(28)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_C and event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            idx = self.currentIndex()
            if idx.isValid():
                val = self.model().data(idx, Qt.ItemDataRole.DisplayRole)
                QApplication.clipboard().setText(str(val or ""))
                return
        super().keyPressEvent(event)


class BigDataView(QWidget):
    """Full workspace for browsing and searching multi-GB CSV/TSV/JSONL/Log/SQL databases."""

    paths_changed = Signal(list)
    limit_changed = Signal(int)

    def __init__(
        self,
        initial_paths: list[str] | None = None,
        default_limit: int = 5000,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._files: dict[str, BigFileMeta] = {}
        self._active_path: str | None = None
        self._last_search: BigSearchResponse | None = None
        self._mode = "browse"  # "browse" | "search"
        self._open_worker: _BigBatchOpenWorker | None = None
        self._index_worker: _BigIndexWorker | _BigBuildAllWorker | None = None
        self._search_worker: _BigSearchWorker | None = None
        self._bloom_queue: list[str] = []
        self._search_targets: list[str] = []
        self._search_headers: list[str] = []
        self._stream_hits_seen = 0
        self._search_t0 = 0.0
        self._file_hit_badges: dict[str, int] = {}
        self._last_polled_badges: dict[str, int] = {}
        self._edit_buf = DbEditBuffer()
        self._insp_record_key: tuple[str, int, list[str], list[str]] | None = None
        self._syncing_insp = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # -- Unified Top Search Bar (Clean, uncluttered) --
        top_frame = QFrame(self)
        top_frame.setObjectName("searchFrame")
        top_lay = QHBoxLayout(top_frame)
        top_lay.setContentsMargins(10, 4, 8, 4)
        top_lay.setSpacing(6)

        self.search_icon = QLabel(top_frame)
        self.search_icon.setFixedSize(18, 18)

        self.search_input = QLineEdit(top_frame)
        self.search_input.setObjectName("searchField")
        self.search_input.setPlaceholderText(tr("bd_search_placeholder"))
        self.search_input.setClearButtonEnabled(True)
        self.search_input.returnPressed.connect(self.run_search)

        self.col_combo = QComboBox(top_frame)
        self.col_combo.addItem(tr("bd_all_columns"), "")
        self.col_combo.setMinimumWidth(130)

        self.case_btn = QToolButton(top_frame)
        self.case_btn.setText("Aa")
        self.case_btn.setCheckable(True)
        self.case_btn.setProperty("mode", True)
        self.case_btn.setToolTip(tr("mode_case"))

        self.word_btn = QToolButton(top_frame)
        self.word_btn.setText(r"\b")
        self.word_btn.setCheckable(True)
        self.word_btn.setProperty("mode", True)
        self.word_btn.setToolTip(tr("mode_whole_word"))

        self.regex_btn = QToolButton(top_frame)
        self.regex_btn.setText(".*")
        self.regex_btn.setCheckable(True)
        self.regex_btn.setProperty("mode", True)
        self.regex_btn.setToolTip(tr("mode_regex"))

        self.limit_combo = QComboBox(top_frame)
        self.limit_combo.addItem(tr("bd_limit_all"), 0)
        for lim in (500, 2000, 5000, 20000, 100000):
            self.limit_combo.addItem(f"Max {lim:,}", lim)
        lim_idx = self.limit_combo.findData(int(default_limit))
        if lim_idx >= 0:
            self.limit_combo.setCurrentIndex(lim_idx)
        else:
            self.limit_combo.addItem(f"Max {int(default_limit):,}", int(default_limit))
            self.limit_combo.setCurrentIndex(self.limit_combo.count() - 1)
        self.limit_combo.currentIndexChanged.connect(
            lambda: self.limit_changed.emit(int(self.limit_combo.currentData() if self.limit_combo.currentData() is not None else 5000))
        )

        self.search_btn = QPushButton(tr("bd_search_btn"), top_frame)
        self.search_btn.setProperty("primary", True)
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_btn.clicked.connect(self.run_search)

        self.cancel_search_btn = QPushButton(tr("cancel"), top_frame)
        self.cancel_search_btn.setProperty("danger", True)
        self.cancel_search_btn.setVisible(False)
        self.cancel_search_btn.clicked.connect(cancel_big_search)

        for w in (self.search_icon, self.search_input):
            top_lay.addWidget(w, 1 if w is self.search_input else 0)
        for w in (
            self.col_combo, self.case_btn, self.word_btn, self.regex_btn,
            self.limit_combo, self.search_btn, self.cancel_search_btn,
        ):
            top_lay.addWidget(w)

        # -- Main 3-Pane Splitter: [Left DB Files & Columns | Center Grid | Right Record Inspector] --
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setHandleWidth(6)

        # Left Panel
        left_card = QFrame(self)
        left_card.setProperty("card", True)
        left_card.setMinimumWidth(220)
        left_card.setMaximumWidth(330)
        llay = QVBoxLayout(left_card)
        llay.setContentsMargins(10, 10, 10, 10)
        llay.setSpacing(8)

        open_row = QHBoxLayout()
        open_row.setSpacing(6)
        self.open_files_btn = QPushButton(tr("bd_open_files"), left_card)
        self.open_files_btn.setProperty("primary", True)
        self.open_files_btn.clicked.connect(self.choose_files)
        self.open_folder_btn = QPushButton(tr("bd_open_folder"), left_card)
        self.open_folder_btn.clicked.connect(self.choose_folder)
        for b in (self.open_files_btn, self.open_folder_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            open_row.addWidget(b)

        files_hdr = QHBoxLayout()
        self.files_lbl = QLabel(tr("bd_files_heading"), left_card)
        self.files_lbl.setProperty("role", "section")
        self.sel_all_btn = QPushButton(tr("bd_select_all"), left_card)
        self.sel_all_btn.setProperty("flat", True)
        self.sel_all_btn.clicked.connect(lambda: self._check_all_files(True))
        self.sel_none_btn = QPushButton(tr("bd_select_none"), left_card)
        self.sel_none_btn.setProperty("flat", True)
        self.sel_none_btn.clicked.connect(lambda: self._check_all_files(False))
        self.clear_files_btn = QPushButton(tr("bd_clear_files"), left_card)
        self.clear_files_btn.setProperty("flat", True)
        self.clear_files_btn.clicked.connect(self._clear_files)
        files_hdr.addWidget(self.files_lbl, 1)
        files_hdr.addWidget(self.sel_all_btn)
        files_hdr.addWidget(self.sel_none_btn)
        files_hdr.addWidget(self.clear_files_btn)

        self.files_filter = QLineEdit(left_card)
        self.files_filter.setPlaceholderText(tr("bd_filter_tables"))
        self.files_filter.setClearButtonEnabled(True)
        self.files_filter.textChanged.connect(self._filter_files_list)

        self.files_list = QListWidget(left_card)
        self.files_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.files_list.customContextMenuRequested.connect(self._show_files_context_menu)
        self.files_list.currentItemChanged.connect(self._on_file_selected)

        self.build_bloom_btn = QPushButton(tr("bd_build_fast_index"), left_card)
        self.build_bloom_btn.setToolTip(tr("bd_build_fast_tooltip"))
        self.build_bloom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.build_bloom_btn.clicked.connect(self.build_all_fast_indexes)

        self.cols_lbl = QLabel(tr("bd_columns_heading"), left_card)
        self.cols_lbl.setProperty("role", "section")
        self.cols_list = QListWidget(left_card)
        self.cols_list.itemDoubleClicked.connect(self._on_column_double_clicked)

        llay.addLayout(open_row)
        llay.addLayout(files_hdr)
        llay.addWidget(self.files_filter)
        llay.addWidget(self.files_list, 3)
        llay.addWidget(self.build_bloom_btn)
        llay.addWidget(self.cols_lbl)
        llay.addWidget(self.cols_list, 2)

        # Center Panel (Unified Toolbar + Table Workspace)
        center_card = QFrame(self)
        center_card.setProperty("card", True)
        clay = QVBoxLayout(center_card)
        clay.setContentsMargins(10, 8, 10, 10)
        clay.setSpacing(6)

        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        self.status_lbl = QLabel("", center_card)
        self.status_lbl.setProperty("role", "muted")
        self.idx_bar = QProgressBar(center_card)
        self.idx_bar.setFixedWidth(150)
        self.idx_bar.setVisible(False)
        self.idx_cancel_btn = QPushButton(tr("cancel"), center_card)
        self.idx_cancel_btn.setProperty("flat", True)
        self.idx_cancel_btn.setVisible(False)
        self.idx_cancel_btn.clicked.connect(cancel_big_index)

        self.browse_btn = QPushButton(tr("bd_back_browse"), center_card)
        self.browse_btn.setVisible(False)
        self.browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_btn.clicked.connect(self._switch_to_browse)

        self.goto_input = QLineEdit(center_card)
        self.goto_input.setPlaceholderText(tr("bd_goto_row"))
        self.goto_input.setToolTip(tr("bd_goto_tooltip"))
        self.goto_input.setFixedWidth(85)
        self.goto_input.returnPressed.connect(self._jump_to_row_input)

        # Edit DB controls: clean toggle + Undo/Redo + ✓ Save + ✕ Discard
        self.edit_btn = QPushButton(tr("bd_edit_btn"), center_card)
        self.edit_btn.setToolTip(tr("bd_edit_tooltip"))
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_btn.clicked.connect(self._enter_edit_mode)

        self.undo_btn = QToolButton(center_card)
        self.undo_btn.setProperty("icon", True)
        self.undo_btn.setToolTip(f"{tr('bd_undo_btn')} (Ctrl+Z)")
        self.undo_btn.setEnabled(False)
        self.undo_btn.setVisible(False)
        self.undo_btn.clicked.connect(self.undo_edit)

        self.redo_btn = QToolButton(center_card)
        self.redo_btn.setProperty("icon", True)
        self.redo_btn.setToolTip(f"{tr('bd_redo_btn')} (Ctrl+Y)")
        self.redo_btn.setEnabled(False)
        self.redo_btn.setVisible(False)
        self.redo_btn.clicked.connect(self.redo_edit)

        self.save_edit_btn = QPushButton(tr("bd_save_edits"), center_card)
        self.save_edit_btn.setProperty("success", True)
        self.save_edit_btn.setToolTip(tr("bd_save_edits_tooltip"))
        self.save_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_edit_btn.setVisible(False)
        self.save_edit_btn.clicked.connect(self.save_edits)

        self.discard_edit_btn = QPushButton(tr("bd_discard_edits"), center_card)
        self.discard_edit_btn.setProperty("danger", True)
        self.discard_edit_btn.setToolTip(tr("bd_discard_edits_tooltip"))
        self.discard_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.discard_edit_btn.setVisible(False)
        self.discard_edit_btn.clicked.connect(self.discard_edits)

        self.export_btn = QPushButton(tr("bd_export_btn"), center_card)
        self.export_btn.setVisible(False)
        self.export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_btn.clicked.connect(self.export_hits)

        status_row.addWidget(self.status_lbl, 1)
        status_row.addWidget(self.idx_bar)
        status_row.addWidget(self.idx_cancel_btn)
        status_row.addWidget(self.browse_btn)
        status_row.addWidget(self.goto_input)
        status_row.addWidget(self.edit_btn)
        status_row.addWidget(self.undo_btn)
        status_row.addWidget(self.redo_btn)
        status_row.addWidget(self.save_edit_btn)
        status_row.addWidget(self.discard_edit_btn)
        status_row.addWidget(self.export_btn)

        self.table_stack = QStackedWidget(center_card)

        # Empty page with friendly onboarding actions
        empty_w = QWidget(center_card)
        elay = QVBoxLayout(empty_w)
        elay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        elay.setSpacing(12)
        self.empty_icon = QLabel(empty_w)
        self.empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title = QLabel(tr("bd_empty_title"), empty_w)
        self.empty_title.setProperty("role", "empty-title")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub = QLabel(tr("bd_empty_subtitle"), empty_w)
        self.empty_sub.setProperty("role", "muted")
        self.empty_sub.setWordWrap(True)
        self.empty_sub.setMaximumWidth(480)
        self.empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_btns = QHBoxLayout()
        empty_btns.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_btns.setSpacing(10)
        self.empty_files_btn = QPushButton(tr("bd_open_files"), empty_w)
        self.empty_files_btn.setProperty("primary", True)
        self.empty_files_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_files_btn.clicked.connect(self.choose_files)
        self.empty_folder_btn = QPushButton(tr("bd_open_folder"), empty_w)
        self.empty_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_folder_btn.clicked.connect(self.choose_folder)
        empty_btns.addWidget(self.empty_files_btn)
        empty_btns.addWidget(self.empty_folder_btn)
        elay.addWidget(self.empty_icon)
        elay.addWidget(self.empty_title)
        elay.addWidget(self.empty_sub)
        elay.addLayout(empty_btns)

        self.browse_model = BigTableModel(self._edit_buf, self)
        self.browse_model.edited.connect(self._on_model_edited)
        self.browse_table = _DataTableView(center_card)
        self.browse_table.setModel(self.browse_model)
        self.browse_table.selectionModel().currentRowChanged.connect(self._on_browse_row_changed)
        self.browse_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.browse_table.customContextMenuRequested.connect(self._browse_context_menu)

        self.search_model = BigSearchModel(self._edit_buf, self)
        self.search_model.edited.connect(self._on_model_edited)
        self.search_table = _DataTableView(center_card)
        self.search_table.setModel(self.search_model)
        self._hl_delegate = _CellHighlightDelegate(self.search_table)
        self.search_table.setItemDelegate(self._hl_delegate)
        self.search_table.selectionModel().currentRowChanged.connect(self._on_search_row_changed)
        self.search_table.doubleClicked.connect(self._on_search_double_clicked)
        self.search_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.search_table.customContextMenuRequested.connect(self._search_context_menu)

        self.table_stack.addWidget(empty_w)
        self.table_stack.addWidget(self.browse_table)
        self.table_stack.addWidget(self.search_table)

        clay.addLayout(status_row)
        clay.addWidget(self.table_stack, 1)

        # Right Panel (Record Inspector)
        right_card = QFrame(self)
        right_card.setProperty("card", True)
        right_card.setMinimumWidth(250)
        right_card.setMaximumWidth(420)
        rlay = QVBoxLayout(right_card)
        rlay.setContentsMargins(10, 10, 10, 10)
        rlay.setSpacing(8)

        insp_hdr = QHBoxLayout()
        self.insp_title = QLabel(tr("bd_inspector_heading"), right_card)
        self.insp_title.setProperty("role", "heading")
        self.copy_json_btn = QPushButton(tr("bd_copy_row_json"), right_card)
        self.copy_json_btn.setProperty("flat", True)
        self.copy_json_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_json_btn.clicked.connect(self._copy_inspector_json)
        insp_hdr.addWidget(self.insp_title, 1)
        insp_hdr.addWidget(self.copy_json_btn)

        self.insp_sub = QLabel(tr("bd_inspector_hint"), right_card)
        self.insp_sub.setProperty("role", "muted")
        self.insp_sub.setWordWrap(True)

        self.inspector = QTableWidget(0, 2, right_card)
        self.inspector.setHorizontalHeaderLabels(["Field", "Value"])
        self.inspector.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.inspector.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.inspector.verticalHeader().setVisible(False)
        self.inspector.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.inspector.setAlternatingRowColors(True)
        self.inspector.setWordWrap(True)
        self.inspector.cellDoubleClicked.connect(self._copy_inspector_cell)
        self.inspector.itemChanged.connect(self._on_inspector_item_changed)

        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self.undo_edit)
        QShortcut(QKeySequence.StandardKey.Redo, self, activated=self.redo_edit)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self.redo_edit)
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.save_edits)

        rlay.addLayout(insp_hdr)
        rlay.addWidget(self.insp_sub)
        rlay.addWidget(self.inspector, 1)

        splitter.addWidget(left_card)
        splitter.addWidget(center_card)
        splitter.addWidget(right_card)
        splitter.setSizes([255, 760, 305])

        root.addWidget(top_frame)
        root.addWidget(splitter, 1)

        self._idx_poll = QTimer(self)
        self._idx_poll.setInterval(150)
        self._idx_poll.timeout.connect(self._poll_index_progress)

        self._search_poll = QTimer(self)
        self._search_poll.setInterval(120)
        self._search_poll.timeout.connect(self._poll_search_progress)

        self._current_record: tuple[list[str], list[str]] | None = None
        self.refresh_theme()

        if initial_paths:
            QTimer.singleShot(100, lambda: self.add_paths(initial_paths))

    def refresh_theme(self) -> None:
        pal = theme.current()
        self.search_icon.setPixmap(icons.pixmap("search", pal.text_muted, 17))
        self.empty_icon.setPixmap(icons.pixmap("database", pal.accent, 44))
        self.edit_btn.setIcon(icons.icon("edit", pal.accent, 14))
        self.undo_btn.setIcon(icons.icon("undo", pal.text, 14))
        self.redo_btn.setIcon(icons.icon("redo", pal.text, 14))
        self.save_edit_btn.setIcon(icons.icon("check", "#052e16", 14))
        self.discard_edit_btn.setIcon(icons.icon("x", pal.danger, 14))
        self.export_btn.setIcon(icons.icon("export", pal.accent, 14))
        self.build_bloom_btn.setIcon(icons.icon("bolt", pal.warning, 14))

    def retranslate_ui(self) -> None:
        self.search_input.setPlaceholderText(tr("bd_search_placeholder"))
        self.col_combo.setItemText(0, tr("bd_all_columns"))
        self.case_btn.setToolTip(tr("mode_case"))
        self.word_btn.setToolTip(tr("mode_whole_word"))
        self.regex_btn.setToolTip(tr("mode_regex"))
        self.search_btn.setText(tr("bd_search_btn"))
        self.cancel_search_btn.setText(tr("cancel"))
        self.browse_btn.setText(tr("bd_back_browse"))
        self.goto_input.setPlaceholderText(tr("bd_goto_row"))
        self.goto_input.setToolTip(tr("bd_goto_tooltip"))
        self.edit_btn.setText(tr("bd_edit_btn"))
        self.edit_btn.setToolTip(tr("bd_edit_tooltip"))
        self.undo_btn.setToolTip(f"{tr('bd_undo_btn')} (Ctrl+Z)")
        self.redo_btn.setToolTip(f"{tr('bd_redo_btn')} (Ctrl+Y)")
        self.save_edit_btn.setText(tr("bd_save_edits"))
        self.save_edit_btn.setToolTip(tr("bd_save_edits_tooltip"))
        self.discard_edit_btn.setText(tr("bd_discard_edits"))
        self.discard_edit_btn.setToolTip(tr("bd_discard_edits_tooltip"))
        self.export_btn.setText(tr("bd_export_btn"))
        self.open_files_btn.setText(tr("bd_open_files"))
        self.open_folder_btn.setText(tr("bd_open_folder"))
        self.empty_files_btn.setText(tr("bd_open_files"))
        self.empty_folder_btn.setText(tr("bd_open_folder"))
        self.files_lbl.setText(tr("bd_files_heading"))
        self.files_filter.setPlaceholderText(tr("bd_filter_tables"))
        self.cols_lbl.setText(tr("bd_columns_heading"))
        self.sel_all_btn.setText(tr("bd_select_all"))
        self.sel_none_btn.setText(tr("bd_select_none"))
        self.clear_files_btn.setText(tr("bd_clear_files"))
        self.build_bloom_btn.setText(tr("bd_build_fast_index"))
        self.build_bloom_btn.setToolTip(tr("bd_build_fast_tooltip"))
        self.limit_combo.setItemText(0, tr("bd_limit_all"))
        self.insp_title.setText(tr("bd_inspector_heading"))
        self.copy_json_btn.setText(tr("bd_copy_row_json"))
        self.empty_title.setText(tr("bd_empty_title"))
        self.empty_sub.setText(tr("bd_empty_subtitle"))

    # -- file management -----------------------------------------------------

    def choose_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, tr("bd_choose_files"), "",
            "Databases, SQL MDF, Excel, SQLite & Logs (*.csv *.tsv *.mdf *.xlsx *.db *.sqlite *.sqlite3 *.gz *.jsonl *.ndjson *.log *.sql *.txt);;All Files (*)",
        )
        if files:
            self.add_paths(files)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("bd_choose_folder"))
        if folder:
            self.add_paths([folder])

    def add_paths(self, paths_in: list[str]) -> None:
        if not paths_in:
            return
        if self._open_worker is not None and self._open_worker.isRunning():
            self._open_worker.wait(3000)

        already = {m.orig_path or p for p, m in self._files.items()} | set(self._files.keys())
        self.idx_bar.setRange(0, 0)
        self.idx_bar.setVisible(True)
        self._open_worker = _BigBatchOpenWorker(list(paths_in), already_loaded=already, parent=self)
        self._open_worker.completed.connect(self._on_batch_open_done)
        self._open_worker.failed.connect(self._on_batch_open_failed)
        self._open_worker.start()

    def _on_batch_open_done(self, metas: list[BigFileMeta], errors: list[tuple[str, str]]) -> None:
        if self._index_worker is None or not self._index_worker.isRunning():
            self.idx_bar.setVisible(False)
            self.idx_bar.setRange(0, 100)
        if errors:
            msg = "\n".join(f"{Path(p).name}: {err}" for p, err in errors[:5])
            QMessageBox.warning(self, tr("error_prefix"), msg)
        added = False
        self.files_list.setUpdatesEnabled(False)
        try:
            for meta in metas:
                if meta.path in self._files:
                    continue
                self._files[meta.path] = meta
                item = QListWidgetItem(self._format_file_label(meta))
                item.setData(Qt.ItemDataRole.UserRole, meta.path)
                item.setToolTip(meta.orig_path or meta.path)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
                self.files_list.addItem(item)
                added = True
        finally:
            self.files_list.setUpdatesEnabled(True)

        if added:
            self.paths_changed.emit(list(self._files.keys()))
            if self.files_list.currentRow() < 0 and self.files_list.count() > 0:
                self.files_list.setCurrentRow(0)
            self.build_all_fast_indexes()

    def _on_batch_open_failed(self, msg: str) -> None:
        if self._index_worker is None or not self._index_worker.isRunning():
            self.idx_bar.setVisible(False)
            self.idx_bar.setRange(0, 100)
        QMessageBox.warning(self, tr("error_prefix"), msg)

    def _clear_files(self) -> None:
        cancel_big_index()
        cancel_big_search()
        self._bloom_queue.clear()
        self._edit_buf.clear()
        self._file_hit_badges.clear()
        self._last_polled_badges.clear()
        self._set_edit_mode_ui(False)
        self._files.clear()
        self._active_path = None
        self.files_list.clear()
        self.cols_list.clear()
        self.browse_model.set_meta(None)
        self.search_model.clear()
        self.table_stack.setCurrentIndex(0)
        self.status_lbl.setText("")
        self.paths_changed.emit([])

    def _filter_files_list(self, text: str) -> None:
        q = text.strip().lower()
        for i in range(self.files_list.count()):
            it = self.files_list.item(i)
            it.setHidden(bool(q) and q not in it.text().lower())

    def _refresh_file_labels(self) -> None:
        for i in range(self.files_list.count()):
            it = self.files_list.item(i)
            p = it.data(Qt.ItemDataRole.UserRole)
            meta = self._files.get(p)
            if meta is not None:
                it.setText(self._format_file_label(meta, self._file_hit_badges.get(p)))

    @staticmethod
    def _format_file_label(meta: BigFileMeta, hit_count: int | None = None) -> str:
        prefix = "" if meta.fully_indexed else "~"
        bolt = "⚡ " if meta.has_bloom else ""
        title = meta.display_name or meta.name
        hit_s = f" · {hit_count:,} hits" if hit_count and hit_count > 0 else ""
        enc_s = f" · [{meta.encoding_label}]" if meta.encoding_label else ""
        return f"{bolt}{title}\n   {human_size(meta.file_size)} · {prefix}{meta.total_rows:,} rows{enc_s}{hit_s}"

    def _show_files_context_menu(self, pos) -> None:
        item = self.files_list.itemAt(pos)
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        meta = self._files.get(path)
        if meta is None:
            return
        menu = QMenu(self)
        act_export_dec = menu.addAction(tr("bd_save_decoded"))
        act_open_this = menu.addAction(tr("bd_back_browse"))
        chosen = menu.exec(self.files_list.viewport().mapToGlobal(pos))
        if chosen == act_open_this:
            self.files_list.setCurrentItem(item)
        elif chosen == act_export_dec:
            self.export_decoded_copy(meta)

    def export_decoded_copy(self, meta: BigFileMeta) -> None:
        default_stem = Path(meta.orig_path or meta.path).stem
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            tr("bd_save_decoded"),
            f"{default_stem}_decoded.csv",
            "UTF-8 CSV (*.csv);;All Files (*)",
        )
        if not out_path:
            return
        try:
            n_rows = export_decoded_file(meta.path, out_path)
            QMessageBox.information(
                self,
                tr("export_success_title"),
                tr("bd_decoded_saved", rows=f"{n_rows:,}", path=Path(out_path).name),
            )
        except Exception as exc:
            QMessageBox.warning(self, tr("error_prefix"), str(exc))

    def _check_all_files(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.files_list.count()):
            self.files_list.item(i).setCheckState(state)

    def _checked_paths(self) -> list[str]:
        res = []
        for i in range(self.files_list.count()):
            it = self.files_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                res.append(it.data(Qt.ItemDataRole.UserRole))
        if not res and self._active_path:
            res.append(self._active_path)
        return res

    def _on_file_selected(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        path = current.data(Qt.ItemDataRole.UserRole)
        self._active_path = path
        meta = self._files.get(path)
        if meta is None:
            return

        self._populate_columns(meta.headers)
        self.browse_model.set_meta(meta)
        self._resize_table_columns(self.browse_table, len(meta.headers))
        self._switch_to_browse()
        self._update_browse_status(meta)

        if (not meta.fully_indexed or not meta.has_bloom) and meta.encoding_code != 6 and (
            self._index_worker is None or not self._index_worker.isRunning()
        ):
            self._start_bg_index(path, build_bloom=True)

    def _populate_columns(self, headers: list[str]) -> None:
        self.cols_list.clear()
        self.col_combo.blockSignals(True)
        self.col_combo.clear()
        self.col_combo.addItem(tr("bd_all_columns"), "")
        for h in headers:
            self.cols_list.addItem(h)
            self.col_combo.addItem(h, h)
        self.col_combo.blockSignals(False)

    def _on_column_double_clicked(self, item: QListWidgetItem) -> None:
        col = item.text()
        cur = self.search_input.text().strip()
        prefix = f"{col}:"
        if prefix not in cur:
            self.search_input.setText(f"{cur} {prefix}".strip() if cur else prefix)
        self.search_input.setFocus()

    def _resize_table_columns(self, table: QTableView, col_count: int) -> None:
        hdr = table.horizontalHeader()
        for c in range(min(col_count, 30)):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            table.setColumnWidth(c, 155)

    def _update_browse_status(self, meta: BigFileMeta) -> None:
        prefix = "" if meta.fully_indexed else "~"
        status = tr(
            "bd_browse_status",
            name=meta.display_name or meta.name,
            rows=f"{prefix}{meta.total_rows:,}",
            size=human_size(meta.file_size),
            cols=len(meta.headers),
        )
        if meta.encoding_label:
            status += f" · [{meta.encoding_label}]"
        self.status_lbl.setText(status)

    # -- background sparse + Bloom indexing ----------------------------------

    def build_all_fast_indexes(self) -> None:
        targets = [p for p, m in self._files.items() if not m.has_bloom]
        if not targets:
            return
        if self._active_path and self._active_path in targets:
            targets.remove(self._active_path)
            targets.insert(0, self._active_path)
        self._bloom_queue.clear()
        if self._index_worker is not None and self._index_worker.isRunning():
            if isinstance(self._index_worker, _BigBuildAllWorker) and set(targets).issubset(
                set(self._index_worker.paths)
            ):
                return
            cancel_big_index()
            self._index_worker.wait(1500)
        self._index_worker = _BigBuildAllWorker(targets, build_bloom=True, parent=self)
        self._index_worker.completed.connect(self._on_build_all_done)
        self._index_worker.failed.connect(self._on_index_failed)
        self.idx_bar.setRange(0, 100)
        self.idx_bar.setValue(0)
        self.idx_bar.setVisible(True)
        self.idx_cancel_btn.setVisible(True)
        self._idx_poll.start()
        self._index_worker.start()

    def _next_bloom_in_queue(self) -> None:
        while self._bloom_queue:
            p = self._bloom_queue.pop(0)
            m = self._files.get(p)
            if m and not m.has_bloom:
                self._start_bg_index(p, build_bloom=True)
                return

    def _start_bg_index(self, path: str, build_bloom: bool = False) -> None:
        if self._index_worker is not None and self._index_worker.isRunning():
            cancel_big_index()
            self._index_worker.wait(1000)
        self._index_worker = _BigIndexWorker(path, build_bloom=build_bloom, parent=self)
        self._index_worker.completed.connect(self._on_index_done)
        self._index_worker.failed.connect(self._on_index_failed)
        self.idx_bar.setRange(0, 100)
        self.idx_bar.setValue(0)
        self.idx_bar.setVisible(True)
        self.idx_cancel_btn.setVisible(True)
        self._idx_poll.start()
        self._index_worker.start()

    def _poll_index_progress(self) -> None:
        done, total, rows = big_index_progress()
        if total > 0:
            pct = int((done * 100) / total)
            self.idx_bar.setValue(min(100, pct))
            if isinstance(self._index_worker, _BigBuildAllWorker):
                n = len(self._index_worker.paths)
                name = Path(self._index_worker.paths[0]).name if n == 1 else f"{n} DBs"
            elif isinstance(self._index_worker, _BigIndexWorker):
                name = Path(self._index_worker.path).name
            else:
                name = ""
            self.status_lbl.setText(tr(
                "bd_indexing_status",
                name=name, done=human_size(done), total=human_size(total), rows=f"{rows:,}",
            ))

    @staticmethod
    def _merge_meta_preserve_display(old_meta: BigFileMeta | None, new_meta: BigFileMeta) -> BigFileMeta:
        if old_meta is None:
            return new_meta
        if old_meta.display_name:
            new_meta.display_name = old_meta.display_name
        if old_meta.orig_path:
            new_meta.orig_path = old_meta.orig_path
        if old_meta.encoding_label and not new_meta.encoding_label:
            new_meta.encoding_label = old_meta.encoding_label
        elif old_meta.encoding_label and "→" in old_meta.encoding_label and new_meta.encoding_label and old_meta.encoding_label not in new_meta.encoding_label:
            prefix = old_meta.encoding_label.split("·", 1)[0].strip()
            if prefix in ("XLSX → CSV", "SQLite → CSV", "GZip → Decoded"):
                new_meta.encoding_label = f"{prefix} · {new_meta.encoding_label}"
        return new_meta

    def _on_build_all_done(self, metas: list[BigFileMeta]) -> None:
        self._idx_poll.stop()
        self.idx_bar.setVisible(False)
        self.idx_cancel_btn.setVisible(False)
        for meta in metas:
            meta = self._merge_meta_preserve_display(self._files.get(meta.path), meta)
            self._files[meta.path] = meta
            if self._active_path == meta.path:
                self.browse_model.update_row_count(meta)
                if self._mode == "browse":
                    self._update_browse_status(meta)
        self._refresh_file_labels()

    def _on_index_done(self, meta: BigFileMeta) -> None:
        self._idx_poll.stop()
        self.idx_bar.setVisible(False)
        self.idx_cancel_btn.setVisible(False)
        meta = self._merge_meta_preserve_display(self._files.get(meta.path), meta)
        self._files[meta.path] = meta
        self._refresh_file_labels()
        if self._active_path == meta.path:
            self.browse_model.update_row_count(meta)
            if self._mode == "browse":
                self._update_browse_status(meta)
        if self._bloom_queue:
            self._next_bloom_in_queue()

    def _on_index_failed(self, msg: str) -> None:
        self._idx_poll.stop()
        self.idx_bar.setVisible(False)
        self.idx_cancel_btn.setVisible(False)
        self._bloom_queue.clear()
        if msg != "cancelled":
            self.status_lbl.setText(f"{tr('error_prefix')}: {msg}")

    # -- navigation & search -------------------------------------------------

    def _switch_to_browse(self) -> None:
        self._mode = "browse"
        self.browse_btn.setVisible(False)
        self.export_btn.setVisible(False)
        if self._active_path and self._active_path in self._files:
            self.table_stack.setCurrentWidget(self.browse_table)
            self._update_browse_status(self._files[self._active_path])
        else:
            self.table_stack.setCurrentIndex(0)

    def _jump_to_row_input(self) -> None:
        txt = self.goto_input.text().strip().replace(",", "")
        if not txt.isdigit() or self._active_path is None:
            return
        row_idx = max(0, int(txt) - 1)
        self.jump_to_row(row_idx)

    def jump_to_row(self, row_idx: int) -> None:
        self._switch_to_browse()
        total = self.browse_model.rowCount()
        if total == 0:
            return
        clamped = min(max(0, row_idx), total - 1)
        idx = self.browse_model.index(clamped, 0)
        self.browse_table.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.browse_table.setCurrentIndex(idx)

    def run_search(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            self._switch_to_browse()
            return
        targets = self._checked_paths()
        if not targets:
            return
        if self._search_worker is not None and self._search_worker.isRunning():
            cancel_big_search()
            self._search_worker.wait(1000)

        active_meta = self._files.get(self._active_path) if self._active_path else None
        headers = active_meta.headers if active_meta else []
        if not headers and targets and targets[0] in self._files:
            headers = self._files[targets[0]].headers

        raw_lim = self.limit_combo.currentData()
        max_results = 5000 if raw_lim is None else int(raw_lim)

        self._search_targets = targets
        self._search_headers = headers
        self._stream_hits_seen = 0
        self._search_t0 = time.perf_counter()
        self._file_hit_badges.clear()
        self._refresh_file_labels()
        self._hl_delegate.set_query(query, self.case_btn.isChecked())
        self.search_model.clear()

        self.search_btn.setEnabled(False)
        self.cancel_search_btn.setVisible(True)
        self.idx_bar.setRange(0, 100)
        self.idx_bar.setValue(0)
        self.idx_bar.setVisible(True)
        self.status_lbl.setText(tr("bd_searching"))
        self._search_worker = _BigSearchWorker(
            targets,
            query,
            self.col_combo.currentData() or "",
            self.case_btn.isChecked(),
            self.word_btn.isChecked(),
            self.regex_btn.isChecked(),
            max_results,
            parent=self,
        )
        self._search_worker.completed.connect(self._on_search_done)
        self._search_worker.failed.connect(self._on_search_failed)
        self._search_poll.start()
        self._search_worker.start()

    def _poll_search_progress(self) -> None:
        if not self._search_targets:
            return
        snap = poll_big_search(self._search_targets, self._stream_hits_seen)
        new_hits = snap["new_hits"]
        self._stream_hits_seen = snap["total_hits"]
        multi = len(self._search_targets) > 1
        if new_hits:
            was_empty = self.search_model.rowCount() == 0
            self.search_model.append_hits(new_hits, self._search_headers, multi)
            if was_empty:
                self._resize_table_columns(
                    self.search_table, len(self._search_headers) + (2 if multi else 1)
                )
                self.table_stack.setCurrentWidget(self.search_table)
                self.browse_btn.setVisible(True)
                self.export_btn.setVisible(True)

        pf_hits = snap["per_file_hits"]
        badges_changed = False
        for i, p in enumerate(self._search_targets):
            if i < len(pf_hits):
                cnt = pf_hits[i]
                if self._last_polled_badges.get(p) != cnt:
                    self._last_polled_badges[p] = cnt
                    self._file_hit_badges[p] = cnt
                    badges_changed = True
        if badges_changed:
            self._refresh_file_labels()

        bd = snap["bytes_done"]
        bt = snap["bytes_total"]
        if bt > 0:
            self.idx_bar.setValue(min(100, int((bd * 100) / bt)))
        dt = max(time.perf_counter() - self._search_t0, 0.01)
        rate = (bd / (1024 * 1024)) / dt
        self.status_lbl.setText(tr(
            "bd_streaming_status",
            hits=f"{snap['total_hits']:,}",
            done=human_size(bd),
            total=human_size(bt),
            rate=rate,
        ))

    def _on_search_done(self, resp: BigSearchResponse) -> None:
        self._search_poll.stop()
        self.idx_bar.setVisible(False)
        self.search_btn.setEnabled(True)
        self.cancel_search_btn.setVisible(False)
        self._last_search = resp
        self._mode = "search"

        active_meta = self._files.get(self._active_path) if self._active_path else None
        headers = active_meta.headers if active_meta else []
        if not headers and resp.hits:
            first_meta = self._files.get(resp.hits[0].file_path)
            if first_meta:
                headers = first_meta.headers
            else:
                headers = [f"Col {i + 1}" for i in range(len(resp.hits[0].cells))]

        multi = len(self._checked_paths()) > 1
        self.search_model.set_results(resp.hits, headers, multi)
        self._resize_table_columns(self.search_table, len(headers) + (2 if multi else 1))
        self.table_stack.setCurrentWidget(self.search_table)
        self.browse_btn.setVisible(True)
        self.export_btn.setVisible(bool(resp.hits))

        for i, p in enumerate(self._search_targets):
            if i < len(resp.per_file_hits):
                self._file_hit_badges[p] = resp.per_file_hits[i]
        self._refresh_file_labels()

        hits_txt = f"{len(resp.hits):,}+" if resp.truncated else f"{len(resp.hits):,}"
        status = tr(
            "bd_search_status",
            hits=hits_txt,
            elapsed=f"{resp.elapsed_ms:.1f}",
            scanned=human_size(resp.bytes_scanned),
        )
        if resp.bloom_used and resp.blocks_total > 0:
            status += " · " + tr(
                "bd_bloom_skipped",
                skipped=f"{resp.blocks_skipped:,}",
                total=f"{resp.blocks_total:,}",
            )
        self.status_lbl.setText(status)
        if resp.hits:
            self.search_table.selectRow(0)

    def _on_search_failed(self, msg: str) -> None:
        self._search_poll.stop()
        self.idx_bar.setVisible(False)
        self.search_btn.setEnabled(True)
        self.cancel_search_btn.setVisible(False)
        self.status_lbl.setText(f"{tr('error_prefix')}: {msg}")

    # -- direct database editing (Edit / Undo / Redo / Save / Discard) ------

    def _set_edit_mode_ui(self, enabled: bool) -> None:
        self._edit_buf.enabled = enabled
        triggers = (
            QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
            if enabled
            else QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.browse_table.setEditTriggers(triggers)
        self.search_table.setEditTriggers(triggers)
        self.inspector.setEditTriggers(triggers)
        self.edit_btn.setVisible(not enabled)
        for w in (self.undo_btn, self.redo_btn, self.save_edit_btn, self.discard_edit_btn):
            w.setVisible(enabled)
        self._refresh_edit_buttons()
        self.browse_model.layoutChanged.emit()
        self.search_model.layoutChanged.emit()

    def _refresh_edit_buttons(self) -> None:
        self.undo_btn.setEnabled(bool(self._edit_buf.undo_stack))
        self.redo_btn.setEnabled(bool(self._edit_buf.redo_stack))
        dirty = self._edit_buf.dirty_rows
        self.save_edit_btn.setEnabled(dirty > 0)
        if self._edit_buf.enabled:
            self.status_lbl.setText(tr("bd_editing_banner", count=dirty))

    def _enter_edit_mode(self) -> None:
        if not self._files:
            return
        self._set_edit_mode_ui(True)
        # Re-render active inspector record with editable col 1
        if self._insp_record_key is not None:
            fpath, rnum, hdrs, base = self._insp_record_key
            cur = self._edit_buf.row_cells(fpath, rnum, base)
            self._show_record(hdrs, cur, self.insp_sub.text(), file_path=fpath, row_num=rnum)

    def _on_model_edited(self) -> None:
        self._refresh_edit_buttons()
        if self._insp_record_key is not None:
            fpath, rnum, hdrs, base = self._insp_record_key
            cur = self._edit_buf.row_cells(fpath, rnum, base)
            self._show_record(hdrs, cur, self.insp_sub.text(), file_path=fpath, row_num=rnum)

    def undo_edit(self) -> None:
        if not self._edit_buf.enabled:
            return
        res = self._edit_buf.undo()
        if res is not None:
            self.browse_model.layoutChanged.emit()
            self.search_model.layoutChanged.emit()
            self._on_model_edited()

    def redo_edit(self) -> None:
        if not self._edit_buf.enabled:
            return
        res = self._edit_buf.redo()
        if res is not None:
            self.browse_model.layoutChanged.emit()
            self.search_model.layoutChanged.emit()
            self._on_model_edited()

    def save_edits(self) -> None:
        if not self._edit_buf.enabled:
            return
        if not self._edit_buf.pending:
            self._set_edit_mode_ui(False)
            if self._active_path and self._active_path in self._files:
                self._update_browse_status(self._files[self._active_path])
            return

        by_file: dict[str, list[tuple[int, list[str]]]] = {}
        for (fpath, rnum), cells in self._edit_buf.pending.items():
            by_file.setdefault(fpath, []).append((rnum, cells))

        total_saved = 0
        try:
            for fpath, edits in by_file.items():
                total_saved += save_big_edits(fpath, edits)
                # Refresh search model cache entries & reopen file cleanly
                for hit in self.search_model._hits:
                    if hit.file_path == fpath and (fpath, hit.row_number) in self._edit_buf.pending:
                        hit.cells = list(self._edit_buf.pending[(fpath, hit.row_number)])
                self._files[fpath] = open_big_file(fpath, build_full=False)
        except Exception as exc:
            QMessageBox.warning(self, tr("error_prefix"), str(exc))
            return

        self._edit_buf.clear()
        self.browse_model._pages.clear()
        if self._active_path and self._active_path in self._files:
            self.browse_model.update_row_count(self._files[self._active_path])
        self._refresh_file_labels()
        self._set_edit_mode_ui(False)
        self.status_lbl.setText(tr("bd_saved_toast", count=total_saved))

    def discard_edits(self) -> None:
        if not self._edit_buf.enabled:
            return
        if self._edit_buf.pending:
            ans = QMessageBox.question(
                self, tr("bd_discard_edits"),
                tr("bd_discard_confirm", count=self._edit_buf.dirty_rows),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._edit_buf.clear()
        self._set_edit_mode_ui(False)
        if self._insp_record_key is not None:
            fpath, rnum, hdrs, base = self._insp_record_key
            self._show_record(hdrs, base, self.insp_sub.text(), file_path=fpath, row_num=rnum)
        if self._active_path and self._active_path in self._files:
            self._update_browse_status(self._files[self._active_path])

    def confirm_discard_on_exit(self) -> bool:
        if not self._edit_buf.pending:
            return True
        ans = QMessageBox.question(
            self, tr("bd_discard_edits"),
            tr("bd_discard_confirm", count=self._edit_buf.dirty_rows),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes

    # -- record inspector & context menus ------------------------------------

    def _on_browse_row_changed(self, current: QModelIndex, _prev) -> None:
        if not current.isValid() or self._active_path not in self._files:
            return
        meta = self._files[self._active_path]
        cells = self.browse_model.row_cells(current.row())
        self._show_record(
            meta.headers, cells, f"{meta.name} · Row {current.row() + 1:,}",
            file_path=meta.path, row_num=current.row(),
        )

    def _on_search_row_changed(self, current: QModelIndex, _prev) -> None:
        if not current.isValid():
            return
        hit = self.search_model.hit_at(current.row())
        if hit is None:
            return
        meta = self._files.get(hit.file_path)
        headers = meta.headers if meta else self.search_model.headers()
        cells = self._edit_buf.row_cells(hit.file_path, hit.row_number, hit.cells)
        self._show_record(
            headers, cells, f"{hit.file_name} · Row {hit.row_number + 1:,}",
            file_path=hit.file_path, row_num=hit.row_number,
        )

    def _on_search_double_clicked(self, index: QModelIndex) -> None:
        if self._edit_buf.enabled:
            return  # Allow double-click cell editing smoothly in Edit Mode
        hit = self.search_model.hit_at(index.row())
        if hit is None:
            return
        if hit.file_path != self._active_path:
            for i in range(self.files_list.count()):
                it = self.files_list.item(i)
                if it.data(Qt.ItemDataRole.UserRole) == hit.file_path:
                    self.files_list.setCurrentItem(it)
                    break
        self.jump_to_row(hit.row_number)

    def _show_record(
        self,
        headers: list[str],
        cells: list[str],
        subtitle: str,
        file_path: str = "",
        row_num: int = -1,
    ) -> None:
        self._syncing_insp = True
        try:
            self._current_record = (headers, cells)
            if file_path and row_num >= 0:
                self._insp_record_key = (file_path, row_num, list(headers), list(cells))
            self.insp_sub.setText(subtitle)
            self.inspector.setRowCount(len(headers))
            for r, h in enumerate(headers):
                val = cells[r] if r < len(cells) else ""
                f_item = QTableWidgetItem(h)
                f_item.setFlags(f_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                v_item = QTableWidgetItem(val)
                v_item.setToolTip(val)
                if self._edit_buf.enabled and file_path and row_num >= 0:
                    v_item.setFlags(v_item.flags() | Qt.ItemFlag.ItemIsEditable)
                else:
                    v_item.setFlags(v_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.inspector.setItem(r, 0, f_item)
                self.inspector.setItem(r, 1, v_item)
            self.inspector.resizeRowsToContents()
        finally:
            self._syncing_insp = False

    def _on_inspector_item_changed(self, item: QTableWidgetItem) -> None:
        if self._syncing_insp or not self._edit_buf.enabled or item.column() != 1:
            return
        if self._insp_record_key is None:
            return
        fpath, rnum, hdrs, base = self._insp_record_key
        if self._edit_buf.record_edit(fpath, rnum, base, item.row(), item.text()):
            self.browse_model.layoutChanged.emit()
            self.search_model.layoutChanged.emit()
            self._refresh_edit_buttons()

    def _copy_inspector_cell(self, row: int, col: int) -> None:
        if self._edit_buf.enabled and col == 1:
            return
        it = self.inspector.item(row, col)
        if it:
            QApplication.clipboard().setText(it.text())

    def _copy_inspector_json(self) -> None:
        if not self._current_record:
            return
        headers, cells = self._current_record
        obj = {h: (cells[i] if i < len(cells) else "") for i, h in enumerate(headers)}
        QApplication.clipboard().setText(json.dumps(obj, indent=2, ensure_ascii=False))

    def _browse_context_menu(self, pos) -> None:
        idx = self.browse_table.indexAt(pos)
        if not idx.isValid() or self._active_path not in self._files:
            return
        meta = self._files[self._active_path]
        cells = self.browse_model.row_cells(idx.row())
        cell_val = cells[idx.column()] if idx.column() < len(cells) else ""
        self._exec_row_menu(self.browse_table.viewport().mapToGlobal(pos), meta.headers, cells, cell_val, None)

    def _search_context_menu(self, pos) -> None:
        idx = self.search_table.indexAt(pos)
        if not idx.isValid():
            return
        hit = self.search_model.hit_at(idx.row())
        if hit is None:
            return
        meta = self._files.get(hit.file_path)
        headers = meta.headers if meta else self.search_model.headers()
        cell_val = str(self.search_model.data(idx, Qt.ItemDataRole.DisplayRole) or "")
        self._exec_row_menu(self.search_table.viewport().mapToGlobal(pos), headers, hit.cells, cell_val, hit)

    def _exec_row_menu(self, global_pos, headers: list[str], cells: list[str], cell_val: str, hit: BigSearchHit | None) -> None:
        menu = QMenu(self)
        a_cell = QAction(tr("bd_copy_cell"), menu)
        a_cell.triggered.connect(lambda: QApplication.clipboard().setText(cell_val))
        menu.addAction(a_cell)

        buf = io.StringIO()
        csv.writer(buf).writerow(cells)
        a_csv = QAction(tr("bd_copy_row_csv"), menu)
        a_csv.triggered.connect(lambda: QApplication.clipboard().setText(buf.getvalue().strip()))
        menu.addAction(a_csv)

        obj = {h: (cells[i] if i < len(cells) else "") for i, h in enumerate(headers)}
        a_json = QAction(tr("bd_copy_row_json"), menu)
        a_json.triggered.connect(lambda: QApplication.clipboard().setText(json.dumps(obj, indent=2, ensure_ascii=False)))
        menu.addAction(a_json)

        if hit is not None:
            menu.addSeparator()
            a_jump = QAction(tr("bd_jump_to_row"), menu)
            a_jump.triggered.connect(lambda: self._on_search_double_clicked(self.search_table.currentIndex()))
            menu.addAction(a_jump)

        menu.exec(global_pos)

    def export_hits(self) -> None:
        if not self._last_search or not self._last_search.hits:
            return
        path_str, selected = QFileDialog.getSaveFileName(
            self, tr("export_dialog_title"), "bigdata_results.csv",
            "CSV (*.csv);;JSON (*.json)",
        )
        if not path_str:
            return
        out = Path(path_str)
        headers = self.search_model.headers()
        try:
            if out.suffix.lower() == ".json" or "JSON" in selected:
                data = [
                    {
                        "_file": h.file_name,
                        "_row": h.row_number + 1,
                        **{col: (h.cells[i] if i < len(h.cells) else "") for i, col in enumerate(headers)},
                    }
                    for h in self._last_search.hits
                ]
                out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            else:
                with out.open("w", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(["File", "Row #"] + headers)
                    for h in self._last_search.hits:
                        w.writerow([h.file_name, h.row_number + 1] + h.cells)
            QMessageBox.information(
                self, tr("export_success_title"),
                tr("export_success_text", count=len(self._last_search.hits)),
            )
        except OSError as exc:
            QMessageBox.warning(self, tr("error_prefix"), str(exc))

    def shutdown(self) -> None:
        self._idx_poll.stop()
        self._search_poll.stop()
        cancel_big_index()
        cancel_big_search()
        if self._open_worker is not None and self._open_worker.isRunning():
            self._open_worker.wait(1500)
        if self._index_worker is not None and self._index_worker.isRunning():
            self._index_worker.wait(1500)
        if self._search_worker is not None and self._search_worker.isRunning():
            self._search_worker.wait(1500)
