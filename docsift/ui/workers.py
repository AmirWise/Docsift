"""Background work so the window never blocks.

IndexWorker   - a QThread that runs one indexing pass.
SearchBackend - a QObject living in its own QThread; owns a DB connection and
                answers search / preview / related requests via signals.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal, Slot

from ..indexing import Indexer
from ..models import IndexProgress, SearchFilters
from ..search import SearchEngine
from ..settings import Settings
from ..storage import Database

log = logging.getLogger(__name__)


class IndexWorker(QThread):
    progress = Signal(object)    # IndexProgress
    completed = Signal(object)   # IndexRunSummary
    failed = Signal(str)

    def __init__(self, db_path: Path, settings: Settings, mode: str, parent=None) -> None:
        super().__init__(parent)
        self.db_path = db_path
        self.settings = settings
        self.mode = mode
        self._stop = False
        self._last_emit = 0.0
        self._last_phase = ""

    def request_stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        indexer = Indexer(self.db_path, self.settings)
        try:
            summary = indexer.run(self.mode, progress=self._report, should_stop=lambda: self._stop)
        except Exception as exc:
            log.exception("indexing failed")
            self.failed.emit(str(exc))
            return
        self.completed.emit(summary)

    def _report(self, p: IndexProgress) -> None:
        now = time.monotonic()
        phase_changed = p.phase != self._last_phase
        finished = p.total and p.done >= p.total
        if phase_changed or finished or now - self._last_emit >= 0.05:
            self._last_phase = p.phase
            self._last_emit = now
            self.progress.emit(p)


class SearchBackend(QObject):
    results_ready = Signal(int, object)         # request id, SearchResponse
    preview_ready = Signal(int, object, str)    # doc id, Document, body
    failed = Signal(str)

    def __init__(self, db_path: Path, fuzzy: bool = True) -> None:
        super().__init__()
        self.db_path = db_path
        self.fuzzy = fuzzy
        self.latest_request = 0   # written by the GUI thread; lets us skip stale work
        self._db: Database | None = None
        self._engine: SearchEngine | None = None

    def _engine_ready(self) -> SearchEngine:
        if self._engine is None:
            self._db = Database(self.db_path)
            self._engine = SearchEngine(self._db, fuzzy=self.fuzzy)
        return self._engine

    @Slot(int, str, object)
    def search(self, request_id: int, text: str, filters: SearchFilters) -> None:
        if request_id < self.latest_request:
            return
        try:
            response = self._engine_ready().search(text, filters)
        except Exception as exc:
            log.exception("search failed")
            self.failed.emit(str(exc))
            return
        if request_id >= self.latest_request:
            self.results_ready.emit(request_id, response)

    @Slot(int, int)
    def related(self, request_id: int, doc_id: int) -> None:
        if request_id < self.latest_request:
            return
        try:
            response = self._engine_ready().related(doc_id)
        except Exception as exc:
            log.exception("related lookup failed")
            self.failed.emit(str(exc))
            return
        if request_id >= self.latest_request:
            self.results_ready.emit(request_id, response)

    @Slot(int)
    def load_preview(self, doc_id: int) -> None:
        try:
            doc, body = self._engine_ready().preview(doc_id)
        except Exception as exc:
            log.exception("preview failed")
            self.failed.emit(str(exc))
            return
        self.preview_ready.emit(doc_id, doc, body)

    @Slot(bool)
    def set_fuzzy(self, enabled: bool) -> None:
        self.fuzzy = enabled
        if self._engine is not None:
            self._engine.fuzzy = enabled

    @Slot()
    def index_changed(self) -> None:
        if self._engine is not None:
            self._engine.invalidate()

    @Slot()
    def shutdown(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None
            self._engine = None
