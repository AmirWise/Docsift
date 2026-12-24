"""Extract text from Office (DOCX, PPTX, XLSX), OpenDocument (ODT), and EPUB archives via Rust `docsift_core`."""
from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path

from .._native import CORE
from ..models import ParsedDocument
from ..utils import clean_text, content_hash, word_count
from .base import ParseError, guess_title


def _core_props_title(zf: zipfile.ZipFile) -> str:
    for prop_name in ("docProps/core.xml", "meta.xml"):
        try:
            raw = zf.read(prop_name)
        except KeyError:
            continue
        m = re.search(rb"<[^>]*:title[^>]*>(.*?)</[^>]*:title>", raw, re.DOTALL)
        if m:
            val = html.unescape(m.group(1).decode("utf-8", errors="replace")).strip()
            if val:
                return val
    return ""


def parse_docx_archive(path: Path, max_chars: int) -> ParsedDocument:
    try:
        chash = content_hash(path.read_bytes())
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "word/document.xml" not in names:
                raise ParseError("missing word/document.xml")

            title = _core_props_title(zf)
            parts: list[str] = []
            collected = 0
            targets = ["word/document.xml"] + sorted(
                n for n in names
                if (n.startswith("word/header") or n.startswith("word/footer")
                    or n in ("word/footnotes.xml", "word/endnotes.xml"))
                and n.endswith(".xml")
            )
            for entry in targets:
                if collected >= max_chars:
                    break
                part_title, part_text = CORE.extract_markup(zf.read(entry), 0, max_chars - collected)
                if not title and part_title:
                    title = part_title
                if part_text:
                    parts.append(part_text)
                    collected += len(part_text)

            text = clean_text("\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("document contains no text")
            return ParsedDocument(text=text, title=title or guess_title(text), content_hash=chash, word_count=word_count(text))
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt docx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"docx extraction failed: {exc}") from exc


def parse_pptx(path: Path, max_chars: int) -> ParsedDocument:
    try:
        chash = content_hash(path.read_bytes())
        with zipfile.ZipFile(path, "r") as zf:
            names = zf.namelist()
            slide_entries = sorted(
                [name for name in names if name.startswith("ppt/slides/slide") and name.endswith(".xml")],
                key=lambda x: int(re.search(r"\d+", x).group(0)) if re.search(r"\d+", x) else 0,
            )
            if not slide_entries:
                raise ParseError("presentation has no slides")

            note_entries = sorted(
                [name for name in names if name.startswith("ppt/notesSlides/notesSlide") and name.endswith(".xml")],
                key=lambda x: int(re.search(r"\d+", x).group(0)) if re.search(r"\d+", x) else 0,
            )
            parts: list[str] = []
            title = _core_props_title(zf)
            total_len = 0
            for entry in slide_entries + note_entries:
                if total_len >= max_chars:
                    break
                slide_title, slide_text = CORE.extract_markup(zf.read(entry), 1, max_chars - total_len)
                if not title and slide_title:
                    title = slide_title
                if slide_text:
                    parts.append(slide_text)
                    total_len += len(slide_text)

            text = clean_text("\n\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("presentation contains no extractable text")
            return ParsedDocument(text=text, title=title or path.stem, content_hash=chash, word_count=word_count(text))
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt pptx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"pptx extraction failed: {exc}") from exc


def parse_xlsx(path: Path, max_chars: int) -> ParsedDocument:
    try:
        chash = content_hash(path.read_bytes())
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            parts: list[str] = []
            total_len = 0
            if "xl/sharedStrings.xml" in names:
                _, ss_text = CORE.extract_markup(zf.read("xl/sharedStrings.xml"), 1, max_chars)
                if ss_text:
                    parts.append(ss_text)
                    total_len += len(ss_text)

            sheet_entries = sorted(
                [n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")],
                key=lambda x: int(re.search(r"\d+", x).group(0)) if re.search(r"\d+", x) else 0,
            )
            for sheet in sheet_entries:
                if total_len >= max_chars:
                    break
                _, sheet_text = CORE.extract_markup(zf.read(sheet), 2, max_chars - total_len)
                if sheet_text:
                    parts.append(sheet_text)
                    total_len += len(sheet_text)

            text = clean_text("  ".join(parts))[:max_chars]
            if not text:
                raise ParseError("spreadsheet contains no extractable text")
            return ParsedDocument(text=text, title=path.stem, content_hash=chash, word_count=word_count(text))
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt xlsx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"xlsx extraction failed: {exc}") from exc


def parse_odt(path: Path, max_chars: int) -> ParsedDocument:
    try:
        chash = content_hash(path.read_bytes())
        with zipfile.ZipFile(path, "r") as zf:
            if "content.xml" not in zf.namelist():
                raise ParseError("missing content.xml in odt archive")
            title = _core_props_title(zf)
            c_title, text = CORE.extract_markup(zf.read("content.xml"), 3, max_chars)
            if not title:
                title = c_title
            if not text:
                raise ParseError("document contains no text")
            return ParsedDocument(text=text, title=title or guess_title(text), content_hash=chash, word_count=word_count(text))
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt odt file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"odt extraction failed: {exc}") from exc


def parse_epub(path: Path, max_chars: int) -> ParsedDocument:
    try:
        chash = content_hash(path.read_bytes())
        with zipfile.ZipFile(path, "r") as zf:
            html_entries = [
                n for n in zf.namelist()
                if n.endswith((".html", ".xhtml", ".htm")) and not n.startswith("META-INF/")
            ]
            if not html_entries:
                raise ParseError("no content documents found in epub")

            parts: list[str] = []
            title = ""
            total_len = 0
            for entry in sorted(html_entries):
                if total_len >= max_chars:
                    break
                e_title, clean_para = CORE.extract_markup(zf.read(entry), 4, max_chars - total_len)
                if not title and e_title:
                    title = e_title
                if clean_para:
                    parts.append(clean_para)
                    total_len += len(clean_para)

            text = clean_text("\n\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("epub contains no readable text")
            return ParsedDocument(text=text, title=title or path.stem, content_hash=chash, word_count=word_count(text))
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt epub file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"epub extraction failed: {exc}") from exc
