"""Turn what the user typed into an FTS5 MATCH expression and extract directives.

Supported syntax:
    word             prefix match  ->  "word"*  (or exact "word" in whole-word mode)
    "some phrase"    exact phrase  ->  "some phrase"
    -word            exclude       ->  ... NOT "word"
    a OR b           either
    NEAR(a b, 5)     proximity within 5 tokens
    name:foo         search only filename
    title:bar        search only title
    body:baz         search only document body
    ext:pdf,docx     filter by file extension
    folder:name      filter by folder
    size:>1mb        minimum file size (supports b, kb, mb, gb)
    size:<500kb      maximum file size
    modified:today   past 24h / week / month / year
    after:2026-01-01 modified on or after YYYY-MM-DD
    before:2026-12-31 modified on or before YYYY-MM-DD
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime

from .normalizer import expand_persian_variants, normalize_text, to_flexible_regex

_TOKEN = re.compile(r'NEAR\(([^)]+)\)|"([^"]*)"|(\S+)', re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_DIRECTIVE = re.compile(
    r"\b(ext|extension|type|folder|path|size|modified|after|before):(\S+)",
    re.IGNORECASE,
)
_FIELD = re.compile(r"^(name|title|body):(.*)$", re.IGNORECASE)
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
    near_dist: int | None = None  # when set, `text` holds space-separated tokens for FTS5 NEAR()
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


def _normalise(raw: str, keep_case: bool = False) -> str:
    norm = normalize_text(raw if keep_case else raw.lower())
    return " ".join(_WORD.findall(norm))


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
    """Extract all search directives (`ext:`, `folder:`, `size:`, `modified:`, `after:`, `before:`)."""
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
    """Backwards-compatible wrapper returning `(cleaned_query, extensions_set, folder_root)`."""
    cleaned, d = extract_all_directives(query)
    return cleaned, d.extensions, d.folder


def parse_query(raw: str) -> list[Term]:
    terms: list[Term] = []
    for m in _TOKEN.finditer(raw.strip()):
        near_body, phrase, bare = m.group(1), m.group(2), m.group(3)
        if near_body is not None:
            # NEAR(word1 word2, 5) or NEAR(word1 word2)
            parts = [p.strip() for p in near_body.split(",", 1)]
            words = _normalise(parts[0])
            dist = 10
            if len(parts) == 2 and parts[1].isdigit():
                dist = max(1, min(100, int(parts[1])))
            if words and " " in words:
                terms.append(Term(words, near_dist=dist))
            elif words:
                terms.append(Term(words))
            continue

        if phrase is not None:
            text = _normalise(phrase)
            if text:
                terms.append(Term(text, phrase=True, raw_text=_normalise(phrase, keep_case=True)))
            continue

        if bare == "OR":
            if terms and not terms[-1].is_or:
                terms.append(Term("", is_or=True))
            continue

        negated = bare.startswith("-") and len(bare) > 1
        if negated:
            bare = bare[1:]

        column: str | None = None
        field_match = _FIELD.match(bare)
        if field_match:
            column = field_match.group(1).lower()
            bare = field_match.group(2)

        bare = bare.strip('"')  # unbalanced quote while typing
        text = _normalise(bare)
        if text:
            terms.append(Term(text, negated=negated, column=column, raw_text=_normalise(bare, keep_case=True)))

    while terms and terms[-1].is_or:
        terms.pop()
    return terms


def has_positive_terms(terms: list[Term]) -> bool:
    return any(not t.negated and not t.is_or for t in terms)


def _quote(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _positive_expr(
    term: Term,
    expansions: dict[str, list[str]] | None,
    whole_word: bool = False,
    persian_expand: bool = False,
) -> str:
    col = f"{term.column}:" if term.column else ""
    if term.near_dist is not None:
        toks = " ".join(_quote(w) for w in term.text.split())
        expr = f"NEAR({toks}, {term.near_dist})"
        return f"{col}{expr}" if col else expr
    if term.phrase:
        return f"{col}{_quote(term.text)}"
    base = f"{col}{_quote(term.text)}"
    if not whole_word and len(term.text) >= 2:
        base += "*"

    extra_exprs: list[str] = []
    if persian_expand and term.single_word:
        for variant in expand_persian_variants(term.text):
            extra_exprs.append(f"{col}{_quote(variant)}")

    alts = expansions.get(term.text) if expansions else None
    if alts:
        for a in alts:
            extra_exprs.append(f"{col}{_quote(a)}")

    if extra_exprs:
        return "(" + " OR ".join([base] + extra_exprs) + ")"
    return base


def build_match(
    terms: list[Term],
    expansions: dict[str, list[str]] | None = None,
    whole_word: bool = False,
    persian_expand: bool = False,
) -> str:
    positive: list[str] = []
    negative: list[str] = []
    pending_or = False

    for term in terms:
        if term.is_or:
            pending_or = True
            continue
        if term.negated:
            col = f"{term.column}:" if term.column else ""
            negative.append(f"{col}{_quote(term.text)}")
            continue
        if positive:
            positive.append("OR" if pending_or else "AND")
        positive.append(_positive_expr(term, expansions, whole_word=whole_word, persian_expand=persian_expand))
        pending_or = False

    if not positive:
        return ""
    match = " ".join(positive)
    if negative:
        match = f"({match}) NOT " + " NOT ".join(negative)
    return match


def highlight_patterns(
    terms: list[Term],
    expansions: dict[str, list[str]] | None = None,
    whole_word: bool = False,
    case_sensitive: bool = False,
) -> list[str]:
    """Regex sources for highlighting hits (used as fallback or for regex mode)."""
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
    """Structured `(text, is_phrase, whole_word)` tuples for fast Rust span matching."""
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
