from __future__ import annotations

from pathlib import Path

from ..models import ParsedDocument
from ..utils import clean_text
from .base import guess_title, read_text


def parse(path: Path, max_chars: int) -> ParsedDocument:
    # UTF-8 can be up to 4 bytes per char; over-read a bit and trim afterwards.
    text = clean_text(read_text(path, max_chars * 4))
    text = text[:max_chars]
    return ParsedDocument(text=text, title=guess_title(text))
