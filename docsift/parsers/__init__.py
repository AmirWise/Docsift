"""Text extraction. Each parser module exposes `parse(path, max_chars) -> ParsedDocument`."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..models import ParsedDocument
from .base import ParseError
from . import markdown, pdf, plaintext, word

ParseFunc = Callable[[Path, int], ParsedDocument]


@dataclass(frozen=True)
class FileType:
    label: str
    extensions: tuple[str, ...]


FILE_TYPES: tuple[FileType, ...] = (
    FileType("Text", (".txt", ".text")),
    FileType("Markdown", (".md", ".markdown")),
    FileType("PDF", (".pdf",)),
    FileType("Word", (".docx",)),
)

_REGISTRY: dict[str, ParseFunc] = {
    ".txt": plaintext.parse,
    ".text": plaintext.parse,
    ".md": markdown.parse,
    ".markdown": markdown.parse,
    ".pdf": pdf.parse,
    ".docx": word.parse,
}


def supported_extensions() -> frozenset[str]:
    return frozenset(_REGISTRY)


def parser_for(ext: str) -> ParseFunc | None:
    return _REGISTRY.get(ext.lower())


def parse_file(path: Path, max_chars: int) -> ParsedDocument:
    func = parser_for(path.suffix)
    if func is None:
        raise ParseError(f"unsupported file type: {path.suffix}")
    return func(path, max_chars)


__all__ = [
    "FILE_TYPES", "FileType", "ParseError", "ParseFunc",
    "parse_file", "parser_for", "supported_extensions",
]
