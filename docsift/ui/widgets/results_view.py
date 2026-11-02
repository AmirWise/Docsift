"""Results list: a QListView with a delegate that paints each hit as a modern card."""
from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction, QColor, QContextMenuEvent, QFont, QFontMetrics, QKeyEvent, QPainter,
    QPainterPath, QPen, QTextDocument, QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QListView, QMenu, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
)

from ... import shell
from ...i18n import tr
from ...models import SearchResult
from ...utils import human_size, relative_time, shorten_home
from .. import theme

RESULT_ROLE = Qt.ItemDataRole.UserRole


class ResultsModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[SearchResult] = []

    def set_results(self, items: list[SearchResult]) -> None:
        self.beginResetModel()
        self._items = list(items)
        self.endResetModel()

    def clear(self) -> None:
        self.set_results([])

    def result_at(self, row: int) -> SearchResult | None:
        return self._items[row] if 0 <= row < len(self._items) else None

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


def snippet_to_html(snippet: str, pal: theme.Palette) -> str:
    text = html.escape(" ".join(snippet.split()))
    open_tag = (
        f'<span style="background-color:{pal.highlight_bg}; color:{pal.highlight_fg}; '
        f'font-weight:600; border-radius:3px; padding:1px 3px;">'
    )
    text = text.replace("\x01", open_tag).replace("\x02", "</span>")
    return f'<span style="color:{pal.text};">{text}</span>'


class ResultDelegate(QStyledItemDelegate):
    MARGIN_X = 6
    MARGIN_Y = 4
    PAD = 12

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._doc = QTextDocument()
        self._doc.setDocumentMargin(0)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        fm = QFontMetrics(option.font)
        height = fm.height() * 4 + self.PAD * 2 + 10 + self.MARGIN_Y * 2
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
        path.addRoundedRect(rect, 10, 10)

        # Card background & border
        bg_color = pal.accent_soft if selected else (pal.hover if hovered else pal.surface)
        painter.fillPath(path, QColor(bg_color))
        border_pen = QPen(QColor(pal.accent if selected else pal.border), 1)
        painter.setPen(border_pen)
        painter.drawPath(path)

        base_font = QFont(option.font)
        fm = QFontMetrics(base_font)
        line = fm.height()
        x = rect.left() + self.PAD
        y = rect.top() + self.PAD
        right = rect.right() - self.PAD
        is_rtl = bool(option.direction == Qt.LayoutDirection.RightToLeft)

        # 1. Type badge (Pill)
        badge_font = QFont(base_font)
        badge_font.setPointSizeF(max(base_font.pointSizeF() - 2, 7.5))
        badge_font.setBold(True)
        bfm = QFontMetrics(badge_font)
        label = item.doc.type_label
        badge_w = bfm.horizontalAdvance(label) + 16
        badge_x = right - badge_w if is_rtl else x
        badge = QRectF(badge_x, y + 1, badge_w, line - 1)
        badge_path = QPainterPath()
        badge_path.addRoundedRect(badge, 6, 6)
        painter.fillPath(badge_path, QColor(theme.type_color(item.doc.ext)))
        painter.setFont(badge_font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)

        # 2. Metadata (date, size, and hits count if > 1)
        meta_parts = [relative_time(item.doc.mtime), human_size(item.doc.size)]
        if item.hits > 1:
            meta_parts.append(tr("hits_count", count=item.hits))
        meta = "  ·  ".join(meta_parts)
        painter.setFont(base_font)
        meta_w = fm.horizontalAdvance(meta)
        painter.setPen(QColor(pal.text_muted))
        if is_rtl:
            painter.drawText(
                QRectF(x, y, meta_w, line),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, meta,
            )
        else:
            painter.drawText(
                QRectF(right - meta_w, y, meta_w, line),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, meta,
            )

        # 3. File name
        name_font = QFont(base_font)
        name_font.setBold(True)
        nfm = QFontMetrics(name_font)
        if is_rtl:
            name_x = x + meta_w + 12
            name_w = max(right - badge_w - 8 - name_x, 40)
            name_align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        else:
            name_x = x + badge_w + 8
            name_w = max(right - meta_w - 12 - name_x, 40)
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

        # 5. Highlighted snippet (two lines, clipped)
        y += line + 6
        width = right - x
        self._doc.setDefaultFont(base_font)
        self._doc.setTextWidth(width)
        if is_rtl:
            self._doc.setDefaultTextOption(QTextOption(Qt.AlignmentFlag.AlignRight))
        else:
            self._doc.setDefaultTextOption(QTextOption(Qt.AlignmentFlag.AlignLeft))
        self._doc.setHtml(snippet_to_html(item.snippet, pal))
        painter.translate(x, y)
        painter.setClipRect(QRectF(0, 0, width, line * 2 + 6))
        painter.setPen(QColor(pal.text))
        self._doc.drawContents(painter)

        painter.restore()


class ResultsList(QListView):
    similar_requested = Signal(object)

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
        # Ctrl+C copies the full path of the selected document
        if (
            event.key() == Qt.Key.Key_C
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
        ):
            res = self.current_result()
            if res is not None:
                QApplication.clipboard().setText(res.doc.path)
                return
        # Enter / Return opens the document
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
