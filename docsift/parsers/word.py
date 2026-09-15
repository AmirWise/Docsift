from __future__ import annotations

from pathlib import Path

from ..models import ParsedDocument
from ..utils import clean_text
from .base import ParseError, guess_title


def parse(path: Path, max_chars: int) -> ParsedDocument:
    try:
        import docx  # python-docx
    except ImportError as exc:  # pragma: no cover
        raise ParseError("python-docx is not installed") from exc

    try:
        document = docx.Document(str(path))
    except Exception as exc:
        raise ParseError(f"python-docx: {exc.__class__.__name__}: {exc}") from exc

    title = ""
    try:
        title = (document.core_properties.title or "").strip()
    except Exception:
        pass

    parts: list[str] = []
    size = 0
    for para in document.paragraphs:
        text = para.text
        if not text or not text.strip():
            continue
        if not title:
            style = (para.style.name if para.style is not None else "") or ""
            if style.startswith(("Heading", "Title")) and len(text) < 120:
                title = text.strip()
        parts.append(text)
        size += len(text)
        if size >= max_chars:
            break

    if size < max_chars:
        for table in document.tables:
            for row in table.rows:
                cells = []
                for cell in row.cells:
                    value = cell.text.strip()
                    if value and (not cells or cells[-1] != value):  # merged cells repeat
                        cells.append(value)
                if cells:
                    parts.append("  ".join(cells))
                    size += sum(len(c) for c in cells)
            if size >= max_chars:
                break

    text = clean_text("\n".join(parts))[:max_chars]
    if not text:
        raise ParseError("document contains no text")
    return ParsedDocument(text=text, title=title or guess_title(text))
