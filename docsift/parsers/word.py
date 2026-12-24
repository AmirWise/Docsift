from __future__ import annotations

from pathlib import Path

from ..models import ParsedDocument
from .office import parse_docx_archive


def parse(path: Path, max_chars: int) -> ParsedDocument:
    return parse_docx_archive(path, max_chars)
