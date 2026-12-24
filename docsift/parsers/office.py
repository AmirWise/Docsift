"""Extract text from Office (DOCX, PPTX, XLSX), OpenDocument (ODT), and EPUB archives.

Uses Python's C-backed zipfile + Rust's native streaming XML/HTML parser (`CORE.extract_markup`)
for high speed and zero heavy XML/python-docx dependencies.
"""
from __future__ import annotations

import html
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .._native import CORE
from ..models import ParsedDocument
from ..utils import clean_text, content_hash, word_count
from .base import ParseError, guess_title

_XML_TAG_RE = re.compile(r"<[^>]+>")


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
    """Fast DOCX extraction (body, tables, headers, footers, footnotes) without python-docx."""
    try:
        raw_bytes = path.read_bytes()
        chash = content_hash(raw_bytes)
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
                xml_bytes = zf.read(entry)
                if CORE is not None:
                    part_title, part_text = CORE.extract_markup(xml_bytes, 0, max_chars - collected)
                else:
                    part_title, part_text = _fallback_docx_xml(xml_bytes, max_chars - collected)
                if not title and part_title:
                    title = part_title
                if part_text:
                    parts.append(part_text)
                    collected += len(part_text)

            text = clean_text("\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("document contains no text")
            return ParsedDocument(
                text=text,
                title=title or guess_title(text),
                content_hash=chash,
                word_count=word_count(text),
            )
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt docx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"docx extraction failed: {exc}") from exc


def _fallback_docx_xml(xml_bytes: bytes, max_chars: int) -> tuple[str, str]:
    root = ET.fromstring(xml_bytes)
    parts: list[str] = []
    title = ""
    total = 0
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for p in root.iter(f"{w_ns}p"):
        texts = [t.text for t in p.iter(f"{w_ns}t") if t.text]
        line = "".join(texts).strip()
        if line:
            parts.append(line)
            total += len(line)
            if total >= max_chars:
                break
    return title, clean_text("\n".join(parts))[:max_chars]


def parse_pptx(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text from PowerPoint presentations (slides + speaker notes)."""
    try:
        raw_bytes = path.read_bytes()
        chash = content_hash(raw_bytes)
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
                raw_xml = zf.read(entry)
                if CORE is not None:
                    slide_title, slide_text = CORE.extract_markup(raw_xml, 1, max_chars - total_len)
                    if not title and slide_title:
                        title = slide_title
                    if slide_text:
                        parts.append(slide_text)
                        total_len += len(slide_text)
                else:
                    try:
                        root = ET.fromstring(raw_xml)
                        slide_texts = [
                            elem.text.strip()
                            for elem in root.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}t")
                            if elem.text and elem.text.strip()
                        ]
                        if slide_texts:
                            if not title:
                                title = slide_texts[0]
                            parts.append(" ".join(slide_texts))
                            total_len += sum(len(t) for t in slide_texts)
                    except ET.ParseError:
                        continue

            text = clean_text("\n\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("presentation contains no extractable text")
            return ParsedDocument(
                text=text,
                title=title or path.stem,
                content_hash=chash,
                word_count=word_count(text),
            )
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt pptx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"pptx extraction failed: {exc}") from exc


def parse_xlsx(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text and strings from Excel spreadsheets across all sheets."""
    try:
        raw_bytes = path.read_bytes()
        chash = content_hash(raw_bytes)
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            parts: list[str] = []
            total_len = 0

            if "xl/sharedStrings.xml" in names:
                xml_bytes = zf.read("xl/sharedStrings.xml")
                if CORE is not None:
                    _, ss_text = CORE.extract_markup(xml_bytes, 1, max_chars)
                    if ss_text:
                        parts.append(ss_text)
                        total_len += len(ss_text)
                else:
                    try:
                        root = ET.fromstring(xml_bytes)
                        for elem in root.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"):
                            if elem.text and elem.text.strip():
                                parts.append(elem.text.strip())
                                total_len += len(elem.text)
                                if total_len >= max_chars:
                                    break
                    except ET.ParseError:
                        pass

            sheet_entries = sorted(
                [n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")],
                key=lambda x: int(re.search(r"\d+", x).group(0)) if re.search(r"\d+", x) else 0,
            )
            for sheet in sheet_entries:
                if total_len >= max_chars:
                    break
                xml_bytes = zf.read(sheet)
                if CORE is not None:
                    _, sheet_text = CORE.extract_markup(xml_bytes, 2, max_chars - total_len)
                    if sheet_text:
                        parts.append(sheet_text)
                        total_len += len(sheet_text)
                else:
                    try:
                        root = ET.fromstring(xml_bytes)
                        for cell in root.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v"):
                            if cell.text and cell.text.strip() and not cell.text.replace(".", "").isdigit():
                                parts.append(cell.text.strip())
                                total_len += len(cell.text)
                                if total_len >= max_chars:
                                    break
                    except ET.ParseError:
                        continue

            text = clean_text("  ".join(parts))[:max_chars]
            if not text:
                raise ParseError("spreadsheet contains no extractable text")
            return ParsedDocument(
                text=text,
                title=path.stem,
                content_hash=chash,
                word_count=word_count(text),
            )
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt xlsx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"xlsx extraction failed: {exc}") from exc


def parse_odt(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text from OpenDocument Text (.odt)."""
    try:
        raw_bytes = path.read_bytes()
        chash = content_hash(raw_bytes)
        with zipfile.ZipFile(path, "r") as zf:
            if "content.xml" not in zf.namelist():
                raise ParseError("missing content.xml in odt archive")
            title = _core_props_title(zf)
            xml_bytes = zf.read("content.xml")
            if CORE is not None:
                c_title, text = CORE.extract_markup(xml_bytes, 3, max_chars)
                if not title:
                    title = c_title
            else:
                root = ET.fromstring(xml_bytes)
                parts: list[str] = []
                for elem in root.iter():
                    tag = elem.tag
                    if tag.endswith("}h") or tag.endswith("}p"):
                        para_text = "".join(elem.itertext()).strip()
                        if para_text:
                            if not title and tag.endswith("}h"):
                                title = para_text
                            parts.append(para_text)
                            if sum(len(p) for p in parts) >= max_chars:
                                break
                text = clean_text("\n\n".join(parts))[:max_chars]

            if not text:
                raise ParseError("document contains no text")
            return ParsedDocument(
                text=text,
                title=title or guess_title(text),
                content_hash=chash,
                word_count=word_count(text),
            )
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt odt file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"odt extraction failed: {exc}") from exc


def parse_epub(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text from EPUB ebooks."""
    try:
        raw_bytes = path.read_bytes()
        chash = content_hash(raw_bytes)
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
                raw_bytes_entry = zf.read(entry)
                if CORE is not None:
                    e_title, clean_para = CORE.extract_markup(raw_bytes_entry, 4, max_chars - total_len)
                    if not title and e_title:
                        title = e_title
                    if clean_para:
                        parts.append(clean_para)
                        total_len += len(clean_para)
                else:
                    raw = raw_bytes_entry.decode("utf-8", errors="replace")
                    if not title:
                        m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
                        if m:
                            title = html.unescape(m.group(1)).strip()
                    cleaned = _XML_TAG_RE.sub(" ", raw)
                    clean_para = clean_text(html.unescape(cleaned))
                    if clean_para:
                        parts.append(clean_para)
                        total_len += len(clean_para)

            text = clean_text("\n\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("epub contains no readable text")
            return ParsedDocument(
                text=text,
                title=title or path.stem,
                content_hash=chash,
                word_count=word_count(text),
            )
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt epub file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"epub extraction failed: {exc}") from exc
