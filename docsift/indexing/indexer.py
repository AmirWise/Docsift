"""Builds and updates the index.

The flow for a run:
  1. scan configured roots (parallel Rust scanner)
  2. compare (path, mtime, size) against what the DB already has
  3. parse changed/new files (parallel Rust batch parser for text/code/md + ThreadPool for PDF/Office)
  4. write them in batches, remove entries for files that are gone
"""
from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from .._native import CORE
from ..models import FileEntry, IndexProgress, IndexRunSummary, ParsedDocument
from ..parsers import TEXT_NATIVE_EXTENSIONS, ParseError, parse_file, supported_extensions
from ..settings import Settings
from ..storage import Database
from ..utils import chunked, prune_nested, word_count
from .scanner import scan

log = logging.getLogger(__name__)

ProgressFn = Callable[[IndexProgress], None]
StopFn = Callable[[], bool]

ParseOutcome = tuple[FileEntry, ParsedDocument | None, str | None]


class Indexer:
    def __init__(self, db_path: Path, settings: Settings) -> None:
        self.db_path = Path(db_path)
        self.settings = settings

    # -- public --------------------------------------------------------------

    def run(self, mode: str = "update", progress: ProgressFn | None = None,
            should_stop: StopFn = lambda: False) -> IndexRunSummary:
        report = progress or (lambda _p: None)
        summary = IndexRunSummary()
        started = time.perf_counter()

        db = Database(self.db_path)
        try:
            if mode == "rebuild":
                db.clear()

            roots = prune_nested(Path(r) for r in self.settings.roots if Path(r).is_dir())
            self._drop_orphaned_roots(db, roots)

            # 1. scan
            report(IndexProgress("scanning"))
            found = self._scan(roots, report, should_stop, summary)
            if should_stop():
                summary.cancelled = True
                return summary

            # 2. diff against the index
            known = db.file_signatures()
            pending: list[FileEntry] = []
            seen: set[str] = set()
            for entry in found:
                key = str(entry.path)
                seen.add(key)
                sig = known.get(key)
                if sig is None or sig.mtime != entry.mtime or sig.size != entry.size:
                    pending.append(entry)
            stale_ids = [sig.id for path, sig in known.items() if path not in seen]

            # 3. parse + write
            total = len(pending)
            report(IndexProgress("indexing", 0, total))
            done = 0

            text_pending: list[FileEntry] = []
            other_pending: list[FileEntry] = []
            if CORE is not None:
                for entry in pending:
                    if entry.path.suffix.lower() in TEXT_NATIVE_EXTENSIONS:
                        text_pending.append(entry)
                    else:
                        other_pending.append(entry)
            else:
                other_pending = pending

            # 3a. Parallel Rust batch parse for text/code/markdown/html/json/csv
            if text_pending and not should_stop():
                for batch in chunked(text_pending, 64):
                    if should_stop():
                        summary.cancelled = True
                        break
                    raw_results = CORE.parse_text_batch(
                        [str(e.path) for e in batch],
                        self.settings.max_text_chars,
                    )
                    with db.transaction():
                        for entry, (ok, title, text_or_err, chash, wc) in zip(batch, raw_results):
                            if ok:
                                parsed = ParsedDocument(
                                    text=text_or_err,
                                    title=title,
                                    content_hash=chash,
                                    word_count=wc,
                                )
                                db.upsert_document(
                                    entry, parsed, None,
                                    word_count=wc, content_hash=chash,
                                )
                                if str(entry.path) in known:
                                    summary.updated += 1
                                else:
                                    summary.added += 1
                            else:
                                db.upsert_document(entry, None, text_or_err, word_count=0)
                                summary.failed += 1
                            done += 1
                            report(IndexProgress("indexing", done, total, entry.path.name))

            # 3b. ThreadPool for PDF & Office archives (Rust XML inside)
            if other_pending and not summary.cancelled:
                workers = self.settings.worker_threads or min(6, os.cpu_count() or 2)
                batch_size = max(8, workers * 4)
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="parse") as pool:
                    for batch in chunked(other_pending, batch_size):
                        if should_stop():
                            summary.cancelled = True
                            break
                        outcomes = list(pool.map(self._parse_one, batch))
                        with db.transaction():
                            for entry, parsed, error in outcomes:
                                wc = (parsed.word_count or word_count(parsed.text)) if parsed else 0
                                chash = parsed.content_hash if parsed else ""
                                db.upsert_document(
                                    entry, parsed, error,
                                    word_count=wc, content_hash=chash,
                                )
                                if error:
                                    summary.failed += 1
                                elif str(entry.path) in known:
                                    summary.updated += 1
                                else:
                                    summary.added += 1
                                done += 1
                                report(IndexProgress("indexing", done, total, entry.path.name))

            # 4. remove what's gone
            if stale_ids and not summary.cancelled:
                report(IndexProgress("removing", 0, len(stale_ids)))
                with db.transaction():
                    summary.removed = db.delete_documents(stale_ids)

            if not summary.cancelled and (mode == "rebuild" or summary.changed > 500):
                report(IndexProgress("optimizing"))
                db.optimize()
                if mode == "rebuild":
                    db.vacuum()

            db.set_last_indexed(time.time())
        finally:
            db.close()

        summary.elapsed = time.perf_counter() - started
        report(IndexProgress("done", done, total))
        log.info(
            "index %s finished in %.1fs: +%d ~%d -%d (failed %d, skipped %d%s)",
            mode, summary.elapsed, summary.added, summary.updated, summary.removed,
            summary.failed, summary.skipped, ", cancelled" if summary.cancelled else "",
        )
        return summary

    # -- internals -----------------------------------------------------------

    def _scan(self, roots: list[Path], report: ProgressFn, should_stop: StopFn,
              summary: IndexRunSummary) -> list[FileEntry]:
        found: list[FileEntry] = []
        max_bytes = self.settings.max_file_bytes
        excluded = set(self.settings.excluded_dirs)
        for i, entry in enumerate(scan(roots, supported_extensions(), excluded, should_stop)):
            if entry.size > max_bytes or entry.size == 0:
                summary.skipped += 1
                continue
            found.append(entry)
            if i % 200 == 0:
                report(IndexProgress("scanning", done=len(found)))
        return found

    @staticmethod
    def _drop_orphaned_roots(db: Database, roots: list[Path]) -> None:
        wanted = {str(r) for r in roots}
        for root in db.roots():
            if root not in wanted:
                removed = db.delete_root(root)
                log.info("dropped %d documents from removed folder %s", removed, root)

    def _parse_one(self, entry: FileEntry) -> ParseOutcome:
        try:
            return entry, parse_file(entry.path, self.settings.max_text_chars), None
        except ParseError as exc:
            return entry, None, str(exc)
        except Exception as exc:  # parser bug or corrupt file; keep going
            log.warning("failed to parse %s: %s", entry.path, exc)
            return entry, None, f"{exc.__class__.__name__}: {exc}"
