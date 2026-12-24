"""Extract text from code, data, markup, script, and configuration files."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from .._native import CORE
from ..models import ParsedDocument
from ..utils import clean_text, content_hash, word_count
from .base import ParseError, guess_title, read_text

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def parse(path: Path, max_chars: int) -> ParsedDocument:
    if CORE is not None:
        ok, title, text, chash, wc = CORE.parse_text_file(str(path), max_chars)
        if not ok:
            raise ParseError(text)
        return ParsedDocument(text=text, title=title, content_hash=chash, word_count=wc)

    raw = read_text(path, max_chars * 4)
    suffix = path.suffix.lower()
    title = ""

    if suffix in (".html", ".htm"):
        m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
        if m:
            title = clean_text(html.unescape(m.group(1)))
        cleaned = _HTML_TAG_RE.sub(" ", raw)
        text = clean_text(html.unescape(cleaned))
    elif suffix in (".json",):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                title = str(data.get("title") or data.get("name") or "")
        except Exception:
            pass
        text = clean_text(raw)
    elif suffix in (".csv", ".tsv"):
        title = path.stem
        text = clean_text(raw)
    else:
        title = guess_title(raw) or path.name
        text = clean_text(raw)

    text = text[:max_chars]
    return ParsedDocument(
        text=text,
        title=title or path.stem,
        content_hash=content_hash(raw.encode("utf-8", errors="ignore")),
        word_count=word_count(text),
    )
