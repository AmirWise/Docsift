"""Turn what the user typed into an FTS5 MATCH expression.

Supported syntax:
    word            prefix match  ->  "word"*
    "some phrase"   exact phrase  ->  "some phrase"
    -word           exclude       ->  ... NOT "word"
    a OR b          either
    name:foo        search only filename
    title:bar       search only title
    body:baz        search only document body
    ext:pdf,docx    filter by file extension (extracted as filter)
    folder:name     filter by folder (extracted as filter)
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .normalizer import normalize_text, to_flexible_regex

_TOKEN = re.compile(r'"([^"]*)"|(\S+)')
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_DIRECTIVE = re.compile(r"\b(ext|extension|type|folder|path):(\S+)", re.IGNORECASE)
_FIELD = re.compile(r"^(name|title|body):(.*)$", re.IGNORECASE)


@dataclass(slots=True)
class Term:
    text: str
    phrase: bool = False
    negated: bool = False
    is_or: bool = False
    column: str | None = None

    @property
    def single_word(self) -> bool:
        return not self.phrase and " " not in self.text


def _normalise(raw: str) -> str:
    norm = normalize_text(raw.lower())
    return " ".join(_WORD.findall(norm))


def extract_directives(query: str) -> tuple[str, set[str] | None, str | None]:
    """Extract directives like `ext:pdf` or `folder:work` from query string.

    Returns: (cleaned_query, extensions_set, folder_root)
    """
    exts: set[str] = set()
    folder: str | None = None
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
        last_end = m.end()

    cleaned_parts.append(query[last_end:])
    cleaned_query = " ".join("".join(cleaned_parts).split())
    return cleaned_query, exts or None, folder


def parse_query(raw: str) -> list[Term]:
    terms: list[Term] = []
    for m in _TOKEN.finditer(raw.strip()):
        phrase, bare = m.group(1), m.group(2)
        if phrase is not None:
            text = _normalise(phrase)
            if text:
                terms.append(Term(text, phrase=True))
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
            terms.append(Term(text, negated=negated, column=column))

    while terms and terms[-1].is_or:
        terms.pop()
    return terms


def has_positive_terms(terms: list[Term]) -> bool:
    return any(not t.negated and not t.is_or for t in terms)


def _quote(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _positive_expr(term: Term, expansions: dict[str, list[str]] | None) -> str:
    col = f"{term.column}:" if term.column else ""
    if term.phrase:
        return f"{col}{_quote(term.text)}"
    base = f"{col}{_quote(term.text)}"
    if len(term.text) >= 2:
        base += "*"
    alts = expansions.get(term.text) if expansions else None
    if alts:
        return "(" + " OR ".join([base] + [f"{col}{_quote(a)}" for a in alts]) + ")"
    return base


def build_match(terms: list[Term], expansions: dict[str, list[str]] | None = None) -> str:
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
        positive.append(_positive_expr(term, expansions))
        pending_or = False

    if not positive:
        return ""
    match = " ".join(positive)
    if negative:
        match = f"({match}) NOT " + " NOT ".join(negative)
    return match


def highlight_patterns(terms: list[Term], expansions: dict[str, list[str]] | None = None) -> list[str]:
    """Regex sources the UI uses to highlight hits in the preview pane."""
    patterns: list[str] = []
    for term in terms:
        if term.negated or term.is_or:
            continue
        pattern = to_flexible_regex(term.text, is_phrase=term.phrase)
        if pattern:
            patterns.append(pattern)
        for alt in (expansions or {}).get(term.text, []):
            alt_pattern = to_flexible_regex(alt, is_phrase=False)
            if alt_pattern:
                patterns.append(alt_pattern)
    return patterns
