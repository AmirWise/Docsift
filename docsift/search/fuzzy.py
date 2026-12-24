"""Typo tolerance using Rust Damerau-Levenshtein + Jaro-Winkler over the full vocabulary.

Falls back to bounded Python Levenshtein if the native Rust core is unavailable.
"""
from __future__ import annotations

from .._native import CORE
from ..storage import Database


def edit_distance(a: str, b: str, limit: int) -> int:
    """Optimal String Alignment (Damerau-Levenshtein) distance with early exit."""
    la, lb = len(a), len(b)
    if abs(la - lb) > limit:
        return limit + 1
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev2 = list(range(lb + 1))
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        best = i
        for j, cb in enumerate(b, 1):
            cost = min(prev[j] + 1, current[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, prev2[j - 2] + 1)
            current.append(cost)
            if cost < best:
                best = cost
        if best > limit:
            return limit + 1
        prev2 = prev
        prev = current
    return prev[-1]


def sync_rust_vocab(db: Database) -> int:
    if CORE is None:
        return 0
    vocab = db.all_vocabulary()
    return CORE.set_vocab(vocab)


def close_terms(db: Database, word: str, limit: int = 3, vocab_synced: bool = False) -> list[str]:
    if len(word) < 3:
        return []
    if CORE is not None:
        if not vocab_synced:
            sync_rust_vocab(db)
        return CORE.fuzzy_match(word, vocab=None, limit=limit)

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
