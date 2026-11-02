from __future__ import annotations

import logging
import re
import sqlite3
import time

from ..models import Document, SearchFilters, SearchResponse, SearchResult, SortOrder
from ..storage import Database
from .fuzzy import close_terms
from .query import build_match, extract_directives, has_positive_terms, highlight_patterns, parse_query
from .similarity import key_terms

log = logging.getLogger(__name__)


class SearchEngine:
    def __init__(self, db: Database, fuzzy: bool = True) -> None:
        self.db = db
        self.fuzzy = fuzzy
        self._fuzzy_cache: dict[str, list[str]] = {}

    def invalidate(self) -> None:
        """Call after the index changed; cached vocabulary lookups may be stale."""
        self._fuzzy_cache.clear()

    # -- search --------------------------------------------------------------

    def search(self, raw: str, filters: SearchFilters) -> SearchResponse:
        started = time.perf_counter()
        clean_raw, extra_exts, extra_folder = extract_directives(raw)
        if extra_exts or extra_folder:
            merged_exts = (filters.extensions or set()) | (extra_exts or set()) if (filters.extensions or extra_exts) else None
            filters = SearchFilters(
                extensions=merged_exts,
                root=extra_folder or filters.root,
                modified_after=filters.modified_after,
                min_size=filters.min_size,
                max_size=filters.max_size,
                sort=filters.sort,
                limit=filters.limit,
            )
            raw = clean_raw

        terms = parse_query(raw)

        if not has_positive_terms(terms):
            if filters.is_active():
                rows, total = self.db.browse(filters)
                return self._response(raw, "", rows, total, started)
            return SearchResponse(raw, "", [], 0, 0.0)

        match = build_match(terms)
        expansions: dict[str, list[str]] = {}
        try:
            rows, total, folders = self.db.search(match, filters)
            if total == 0 and self.fuzzy:
                expansions = self._expansions(terms)
                if expansions:
                    match = build_match(terms, expansions)
                    rows, total, folders = self.db.search(match, filters)
        except sqlite3.OperationalError as exc:
            log.debug("bad match expression %r: %s", match, exc)
            return SearchResponse(raw, match, [], 0, _ms(started), error="Couldn't understand that query.")

        return self._response(
            raw, match, rows, total, started,
            highlight=highlight_patterns(terms, expansions), fuzzy=expansions,
            folders=folders,
        )

    def related(self, doc_id: int, limit: int = 25) -> SearchResponse:
        started = time.perf_counter()
        doc = self.db.get_document(doc_id)
        body = self.db.get_body(doc_id)
        label = doc.name if doc else str(doc_id)
        if not body:
            return SearchResponse(label, "", [], 0, _ms(started))

        # Title words are usually a strong signal; give them a head start.
        sample = ((doc.title + "\n") * 3 if doc and doc.title else "") + body[:200_000]
        terms = key_terms(sample, self.db)
        if not terms:
            return SearchResponse(label, "", [], 0, _ms(started))

        match = " OR ".join(f'"{t}"' for t in terms)
        filters = SearchFilters(sort=SortOrder.RELEVANCE, limit=limit)
        rows, total, folders = self.db.search(match, filters, exclude_id=doc_id)
        return self._response(
            label, match, rows, total, started,
            highlight=[r"\b" + re.escape(t) + r"\w*" for t in terms],
            folders=folders,
        )

    def preview(self, doc_id: int) -> tuple[Document | None, str]:
        return self.db.get_document(doc_id), self.db.get_body(doc_id)

    # -- helpers -------------------------------------------------------------

    def _expansions(self, terms) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for term in terms:
            if term.negated or term.is_or or not term.single_word or len(term.text) < 4:
                continue
            if term.text not in self._fuzzy_cache:
                self._fuzzy_cache[term.text] = close_terms(self.db, term.text)
            alts = self._fuzzy_cache[term.text]
            if alts:
                found[term.text] = alts
        return found

    @staticmethod
    def _response(query, match, rows, total, started, highlight=None, fuzzy=None,
                  folders: dict[str, int] | None = None) -> SearchResponse:
        results = [
            SearchResult(doc=d, score=score, snippet=snip, hits=hits if len(rest) else 0)
            for d, score, snip, *rest in rows
            for hits in [rest[0] if rest else 0]
        ]
        return SearchResponse(
            query=query, match_expr=match, results=results, total=total,
            elapsed_ms=_ms(started), highlight=highlight or [], fuzzy_terms=fuzzy or {},
            total_hits=sum(r.hits for r in results), folder_hits=folders or {},
        )


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0
