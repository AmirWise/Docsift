"""Code, config, RTF, HTML, JSON, and CSV extraction delegated to Rust `docsift_core`."""
from __future__ import annotations

from pathlib import Path

from .._native import CORE
from ..models import ParsedDocument
from .base import ParseError


def parse(path: Path, max_chars: int) -> ParsedDocument:
    ok, title, text, chash, wc = CORE.parse_text_file(str(path), max_chars)
    if not ok:
        raise ParseError(text)
    return ParsedDocument(text=text, title=title, content_hash=chash, word_count=wc)
