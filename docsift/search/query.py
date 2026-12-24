"""Query parsing and FTS5 MATCH expression building delegated to Rust `docsift_core`."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime

from .._native import CORE
from ..normalizer import expand_persian_variants, to_flexible_regex

_DIRECTIVE = re.compile(
    r"\b(ext|extension|type|folder|path|size|modified|after|before):(\S+)",
    re.IGNORECASE,
)
_SIZE_VAL = re.compile(r"^([<>]=?)(\d+(?:\.\d+)?)(b|kb|mb|gb)?$", re.IGNORECASE)
_UNIT_MULT = {"b": 1, "kb": 1024, "mb": 1024 ** 2, "gb": 1024 ** 3, None: 1}
_MOD_WINDOWS = {"today": 86400, "24h": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}


@dataclass(slots=True)
class Term:
    text: str
    phrase: bool = False
    negated: bool = False
    is_or: bool = False
    column: str | None = None
    near_dist: int | None = None
    raw_text: str = ""

    @property
    def single_word(self) -> bool:
        return not self.phrase and self.near_dist is None and " " not in self.text


@dataclass(slots=True)
class QueryDirectives:
    extensions: set[str] | None = None
    folder: str | None = None
    min_size: int | None = None
    max_size: int | None = None
    modified_after: float | None = None
    modified_before: float | None = None


def _parse_date_ts(val: str, end_of_day: bool = False) -> float | None:
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(val.strip(), fmt)
            if end_of_day:
                dt = dt.replace(hour=23, minute=59, second=59)
            return dt.timestamp()
        except ValueError:
            continue
    return None


def extract_all_directives(query: str) -> tuple[str, QueryDirectives]:
    exts: set[str] = set()
    folder: str | None = None
    min_size: int | None = None
    max_size: int | None = None
    modified_after: float | None = None
    modified_before: float | None = None

    cleaned_parts: list[str] = []
    last_end = 0

    for m in _DIRECTIVE.finditer(query):
        cleaned_parts.append(query[last_end:m.start()])
        key, val = m.group(1).lower(), m.group(2)
        if key in ("ext", "extension", "type"):
            for e in val.split(","):
                e = e.strip().lower()
                if e:
                    exts.add(e if e.startswith(".") else "." + e)
        elif key in ("folder", "path"):
            folder = val.strip()
        elif key == "size":
            sm = _SIZE_VAL.match(val.strip())
            if sm:
                op, num, unit = sm.group(1), float(sm.group(2)), sm.group(3)
                byte_val = int(num * _UNIT_MULT.get(unit.lower() if unit else None, 1))
                if op.startswith(">"):
                    min_size = byte_val
                elif op.startswith("<"):
                    max_size = byte_val
        elif key == "modified":
            secs = _MOD_WINDOWS.get(val.strip().lower())
            if secs:
                modified_after = time.time() - secs
        elif key == "after":
            ts = _parse_date_ts(val, end_of_day=False)
            if ts is not None:
                modified_after = ts
        elif key == "before":
            ts = _parse_date_ts(val, end_of_day=True)
            if ts is not None:
                modified_before = ts
        last_end = m.end()

    cleaned_parts.append(query[last_end:])
    cleaned_query = " ".join("".join(cleaned_parts).split())
    return cleaned_query, QueryDirectives(
        extensions=exts or None,
        folder=folder,
        min_size=min_size,
        max_size=max_size,
        modified_after=modified_after,
        modified_before=modified_before,
    )


def extract_directives(query: str) -> tuple[str, set[str] | None, str | None]:
    cleaned, d = extract_all_directives(query)
    return cleaned, d.extensions, d.folder


def parse_query(raw: str) -> list[Term]:
    return [
        Term(
            text=text,
            raw_text=raw_text,
            phrase=phrase,
            negated=negated,
            is_or=is_or,
            column=col or None,
            near_dist=None if nd < 0 else nd,
        )
        for text, raw_text, phrase, negated, is_or, col, nd in CORE.parse_query(raw)
    ]


def has_positive_terms(terms: list[Term]) -> bool:
    return any(not t.negated and not t.is_or for t in terms)


def build_match(
    terms: list[Term],
    expansions: dict[str, list[str]] | None = None,
    whole_word: bool = False,
    persian_expand: bool = False,
) -> str:
    return CORE.build_match(terms, expansions, whole_word=whole_word, persian_expand=persian_expand)


def highlight_patterns(
    terms: list[Term],
    expansions: dict[str, list[str]] | None = None,
    whole_word: bool = False,
    case_sensitive: bool = False,
) -> list[str]:
    patterns: list[str] = []
    for term in terms:
        if term.negated or term.is_or:
            continue
        t_val = (term.raw_text or term.text) if case_sensitive else term.text
        if term.near_dist is not None:
            for w in t_val.split():
                p = to_flexible_regex(w, is_phrase=False, whole_word=whole_word)
                if p:
                    patterns.append(p)
            continue
        pattern = to_flexible_regex(t_val, is_phrase=term.phrase, whole_word=whole_word)
        if pattern:
            patterns.append(pattern)
        for alt in (expansions or {}).get(term.text, []):
            alt_pattern = to_flexible_regex(alt, is_phrase=False, whole_word=whole_word)
            if alt_pattern:
                patterns.append(alt_pattern)
    return patterns


def highlight_term_specs(
    terms: list[Term],
    expansions: dict[str, list[str]] | None = None,
    whole_word: bool = False,
    case_sensitive: bool = False,
) -> list[tuple[str, bool, bool]]:
    specs: list[tuple[str, bool, bool]] = []
    for term in terms:
        if term.negated or term.is_or:
            continue
        t_val = (term.raw_text or term.text) if case_sensitive else term.text
        if term.near_dist is not None:
            for w in t_val.split():
                specs.append((w, False, whole_word))
            continue
        specs.append((t_val, term.phrase, whole_word))
        if term.single_word:
            for variant in expand_persian_variants(t_val):
                specs.append((variant, True, False))
        for alt in (expansions or {}).get(term.text, []):
            specs.append((alt, False, whole_word))
    return specs
