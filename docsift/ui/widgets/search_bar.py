from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QStringListModel, Qt, Signal
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtWidgets import QCompleter, QHBoxLayout, QLineEdit, QMenu, QToolButton, QWidget

from ...i18n import tr


class SearchBar(QWidget):
    text_changed = Signal(str)
    submitted = Signal(str)
    move_down = Signal()          # user pressed Down; focus should go to the results
    clear_history = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.field = QLineEdit(self)
        self.field.setObjectName("searchField")
        self.field.setPlaceholderText(tr("search_placeholder"))
        self.field.setClearButtonEnabled(True)
        self.field.installEventFilter(self)
        self.field.textChanged.connect(self.text_changed)
        self.field.returnPressed.connect(lambda: self.submitted.emit(self.field.text()))

        self._history_model = QStringListModel(self)
        completer = QCompleter(self._history_model, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        completer.setMaxVisibleItems(8)
        self.field.setCompleter(completer)

        self.history_button = QToolButton(self)
        self.history_button.setText(tr("recent_searches"))
        self.history_button.setProperty("icon", True)
        self.history_button.setToolTip(tr("recent_searches_tooltip"))
        self.history_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.history_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu = QMenu(self.history_button)
        self.history_button.setMenu(self._menu)
        self._menu.aboutToShow.connect(self._rebuild_menu)

        layout.addWidget(self.field, 1)
        layout.addWidget(self.history_button, 0)
        self._history: list[str] = []

    def retranslate_ui(self) -> None:
        self.field.setPlaceholderText(tr("search_placeholder"))
        self.history_button.setText(tr("recent_searches"))
        self.history_button.setToolTip(tr("recent_searches_tooltip"))

    # -- api -----------------------------------------------------------------

    def text(self) -> str:
        return self.field.text()

    def set_text(self, text: str) -> None:
        self.field.setText(text)

    def focus(self) -> None:
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.field.selectAll()

    def set_history(self, items: list[str]) -> None:
        self._history = list(items)
        self._history_model.setStringList(self._history)
        self.history_button.setEnabled(bool(items))

    # -- internals -----------------------------------------------------------

    def _rebuild_menu(self) -> None:
        self._menu.clear()
        if not self._history:
            empty = QAction(tr("no_recent_searches"), self._menu)
            empty.setEnabled(False)
            self._menu.addAction(empty)
            return
        for query in self._history[:15]:
            action = QAction(query, self._menu)
            action.triggered.connect(lambda _=False, q=query: self._use_history(q))
            self._menu.addAction(action)
        self._menu.addSeparator()
        clear = QAction(tr("clear_history"), self._menu)
        clear.triggered.connect(self.clear_history)
        self._menu.addAction(clear)

    def _use_history(self, query: str) -> None:
        self.field.setText(query)
        self.submitted.emit(query)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.field and event.type() == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            key = event.key()
            popup = self.field.completer().popup()
            if key == Qt.Key.Key_Down and not (popup and popup.isVisible()):
                self.move_down.emit()
                return True
            if key == Qt.Key.Key_Up and not self.field.text().strip():
                if self._history and self.history_button.isEnabled():
                    self.history_button.showMenu()
                    return True
            if key == Qt.Key.Key_Escape:
                if self.field.text():
                    self.field.clear()
                    return True
        return super().eventFilter(obj, event)
