"""Typo tolerance delegated to Rust Damerau-Levenshtein + Jaro-Winkler over the full vocabulary."""
from __future__ import annotations

from .._native import CORE
from ..storage import Database


def sync_rust_vocab(db: Database) -> int:
    return CORE.set_vocab(db.all_vocabulary())


def close_terms(db: Database, word: str, limit: int = 3, vocab_synced: bool = False) -> list[str]:
    if len(word) < 3:
        return []
    if not vocab_synced:
        sync_rust_vocab(db)
    return CORE.fuzzy_match(word, vocab=None, limit=limit)
