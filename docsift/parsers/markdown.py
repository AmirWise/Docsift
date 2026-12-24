"""Markdown is indexed as text with the most common syntax stripped so snippets read cleanly."""
from __future__ import annotations

import re
from pathlib import Path

from .._native import CORE
from ..models import ParsedDocument
from ..utils import clean_text, content_hash, word_count
from .base import ParseError, guess_title, read_text

_FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*\n", re.S)
_FM_TITLE = re.compile(r"^title:\s*[\"']?(.+?)[\"']?\s*$", re.M)
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", re.M)
_HEADING_MARK = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.M)
_FENCE = re.compile(r"^[ \t]*(```|~~~).*$", re.M)
_IMAGE_OR_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_HTML_TAG = re.compile(r"</?[a-zA-Z][^>\n]{0,80}>")
_BLOCKQUOTE = re.compile(r"^[ \t]{0,3}>[ \t]?", re.M)
_LIST_MARK = re.compile(r"^[ \t]*(?:[-*+]|\d+\.)[ \t]+(?:\[[ xX]\][ \t]+)?", re.M)
_EMPHASIS = re.compile(r"(\*{1,3}|_{1,3}|~~|`)(?=\S)(.+?)(?<=\S)\1")
_TABLE_RULE = re.compile(r"^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*$", re.M)


def parse(path: Path, max_chars: int) -> ParsedDocument:
    if CORE is not None:
        ok, title, text, chash, wc = CORE.parse_text_file(str(path), max_chars)
        if not ok:
            raise ParseError(text)
        return ParsedDocument(text=text, title=title, content_hash=chash, word_count=wc)

    raw = read_text(path, max_chars * 4).replace("\r\n", "\n")
    title = ""

    fm = _FRONT_MATTER.match(raw)
    if fm:
        m = _FM_TITLE.search(fm.group(1))
        if m:
            title = m.group(1).strip()
        raw = raw[fm.end():]

    if not title:
        m = _HEADING.search(raw)
        if m:
            title = _EMPHASIS.sub(r"\2", m.group(1)).strip()

    text = _FENCE.sub("", raw)
    text = _IMAGE_OR_LINK.sub(r"\1", text)
    text = _REF_LINK.sub(r"\1", text)
    text = _HTML_TAG.sub(" ", text)
    text = _TABLE_RULE.sub("", text)
    text = _HEADING_MARK.sub("", text)
    text = _BLOCKQUOTE.sub("", text)
    text = _LIST_MARK.sub("", text)
    text = _EMPHASIS.sub(r"\2", text)
    text = text.replace("|", " ")

    text = clean_text(text)[:max_chars]
    return ParsedDocument(
        text=text,
        title=title or guess_title(text),
        content_hash=content_hash(raw.encode("utf-8", errors="ignore")),
        word_count=word_count(text),
    )
