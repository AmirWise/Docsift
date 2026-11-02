from __future__ import annotations

import base64
import csv
import json
import logging
from pathlib import Path

from PySide6.QtCore import QByteArray, QMetaObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QPushButton, QSplitter, QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from .. import APP_NAME, paths, shell
from ..i18n import set_language, tr
from ..models import Document, SearchResponse
from ..settings import Settings
from ..storage import Database
from ..utils import format_date
from . import theme
from .widgets import EmptyState, FilterBar, PreviewPane, ResultsList, SearchBar, StatusWidget
from .widgets.folders_dialog import SettingsDialog
from .workers import IndexWorker, SearchBackend

log = logging.getLogger(__name__)

SEARCH_DEBOUNCE_MS = 160


class MainWindow(QMainWindow):
    _search_request = Signal(int, str, object)
    _related_request = Signal(int, int)
    _preview_request = Signal(int)
    _fuzzy_changed = Signal(bool)
    _index_changed = Signal()

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.db = Database(paths.db_path())  # GUI-thread connection: stats + history only

        self._request_id = 0
        self._response: SearchResponse | None = None
        self._mode = "search"                 # or "related"
        self._related_to: Document | None = None
        self._index_worker: IndexWorker | None = None
        self._pending_preview_id: int | None = None

        set_language(self.settings.language)
        if self.settings.rtl or self.settings.language == "fa":
            self.set_rtl_direction(True)

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(980, 640)
        self.setWindowIcon(QIcon(str(paths.assets_dir() / "icon.ico")))
        self.setAcceptDrops(True)
        self._build_ui()
        self._start_backend()
        self._bind_shortcuts()
        self._restore_state()

        self._refresh_stats()
        self._refresh_history()
        self._show_idle_state()

        if self.settings.roots and self.settings.update_on_launch:
            QTimer.singleShot(500, lambda: self.start_indexing("update"))

    # -- construction --------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget(self)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 16, 20, 10)
        root.setSpacing(12)

        # header
        header = QHBoxLayout()
        header.setSpacing(8)
        brand = QLabel(APP_NAME, central)
        brand.setProperty("role", "brand")
        self.tagline = QLabel(tr("app_tagline"), central)
        self.tagline.setProperty("role", "muted")
        header.addWidget(brand)
        header.addSpacing(4)
        header.addWidget(self.tagline)
        header.addStretch(1)

        self.folders_button = QPushButton(tr("folders_btn"), central)
        self.folders_button.clicked.connect(self.open_folders_dialog)
        self.update_button = QPushButton(tr("update_index_btn"), central)
        self.update_button.setToolTip(tr("update_index_tooltip"))
        self.update_button.clicked.connect(lambda: self.start_indexing("update"))
        self.rebuild_button = QPushButton(tr("rebuild_btn"), central)
        self.rebuild_button.setToolTip(tr("rebuild_tooltip"))
        self.rebuild_button.clicked.connect(self.confirm_rebuild)
        self.settings_button = QPushButton(tr("settings_btn"), central)
        self.settings_button.setToolTip(tr("settings_tooltip"))
        self.settings_button.clicked.connect(lambda: self.open_settings_dialog(0))
        self.shortcuts_button = QToolButton(central)
        self.shortcuts_button.setText("?")
        self.shortcuts_button.setProperty("icon", True)
        self.shortcuts_button.setToolTip(tr("shortcuts_tooltip"))
        self.shortcuts_button.clicked.connect(self.show_shortcuts_dialog)
        self.theme_button = QToolButton(central)
        self.theme_button.setProperty("icon", True)
        self.theme_button.setToolTip(tr("theme_toggle_tooltip"))
        self.theme_button.clicked.connect(self.toggle_theme)
        for b in (self.folders_button, self.update_button, self.rebuild_button, self.settings_button, self.shortcuts_button, self.theme_button):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            header.addWidget(b)
        self._update_theme_button()

        # search + filters
        self.search_bar = SearchBar(central)
        self.search_bar.text_changed.connect(self._on_text_changed)
        self.search_bar.submitted.connect(self._on_submitted)
        self.search_bar.move_down.connect(lambda: self.results.focus_first())
        self.search_bar.clear_history.connect(self._clear_history)

        self.filter_bar = FilterBar(central)
        self.filter_bar.changed.connect(self._run_search)

        # results card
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
        self.results.selectionModel().currentChanged.connect(self._on_current_changed)

        self.empty = EmptyState(results_card)
        self.empty.action.connect(self.open_folders_dialog)

        self.results_stack = QStackedWidget(results_card)
        self.results_stack.addWidget(self.results)
        self.results_stack.addWidget(self.empty)

        rc_layout.addLayout(results_header)
        rc_layout.addWidget(self.results_stack, 1)

        # preview card
        self.preview = PreviewPane(central)
        self.preview.open_requested.connect(self._open_document)
        self.preview.reveal_requested.connect(lambda d: shell.reveal_file(d.path))
        self.preview.similar_requested.connect(self.find_similar)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, central)
        self.splitter.addWidget(results_card)
        self.splitter.addWidget(self.preview)
        self.splitter.setStretchFactor(0, 5)
        self.splitter.setStretchFactor(1, 4)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setSizes([560, 460])

        self.status = StatusWidget(central)
        self.status.cancel_requested.connect(self.cancel_indexing)

        root.addLayout(header)
        root.addWidget(self.search_bar)
        root.addWidget(self.filter_bar)
        root.addWidget(self.splitter, 1)
        root.addWidget(self.status)
        self.setCentralWidget(central)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(SEARCH_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._run_search)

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
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self.open_current)
        QShortcut(QKeySequence("Ctrl+Shift+O"), self, activated=self.reveal_current)
        QShortcut(QKeySequence("F5"), self, activated=lambda: self.start_indexing("update"))
        QShortcut(QKeySequence("Ctrl+,"), self, activated=lambda: self.open_settings_dialog(0))
        QShortcut(QKeySequence("Ctrl+Shift+T"), self, activated=self.toggle_theme)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self._open_first)
        QShortcut(QKeySequence("F1"), self, activated=self.show_shortcuts_dialog)
        QShortcut(QKeySequence("Ctrl+E"), self, activated=self.export_results)
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape)

    # -- drag and drop -------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        added_any = False
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    p = Path(url.toLocalFile())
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
            self.results_note.setText(f"to {name}  ·  {len(response.results)} found  ·  {response.elapsed_ms:.0f} ms")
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
        text += f"  ·  {r.elapsed_ms:.0f} ms"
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
            self.preview.clear()
            return
        self._pending_preview_id = item.doc.id
        self._preview_request.emit(item.doc.id)

    def _on_preview(self, doc_id: int, doc: Document | None, body: str) -> None:
        if doc is None or doc_id != self._pending_preview_id:
            return
        patterns = self._response.highlight if self._response else []
        file_hits = folder_hits = total_hits = 0
        if self._response is not None:
            total_hits = self._response.total_hits
            folder_hits = self._response.folder_hits.get(doc.root, 0)
            for result in self._response.results:
                if result.doc.id == doc_id:
                    file_hits = result.hits
                    break
        self.preview.show_document(doc, body, patterns, file_hits, folder_hits, total_hits)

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
            "CSV (*.csv);;JSON (*.json)",
        )
        if not path_str:
            return
        out_path = Path(path_str)
        try:
            if out_path.suffix.lower() == ".json" or "JSON" in selected_filter:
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
        dlg.resize(480, 420)
        vbox = QVBoxLayout(dlg)
        vbox.setContentsMargins(20, 20, 20, 20)
        vbox.setSpacing(14)

        heading = QLabel(tr("shortcuts_heading"), dlg)
        heading.setProperty("role", "heading")
        vbox.addWidget(heading)

        shortcuts = [
            ("Ctrl+K / Ctrl+F / Ctrl+L", tr("shortcut_search")),
            ("Enter", tr("shortcut_open")),
            ("Shift+Enter", tr("shortcut_reveal")),
            ("Ctrl+C", tr("shortcut_copy_path")),
            ("Ctrl+O", tr("shortcut_open")),
            ("Ctrl+Shift+O", tr("shortcut_reveal")),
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
        except Exception as exc:  # a busy DB shouldn't interrupt the user
            log.debug("history write skipped: %s", exc)
        self._refresh_history()

    def _refresh_history(self) -> None:
        self.search_bar.set_history(self.db.recent_searches(self.settings.history_limit))

    def _clear_history(self) -> None:
        self.db.clear_history()
        self._refresh_history()

    # -- indexing ------------------------------------------------------------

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
            self._fuzzy_changed.emit(self.settings.fuzzy_search)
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
        """Set right-to-left text direction for Persian/Arabic UI elements."""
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
        self.export_button.setText(tr("export_btn"))
        self.export_button.setToolTip(tr("export_tooltip"))
        self.back_button.setText(tr("back_to_search"))
        self.results_label.setText(tr("results") if self._mode != "related" else tr("similar_files"))

        self.search_bar.retranslate_ui()
        self.filter_bar.retranslate_ui()
        self.preview.retranslate_ui()
        self.status.retranslate_ui()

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

    def toggle_theme(self) -> None:
        self.settings.theme = "light" if self.settings.theme == "dark" else "dark"
        theme.switch(QApplication.instance(), self.settings.theme)
        if self.settings.rtl or self.settings.language == "fa":
            self.set_rtl_direction(True)
        self._update_theme_button()
        self.results.viewport().update()
        self.preview.refresh_theme()
        self.settings.save()

    def _update_theme_button(self) -> None:
        self.theme_button.setText("☀" if self.settings.theme == "dark" else "☾")

    # -- window state --------------------------------------------------------

    def _restore_state(self) -> None:
        if self.settings.window_geometry:
            try:
                self.restoreGeometry(QByteArray(base64.b64decode(self.settings.window_geometry)))
            except (ValueError, TypeError):
                pass
        else:
            self.resize(1240, 800)
        if len(self.settings.splitter_sizes) == 2:
            self.splitter.setSizes(self.settings.splitter_sizes)

    def closeEvent(self, event: QCloseEvent) -> None:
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
