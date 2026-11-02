"""Extract text from code, data, markup, script, and configuration files."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from ..models import ParsedDocument
from ..utils import clean_text
from .base import guess_title, read_text

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def parse(path: Path, max_chars: int) -> ParsedDocument:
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
            # If json dictionary, extract root keys or title field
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
    return ParsedDocument(text=text, title=title or path.stem)
