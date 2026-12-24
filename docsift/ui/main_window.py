from __future__ import annotations

import base64
import csv
import json
import logging
from pathlib import Path

from PySide6.QtCore import QByteArray, QMetaObject, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QAction, QCloseEvent, QColor, QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QPainter, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QColorDialog, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton, QSplitter, QStackedWidget,
    QToolButton, QVBoxLayout, QWidget,
)

from .. import APP_NAME, __version__, paths, shell
from ..bigdata import BIGDATA_EXTENSIONS
from ..i18n import set_language, tr
from ..models import Document, SavedSearch, SearchResponse
from ..settings import Settings, VALID_THEMES
from ..storage import Database
from ..utils import format_date
from . import icons, theme
from .widgets import (
    BigDataView, DuplicatesDialog, EmptyState, FailedFilesDialog, FilterBar, PreviewPane,
    ResultsList, SearchBar, SettingsDialog, Sidebar, StatusWidget,
)
from .workers import IndexWorker, QuickWatchWorker, SearchBackend

log = logging.getLogger(__name__)

SEARCH_DEBOUNCE_MS = 120
PREVIEW_DEBOUNCE_MS = 35
AUTO_WATCH_INTERVAL_MS = 18_000


class MainWindow(QMainWindow):
    _search_request = Signal(int, str, object)
    _related_request = Signal(int, int)
    _preview_request = Signal(int)
    _fuzzy_changed = Signal(bool)
    _index_changed = Signal()

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.db = Database(paths.db_path())  # GUI-thread connection: stats, pins, saved searches, history

        self._request_id = 0
        self._response: SearchResponse | None = None
        self._mode = "search"                 # or "related"
        self._related_to: Document | None = None
        self._index_worker: IndexWorker | None = None
        self._watch_worker: QuickWatchWorker | None = None
        self._pending_preview_id: int | None = None

        set_language(self.settings.language)
        if self.settings.rtl or self.settings.language == "fa":
            self.set_rtl_direction(True)

        self.setWindowTitle(f"{APP_NAME}  v{__version__}")
        self.setMinimumSize(1040, 680)
        self.setWindowIcon(QIcon(str(paths.assets_dir() / "icon.ico")))
        self.setAcceptDrops(True)

        self._build_ui()
        self._start_backend()
        self._bind_shortcuts()
        self._restore_state()

        self._refresh_stats()
        self._refresh_history()
        self._refresh_saved_searches()
        self._show_idle_state()

        if self.settings.roots and self.settings.update_on_launch:
            QTimer.singleShot(450, lambda: self.start_indexing("update"))

        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(AUTO_WATCH_INTERVAL_MS)
        self._watch_timer.timeout.connect(self._run_auto_watch)
        if self.settings.auto_watch:
            self._watch_timer.start()

    # -- construction --------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 10)
        root.setSpacing(10)

        # Header
        header = QHBoxLayout()
        header.setSpacing(8)

        self.sidebar_btn = QToolButton(central)
        self.sidebar_btn.setProperty("icon", True)
        self.sidebar_btn.setIconSize(QSize(16, 16))
        self.sidebar_btn.setCheckable(True)
        self.sidebar_btn.setChecked(self.settings.show_sidebar)
        self.sidebar_btn.setToolTip(tr("toggle_sidebar_tooltip"))
        self.sidebar_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_btn.toggled.connect(self._toggle_sidebar)

        self.brand_icon = QLabel(central)
        self.brand_icon.setFixedSize(22, 22)

        brand = QLabel(APP_NAME, central)
        brand.setProperty("role", "brand")
        self.tagline = QLabel(tr("app_tagline"), central)
        self.tagline.setProperty("role", "muted")

        header.addWidget(self.sidebar_btn)
        header.addSpacing(2)
        header.addWidget(self.brand_icon)
        header.addWidget(brand)
        header.addSpacing(4)
        header.addWidget(self.tagline)
        header.addSpacing(14)

        # Workspace mode switcher: sleek segmented pill (Documents | Big Data / DB)
        self._app_mode_group = QButtonGroup(central)
        self._app_mode_group.setExclusive(True)
        mode_pill = QFrame(central)
        mode_pill.setProperty("card", True)
        mp_lay = QHBoxLayout(mode_pill)
        mp_lay.setContentsMargins(3, 3, 3, 3)
        mp_lay.setSpacing(2)

        self.mode_docs_btn = QToolButton(mode_pill)
        self.mode_docs_btn.setText(tr("mode_documents"))
        self.mode_docs_btn.setCheckable(True)
        self.mode_docs_btn.setChecked(True)
        self.mode_docs_btn.setProperty("segment", True)
        self.mode_docs_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.mode_docs_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.mode_bigdata_btn = QToolButton(mode_pill)
        self.mode_bigdata_btn.setText(tr("mode_bigdata"))
        self.mode_bigdata_btn.setCheckable(True)
        self.mode_bigdata_btn.setProperty("segment", True)
        self.mode_bigdata_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.mode_bigdata_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self._app_mode_group.addButton(self.mode_docs_btn, 0)
        self._app_mode_group.addButton(self.mode_bigdata_btn, 1)
        self.mode_docs_btn.clicked.connect(lambda: self._switch_app_mode(0))
        self.mode_bigdata_btn.clicked.connect(lambda: self._switch_app_mode(1))

        mp_lay.addWidget(self.mode_docs_btn)
        mp_lay.addWidget(self.mode_bigdata_btn)
        header.addWidget(mode_pill)
        header.addStretch(1)

        self.folders_button = QPushButton(tr("folders_btn"), central)
        self.folders_button.setIconSize(QSize(15, 15))
        self.folders_button.clicked.connect(self.open_folders_dialog)

        self.update_button = QPushButton(tr("update_index_btn"), central)
        self.update_button.setIconSize(QSize(15, 15))
        self.update_button.setToolTip(tr("update_index_tooltip"))
        self.update_button.clicked.connect(lambda: self.start_indexing("update"))

        self.rebuild_button = QPushButton(tr("rebuild_btn"), central)
        self.rebuild_button.setIconSize(QSize(15, 15))
        self.rebuild_button.setToolTip(tr("rebuild_tooltip"))
        self.rebuild_button.clicked.connect(self.confirm_rebuild)

        self.settings_button = QPushButton(tr("settings_btn"), central)
        self.settings_button.setIconSize(QSize(15, 15))
        self.settings_button.setToolTip(tr("settings_tooltip"))
        self.settings_button.clicked.connect(lambda: self.open_settings_dialog(0))

        self.shortcuts_button = QToolButton(central)
        self.shortcuts_button.setProperty("icon", True)
        self.shortcuts_button.setIconSize(QSize(15, 15))
        self.shortcuts_button.setToolTip(tr("shortcuts_tooltip"))
        self.shortcuts_button.clicked.connect(self.show_shortcuts_dialog)

        self.theme_button = QToolButton(central)
        self.theme_button.setProperty("icon", True)
        self.theme_button.setIconSize(QSize(15, 15))
        self.theme_button.setToolTip(tr("theme_toggle_tooltip"))
        self.theme_button.clicked.connect(self._show_theme_menu)

        for b in (
            self.folders_button, self.update_button, self.rebuild_button,
            self.settings_button, self.shortcuts_button, self.theme_button,
        ):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            header.addWidget(b)

        # Search bar + Filter bar
        self.search_bar = SearchBar(central)
        self.search_bar.fuzzy_btn.setChecked(self.settings.fuzzy_search)
        self.search_bar.text_changed.connect(self._on_text_changed)
        self.search_bar.submitted.connect(self._on_submitted)
        self.search_bar.move_down.connect(lambda: self.results.focus_first())
        self.search_bar.clear_history.connect(self._clear_history)
        self.search_bar.modes_changed.connect(self._on_search_modes_changed)
        self.search_bar.save_search_requested.connect(self._prompt_save_search)

        self.filter_bar = FilterBar(central)
        self.filter_bar.changed.connect(self._run_search)

        # Workspace body: Sidebar + (Results | Preview)
        workspace = QHBoxLayout()
        workspace.setSpacing(10)

        self.sidebar = Sidebar(central)
        self.sidebar.setVisible(self.settings.show_sidebar)
        self.sidebar.view_selected.connect(self._on_sidebar_view)
        self.sidebar.duplicates_requested.connect(self.open_duplicates_dialog)
        self.sidebar.failed_requested.connect(self.open_failed_dialog)
        self.sidebar.folder_selected.connect(self._on_sidebar_folder)
        self.sidebar.type_selected.connect(self._on_sidebar_type)
        self.sidebar.saved_search_selected.connect(self._apply_saved_search)
        self.sidebar.saved_search_deleted.connect(self._delete_saved_search)

        # Results card
        results_card = QFrame(central)
        results_card.setProperty("card", True)
        rc_layout = QVBoxLayout(results_card)
        rc_layout.setContentsMargins(8, 10, 8, 8)
        rc_layout.setSpacing(6)

        results_header = QHBoxLayout()
        results_header.setContentsMargins(10, 0, 6, 0)
        self.results_label = QLabel(tr("results"), results_card)
        self.results_label.setProperty("role", "heading")
        self.results_note = QLabel(results_card)
        self.results_note.setProperty("role", "muted")
        self.export_button = QPushButton(tr("export_btn"), results_card)
        self.export_button.setProperty("flat", True)
        self.export_button.setIconSize(QSize(14, 14))
        self.export_button.setToolTip(tr("export_tooltip"))
        self.export_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_button.clicked.connect(self.export_results)
        self.export_button.setVisible(False)
        self.back_button = QPushButton(tr("back_to_search"), results_card)
        self.back_button.setProperty("flat", True)
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.clicked.connect(self._leave_related_mode)
        self.back_button.setVisible(False)
        results_header.addWidget(self.results_label)
        results_header.addSpacing(8)
        results_header.addWidget(self.results_note, 1)
        results_header.addWidget(self.export_button)
        results_header.addWidget(self.back_button)

        self.results = ResultsList(results_card)
        self.results.activated.connect(lambda _i: self.open_current())
        self.results.similar_requested.connect(self.find_similar)
        self.results.pin_toggled.connect(self._toggle_pin_doc)
        self.results.selectionModel().currentChanged.connect(self._on_current_changed)

        self.empty = EmptyState(results_card)
        self.empty.action.connect(self.open_folders_dialog)

        self.results_stack = QStackedWidget(results_card)
        self.results_stack.addWidget(self.results)
        self.results_stack.addWidget(self.empty)

        rc_layout.addLayout(results_header)
        rc_layout.addWidget(self.results_stack, 1)

        # Preview card
        self.preview = PreviewPane(central)
        self.preview.open_requested.connect(self._open_document)
        self.preview.reveal_requested.connect(lambda d: shell.reveal_file(d.path))
        self.preview.similar_requested.connect(self.find_similar)
        self.preview.pin_toggled.connect(self._toggle_pin_doc)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, central)
        self.splitter.addWidget(results_card)
        self.splitter.addWidget(self.preview)
        self.splitter.setStretchFactor(0, 5)
        self.splitter.setStretchFactor(1, 5)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setSizes([520, 520])

        workspace.addWidget(self.sidebar)
        workspace.addWidget(self.splitter, 1)

        self.status = StatusWidget(central)
        self.status.cancel_requested.connect(self.cancel_indexing)

        # Documents workspace container
        docs_page = QWidget(central)
        docs_lay = QVBoxLayout(docs_page)
        docs_lay.setContentsMargins(0, 0, 0, 0)
        docs_lay.setSpacing(10)
        docs_lay.addWidget(self.search_bar)
        docs_lay.addWidget(self.filter_bar)
        docs_lay.addLayout(workspace, 1)

        # Big Data / Massive DB workspace container
        self.bigdata_view = BigDataView(
            initial_paths=self.settings.bigdata_paths,
            default_limit=self.settings.bigdata_max_results,
            parent=central,
        )
        self.bigdata_view.paths_changed.connect(self._on_bigdata_paths_changed)
        self.bigdata_view.limit_changed.connect(self._on_bigdata_limit_changed)

        self.main_stack = QStackedWidget(central)
        self.main_stack.addWidget(docs_page)
        self.main_stack.addWidget(self.bigdata_view)

        root.addLayout(header)
        root.addWidget(self.main_stack, 1)
        root.addWidget(self.status)
        self.setCentralWidget(central)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(SEARCH_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._run_search)

        self._preview_debounce = QTimer(self)
        self._preview_debounce.setSingleShot(True)
        self._preview_debounce.setInterval(PREVIEW_DEBOUNCE_MS)
        self._preview_debounce.timeout.connect(self._dispatch_preview)

        self._refresh_header_icons()

    def _refresh_header_icons(self) -> None:
        pal = theme.current()
        self.brand_icon.setPixmap(icons.pixmap("logo", pal.accent, 21))
        self.sidebar_btn.setIcon(icons.icon("sidebar", pal.text, 16))
        self.folders_button.setIcon(icons.icon("folder", pal.text, 15))
        self.update_button.setIcon(icons.icon("refresh", pal.accent, 15))
        self.rebuild_button.setIcon(icons.icon("rebuild", pal.text_muted, 15))
        self.settings_button.setIcon(icons.icon("settings", pal.text, 15))
        self.shortcuts_button.setIcon(icons.icon("help", pal.text_muted, 15))
        self.export_button.setIcon(icons.icon("export", pal.accent, 14))
        self.mode_docs_btn.setIcon(icons.icon("file", pal.accent, 14))
        self.mode_bigdata_btn.setIcon(icons.icon("database", pal.accent, 14))
        is_dark_family = self.settings.theme in ("dark", "nord")
        self.theme_button.setIcon(icons.icon("sun" if is_dark_family else "moon", pal.text, 15))

    def _start_backend(self) -> None:
        self._search_thread = QThread(self)
        self._search_thread.setObjectName("search")
        self._backend = SearchBackend(paths.db_path(), fuzzy=self.settings.fuzzy_search)
        self._backend.moveToThread(self._search_thread)
        self._backend.results_ready.connect(self._on_results)
        self._backend.preview_ready.connect(self._on_preview)
        self._backend.failed.connect(lambda msg: self.results_note.setText(f"{tr('error_prefix')}: {msg}"))
        self._search_request.connect(self._backend.search)
        self._related_request.connect(self._backend.related)
        self._preview_request.connect(self._backend.load_preview)
        self._fuzzy_changed.connect(self._backend.set_fuzzy)
        self._index_changed.connect(self._backend.index_changed)
        self._search_thread.start()

    def _bind_shortcuts(self) -> None:
        for keys in ("Ctrl+L", "Ctrl+K", "Ctrl+F"):
            QShortcut(QKeySequence(keys), self, activated=self.search_bar.focus)
        QShortcut(QKeySequence("Ctrl+B"), self, activated=lambda: self.sidebar_btn.toggle())
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self.open_current)
        QShortcut(QKeySequence("Ctrl+Shift+O"), self, activated=self.reveal_current)
        QShortcut(QKeySequence("F5"), self, activated=lambda: self.start_indexing("update"))
        QShortcut(QKeySequence("Ctrl+,"), self, activated=lambda: self.open_settings_dialog(0))
        QShortcut(QKeySequence("Ctrl+Shift+T"), self, activated=self.toggle_theme)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self._open_first)
        QShortcut(QKeySequence("F1"), self, activated=self.show_shortcuts_dialog)
        QShortcut(QKeySequence("Ctrl+E"), self, activated=self.export_results)
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self._switch_app_mode(0))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self._switch_app_mode(1))
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape)

    def _switch_app_mode(self, idx: int) -> None:
        self.main_stack.setCurrentIndex(idx)
        self.mode_docs_btn.setChecked(idx == 0)
        self.mode_bigdata_btn.setChecked(idx == 1)
        is_docs = (idx == 0)
        for w in (self.sidebar_btn, self.folders_button, self.update_button, self.rebuild_button):
            w.setVisible(is_docs)

    def _on_bigdata_paths_changed(self, paths_list: list[str]) -> None:
        self.settings.bigdata_paths = list(paths_list)
        try:
            self.settings.save()
        except OSError:
            pass

    def _on_bigdata_limit_changed(self, limit: int) -> None:
        self.settings.bigdata_max_results = int(limit)
        try:
            self.settings.save()
        except OSError:
            pass

    # -- sidebar & quick views -----------------------------------------------

    def _toggle_sidebar(self, visible: bool) -> None:
        self.settings.show_sidebar = visible
        self.sidebar.setVisible(visible)

    def _on_sidebar_view(self, view: str) -> None:
        if view == "all":
            self.filter_bar.reset()
        elif view == "pinned":
            self.filter_bar.set_modified_seconds(None)
            self.filter_bar.set_pinned_only(True)
        elif view == "recent":
            self.filter_bar.set_pinned_only(False)
            self.filter_bar.set_modified_seconds(86400)

    def _on_sidebar_folder(self, root: object) -> None:
        self.sidebar.select_all_view()
        self.filter_bar.set_pinned_only(False)
        self.filter_bar.set_root_filter(root if isinstance(root, str) else None)

    def _on_sidebar_type(self, extensions: object) -> None:
        self.sidebar.select_all_view()
        self.filter_bar.set_pinned_only(False)
        self.filter_bar.set_type_filter(extensions if isinstance(extensions, tuple) else None)

    def _prompt_save_search(self) -> None:
        query = self.search_bar.text().strip()
        if not query and not self.filter_bar.is_active():
            return
        name, ok = QInputDialog.getText(
            self,
            tr("save_search_title"),
            tr("save_search_prompt"),
            text=query or "Filtered view",
        )
        if ok and name.strip():
            self.db.save_search(name.strip(), query, self.filter_bar.serialize_state())
            self._refresh_saved_searches()

    def _apply_saved_search(self, saved: SavedSearch) -> None:
        self.search_bar.field.blockSignals(True)
        self.search_bar.set_text(saved.query)
        self.search_bar.field.blockSignals(False)
        self.filter_bar.restore_state(saved.filters_json)

    def _delete_saved_search(self, search_id: int) -> None:
        self.db.delete_saved_search(search_id)
        self._refresh_saved_searches()

    def _refresh_saved_searches(self) -> None:
        self.sidebar.set_saved_searches(self.db.list_saved_searches())

    def _toggle_pin_doc(self, doc: Document) -> None:
        new_state = self.db.toggle_pin(doc.id)
        doc.pinned = new_state
        self.results.model_.update_doc_pin(doc.id, new_state)
        self.preview.update_pin_state(doc.id, new_state)
        self._refresh_stats()

    def open_duplicates_dialog(self) -> None:
        dlg = DuplicatesDialog(self.db, self)
        dlg.exec()
        if dlg.deleted_any:
            self._index_changed.emit()
            self._refresh_stats()
            if self._response is not None:
                self._run_search()

    def open_failed_dialog(self) -> None:
        dlg = FailedFilesDialog(self.db, self)
        dlg.exec()

    # -- drag and drop -------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    p = Path(url.toLocalFile())
                    if p.is_dir() or (p.is_file() and p.suffix.lower() in BIGDATA_EXTENSIONS):
                        event.acceptProposedAction()
                        return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            local_paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
            # If in Big Data mode or dropped big DB files directly, open in Big Data Explorer
            if self.main_stack.currentIndex() == 1 or any(
                p.is_file() and p.suffix.lower() in BIGDATA_EXTENSIONS for p in local_paths
            ):
                self._switch_app_mode(1)
                self.bigdata_view.add_paths([str(p) for p in local_paths])
                event.acceptProposedAction()
                return
            added_any = False
            for p in local_paths:
                if p.is_dir() and self.settings.add_root(p):
                    added_any = True
            if added_any:
                self.settings.save()
                self._refresh_stats()
                self.start_indexing("update")
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _on_escape(self) -> None:
        if self.search_bar.text():
            self.search_bar.field.clear()
        elif self._mode == "related":
            self._leave_related_mode()

    # -- searching -----------------------------------------------------------

    def _on_text_changed(self, _text: str) -> None:
        if self._mode == "related":
            self._mode = "search"
            self._related_to = None
            self.back_button.setVisible(False)
        self._debounce.start()

    def _on_search_modes_changed(self) -> None:
        fuzzy = self.search_bar.fuzzy_enabled()
        if fuzzy != self.settings.fuzzy_search:
            self.settings.fuzzy_search = fuzzy
            self._fuzzy_changed.emit(fuzzy)
        self._run_search()

    def _on_submitted(self, text: str) -> None:
        self._debounce.stop()
        self._remember(text)
        self._run_search()

    def _next_request(self) -> int:
        self._request_id += 1
        self._backend.latest_request = self._request_id
        return self._request_id

    def _run_search(self) -> None:
        if self._mode == "related" and self._related_to is not None:
            self._request_related(self._related_to)
            return
        text = self.search_bar.text().strip()
        filters = self.filter_bar.filters(limit=self.settings.results_limit)
        filters.case_sensitive = self.search_bar.case_sensitive()
        filters.whole_word = self.search_bar.whole_word()
        filters.regex_mode = self.search_bar.regex_mode()

        if not text and not filters.is_active():
            self._response = None
            self.results.set_results([])
            self.preview.clear()
            self.export_button.setVisible(False)
            self._show_idle_state()
            return
        self.results_note.setText(tr("searching"))
        self._search_request.emit(self._next_request(), text, filters)

    def _on_results(self, request_id: int, response: SearchResponse) -> None:
        if request_id != self._request_id:
            return
        self._response = response
        self.results.set_results(response.results)
        self.export_button.setVisible(bool(response.results))

        if response.error:
            self.results_label.setText(tr("results"))
            self.results_note.setText(response.error)
        elif self._mode == "related":
            name = self._related_to.name if self._related_to else response.query
            self.results_label.setText(tr("similar_files"))
            self.results_note.setText(f"to {name}  ·  {len(response.results)} found  ·  {response.elapsed_ms:.1f} ms")
        else:
            self.results_label.setText(tr("results"))
            self.results_note.setText(self._describe(response))

        if response.results:
            self.results_stack.setCurrentWidget(self.results)
            self.results.select_first()
        else:
            self.preview.clear()
            self._show_no_results(response)

    @staticmethod
    def _describe(r: SearchResponse) -> str:
        if r.total > len(r.results):
            text = tr("showing_matches", results=f"{len(r.results):,}", total=f"{r.total:,}")
        else:
            plural = "" if r.total == 1 else "es"
            text = tr("matches_count", total=f"{r.total:,}", plural=plural)
        text += f"  ·  {r.elapsed_ms:.1f} ms"
        if r.fuzzy_terms:
            hints = ", ".join(f"{k} → {'/'.join(v)}" for k, v in list(r.fuzzy_terms.items())[:3])
            text += f"  ·  {tr('also_tried', hints=hints)}"
        return text

    # -- related files -------------------------------------------------------

    def find_similar(self, doc: Document) -> None:
        self._mode = "related"
        self._related_to = doc
        self.back_button.setVisible(True)
        self._request_related(doc)

    def _request_related(self, doc: Document) -> None:
        self.results_note.setText(tr("looking_for_similar"))
        self._related_request.emit(self._next_request(), doc.id)

    def _leave_related_mode(self) -> None:
        self._mode = "search"
        self._related_to = None
        self.back_button.setVisible(False)
        self._run_search()

    # -- preview -------------------------------------------------------------

    def _on_current_changed(self, current, _previous) -> None:
        item = self.results.model_.result_at(current.row()) if current.isValid() else None
        if item is None:
            self._pending_preview_id = None
            self._preview_debounce.stop()
            self.preview.clear()
            return
        self._pending_preview_id = item.doc.id
        self._preview_debounce.start()

    def _dispatch_preview(self) -> None:
        if self._pending_preview_id is not None:
            self._preview_request.emit(self._pending_preview_id)

    def _on_preview(self, doc_id: int, doc: Document | None, body: str) -> None:
        if doc is None or doc_id != self._pending_preview_id:
            return
        patterns = self._response.highlight if self._response else []
        term_specs = self._response.highlight_terms if self._response else []
        case_sensitive = self._response.case_sensitive if self._response else False
        file_hits = folder_hits = total_hits = 0
        if self._response is not None:
            total_hits = self._response.total_hits
            folder_hits = self._response.folder_hits.get(doc.root, 0)
            for result in self._response.results:
                if result.doc.id == doc_id:
                    file_hits = result.hits
                    break
        self.preview.show_document(
            doc, body, patterns, file_hits, folder_hits, total_hits,
            term_specs=term_specs, case_sensitive=case_sensitive,
        )

    # -- opening files -------------------------------------------------------

    def open_current(self) -> None:
        item = self.results.current_result()
        if item is not None:
            self._open_document(item.doc)

    def _open_first(self) -> None:
        self.results.select_first()
        self.open_current()

    def reveal_current(self) -> None:
        item = self.results.current_result()
        if item is not None:
            shell.reveal_file(item.doc.path)

    def _open_document(self, doc: Document) -> None:
        if self._mode == "search":
            self._remember(self.search_bar.text())
        if not shell.open_file(doc.path):
            QMessageBox.warning(self, tr("could_not_open_title"), tr("could_not_open_text", path=doc.path))

    # -- export & shortcuts --------------------------------------------------

    def export_results(self) -> None:
        if not self._response or not self._response.results:
            return
        path_str, selected_filter = QFileDialog.getSaveFileName(
            self, tr("export_dialog_title"), "docsift_results.csv",
            "CSV (*.csv);;JSON (*.json);;Markdown (*.md)",
        )
        if not path_str:
            return
        out_path = Path(path_str)
        try:
            ext = out_path.suffix.lower()
            if ext == ".json" or "JSON" in selected_filter:
                data = [
                    {
                        "name": r.doc.name,
                        "path": r.doc.path,
                        "ext": r.doc.ext,
                        "size": r.doc.size,
                        "mtime": r.doc.mtime,
                        "title": r.doc.title,
                        "score": r.score,
                        "hits": r.hits,
                        "snippet": r.snippet.replace("\x01", "").replace("\x02", ""),
                    }
                    for r in self._response.results
                ]
                out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            elif ext == ".md" or "Markdown" in selected_filter:
                lines = [f"# Docsift Results — `{self._response.query}`\n"]
                for r in self._response.results:
                    snip = r.snippet.replace("\x01", "**").replace("\x02", "**")
                    lines.append(f"- **{r.doc.name}** (`{r.doc.path}`) — {r.hits} hits\n  > {snip}\n")
                out_path.write_text("\n".join(lines), encoding="utf-8")
            else:
                with out_path.open("w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.writer(f)
                    writer.writerow(["Name", "Path", "Extension", "Size", "Modified", "Title", "Hits", "Snippet"])
                    for r in self._response.results:
                        snip = r.snippet.replace("\x01", "").replace("\x02", "")
                        writer.writerow([
                            r.doc.name, r.doc.path, r.doc.ext, r.doc.size,
                            format_date(r.doc.mtime), r.doc.title, r.hits, snip,
                        ])
            QMessageBox.information(self, tr("export_success_title"), tr("export_success_text", count=len(self._response.results)))
        except OSError as exc:
            QMessageBox.warning(self, tr("error_prefix"), str(exc))

    def show_shortcuts_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("shortcuts_dialog_title"))
        dlg.resize(480, 440)
        vbox = QVBoxLayout(dlg)
        vbox.setContentsMargins(20, 20, 20, 20)
        vbox.setSpacing(14)

        heading = QLabel(tr("shortcuts_heading"), dlg)
        heading.setProperty("role", "heading")
        vbox.addWidget(heading)

        shortcuts = [
            ("Ctrl+K / Ctrl+F / Ctrl+L", tr("shortcut_search")),
            ("Ctrl+B", tr("shortcut_sidebar")),
            ("Enter / Ctrl+O", tr("shortcut_open")),
            ("Shift+Enter / Ctrl+Shift+O", tr("shortcut_reveal")),
            ("Ctrl+C", tr("shortcut_copy_path")),
            ("F3 / Shift+F3", tr("shortcut_matches")),
            ("Ctrl++ / Ctrl+-", tr("shortcut_zoom")),
            ("F5", tr("shortcut_update")),
            ("Ctrl+E", tr("shortcut_export")),
            ("Ctrl+Shift+T", tr("shortcut_theme")),
            ("Ctrl+,", tr("shortcut_settings")),
            ("Esc", tr("shortcut_clear")),
        ]

        table = QFormLayout()
        table.setSpacing(10)
        for key, desc in shortcuts:
            k_lbl = QLabel(key, dlg)
            k_lbl.setProperty("role", "pill")
            table.addRow(k_lbl, QLabel(desc, dlg))
        vbox.addLayout(table)

        btn = QPushButton(tr("close"), dlg)
        btn.clicked.connect(dlg.accept)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        vbox.addWidget(btn, 0, Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    # -- history -------------------------------------------------------------

    def _remember(self, text: str) -> None:
        text = text.strip()
        if len(text) < 2:
            return
        try:
            self.db.add_history(text, keep=self.settings.history_limit)
        except Exception as exc:
            log.debug("history write skipped: %s", exc)
        self._refresh_history()

    def _refresh_history(self) -> None:
        self.search_bar.set_history(self.db.recent_searches(self.settings.history_limit))

    def _clear_history(self) -> None:
        self.db.clear_history()
        self._refresh_history()

    # -- indexing & auto-watch -----------------------------------------------

    def _run_auto_watch(self) -> None:
        if not self.settings.auto_watch or not self.settings.roots:
            return
        if self._index_worker is not None and self._index_worker.isRunning():
            return
        if self._watch_worker is not None and self._watch_worker.isRunning():
            return
        self._watch_worker = QuickWatchWorker(paths.db_path(), self.settings, parent=self)
        self._watch_worker.changes_detected.connect(lambda: self.start_indexing("update"))
        self._watch_worker.finished.connect(self._on_watch_finished)
        self._watch_worker.start()

    def _on_watch_finished(self) -> None:
        w, self._watch_worker = self._watch_worker, None
        if w is not None:
            w.deleteLater()

    def start_indexing(self, mode: str) -> None:
        if self._index_worker is not None and self._index_worker.isRunning():
            return
        if not self.settings.roots:
            self.open_folders_dialog()
            return
        self._index_worker = IndexWorker(paths.db_path(), self.settings, mode, parent=self)
        self._index_worker.progress.connect(self.status.set_progress)
        self._index_worker.completed.connect(self._on_index_done)
        self._index_worker.failed.connect(self._on_index_failed)
        self._index_worker.finished.connect(self._on_index_finished)
        self._set_index_buttons(False)
        self.status.set_busy(True)
        self._index_worker.start()
        if self._response is None:
            self._show_idle_state()

    def cancel_indexing(self) -> None:
        if self._index_worker is not None:
            self._index_worker.request_stop()

    def confirm_rebuild(self) -> None:
        answer = QMessageBox.question(
            self, tr("rebuild_dialog_title"),
            tr("rebuild_dialog_text"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.start_indexing("rebuild")

    def _on_index_done(self, summary) -> None:
        self.status.show_summary(summary)
        if summary.changed:
            self._index_changed.emit()
            if self._response is not None or self.filter_bar.is_active() or self.search_bar.text().strip():
                self._run_search()

    def _on_index_failed(self, message: str) -> None:
        self.status.show_error(message)

    def _on_index_finished(self) -> None:
        self._set_index_buttons(True)
        self._refresh_stats()
        if self._response is None:
            self._show_idle_state()
        worker, self._index_worker = self._index_worker, None
        if worker is not None:
            worker.deleteLater()

    def _set_index_buttons(self, enabled: bool) -> None:
        self.update_button.setEnabled(enabled)
        self.rebuild_button.setEnabled(enabled)

    def _refresh_stats(self) -> None:
        self._stats = self.db.stats()
        self.status.set_stats(self._stats)
        self.sidebar.update_stats(self._stats)
        roots = list(dict.fromkeys(self.settings.roots + self._stats.roots))
        self.filter_bar.set_roots(roots)

    # -- settings & folders dialogs ------------------------------------------

    def open_settings_dialog(self, initial_tab: int = 0) -> None:
        dialog = SettingsDialog(self.settings, self)
        dialog.tabs.setCurrentIndex(initial_tab)
        if dialog.exec() != SettingsDialog.DialogCode.Accepted:
            return
        before_fuzzy = self.settings.fuzzy_search
        dialog.apply_to(self.settings)
        self.settings.save()
        if self.settings.fuzzy_search != before_fuzzy:
            self.search_bar.fuzzy_btn.setChecked(self.settings.fuzzy_search)
            self._fuzzy_changed.emit(self.settings.fuzzy_search)
        if self.settings.auto_watch:
            if not self._watch_timer.isActive():
                self._watch_timer.start()
        else:
            self._watch_timer.stop()
        if dialog.theme_changed:
            self._apply_theme_name(self.settings.theme)
        if dialog.language_changed:
            self.apply_language()
        self._refresh_stats()
        self._show_idle_state()
        if dialog.run_update and self.settings.roots:
            self.start_indexing("update")

    def open_folders_dialog(self) -> None:
        self.open_settings_dialog(initial_tab=1)

    def apply_language(self) -> None:
        set_language(self.settings.language)
        rtl_enabled = (self.settings.language == "fa" or self.settings.rtl)
        self.set_rtl_direction(rtl_enabled)
        self.retranslate_ui()

    def set_rtl_direction(self, enabled: bool) -> None:
        direction = Qt.LayoutDirection.RightToLeft if enabled else Qt.LayoutDirection.LeftToRight
        self.setLayoutDirection(direction)
        app = QApplication.instance()
        if app is not None:
            app.setLayoutDirection(direction)
        results = getattr(self, "results", None)
        if results is not None:
            results.viewport().update()

    def retranslate_ui(self) -> None:
        self.tagline.setText(tr("app_tagline"))
        self.folders_button.setText(tr("folders_btn"))
        self.update_button.setText(tr("update_index_btn"))
        self.update_button.setToolTip(tr("update_index_tooltip"))
        self.rebuild_button.setText(tr("rebuild_btn"))
        self.rebuild_button.setToolTip(tr("rebuild_tooltip"))
        self.settings_button.setText(tr("settings_btn"))
        self.settings_button.setToolTip(tr("settings_tooltip"))
        self.shortcuts_button.setToolTip(tr("shortcuts_tooltip"))
        self.theme_button.setToolTip(tr("theme_toggle_tooltip"))
        self.sidebar_btn.setToolTip(tr("toggle_sidebar_tooltip"))
        self.export_button.setText(tr("export_btn"))
        self.export_button.setToolTip(tr("export_tooltip"))
        self.back_button.setText(tr("back_to_search"))
        self.results_label.setText(tr("results") if self._mode != "related" else tr("similar_files"))

        self.search_bar.retranslate_ui()
        self.filter_bar.retranslate_ui()
        self.sidebar.retranslate_ui()
        self.preview.retranslate_ui()
        self.status.retranslate_ui()
        self.mode_docs_btn.setText(tr("mode_documents"))
        self.mode_bigdata_btn.setText(tr("mode_bigdata"))
        self.bigdata_view.retranslate_ui()

        if self._response is None or not self._response.results:
            self._show_idle_state()
        else:
            self.results_note.setText(self._describe(self._response))

    # -- empty states --------------------------------------------------------

    def _show_idle_state(self) -> None:
        if self._response is not None and self._response.results:
            return
        indexing = self._index_worker is not None and self._index_worker.isRunning()
        self.results_label.setText(tr("results"))
        self.results_note.setText("")
        if not self.settings.roots:
            self.empty.show_message(
                "+", tr("empty_pick_folder_title"),
                tr("empty_pick_folder_subtitle"),
                tr("empty_pick_folder_action"),
            )
        elif self._stats.documents == 0 and indexing:
            self.empty.show_message("…", tr("empty_indexing_title"), tr("empty_indexing_subtitle"))
        elif self._stats.documents == 0:
            self.empty.show_message(
                "!", tr("empty_nothing_indexed_title"),
                tr("empty_nothing_indexed_subtitle"),
                tr("empty_nothing_indexed_action"),
            )
            self._retarget_empty_action(lambda: self.start_indexing("update"))
            self.results_stack.setCurrentWidget(self.empty)
            return
        else:
            self.empty.show_message(
                "⌕", tr("empty_search_title", count=f"{self._stats.documents:,}"),
                tr("empty_search_subtitle"),
            )
        self._retarget_empty_action(self.open_folders_dialog)
        self.results_stack.setCurrentWidget(self.empty)

    def _show_no_results(self, response: SearchResponse) -> None:
        if self._mode == "related":
            self.empty.show_message("≈", tr("empty_no_similar_title"), tr("empty_no_similar_subtitle"))
        else:
            subtitle = tr("empty_no_matches_subtitle_filters") if self.filter_bar.is_active() \
                else tr("empty_no_matches_subtitle")
            self.empty.show_message("∅", tr("empty_no_matches_title", query=response.query), subtitle)
        self.results_stack.setCurrentWidget(self.empty)

    def _retarget_empty_action(self, slot) -> None:
        try:
            self.empty.action.disconnect()
        except (RuntimeError, TypeError):
            pass
        self.empty.action.connect(slot)

    # -- theme ---------------------------------------------------------------

    def _apply_theme_name(self, name: str) -> None:
        self.settings.theme = name
        app = QApplication.instance()
        theme.apply(
            app,
            name,
            self.settings.font_family or "Vazirmatn",
            int(self.settings.font_size),
            accent_color=self.settings.accent_color,
            density=self.settings.row_density,
        )
        if self.settings.rtl or self.settings.language == "fa":
            self.set_rtl_direction(True)
        self._refresh_header_icons()
        self.search_bar.refresh_theme()
        self.sidebar.refresh_theme()
        self.results.viewport().update()
        self.preview.refresh_theme()
        self.bigdata_view.refresh_theme()

    def _show_theme_menu(self) -> None:
        menu = QMenu(self)
        for key in VALID_THEMES:
            pal = theme.PALETTES[key]
            pix = QPixmap(14, 14)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(QColor(pal.bg))
            p.setPen(QColor(pal.accent))
            p.drawRoundedRect(1, 1, 12, 12, 4, 4)
            p.setBrush(QColor(pal.accent))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(4, 4, 6, 6)
            p.end()
            act = QAction(QIcon(pix), tr(f"theme_{key}"), menu)
            act.setCheckable(True)
            act.setChecked(self.settings.theme == key and not self.settings.accent_color)
            act.triggered.connect(lambda _=False, k=key: (setattr(self.settings, "accent_color", ""), self._apply_theme_name(k), self.settings.save()))
            menu.addAction(act)
        menu.addSeparator()
        pick_act = QAction(tr("accent_color") + "…", menu)
        pick_act.triggered.connect(self._pick_quick_accent)
        menu.addAction(pick_act)
        menu.exec(self.theme_button.mapToGlobal(self.theme_button.rect().bottomLeft()))

    def _pick_quick_accent(self) -> None:
        cur_pal = theme.current()
        chosen = QColorDialog.getColor(QColor(self.settings.accent_color or cur_pal.accent), self, tr("accent_color"))
        if chosen.isValid():
            self.settings.accent_color = chosen.name()
            self._apply_theme_name(self.settings.theme)
            self.settings.save()

    def toggle_theme(self) -> None:
        idx = VALID_THEMES.index(self.settings.theme) if self.settings.theme in VALID_THEMES else 0
        next_theme = VALID_THEMES[(idx + 1) % len(VALID_THEMES)]
        self._apply_theme_name(next_theme)
        self.settings.save()

    # -- window state --------------------------------------------------------

    def _restore_state(self) -> None:
        if self.settings.window_geometry:
            try:
                self.restoreGeometry(QByteArray(base64.b64decode(self.settings.window_geometry)))
            except (ValueError, TypeError):
                pass
        else:
            self.resize(1320, 840)
        if len(self.settings.splitter_sizes) == 2:
            self.splitter.setSizes(self.settings.splitter_sizes)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.bigdata_view.shutdown()
        self._watch_timer.stop()
        if self._watch_worker is not None and self._watch_worker.isRunning():
            self._watch_worker.wait(1000)
        if self._index_worker is not None and self._index_worker.isRunning():
            self._index_worker.request_stop()
            self._index_worker.wait(5000)
        QMetaObject.invokeMethod(self._backend, "shutdown", Qt.ConnectionType.BlockingQueuedConnection)
        self._search_thread.quit()
        self._search_thread.wait(2000)

        self.settings.window_geometry = base64.b64encode(bytes(self.saveGeometry())).decode("ascii")
        self.settings.splitter_sizes = self.splitter.sizes()
        try:
            self.settings.save()
        except OSError as exc:
            log.warning("could not save settings: %s", exc)
        self.db.close()
        super().closeEvent(event)
