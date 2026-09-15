from __future__ import annotations

import logging
from pathlib import Path

from ..models import ParsedDocument
from ..utils import clean_text
from .base import ParseError

log = logging.getLogger(__name__)


def parse(path: Path, max_chars: int) -> ParsedDocument:
    # Imported lazily: pypdf is slow-ish to import and only needed when a PDF shows up.
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ParseError("pypdf is not installed") from exc

    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:
                raise ParseError("encrypted PDF") from exc

        parts: list[str] = []
        collected = 0
        for page in reader.pages:
            try:
                chunk = page.extract_text() or ""
            except Exception as exc:  # one broken page shouldn't sink the file
                log.debug("page extraction failed in %s: %s", path, exc)
                continue
            if chunk:
                parts.append(chunk)
                collected += len(chunk)
                if collected >= max_chars:
                    break

        title = ""
        try:
            meta = reader.metadata
            if meta and meta.title:
                title = str(meta.title).strip()
        except Exception:
            pass
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"pypdf: {exc.__class__.__name__}: {exc}") from exc

    text = clean_text("\n\n".join(parts))[:max_chars]
    if not text:
        raise ParseError("no extractable text (scanned PDF?)")
    if title.lower() in ("untitled", "microsoft word", "") or len(title) > 200:
        title = ""
    return ParsedDocument(text=text, title=title)
