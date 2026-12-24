from __future__ import annotations

import logging
import re
import sqlite3
import time
from pathlib import Path

from .._native import CORE
from ..models import Document, SearchFilters, SearchResponse, SearchResult, SortOrder
from ..storage import Database
from .fuzzy import close_terms, sync_rust_vocab
from .query import (
    build_match, extract_all_directives, has_positive_terms, highlight_patterns,
    highlight_term_specs, parse_query,
)
from .similarity import key_terms

log = logging.getLogger(__name__)


class SearchEngine:
    def __init__(self, db: Database, fuzzy: bool = True) -> None:
        self.db = db
        self.fuzzy = fuzzy
        self._fuzzy_cache: dict[str, list[str]] = {}
        self._vocab_synced = False

    def invalidate(self) -> None:
        """Call after the index changed; cached vocabulary lookups may be stale."""
        self._fuzzy_cache.clear()
        self._vocab_synced = False

    # -- search --------------------------------------------------------------

    def _resolve_folder_directive(self, folder_val: str | None, current_root: str | None) -> str | None:
        if not folder_val:
            return current_root
        roots = self.db.roots()
        if folder_val in roots:
            return folder_val
        low = folder_val.lower()
        for r in roots:
            if Path(r).name.lower() == low or low in r.lower():
                return r
        return folder_val

    def search(self, raw: str, filters: SearchFilters) -> SearchResponse:
        started = time.perf_counter()

        # Support `/regex/` literal syntax automatically if enclosed in slashes
        is_slash_regex = len(raw.strip()) >= 3 and raw.strip().startswith("/") and raw.strip().endswith("/")
        regex_mode = filters.regex_mode or is_slash_regex
        if is_slash_regex and not filters.regex_mode:
            raw = raw.strip()[1:-1]

        if not regex_mode:
            clean_raw, directives = extract_all_directives(raw)
            if any((
                directives.extensions, directives.folder, directives.min_size is not None,
                directives.max_size is not None, directives.modified_after is not None,
                directives.modified_before is not None,
            )):
                merged_exts = (
                    (filters.extensions or set()) | (directives.extensions or set())
                    if (filters.extensions or directives.extensions) else None
                )
                resolved_root = self._resolve_folder_directive(directives.folder, filters.root)
                filters = SearchFilters(
                    extensions=merged_exts,
                    root=resolved_root,
                    modified_after=directives.modified_after or filters.modified_after,
                    modified_before=directives.modified_before or filters.modified_before,
                    min_size=directives.min_size if directives.min_size is not None else filters.min_size,
                    max_size=directives.max_size if directives.max_size is not None else filters.max_size,
                    sort=filters.sort,
                    limit=filters.limit,
                    whole_word=filters.whole_word,
                    case_sensitive=filters.case_sensitive,
                    regex_mode=regex_mode,
                    pinned_only=filters.pinned_only,
                )
                raw = clean_raw

        if regex_mode and raw.strip():
            return self._regex_search(raw.strip(), filters, started)

        terms = parse_query(raw)

        if not has_positive_terms(terms):
            if filters.is_active():
                rows, total = self.db.browse(filters)
                return self._response(raw, "", rows, total, started, case_sensitive=filters.case_sensitive)
            return SearchResponse(raw, "", [], 0, 0.0)

        match = build_match(terms, whole_word=filters.whole_word, persian_expand=True)
        expansions: dict[str, list[str]] = {}
        try:
            rows, total, folders = self.db.search(match, filters)
            if total == 0 and self.fuzzy and not filters.whole_word:
                expansions = self._expansions(terms)
                if expansions:
                    match = build_match(
                        terms, expansions,
                        whole_word=filters.whole_word,
                        persian_expand=True,
                    )
                    rows, total, folders = self.db.search(match, filters)
        except sqlite3.OperationalError as exc:
            log.debug("bad match expression %r: %s", match, exc)
            return SearchResponse(raw, match, [], 0, _ms(started), error="Couldn't understand that query.")

        specs = highlight_term_specs(
            terms, expansions, whole_word=filters.whole_word, case_sensitive=filters.case_sensitive,
        )
        patterns = highlight_patterns(
            terms, expansions, whole_word=filters.whole_word, case_sensitive=filters.case_sensitive,
        )

        # If case_sensitive is requested, post-filter candidates accurately in parallel Rust/Python
        if filters.case_sensitive and rows:
            filtered_rows: list[tuple[Document, float, str, int]] = []
            new_folders: dict[str, int] = {}
            if CORE is not None:
                row_map = {doc.id: (doc, score, snip) for doc, score, snip, _ in rows}
                batch_in = [
                    (doc.id, f"{doc.name}\n{doc.title}\n" + self.db.get_body(doc.id))
                    for doc, _s, _sn, _h in rows
                ]
                for did, hits, new_snip in CORE.batch_count_and_snippet(specs, True, 70, batch_in):
                    doc, score, old_snip = row_map[did]
                    filtered_rows.append((doc, score, new_snip or old_snip, hits))
                    new_folders[doc.root] = new_folders.get(doc.root, 0) + hits
            else:
                compiled = [re.compile(p) for p in patterns if p]
                for doc, score, snip, _hits in rows:
                    combined = f"{doc.name}\n{doc.title}\n" + self.db.get_body(doc.id)
                    hits = sum(len(p.findall(combined)) for p in compiled)
                    if hits > 0:
                        filtered_rows.append((doc, score, snip, hits))
                        new_folders[doc.root] = new_folders.get(doc.root, 0) + hits
            rows = filtered_rows
            total = len(filtered_rows)
            folders = new_folders

        return self._response(
            raw, match, rows, total, started,
            highlight=patterns,
            highlight_terms=specs,
            fuzzy=expansions,
            folders=folders,
            case_sensitive=filters.case_sensitive,
        )

    def _regex_search(self, pattern: str, filters: SearchFilters, started: float) -> SearchResponse:
        flags = 0 if filters.case_sensitive else re.IGNORECASE
        final_pat = rf"\b(?:{pattern})\b" if filters.whole_word else pattern
        try:
            compiled = re.compile(final_pat, flags)
        except re.error as exc:
            return SearchResponse(pattern, final_pat, [], 0, _ms(started), error=f"Invalid regex: {exc}", regex_mode=True)

        results: list[SearchResult] = []
        folders: dict[str, int] = {}
        total_matches = 0

        if CORE is not None:
            docs_iter = list(self.db.iter_filtered_for_scan(filters))
            doc_map = {d.id: d for d, _ in docs_iter}
            supported, rust_hits = CORE.batch_regex_search(
                pattern,
                filters.case_sensitive,
                filters.whole_word,
                0,
                [(d.id, d.name, b) for d, b in docs_iter],
            )
            if supported:
                total_matches = len(rust_hits)
                for did, hits, snip in rust_hits[: filters.limit]:
                    doc = doc_map[did]
                    results.append(SearchResult(doc=doc, score=-float(hits), snippet=snip, hits=hits))
                    folders[doc.root] = folders.get(doc.root, 0) + hits
                if filters.sort in (SortOrder.RELEVANCE, SortOrder.HITS):
                    results.sort(key=lambda r: r.hits, reverse=True)
                return SearchResponse(
                    query=pattern,
                    match_expr=final_pat,
                    results=results,
                    total=total_matches,
                    elapsed_ms=_ms(started),
                    highlight=[final_pat],
                    highlight_terms=[],
                    total_hits=sum(r.hits for r in results),
                    folder_hits=folders,
                    case_sensitive=filters.case_sensitive,
                    regex_mode=True,
                )

        for doc, body in self.db.iter_filtered_for_scan(filters):
            name_hits = len(compiled.findall(doc.name))
            body_matches = list(compiled.finditer(body))
            hits = name_hits + len(body_matches)
            if hits == 0:
                continue
            total_matches += 1
            if len(results) < filters.limit:
                snip = _regex_snippet(body, body_matches)
                results.append(SearchResult(doc=doc, score=-float(hits), snippet=snip, hits=hits))
                folders[doc.root] = folders.get(doc.root, 0) + hits

        if filters.sort in (SortOrder.RELEVANCE, SortOrder.HITS):
            results.sort(key=lambda r: r.hits, reverse=True)

        return SearchResponse(
            query=pattern,
            match_expr=final_pat,
            results=results,
            total=total_matches,
            elapsed_ms=_ms(started),
            highlight=[final_pat],
            highlight_terms=[],
            total_hits=sum(r.hits for r in results),
            folder_hits=folders,
            case_sensitive=filters.case_sensitive,
            regex_mode=True,
        )

    def related(self, doc_id: int, limit: int = 25) -> SearchResponse:
        started = time.perf_counter()
        doc = self.db.get_document(doc_id)
        body = self.db.get_body(doc_id)
        label = doc.name if doc else str(doc_id)
        if not body:
            return SearchResponse(label, "", [], 0, _ms(started))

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
            highlight_terms=[(t, False, False) for t in terms],
            folders=folders,
        )

    def preview(self, doc_id: int) -> tuple[Document | None, str]:
        return self.db.get_document(doc_id), self.db.get_body(doc_id)

    # -- helpers -------------------------------------------------------------

    def _expansions(self, terms) -> dict[str, list[str]]:
        if CORE is not None and not self._vocab_synced:
            sync_rust_vocab(self.db)
            self._vocab_synced = True

        found: dict[str, list[str]] = {}
        for term in terms:
            if term.negated or term.is_or or not term.single_word or len(term.text) < 4:
                continue
            if term.text not in self._fuzzy_cache:
                self._fuzzy_cache[term.text] = close_terms(
                    self.db, term.text, vocab_synced=self._vocab_synced,
                )
            alts = self._fuzzy_cache[term.text]
            if alts:
                found[term.text] = alts
        return found

    @staticmethod
    def _response(query, match, rows, total, started, highlight=None, highlight_terms=None,
                  fuzzy=None, folders: dict[str, int] | None = None,
                  case_sensitive: bool = False) -> SearchResponse:
        results = [
            SearchResult(doc=d, score=score, snippet=snip, hits=hits if len(rest) else 0)
            for d, score, snip, *rest in rows
            for hits in [rest[0] if rest else 0]
        ]
        return SearchResponse(
            query=query, match_expr=match, results=results, total=total,
            elapsed_ms=_ms(started), highlight=highlight or [],
            highlight_terms=highlight_terms or [],
            fuzzy_terms=fuzzy or {},
            total_hits=sum(r.hits for r in results), folder_hits=folders or {},
            case_sensitive=case_sensitive,
        )


def _regex_snippet(body: str, matches: list[re.Match], radius: int = 70) -> str:
    if not body:
        return ""
    if not matches:
        return body[:200]
    first = matches[0]
    start = max(0, first.start() - radius)
    end = min(len(body), first.end() + radius * 2)
    out = ["… "] if start > 0 else []
    cursor = start
    for m in matches:
        if m.end() <= start:
            continue
        if m.start() >= end:
            break
        s, e = max(start, m.start()), min(end, m.end())
        out.append(body[cursor:s])
        out.append("\x01" + body[s:e] + "\x02")
        cursor = e
    out.append(body[cursor:end])
    if end < len(body):
        out.append(" …")
    return "".join(out)


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0
