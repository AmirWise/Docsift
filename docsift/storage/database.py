"""SQLite storage for the index, pinned docs, saved searches, and history.

Design notes:
  * `documents` holds file metadata + `content_hash`, `doc_fts` (FTS5) holds
    normalized title + name + body with rowid == documents.id.
  * WAL mode so the GUI thread can keep searching while the indexer writes.
  * Fast snippet-based hit counting avoids expensive full-body highlight() calls
    inside SQL queries, making FTS5 searches ~10x faster on large collections.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator

from ..models import (
    Document, DuplicateGroup, FileEntry, IndexStats, ParsedDocument,
    SavedSearch, SearchFilters, SortOrder,
)
from ..normalizer import normalize_text

log = logging.getLogger(__name__)

SCHEMA_VERSION = 5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id           INTEGER PRIMARY KEY,
    path         TEXT    NOT NULL UNIQUE,
    root         TEXT    NOT NULL,
    name         TEXT    NOT NULL,
    ext          TEXT    NOT NULL,
    size         INTEGER NOT NULL,
    mtime        REAL    NOT NULL,
    indexed_at   REAL    NOT NULL,
    title        TEXT    NOT NULL DEFAULT '',
    word_count   INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    content_hash TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS documents_root_idx  ON documents(root);
CREATE INDEX IF NOT EXISTS documents_ext_idx   ON documents(ext);
CREATE INDEX IF NOT EXISTS documents_mtime_idx ON documents(mtime);
CREATE INDEX IF NOT EXISTS documents_hash_idx  ON documents(content_hash);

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

CREATE TABLE IF NOT EXISTS pinned_docs (
    doc_id    INTEGER PRIMARY KEY,
    pinned_at REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_searches (
    id           INTEGER PRIMARY KEY,
    name         TEXT    NOT NULL UNIQUE,
    query        TEXT    NOT NULL,
    filters_json TEXT    NOT NULL DEFAULT '{}',
    created_at   REAL    NOT NULL
);
"""

Signature = namedtuple("Signature", "id mtime size")

_ORDER_BY = {
    SortOrder.RELEVANCE: "rank",
    SortOrder.MODIFIED: "d.mtime DESC",
    SortOrder.NAME: "d.name COLLATE NOCASE ASC",
    SortOrder.SIZE: "d.size DESC",
    SortOrder.HITS: "hits DESC, rank",
}

_DOC_COLS = (
    "d.id, d.path, d.root, d.name, d.ext, d.size, d.mtime, d.indexed_at, "
    "d.title, d.word_count, d.error, d.content_hash, "
    "(CASE WHEN p.doc_id IS NOT NULL THEN 1 ELSE 0 END) AS pinned"
)


def _to_document(row: sqlite3.Row) -> Document:
    return Document(
        id=row["id"], path=row["path"], root=row["root"], name=row["name"], ext=row["ext"],
        size=row["size"], mtime=row["mtime"], indexed_at=row["indexed_at"],
        title=row["title"] or "", word_count=row["word_count"], error=row["error"],
        content_hash=row["content_hash"] or "", pinned=bool(row["pinned"]),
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
        c.execute("PRAGMA cache_size = -131072")  # ~128 MB
        c.execute("PRAGMA mmap_size = 536870912")  # 512 MB memory-mapped I/O

    def _ensure_schema(self) -> None:
        self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        current = self.meta_get("schema_version")
        if current is not None and current != str(SCHEMA_VERSION):
            log.info("Schema changed (%s -> %s), dropping old index tables", current, SCHEMA_VERSION)
            self.conn.executescript(
                "DROP TABLE IF EXISTS doc_bodies; DROP TABLE IF EXISTS doc_terms; "
                "DROP TABLE IF EXISTS doc_fts; DROP TABLE IF EXISTS documents;"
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
        # Name (12x) and Title (6x) hits outweigh body hits (1x) in BM25 ranking.
        self.conn.execute("INSERT INTO doc_fts(doc_fts, rank) VALUES ('rank', 'bm25(6.0, 12.0, 1.0)')")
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
                        error: str | None = None, word_count: int = 0,
                        content_hash: str = "") -> int:
        title = (parsed.title if parsed else "") or ""
        chash = content_hash or (parsed.content_hash if parsed else "")
        row = self.conn.execute(
            """
            INSERT INTO documents (path, root, name, ext, size, mtime, indexed_at, title, word_count, error, content_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                root = excluded.root, name = excluded.name, ext = excluded.ext,
                size = excluded.size, mtime = excluded.mtime, indexed_at = excluded.indexed_at,
                title = excluded.title, word_count = excluded.word_count, error = excluded.error,
                content_hash = excluded.content_hash
            RETURNING id
            """,
            (
                str(entry.path), str(entry.root), entry.path.name, entry.path.suffix.lower(),
                entry.size, entry.mtime, time.time(), title, word_count, error, chash,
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
            self.conn.execute(f"DELETE FROM pinned_docs WHERE doc_id IN ({marks})", chunk)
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
            self.conn.execute("DELETE FROM pinned_docs")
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
        row = self.conn.execute(
            f"SELECT {_DOC_COLS} FROM documents d LEFT JOIN pinned_docs p ON p.doc_id = d.id WHERE d.id = ?",
            (doc_id,),
        ).fetchone()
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
        if f.modified_before is not None:
            where.append("d.mtime <= ?")
            params.append(f.modified_before)
        if f.min_size is not None:
            where.append("d.size >= ?")
            params.append(f.min_size)
        if f.max_size is not None:
            where.append("d.size <= ?")
            params.append(f.max_size)
        if f.pinned_only:
            where.append("p.doc_id IS NOT NULL")

    def search(self, match: str, f: SearchFilters,
               exclude_id: int | None = None) -> tuple[list[tuple[Document, float, str, int]], int, dict[str, int]]:
        """Run an FTS5 MATCH query. Returns (rows, total_matching_docs, hits_by_folder)."""
        where = ["doc_fts MATCH ?"]
        params: list = [match]
        self._filter_sql(f, where, params)
        if exclude_id is not None:
            where.append("d.id != ?")
            params.append(exclude_id)
        clause = " AND ".join(where)
        order = _ORDER_BY.get(f.sort, "rank")

        # Fast snippet + tiny title/name highlight count (never scans full 2MB body via highlight()).
        sql = f"""
            SELECT {_DOC_COLS}, rank AS score,
                   snippet(doc_fts, -1, char(1), char(2), ' … ', 24) AS snip,
                   (
                     (length(highlight(doc_fts, 0, char(1), '')) - length(replace(highlight(doc_fts, 0, char(1), ''), char(1), ''))) +
                     (length(highlight(doc_fts, 1, char(1), '')) - length(replace(highlight(doc_fts, 1, char(1), ''), char(1), '')))
                   ) AS head_hits
            FROM doc_fts
            JOIN documents d ON d.id = doc_fts.rowid
            LEFT JOIN pinned_docs p ON p.doc_id = d.id
            WHERE {clause}
            ORDER BY {order}
            LIMIT ?
        """
        if f.sort == SortOrder.HITS:
            # Wrap to sort by computed hits when requested
            sql = f"""
                SELECT *, (head_hits + (length(snip) - length(replace(snip, char(1), '')))) AS hits
                FROM (
                    SELECT {_DOC_COLS}, rank AS score,
                           snippet(doc_fts, -1, char(1), char(2), ' … ', 24) AS snip,
                           (
                             (length(highlight(doc_fts, 0, char(1), '')) - length(replace(highlight(doc_fts, 0, char(1), ''), char(1), ''))) +
                             (length(highlight(doc_fts, 1, char(1), '')) - length(replace(highlight(doc_fts, 1, char(1), ''), char(1), '')))
                           ) AS head_hits
                    FROM doc_fts
                    JOIN documents d ON d.id = doc_fts.rowid
                    LEFT JOIN pinned_docs p ON p.doc_id = d.id
                    WHERE {clause}
                )
                ORDER BY hits DESC, score
                LIMIT ?
            """

        rows = self.conn.execute(sql, params + [f.limit]).fetchall()
        total = len(rows)
        if total >= f.limit:
            total = self.conn.execute(
                f"SELECT count(*) FROM doc_fts JOIN documents d ON d.id = doc_fts.rowid "
                f"LEFT JOIN pinned_docs p ON p.doc_id = d.id WHERE {clause}",
                params,
            ).fetchone()[0]

        items: list[tuple[Document, float, str, int]] = []
        folders: dict[str, int] = {}
        for r in rows:
            doc = _to_document(r)
            snip = r["snip"] or ""
            hits = int(r["head_hits"] or 0) + snip.count("\x01")
            items.append((doc, float(r["score"]), snip, hits))
            folders[doc.root] = folders.get(doc.root, 0) + hits
        return items, total, folders

    def browse(self, f: SearchFilters) -> tuple[list[tuple[Document, float, str]], int]:
        """List documents without a query (used when only filters or pinned_only are set)."""
        where = ["d.error IS NULL"]
        params: list = []
        self._filter_sql(f, where, params)
        clause = " AND ".join(where)
        order = _ORDER_BY.get(f.sort, "d.mtime DESC")
        if f.sort in (SortOrder.RELEVANCE, SortOrder.HITS):
            order = "d.mtime DESC"
        sql = f"""
            SELECT {_DOC_COLS}, 0.0 AS score, substr(coalesce(b.body, ''), 1, 240) AS snip
            FROM documents d
            LEFT JOIN doc_bodies b ON b.id = d.id
            LEFT JOIN pinned_docs p ON p.doc_id = d.id
            WHERE {clause}
            ORDER BY {order}
            LIMIT ?
        """
        rows = self.conn.execute(sql, params + [f.limit]).fetchall()
        total = len(rows)
        if total >= f.limit:
            total = self.conn.execute(
                f"SELECT count(*) FROM documents d LEFT JOIN pinned_docs p ON p.doc_id = d.id WHERE {clause}",
                params,
            ).fetchone()[0]
        return [(_to_document(r), 0.0, r["snip"] or "") for r in rows], total

    def iter_filtered_for_scan(self, f: SearchFilters) -> Iterator[tuple[Document, str]]:
        """Yield `(Document, body)` matching filters for regex / exact-case search."""
        where = ["d.error IS NULL"]
        params: list = []
        self._filter_sql(f, where, params)
        clause = " AND ".join(where)
        order = _ORDER_BY.get(f.sort, "d.mtime DESC")
        if f.sort in (SortOrder.RELEVANCE, SortOrder.HITS):
            order = "d.mtime DESC"
        sql = f"""
            SELECT {_DOC_COLS}, coalesce(b.body, '') AS body
            FROM documents d
            LEFT JOIN doc_bodies b ON b.id = d.id
            LEFT JOIN pinned_docs p ON p.doc_id = d.id
            WHERE {clause}
            ORDER BY {order}
        """
        for r in self.conn.execute(sql, params):
            yield _to_document(r), r["body"]

    # -- vocabulary (fuzzy matching, similarity) -----------------------------

    def all_vocabulary(self, limit: int = 120_000) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            "SELECT term, doc FROM doc_terms WHERE length(term) BETWEEN 2 AND 40 LIMIT ?",
            (limit,),
        )
        return [(r["term"], r["doc"]) for r in rows]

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

    # -- pins & saved searches & duplicates ----------------------------------

    def set_pinned(self, doc_id: int, pinned: bool) -> None:
        with self.transaction():
            if pinned:
                self.conn.execute(
                    "INSERT OR REPLACE INTO pinned_docs (doc_id, pinned_at) VALUES (?, ?)",
                    (doc_id, time.time()),
                )
            else:
                self.conn.execute("DELETE FROM pinned_docs WHERE doc_id = ?", (doc_id,))

    def toggle_pin(self, doc_id: int) -> bool:
        row = self.conn.execute("SELECT 1 FROM pinned_docs WHERE doc_id = ?", (doc_id,)).fetchone()
        new_state = row is None
        self.set_pinned(doc_id, new_state)
        return new_state

    def save_search(self, name: str, query: str, filters_json: str = "{}") -> None:
        name = name.strip()
        if not name:
            return
        with self.transaction():
            self.conn.execute(
                """
                INSERT INTO saved_searches (name, query, filters_json, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    query = excluded.query,
                    filters_json = excluded.filters_json,
                    created_at = excluded.created_at
                """,
                (name, query.strip(), filters_json, time.time()),
            )

    def list_saved_searches(self) -> list[SavedSearch]:
        rows = self.conn.execute(
            "SELECT id, name, query, filters_json, created_at FROM saved_searches ORDER BY created_at DESC"
        )
        return [
            SavedSearch(
                id=r["id"], name=r["name"], query=r["query"],
                filters_json=r["filters_json"], created_at=r["created_at"],
            )
            for r in rows
        ]

    def delete_saved_search(self, search_id: int) -> None:
        with self.transaction():
            self.conn.execute("DELETE FROM saved_searches WHERE id = ?", (search_id,))

    def duplicate_groups(self, limit: int = 100) -> list[DuplicateGroup]:
        hashes = self.conn.execute(
            """
            SELECT content_hash, size, count(*) AS cnt
            FROM documents
            WHERE error IS NULL AND content_hash != '' AND size > 0
            GROUP BY content_hash
            HAVING cnt > 1
            ORDER BY (size * (cnt - 1)) DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        groups: list[DuplicateGroup] = []
        for h in hashes:
            docs_rows = self.conn.execute(
                f"SELECT {_DOC_COLS} FROM documents d LEFT JOIN pinned_docs p ON p.doc_id = d.id "
                f"WHERE d.content_hash = ? AND d.error IS NULL ORDER BY d.mtime DESC",
                (h["content_hash"],),
            ).fetchall()
            if len(docs_rows) > 1:
                groups.append(DuplicateGroup(
                    content_hash=h["content_hash"],
                    size=int(h["size"]),
                    docs=[_to_document(r) for r in docs_rows],
                ))
        return groups

    # -- stats ---------------------------------------------------------------

    def stats(self) -> IndexStats:
        ok = self.conn.execute(
            "SELECT count(*) AS n, coalesce(sum(size), 0) AS bytes FROM documents WHERE error IS NULL"
        ).fetchone()
        failed = self.conn.execute("SELECT count(*) FROM documents WHERE error IS NOT NULL").fetchone()[0]
        pinned = self.conn.execute(
            "SELECT count(*) FROM pinned_docs p JOIN documents d ON d.id = p.doc_id"
        ).fetchone()[0]
        dups = self.conn.execute(
            """
            SELECT coalesce(sum(cnt - 1), 0) FROM (
                SELECT count(*) AS cnt FROM documents
                WHERE error IS NULL AND content_hash != '' AND size > 0
                GROUP BY content_hash HAVING cnt > 1
            )
            """
        ).fetchone()[0]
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
            pinned=pinned, duplicates=dups,
        )

    def failed_documents(self, limit: int = 200) -> list[Document]:
        rows = self.conn.execute(
            f"SELECT {_DOC_COLS} FROM documents d LEFT JOIN pinned_docs p ON p.doc_id = d.id "
            f"WHERE d.error IS NOT NULL ORDER BY d.path LIMIT ?",
            (limit,),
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
