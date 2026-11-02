"""Typo tolerance without an extra index: look up near-neighbours of a word
in the FTS5 vocabulary table and OR them into the query.

Only runs when the exact query comes back empty, so the common path stays
as fast as plain FTS.
"""
from __future__ import annotations

from ..storage import Database


def edit_distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, bailing out early once it exceeds `limit`."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        best = i
        for j, cb in enumerate(b, 1):
            cost = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb))
            current.append(cost)
            if cost < best:
                best = cost
        if best > limit:
            return limit + 1
        previous = current
    return previous[-1]


def close_terms(db: Database, word: str, limit: int = 3) -> list[str]:
    if len(word) < 3:
        return []
    max_dist = 1 if len(word) <= 5 else 2
    candidates = db.terms_with_prefix(word[0], len(word) - max_dist, len(word) + max_dist)
    scored: list[tuple[int, int, str]] = []
    seen: set[str] = set()

    for term, doc_count in candidates:
        if term == word:
            continue
        dist = edit_distance(word, term, max_dist)
        if dist <= max_dist:
            scored.append((dist, -doc_count, term))
            seen.add(term)

    # Fallback when prefix didn't match (e.g. typo was in the first letter)
    if not scored:
        by_len = db.terms_by_length(max(1, len(word) - max_dist), len(word) + max_dist, limit=1500)
        for term, doc_count in by_len:
            if term == word or term in seen:
                continue
            dist = edit_distance(word, term, max_dist)
            if dist <= max_dist:
                scored.append((dist, -doc_count, term))

    scored.sort()
    return [term for _, _, term in scored[:limit]]
