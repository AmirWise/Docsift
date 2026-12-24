from __future__ import annotations

from pathlib import Path

from .._native import CORE
from ..models import ParsedDocument
from ..utils import clean_text, content_hash, word_count
from .base import guess_title, read_text


def parse(path: Path, max_chars: int) -> ParsedDocument:
    if CORE is not None:
        from .base import ParseError
        ok, title, text, chash, wc = CORE.parse_text_file(str(path), max_chars)
        if not ok:
            raise ParseError(text)
        return ParsedDocument(text=text, title=title, content_hash=chash, word_count=wc)
    raw = read_text(path, max_chars * 4)
    text = clean_text(raw)[:max_chars]
    return ParsedDocument(
        text=text,
        title=guess_title(text),
        content_hash=content_hash(raw.encode("utf-8", errors="ignore")),
        word_count=word_count(text),
    )
