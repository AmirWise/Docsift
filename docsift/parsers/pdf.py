from __future__ import annotations

import logging
from pathlib import Path

from ..models import ParsedDocument
from ..utils import clean_text, content_hash, word_count
from .base import ParseError

log = logging.getLogger(__name__)


def _fold_pdf_ligatures(text: str) -> str:
    """Fold PDF typographic ligatures and presentation forms while preserving formatting."""
    if not text:
        return ""
    # Replace Latin ligatures and strip NULs cleanly
    for lig, rep in (
        ("\ufb00", "ff"), ("\ufb01", "fi"), ("\ufb02", "fl"),
        ("\ufb03", "ffi"), ("\ufb04", "ffl"), ("\ufb05", "st"), ("\ufb06", "st"),
    ):
        if lig in text:
            text = text.replace(lig, rep)
    return text


def parse(path: Path, max_chars: int) -> ParsedDocument:
    # Imported lazily: pypdf is only needed when a PDF shows up.
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ParseError("pypdf is not installed") from exc

    try:
        raw_bytes = path.read_bytes()
        chash = content_hash(raw_bytes)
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

    text = clean_text(_fold_pdf_ligatures("\n\n".join(parts)))[:max_chars]
    if not text:
        raise ParseError("no extractable text (scanned PDF?)")
    if title.lower() in ("untitled", "microsoft word", "") or len(title) > 200:
        title = ""
    return ParsedDocument(
        text=text,
        title=title,
        content_hash=chash,
        word_count=word_count(text),
    )
