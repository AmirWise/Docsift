"""Text extraction. Each parser module exposes `parse(path, max_chars) -> ParsedDocument`."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..models import ParsedDocument
from .base import ParseError
from . import code_and_data, markdown, office, pdf, plaintext, word

ParseFunc = Callable[[Path, int], ParsedDocument]


@dataclass(frozen=True)
class FileType:
    label: str
    extensions: tuple[str, ...]


FILE_TYPES: tuple[FileType, ...] = (
    FileType("Text", (".txt", ".text", ".rtf", ".log")),
    FileType("Markdown", (".md", ".markdown")),
    FileType("PDF", (".pdf",)),
    FileType("Word & Docs", (".docx", ".odt", ".epub")),
    FileType("Sheets & Data", (".xlsx", ".csv", ".tsv")),
    FileType("Slides", (".pptx",)),
    FileType("Code & Config", (
        ".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".htm",
        ".css", ".sql", ".sh", ".bat", ".ps1", ".json",
        ".yaml", ".yml", ".toml", ".xml", ".ini", ".cfg", ".env", ".tex",
    )),
)

TEXT_NATIVE_EXTENSIONS: frozenset[str] = frozenset({
    ".txt", ".text", ".rtf", ".log", ".md", ".markdown",
    ".csv", ".tsv", ".py", ".js", ".jsx", ".ts", ".tsx",
    ".html", ".htm", ".css", ".sql", ".sh", ".bat", ".ps1",
    ".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".cfg", ".env", ".tex",
})

_REGISTRY: dict[str, ParseFunc] = {
    ".txt": plaintext.parse,
    ".text": plaintext.parse,
    ".rtf": code_and_data.parse,
    ".log": code_and_data.parse,
    ".md": markdown.parse,
    ".markdown": markdown.parse,
    ".pdf": pdf.parse,
    ".docx": word.parse,
    ".odt": office.parse_odt,
    ".epub": office.parse_epub,
    ".xlsx": office.parse_xlsx,
    ".csv": code_and_data.parse,
    ".tsv": code_and_data.parse,
    ".pptx": office.parse_pptx,
    ".py": code_and_data.parse,
    ".js": code_and_data.parse,
    ".jsx": code_and_data.parse,
    ".ts": code_and_data.parse,
    ".tsx": code_and_data.parse,
    ".html": code_and_data.parse,
    ".htm": code_and_data.parse,
    ".css": code_and_data.parse,
    ".sql": code_and_data.parse,
    ".sh": code_and_data.parse,
    ".bat": code_and_data.parse,
    ".ps1": code_and_data.parse,
    ".json": code_and_data.parse,
    ".yaml": code_and_data.parse,
    ".yml": code_and_data.parse,
    ".toml": code_and_data.parse,
    ".xml": code_and_data.parse,
    ".ini": code_and_data.parse,
    ".cfg": code_and_data.parse,
    ".env": code_and_data.parse,
    ".tex": code_and_data.parse,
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
    "FILE_TYPES", "FileType", "ParseError", "ParseFunc", "TEXT_NATIVE_EXTENSIONS",
    "parse_file", "parser_for", "supported_extensions",
]
