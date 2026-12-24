from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSize, QStringListModel, Qt, Signal
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtWidgets import (
    QCompleter, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
    QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from ...i18n import tr
from .. import icons, theme


class SearchBar(QWidget):
    text_changed = Signal(str)
    submitted = Signal(str)
    move_down = Signal()
    clear_history = Signal()
    modes_changed = Signal()
    save_search_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        # Unified command search frame
        frame = QFrame(self)
        frame.setObjectName("searchFrame")
        flayout = QHBoxLayout(frame)
        flayout.setContentsMargins(12, 2, 8, 2)
        flayout.setSpacing(6)

        self.search_icon = QLabel(frame)
        self.search_icon.setFixedSize(18, 18)

        self.field = QLineEdit(frame)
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

        # Inline mode toggle buttons
        self.case_btn = QToolButton(frame)
        self.case_btn.setText("Aa")
        self.case_btn.setCheckable(True)
        self.case_btn.setProperty("mode", True)
        self.case_btn.setToolTip(tr("mode_case"))
        self.case_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.case_btn.toggled.connect(lambda _c: self.modes_changed.emit())

        self.word_btn = QToolButton(frame)
        self.word_btn.setText(r"\b")
        self.word_btn.setCheckable(True)
        self.word_btn.setProperty("mode", True)
        self.word_btn.setToolTip(tr("mode_whole_word"))
        self.word_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.word_btn.toggled.connect(lambda _c: self.modes_changed.emit())

        self.regex_btn = QToolButton(frame)
        self.regex_btn.setText(".*")
        self.regex_btn.setCheckable(True)
        self.regex_btn.setProperty("mode", True)
        self.regex_btn.setToolTip(tr("mode_regex"))
        self.regex_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.regex_btn.toggled.connect(lambda _c: self.modes_changed.emit())

        self.fuzzy_btn = QToolButton(frame)
        self.fuzzy_btn.setText("≈")
        self.fuzzy_btn.setCheckable(True)
        self.fuzzy_btn.setChecked(True)
        self.fuzzy_btn.setProperty("mode", True)
        self.fuzzy_btn.setToolTip(tr("mode_fuzzy"))
        self.fuzzy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fuzzy_btn.toggled.connect(lambda _c: self.modes_changed.emit())

        self.syntax_btn = QToolButton(frame)
        self.syntax_btn.setProperty("icon", True)
        self.syntax_btn.setIconSize(QSize(15, 15))
        self.syntax_btn.setToolTip(tr("syntax_help_tooltip"))
        self.syntax_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.syntax_btn.clicked.connect(self._show_syntax_help)

        flayout.addWidget(self.search_icon)
        flayout.addWidget(self.field, 1)
        flayout.addWidget(self.case_btn)
        flayout.addWidget(self.word_btn)
        flayout.addWidget(self.regex_btn)
        flayout.addWidget(self.fuzzy_btn)
        flayout.addWidget(self.syntax_btn)

        # Save search & Recent searches buttons
        self.save_btn = QToolButton(self)
        self.save_btn.setProperty("icon", True)
        self.save_btn.setIconSize(QSize(16, 16))
        self.save_btn.setToolTip(tr("save_search_tooltip"))
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self.save_search_requested)

        self.history_button = QToolButton(self)
        self.history_button.setText(tr("recent_searches"))
        self.history_button.setProperty("icon", True)
        self.history_button.setIconSize(QSize(15, 15))
        self.history_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.history_button.setToolTip(tr("recent_searches_tooltip"))
        self.history_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.history_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._menu = QMenu(self.history_button)
        self.history_button.setMenu(self._menu)
        self._menu.aboutToShow.connect(self._rebuild_menu)

        outer.addWidget(frame, 1)
        outer.addWidget(self.save_btn, 0)
        outer.addWidget(self.history_button, 0)
        self._history: list[str] = []
        self.refresh_theme()

    def refresh_theme(self) -> None:
        pal = theme.current()
        self.search_icon.setPixmap(icons.pixmap("search", pal.text_muted, 17))
        self.syntax_btn.setIcon(icons.icon("help", pal.text_muted, 15))
        self.save_btn.setIcon(icons.icon("bookmark", pal.text_muted, 16))
        self.history_button.setIcon(icons.icon("clock", pal.text_muted, 15))

    def retranslate_ui(self) -> None:
        self.field.setPlaceholderText(tr("search_placeholder"))
        self.history_button.setText(tr("recent_searches"))
        self.history_button.setToolTip(tr("recent_searches_tooltip"))
        self.case_btn.setToolTip(tr("mode_case"))
        self.word_btn.setToolTip(tr("mode_whole_word"))
        self.regex_btn.setToolTip(tr("mode_regex"))
        self.fuzzy_btn.setToolTip(tr("mode_fuzzy"))
        self.syntax_btn.setToolTip(tr("syntax_help_tooltip"))
        self.save_btn.setToolTip(tr("save_search_tooltip"))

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

    def case_sensitive(self) -> bool:
        return self.case_btn.isChecked()

    def whole_word(self) -> bool:
        return self.word_btn.isChecked()

    def regex_mode(self) -> bool:
        return self.regex_btn.isChecked()

    def fuzzy_enabled(self) -> bool:
        return self.fuzzy_btn.isChecked()

    # -- internals -----------------------------------------------------------

    def _show_syntax_help(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("syntax_help_title"))
        dlg.resize(500, 420)
        vbox = QVBoxLayout(dlg)
        vbox.setContentsMargins(20, 18, 20, 18)
        vbox.setSpacing(10)

        title = QLabel(tr("syntax_help_title"), dlg)
        title.setProperty("role", "heading")
        vbox.addWidget(title)

        rows = [
            ("word", "Prefix match (also matches Persian/Arabic variants)"),
            ('"exact phrase"', "Match exact words in sequence"),
            ("-word", "Exclude documents containing word"),
            ("a OR b", "Match either term"),
            ("NEAR(a b, 5)", "Words within 5 tokens of each other"),
            ("name: / title: / body:", "Scope term to filename, title, or body"),
            ("ext:pdf,docx", "Filter by file extensions"),
            ("folder:work", "Filter to folder matching name"),
            ("size:>1mb  size:<500kb", "Filter by file size"),
            ("modified:today / week", "Filter by modification window"),
            ("after:2026-01-01", "Modified on or after date (also before:)"),
            ("/regex/", "Run regular expression search"),
        ]
        for syntax, desc in rows:
            line = QHBoxLayout()
            k = QLabel(syntax, dlg)
            k.setProperty("role", "pill")
            k.setMinimumWidth(160)
            v = QLabel(desc, dlg)
            v.setProperty("role", "muted")
            v.setWordWrap(True)
            line.addWidget(k)
            line.addWidget(v, 1)
            vbox.addLayout(line)

        close_btn = QPushButton(tr("close"), dlg)
        close_btn.clicked.connect(dlg.accept)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        vbox.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignRight)
        dlg.exec()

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
