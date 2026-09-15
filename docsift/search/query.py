"""Turn what the user typed into an FTS5 MATCH expression.

Supported syntax (kept deliberately small):

    word            prefix match  ->  "word"*
    "some phrase"   exact phrase  ->  "some phrase"
    -word           exclude       ->  ... NOT "word"
    a OR b          either

Every term is quoted so FTS5 never sees raw punctuation or keywords, and
tokens are split the same way unicode61 does it (letters/digits only), so a
bare `e-mail` becomes the phrase "e mail" and behaves as people expect.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_TOKEN = re.compile(r'"([^"]*)"|(\S+)')
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(slots=True)
class Term:
    text: str
    phrase: bool = False
    negated: bool = False
    is_or: bool = False

    @property
    def single_word(self) -> bool:
        return not self.phrase and " " not in self.text


def _normalise(raw: str) -> str:
    return " ".join(_WORD.findall(raw.lower()))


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
        bare = bare.strip('"')  # unbalanced quote while typing
        text = _normalise(bare)
        if text:
            terms.append(Term(text, negated=negated))

    while terms and terms[-1].is_or:
        terms.pop()
    return terms


def has_positive_terms(terms: list[Term]) -> bool:
    return any(not t.negated and not t.is_or for t in terms)


def _quote(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _positive_expr(term: Term, expansions: dict[str, list[str]] | None) -> str:
    if term.phrase:
        return _quote(term.text)
    base = _quote(term.text)
    if len(term.text) >= 2:
        base += "*"
    alts = expansions.get(term.text) if expansions else None
    if alts:
        return "(" + " OR ".join([base] + [_quote(a) for a in alts]) + ")"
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
            negative.append(_quote(term.text))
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
        words = term.text.split()
        if term.phrase:
            patterns.append(r"\b" + r"\W+".join(re.escape(w) for w in words) + r"\b")
        else:
            body = r"\W+".join(re.escape(w) for w in words)
            patterns.append(r"\b" + body + (r"\w*" if len(term.text) >= 2 else r"\b"))
        for alt in (expansions or {}).get(term.text, []):
            patterns.append(r"\b" + re.escape(alt) + r"\b")
    return patterns
