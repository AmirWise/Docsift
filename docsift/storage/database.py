"""SQLite storage for the index.

Design notes:
  * `documents` holds file metadata, `doc_fts` (FTS5) holds title + body with
    rowid == documents.id. Files that failed to parse still get a `documents`
    row (with `error` set) so we don't retry them on every run, but no FTS row.
  * WAL mode so the GUI thread can keep searching while the indexer writes.
  * One Database instance per thread. sqlite3 connections aren't shareable.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator

from ..models import Document, FileEntry, IndexStats, ParsedDocument, SearchFilters, SortOrder
from ..normalizer import normalize_text

log = logging.getLogger(__name__)

SCHEMA_VERSION = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id          INTEGER PRIMARY KEY,
    path        TEXT    NOT NULL UNIQUE,
    root        TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    ext         TEXT    NOT NULL,
    size        INTEGER NOT NULL,
    mtime       REAL    NOT NULL,
    indexed_at  REAL    NOT NULL,
    title       TEXT    NOT NULL DEFAULT '',
    word_count  INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS documents_root_idx  ON documents(root);
CREATE INDEX IF NOT EXISTS documents_ext_idx   ON documents(ext);
CREATE INDEX IF NOT EXISTS documents_mtime_idx ON documents(mtime);

CREATE TABLE IF NOT EXISTS doc_bodies (
    id          INTEGER PRIMARY KEY,
    body        TEXT    NOT NULL DEFAULT ''
);

CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5(
    title, name, body,
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE VIRTUAL TABLE IF NOT EXISTS doc_terms USING fts5vocab('doc_fts', 'row');

CREATE TABLE IF NOT EXISTS search_history (
    id        INTEGER PRIMARY KEY,
    query     TEXT    NOT NULL UNIQUE,
    last_used REAL    NOT NULL,
    uses      INTEGER NOT NULL DEFAULT 1
);
"""

Signature = namedtuple("Signature", "id mtime size")

_ORDER_BY = {
    SortOrder.RELEVANCE: "rank",
    SortOrder.MODIFIED: "d.mtime DESC",
    SortOrder.NAME: "d.name COLLATE NOCASE ASC",
    SortOrder.SIZE: "d.size DESC",
}

# Column list used everywhere we read a document row back.
_DOC_COLS = "d.id, d.path, d.root, d.name, d.ext, d.size, d.mtime, d.indexed_at, d.title, d.word_count, d.error"

# Counts how many times the current MATCH expression hits a row (title + name + body).
_HITS_EXPR = (
    "(length(highlight(doc_fts, 0, char(1), '')) - length(replace(highlight(doc_fts, 0, char(1), ''), char(1), ''))) + "
    "(length(highlight(doc_fts, 1, char(1), '')) - length(replace(highlight(doc_fts, 1, char(1), ''), char(1), ''))) + "
    "(length(highlight(doc_fts, 2, char(1), '')) - length(replace(highlight(doc_fts, 2, char(1), ''), char(1), '')))"
)


def _to_document(row: sqlite3.Row) -> Document:
    return Document(
        id=row["id"], path=row["path"], root=row["root"], name=row["name"], ext=row["ext"],
        size=row["size"], mtime=row["mtime"], indexed_at=row["indexed_at"],
        title=row["title"] or "", word_count=row["word_count"], error=row["error"],
    )


def _chunks(items: list, size: int = 500) -> Iterator[list]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


class Database:
    def __init__(self, path: str | Path, timeout: float = 10.0) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=timeout, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self._configure()
        self._ensure_schema()

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- setup ---------------------------------------------------------------

    def _configure(self) -> None:
        c = self.conn
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA synchronous = NORMAL")
        c.execute("PRAGMA temp_store = MEMORY")
        c.execute("PRAGMA cache_size = -16000")  # ~16 MB

    def _ensure_schema(self) -> None:
        self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        current = self.meta_get("schema_version")
        if current is not None and current != str(SCHEMA_VERSION):
            # A search index is cheap to rebuild; migrations aren't worth it.
            log.info("Schema changed (%s -> %s), dropping old index", current, SCHEMA_VERSION)
            self.conn.executescript(
                "DROP TABLE IF EXISTS doc_bodies; DROP TABLE IF EXISTS doc_terms; DROP TABLE IF EXISTS doc_fts; DROP TABLE IF EXISTS documents;"
            )
            self.meta_set("last_indexed", "")
        try:
            self.conn.executescript(_SCHEMA)
        except sqlite3.OperationalError as exc:
            if "fts5" in str(exc).lower():
                raise RuntimeError(
                    "Your Python's SQLite was built without FTS5. "
                    "Install a Python build with a recent SQLite (3.35+ with FTS5)."
                ) from exc
            raise
        # Title and Name hits count more than body hits in relevance ranking.
        self.conn.execute("INSERT INTO doc_fts(doc_fts, rank) VALUES ('rank', 'bm25(5.0, 10.0, 1.0)')")
        self.meta_set("schema_version", str(SCHEMA_VERSION))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.conn.execute("BEGIN")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    # -- meta ----------------------------------------------------------------

    def meta_get(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def meta_set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def last_indexed(self) -> float | None:
        raw = self.meta_get("last_indexed")
        try:
            return float(raw) if raw else None
        except ValueError:
            return None

    def set_last_indexed(self, ts: float) -> None:
        self.meta_set("last_indexed", repr(ts))

    # -- writing documents ---------------------------------------------------

    def upsert_document(self, entry: FileEntry, parsed: ParsedDocument | None,
                        error: str | None = None, word_count: int = 0) -> int:
        title = (parsed.title if parsed else "") or ""
        row = self.conn.execute(
            """
            INSERT INTO documents (path, root, name, ext, size, mtime, indexed_at, title, word_count, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                root = excluded.root, name = excluded.name, ext = excluded.ext,
                size = excluded.size, mtime = excluded.mtime, indexed_at = excluded.indexed_at,
                title = excluded.title, word_count = excluded.word_count, error = excluded.error
            RETURNING id
            """,
            (
                str(entry.path), str(entry.root), entry.path.name, entry.path.suffix.lower(),
                entry.size, entry.mtime, time.time(), title, word_count, error,
            ),
        ).fetchone()
        doc_id = int(row["id"])
        self.conn.execute("DELETE FROM doc_fts WHERE rowid = ?", (doc_id,))
        self.conn.execute("DELETE FROM doc_bodies WHERE id = ?", (doc_id,))
        if parsed is not None:
            self.conn.execute(
                "INSERT INTO doc_bodies (id, body) VALUES (?, ?)",
                (doc_id, parsed.text),
            )
            title_norm = normalize_text(title)
            name_norm = normalize_text(entry.path.name)
            body_norm = normalize_text(parsed.text)
            self.conn.execute(
                "INSERT INTO doc_fts (rowid, title, name, body) VALUES (?, ?, ?, ?)",
                (doc_id, title_norm, name_norm, body_norm),
            )
        return doc_id

    def delete_documents(self, ids: Iterable[int]) -> int:
        ids = list(ids)
        for chunk in _chunks(ids):
            marks = ",".join("?" * len(chunk))
            self.conn.execute(f"DELETE FROM doc_bodies WHERE id IN ({marks})", chunk)
            self.conn.execute(f"DELETE FROM doc_fts WHERE rowid IN ({marks})", chunk)
            self.conn.execute(f"DELETE FROM documents WHERE id IN ({marks})", chunk)
        return len(ids)

    def delete_root(self, root: str) -> int:
        ids = [r["id"] for r in self.conn.execute("SELECT id FROM documents WHERE root = ?", (root,))]
        with self.transaction():
            return self.delete_documents(ids)

    def clear(self) -> None:
        with self.transaction():
            self.conn.execute("DELETE FROM doc_bodies")
            self.conn.execute("DELETE FROM doc_fts")
            self.conn.execute("DELETE FROM documents")

    def optimize(self) -> None:
        self.conn.execute("INSERT INTO doc_fts(doc_fts) VALUES ('optimize')")

    def vacuum(self) -> None:
        self.conn.execute("VACUUM")

    # -- reading documents ---------------------------------------------------

    def file_signatures(self) -> dict[str, Signature]:
        rows = self.conn.execute("SELECT id, path, mtime, size FROM documents")
        return {r["path"]: Signature(r["id"], r["mtime"], r["size"]) for r in rows}

    def roots(self) -> list[str]:
        return [r["root"] for r in self.conn.execute("SELECT DISTINCT root FROM documents ORDER BY root")]

    def get_document(self, doc_id: int) -> Document | None:
        row = self.conn.execute(f"SELECT {_DOC_COLS} FROM documents d WHERE d.id = ?", (doc_id,)).fetchone()
        return _to_document(row) if row else None

    def get_body(self, doc_id: int) -> str:
        row = self.conn.execute("SELECT body FROM doc_bodies WHERE id = ?", (doc_id,)).fetchone()
        if row and row["body"]:
            return row["body"]
        row = self.conn.execute("SELECT body FROM doc_fts WHERE rowid = ?", (doc_id,)).fetchone()
        return row["body"] if row else ""

    def document_count(self) -> int:
        return self.conn.execute("SELECT count(*) FROM documents WHERE error IS NULL").fetchone()[0]

    # -- searching -----------------------------------------------------------

    @staticmethod
    def _filter_sql(f: SearchFilters, where: list[str], params: list) -> None:
        if f.extensions:
            exts = sorted(f.extensions)
            where.append(f"d.ext IN ({','.join('?' * len(exts))})")
            params.extend(exts)
        if f.root:
            where.append("d.root = ?")
            params.append(f.root)
        if f.modified_after is not None:
            where.append("d.mtime >= ?")
            params.append(f.modified_after)
        if f.min_size is not None:
            where.append("d.size >= ?")
            params.append(f.min_size)
        if f.max_size is not None:
            where.append("d.size <= ?")
            params.append(f.max_size)

    def search(self, match: str, f: SearchFilters,
               exclude_id: int | None = None) -> tuple[list[tuple[Document, float, str, int]], int, dict[str, int]]:
        """Run an FTS5 MATCH query. Returns (rows, total_matching_docs, hits_by_folder).

        Each row carries its per-document hit count, and hits_by_folder maps each
        indexed folder to the number of matches found inside it.
        """
        where = ["doc_fts MATCH ?"]
        params: list = [match]
        self._filter_sql(f, where, params)
        if exclude_id is not None:
            where.append("d.id != ?")
            params.append(exclude_id)
        clause = " AND ".join(where)
        order = _ORDER_BY.get(f.sort, "rank")

        sql = f"""
            SELECT {_DOC_COLS}, rank AS score,
                   snippet(doc_fts, -1, char(1), char(2), ' … ', 22) AS snip,
                   ({_HITS_EXPR}) AS hits
            FROM doc_fts JOIN documents d ON d.id = doc_fts.rowid
            WHERE {clause}
            ORDER BY {order}
            LIMIT ?
        """
        rows = self.conn.execute(sql, params + [f.limit]).fetchall()
        total = len(rows)
        if total >= f.limit:
            total = self.conn.execute(
                f"SELECT count(*) FROM doc_fts JOIN documents d ON d.id = doc_fts.rowid WHERE {clause}",
                params,
            ).fetchone()[0]
        items = [
            (_to_document(r), float(r["score"]), r["snip"] or "", int(r["hits"] or 0))
            for r in rows
        ]
        folders: dict[str, int] = {}
        for doc, _score, _snip, hits in items:
            folders[doc.root] = folders.get(doc.root, 0) + hits
        return items, total, folders

    def browse(self, f: SearchFilters) -> tuple[list[tuple[Document, float, str]], int]:
        """List documents without a query (used when only filters are set)."""
        where = ["d.error IS NULL"]
        params: list = []
        self._filter_sql(f, where, params)
        clause = " AND ".join(where)
        order = _ORDER_BY.get(f.sort, "d.mtime DESC")
        if f.sort == SortOrder.RELEVANCE:
            order = "d.mtime DESC"
        sql = f"""
            SELECT {_DOC_COLS}, 0.0 AS score, substr(coalesce(b.body, ''), 1, 240) AS snip
            FROM documents d LEFT JOIN doc_bodies b ON b.id = d.id
            WHERE {clause}
            ORDER BY {order}
            LIMIT ?
        """
        rows = self.conn.execute(sql, params + [f.limit]).fetchall()
        total = len(rows)
        if total >= f.limit:
            total = self.conn.execute(f"SELECT count(*) FROM documents d WHERE {clause}", params).fetchone()[0]
        return [(_to_document(r), 0.0, r["snip"] or "") for r in rows], total

    # -- vocabulary (fuzzy matching, similarity) -----------------------------

    def terms_with_prefix(self, prefix: str, min_len: int, max_len: int,
                          limit: int = 5000) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            """
            SELECT term, doc FROM doc_terms
            WHERE term >= ? AND term < ? AND length(term) BETWEEN ? AND ?
            LIMIT ?
            """,
            (prefix, prefix + "\uffff", min_len, max_len, limit),
        )
        return [(r["term"], r["doc"]) for r in rows]

    def terms_by_length(self, min_len: int, max_len: int, limit: int = 2000) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            """
            SELECT term, doc FROM doc_terms
            WHERE length(term) BETWEEN ? AND ?
            ORDER BY doc DESC
            LIMIT ?
            """,
            (min_len, max_len, limit),
        )
        return [(r["term"], r["doc"]) for r in rows]

    def term_doc_counts(self, terms: list[str]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for chunk in _chunks(terms):
            marks = ",".join("?" * len(chunk))
            for r in self.conn.execute(f"SELECT term, doc FROM doc_terms WHERE term IN ({marks})", chunk):
                counts[r["term"]] = r["doc"]
        return counts

    # -- stats ---------------------------------------------------------------

    def stats(self) -> IndexStats:
        ok = self.conn.execute(
            "SELECT count(*) AS n, coalesce(sum(size), 0) AS bytes FROM documents WHERE error IS NULL"
        ).fetchone()
        failed = self.conn.execute("SELECT count(*) FROM documents WHERE error IS NOT NULL").fetchone()[0]
        by_ext = {
            r["ext"]: r["n"]
            for r in self.conn.execute(
                "SELECT ext, count(*) AS n FROM documents WHERE error IS NULL GROUP BY ext ORDER BY n DESC"
            )
        }
        db_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                db_bytes += p.stat().st_size
        return IndexStats(
            documents=ok["n"], failed=failed, total_bytes=ok["bytes"], by_ext=by_ext,
            roots=self.roots(), last_indexed=self.last_indexed(), db_bytes=db_bytes,
        )

    def failed_documents(self, limit: int = 200) -> list[Document]:
        rows = self.conn.execute(
            f"SELECT {_DOC_COLS} FROM documents d WHERE d.error IS NOT NULL ORDER BY d.path LIMIT ?", (limit,)
        )
        return [_to_document(r) for r in rows]

    # -- search history ------------------------------------------------------

    def add_history(self, query: str, keep: int = 30) -> None:
        query = query.strip()
        if not query:
            return
        with self.transaction():
            self.conn.execute(
                """
                INSERT INTO search_history (query, last_used, uses) VALUES (?, ?, 1)
                ON CONFLICT(query) DO UPDATE SET last_used = excluded.last_used, uses = uses + 1
                """,
                (query, time.time()),
            )
            self.conn.execute(
                """
                DELETE FROM search_history WHERE id NOT IN (
                    SELECT id FROM search_history ORDER BY last_used DESC LIMIT ?
                )
                """,
                (keep,),
            )

    def recent_searches(self, limit: int = 30) -> list[str]:
        rows = self.conn.execute("SELECT query FROM search_history ORDER BY last_used DESC LIMIT ?", (limit,))
        return [r["query"] for r in rows]

    def clear_history(self) -> None:
        self.conn.execute("DELETE FROM search_history")
