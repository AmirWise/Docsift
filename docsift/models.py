"""Plain data types shared between the storage, indexing, search and UI layers."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class SortOrder(str, Enum):
    RELEVANCE = "relevance"
    MODIFIED = "modified"
    NAME = "name"
    SIZE = "size"


@dataclass(slots=True)
class FileEntry:
    """A file found by the scanner, before it has been parsed."""

    path: Path
    root: Path
    size: int
    mtime: float


@dataclass(slots=True)
class ParsedDocument:
    text: str
    title: str = ""


@dataclass(slots=True)
class Document:
    id: int
    path: str
    root: str
    name: str
    ext: str
    size: int
    mtime: float
    indexed_at: float
    title: str = ""
    word_count: int = 0
    error: str | None = None

    @property
    def type_label(self) -> str:
        return self.ext.lstrip(".").upper()


@dataclass(slots=True)
class SearchFilters:
    extensions: set[str] | None = None  # None means "any"
    root: str | None = None
    modified_after: float | None = None
    min_size: int | None = None
    max_size: int | None = None
    sort: SortOrder = SortOrder.RELEVANCE
    limit: int = 200

    def is_active(self) -> bool:
        return any(
            v is not None
            for v in (self.extensions, self.root, self.modified_after, self.min_size, self.max_size)
        )


@dataclass(slots=True)
class SearchResult:
    doc: Document
    score: float
    snippet: str  # matches are wrapped in \x01 ... \x02 markers
    hits: int = 0  # query matches inside this document (title + body)


@dataclass(slots=True)
class SearchResponse:
    query: str
    match_expr: str
    results: list[SearchResult]
    total: int
    elapsed_ms: float
    highlight: list[str] = field(default_factory=list)  # regex sources for the preview
    fuzzy_terms: dict[str, list[str]] = field(default_factory=dict)
    total_hits: int = 0  # query matches across the returned documents
    folder_hits: dict[str, int] = field(default_factory=dict)  # matches per indexed folder
    error: str | None = None


@dataclass(slots=True)
class IndexProgress:
    phase: str  # scanning | indexing | removing | optimizing | done
    done: int = 0
    total: int = 0
    current: str = ""


@dataclass(slots=True)
class IndexRunSummary:
    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    failed: int = 0
    elapsed: float = 0.0
    cancelled: bool = False

    @property
    def changed(self) -> int:
        return self.added + self.updated + self.removed


@dataclass(slots=True)
class IndexStats:
    documents: int
    failed: int
    total_bytes: int
    by_ext: dict[str, int]
    roots: list[str]
    last_indexed: float | None
    db_bytes: int
