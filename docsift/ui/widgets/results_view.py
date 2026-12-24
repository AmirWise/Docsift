"""Results list: QListView with a zero-HTML QTextLayout delegate for buttery-smooth 60fps scrolling."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QModelIndex, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction, QColor, QContextMenuEvent, QFont, QFontMetrics, QKeyEvent, QPainter,
    QPainterPath, QPen, QTextCharFormat, QTextLayout, QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QListView, QMenu, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
)

from ... import shell
from ...i18n import tr
from ...models import SearchResult
from ...utils import human_size, relative_time, shorten_home
from .. import icons, theme

RESULT_ROLE = Qt.ItemDataRole.UserRole


def _parse_snippet(snippet: str) -> tuple[str, list[tuple[int, int]]]:
    """Strip `\x01...\x02` markers into `(clean_text, [(start, len), ...])` without HTML parsing."""
    collapsed = " ".join(snippet.split())
    if "\x01" not in collapsed:
        return collapsed, []
    out: list[str] = []
    spans: list[tuple[int, int]] = []
    pos = 0
    i = 0
    n = len(collapsed)
    while i < n:
        s = collapsed.find("\x01", i)
        if s == -1:
            out.append(collapsed[i:])
            break
        if s > i:
            seg = collapsed[i:s]
            out.append(seg)
            pos += len(seg)
        e = collapsed.find("\x02", s + 1)
        if e == -1:
            seg = collapsed[s + 1:]
            out.append(seg)
            spans.append((pos, len(seg)))
            break
        seg = collapsed[s + 1:e]
        out.append(seg)
        if seg:
            spans.append((pos, len(seg)))
            pos += len(seg)
        i = e + 1
    return "".join(out), spans


class ResultsModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[SearchResult] = []
        self._parsed_snippets: list[tuple[str, list[tuple[int, int]]]] = []

    def set_results(self, items: list[SearchResult]) -> None:
        self.beginResetModel()
        self._items = list(items)
        self._parsed_snippets = [_parse_snippet(it.snippet) for it in self._items]
        self.endResetModel()

    def clear(self) -> None:
        self.set_results([])

    def result_at(self, row: int) -> SearchResult | None:
        return self._items[row] if 0 <= row < len(self._items) else None

    def parsed_snippet_at(self, row: int) -> tuple[str, list[tuple[int, int]]]:
        return self._parsed_snippets[row] if 0 <= row < len(self._parsed_snippets) else ("", [])

    def update_doc_pin(self, doc_id: int, pinned: bool) -> None:
        for row, item in enumerate(self._items):
            if item.doc.id == doc_id:
                item.doc.pinned = pinned
                idx = self.index(row, 0)
                self.dataChanged.emit(idx, idx)
                break

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item = self._items[index.row()]
        if role == RESULT_ROLE:
            return item
        if role == Qt.ItemDataRole.DisplayRole:
            return item.doc.name
        if role == Qt.ItemDataRole.ToolTipRole:
            return item.doc.path
        return None


class ResultDelegate(QStyledItemDelegate):
    MARGIN_X = 6
    MARGIN_Y = 4
    PAD = 13

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        fm = QFontMetrics(option.font)
        height = fm.height() * 4 + self.PAD * 2 + 14 + self.MARGIN_Y * 2
        return QSize(max(option.rect.width(), 200), height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        item: SearchResult | None = index.data(RESULT_ROLE)
        if item is None:
            super().paint(painter, option, index)
            return

        pal = theme.current()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        rect = QRectF(option.rect).adjusted(self.MARGIN_X, self.MARGIN_Y, -self.MARGIN_X, -self.MARGIN_Y)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)

        bg_color = pal.accent_soft if selected else (pal.hover if hovered else pal.surface)
        painter.fillPath(path, QColor(bg_color))
        border_pen = QPen(QColor(pal.accent if selected else pal.border), 1.4 if selected else 1.0)
        painter.setPen(border_pen)
        painter.drawPath(path)

        is_rtl = bool(option.direction == Qt.LayoutDirection.RightToLeft)
        # Subtle colored stripe along leading edge for clean visual hierarchy
        if selected or hovered:
            stripe_w = 3.5
            stripe_x = (rect.right() - stripe_w - 1) if is_rtl else (rect.left() + 1)
            stripe_rect = QRectF(stripe_x, rect.top() + 8, stripe_w, rect.height() - 16)
            stripe_path = QPainterPath()
            stripe_path.addRoundedRect(stripe_rect, 1.5, 1.5)
            painter.fillPath(stripe_path, QColor(pal.accent if selected else theme.type_color(item.doc.ext)))

        base_font = option.font
        fm = QFontMetrics(base_font)
        line = fm.height()
        x = rect.left() + self.PAD
        y = rect.top() + self.PAD
        right = rect.right() - self.PAD

        # 1. Type badge (Pill)
        badge_font = QFont(base_font)
        badge_font.setPointSizeF(max(base_font.pointSizeF() - 2, 7.5))
        badge_font.setBold(True)
        bfm = QFontMetrics(badge_font)
        label = item.doc.type_label or "DOC"
        badge_w = bfm.horizontalAdvance(label) + 16
        badge_x = right - badge_w if is_rtl else x
        badge = QRectF(badge_x, y + 1, badge_w, line - 1)
        badge_path = QPainterPath()
        badge_path.addRoundedRect(badge, 6, 6)
        painter.fillPath(badge_path, QColor(theme.type_color(item.doc.ext)))
        painter.setFont(badge_font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)

        # Optional pin star next to badge
        star_offset = 0
        if item.doc.pinned:
            star_size = max(12, line - 4)
            star_x = (badge_x - star_size - 6) if is_rtl else (badge_x + badge_w + 6)
            star_pm = icons.pixmap("star_filled", pal.warning, star_size)
            painter.drawPixmap(int(star_x), int(y + 2), star_pm)
            star_offset = star_size + 6

        # 2. Hits accent pill + Metadata (date, size)
        hit_pill_w = 0.0
        if item.hits > 0:
            hit_txt = tr("hits_count", count=item.hits)
            hit_pill_w = bfm.horizontalAdvance(hit_txt) + 14
            hp_x = x if is_rtl else (right - hit_pill_w)
            hp_rect = QRectF(hp_x, y + 1, hit_pill_w, line - 1)
            hp_path = QPainterPath()
            hp_path.addRoundedRect(hp_rect, 6, 6)
            painter.fillPath(hp_path, QColor(pal.accent_soft))
            painter.setFont(badge_font)
            painter.setPen(QColor(pal.accent_strong))
            painter.drawText(hp_rect, Qt.AlignmentFlag.AlignCenter, hit_txt)

        meta = f"{relative_time(item.doc.mtime)}  ·  {human_size(item.doc.size)}"
        painter.setFont(base_font)
        meta_w = fm.horizontalAdvance(meta)
        meta_total_w = meta_w + (hit_pill_w + 8 if hit_pill_w > 0 else 0)
        painter.setPen(QColor(pal.text_muted))
        if is_rtl:
            mx = x + (hit_pill_w + 8 if hit_pill_w > 0 else 0)
            painter.drawText(
                QRectF(mx, y, meta_w, line),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, meta,
            )
        else:
            mx = right - meta_total_w
            painter.drawText(
                QRectF(mx, y, meta_w, line),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, meta,
            )

        # 3. File name
        name_font = QFont(base_font)
        name_font.setBold(True)
        nfm = QFontMetrics(name_font)
        if is_rtl:
            name_x = x + meta_total_w + 12
            name_w = max(right - badge_w - star_offset - 8 - name_x, 40)
            name_align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        else:
            name_x = x + badge_w + star_offset + 8
            name_w = max(right - meta_total_w - 12 - name_x, 40)
            name_align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

        painter.setFont(name_font)
        painter.setPen(QColor(pal.text))
        painter.drawText(
            QRectF(name_x, y, name_w, line),
            name_align,
            nfm.elidedText(item.doc.name, Qt.TextElideMode.ElideMiddle, int(name_w)),
        )

        # 4. Folder path
        y += line + 3
        folder = shorten_home(Path(item.doc.path).parent)
        painter.setFont(base_font)
        painter.setPen(QColor(pal.text_muted))
        folder_align = (Qt.AlignmentFlag.AlignRight if is_rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
        painter.drawText(
            QRectF(x, y, right - x, line),
            folder_align,
            fm.elidedText(folder, Qt.TextElideMode.ElideMiddle, int(right - x)),
        )

        # 5. Highlighted snippet via fast QTextLayout (no HTML parser overhead!)
        y += line + 6
        width = max(right - x, 40)
        model = index.model()
        if isinstance(model, ResultsModel):
            snip_text, spans = model.parsed_snippet_at(index.row())
        else:
            snip_text, spans = _parse_snippet(item.snippet)

        layout = QTextLayout(snip_text, base_font)
        text_opt = QTextOption(Qt.AlignmentFlag.AlignRight if is_rtl else Qt.AlignmentFlag.AlignLeft)
        text_opt.setWrapMode(QTextOption.WrapMode.WordWrap)
        layout.setTextOption(text_opt)

        if spans:
            hl_fmt = QTextCharFormat()
            hl_fmt.setBackground(QColor(pal.highlight_bg))
            hl_fmt.setForeground(QColor(pal.highlight_fg))
            hl_fmt.setFontWeight(QFont.Weight.DemiBold)
            ranges = []
            for start, length in spans:
                r = QTextLayout.FormatRange()
                r.start = start
                r.length = length
                r.format = hl_fmt
                ranges.append(r)
            layout.setFormats(ranges)

        layout.beginLayout()
        cur_y = 0.0
        max_h = line * 2 + 2
        while cur_y < max_h:
            tline = layout.createLine()
            if not tline.isValid():
                break
            tline.setLineWidth(width)
            tline.setPosition(QPointF(0.0, cur_y))
            cur_y += line
        layout.endLayout()

        painter.setPen(QColor(pal.text))
        painter.setClipRect(QRectF(x, y, width, line * 2 + 4))
        layout.draw(painter, QPointF(x, y))

        painter.restore()


class ResultsList(QListView):
    similar_requested = Signal(object)
    pin_toggled = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.model_ = ResultsModel(self)
        self.setModel(self.model_)
        self.setItemDelegate(ResultDelegate(self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_results(self, items: list[SearchResult]) -> None:
        self.model_.set_results(items)

    def current_result(self) -> SearchResult | None:
        index = self.currentIndex()
        return self.model_.result_at(index.row()) if index.isValid() else None

    def select_first(self) -> None:
        if self.model_.rowCount():
            self.setCurrentIndex(self.model_.index(0, 0))

    def focus_first(self) -> None:
        if not self.currentIndex().isValid():
            self.select_first()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() == Qt.Key.Key_C
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
        ):
            res = self.current_result()
            if res is not None:
                QApplication.clipboard().setText(res.doc.path)
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() == Qt.KeyboardModifier.ShiftModifier:
                res = self.current_result()
                if res is not None:
                    shell.reveal_file(res.doc.path)
                    return
            self.activated.emit(self.currentIndex())
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        item = self.current_result()
        if item is None:
            return

        menu = QMenu(self)

        open_act = QAction(tr("open"), menu)
        open_act.setShortcut("Enter")
        open_act.triggered.connect(lambda: shell.open_file(item.doc.path))
        menu.addAction(open_act)

        reveal_act = QAction(tr("show_in_folder"), menu)
        reveal_act.setShortcut("Shift+Enter")
        reveal_act.triggered.connect(lambda: shell.reveal_file(item.doc.path))
        menu.addAction(reveal_act)

        pin_act = QAction(tr("unpin_doc") if item.doc.pinned else tr("pin_doc"), menu)
        pin_act.triggered.connect(lambda: self.pin_toggled.emit(item.doc))
        menu.addAction(pin_act)

        menu.addSeparator()

        copy_path_act = QAction(tr("copy_path"), menu)
        copy_path_act.setShortcut("Ctrl+C")
        copy_path_act.triggered.connect(lambda: QApplication.clipboard().setText(item.doc.path))
        menu.addAction(copy_path_act)

        copy_name_act = QAction(tr("copy_name"), menu)
        copy_name_act.triggered.connect(lambda: QApplication.clipboard().setText(item.doc.name))
        menu.addAction(copy_name_act)

        clean_snip = item.snippet.replace("\x01", "").replace("\x02", "")
        if clean_snip:
            copy_snip_act = QAction(tr("copy_snippet"), menu)
            copy_snip_act.triggered.connect(lambda: QApplication.clipboard().setText(clean_snip))
            menu.addAction(copy_snip_act)

        menu.addSeparator()

        similar_act = QAction(tr("find_similar"), menu)
        similar_act.triggered.connect(lambda: self.similar_requested.emit(item.doc))
        menu.addAction(similar_act)

        menu.exec(event.globalPos())
