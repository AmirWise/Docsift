"""Extract text from Office (PPTX, XLSX), OpenDocument (ODT), and EPUB archives using stdlib."""
from __future__ import annotations

import html
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from ..models import ParsedDocument
from ..utils import clean_text
from .base import ParseError, guess_title

_XML_TAG_RE = re.compile(r"<[^>]+>")


def parse_pptx(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text from PowerPoint presentations."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            slide_entries = sorted(
                [name for name in zf.namelist() if name.startswith("ppt/slides/slide") and name.endswith(".xml")],
                key=lambda x: int(re.search(r"\d+", x).group(0)) if re.search(r"\d+", x) else 0,
            )
            if not slide_entries:
                raise ParseError("presentation has no slides")

            parts: list[str] = []
            title = ""
            total_len = 0

            for entry in slide_entries:
                raw_xml = zf.read(entry)
                try:
                    root = ET.fromstring(raw_xml)
                    slide_texts: list[str] = []
                    for elem in root.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}t"):
                        if elem.text and elem.text.strip():
                            slide_texts.append(elem.text.strip())
                    if slide_texts:
                        if not title:
                            title = slide_texts[0]
                        parts.append(" ".join(slide_texts))
                        total_len += sum(len(t) for t in slide_texts)
                        if total_len >= max_chars:
                            break
                except ET.ParseError:
                    continue

            text = clean_text("\n\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("presentation contains no extractable text")
            return ParsedDocument(text=text, title=title or path.stem)
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt pptx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"pptx extraction failed: {exc}") from exc


def parse_xlsx(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text and strings from Excel spreadsheets."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            parts: list[str] = []
            total_len = 0

            # 1. Read shared strings table (where most text lives)
            if "xl/sharedStrings.xml" in names:
                try:
                    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for elem in root.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"):
                        if elem.text and elem.text.strip():
                            parts.append(elem.text.strip())
                            total_len += len(elem.text)
                            if total_len >= max_chars:
                                break
                except ET.ParseError:
                    pass

            # 2. Read cell values from first few worksheets if needed
            sheet_entries = sorted([n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")])
            for sheet in sheet_entries[:5]:
                if total_len >= max_chars:
                    break
                try:
                    root = ET.fromstring(zf.read(sheet))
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
            return ParsedDocument(text=text, title=path.stem)
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt xlsx file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"xlsx extraction failed: {exc}") from exc


def parse_odt(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text from OpenDocument Text (.odt)."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "content.xml" not in zf.namelist():
                raise ParseError("missing content.xml in odt archive")
            root = ET.fromstring(zf.read("content.xml"))
            parts: list[str] = []
            title = ""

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
            return ParsedDocument(text=text, title=title or guess_title(text))
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt odt file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"odt extraction failed: {exc}") from exc


def parse_epub(path: Path, max_chars: int) -> ParsedDocument:
    """Extract text from EPUB ebooks."""
    try:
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
                try:
                    raw = zf.read(entry).decode("utf-8", errors="replace")
                    # Try to extract title
                    if not title:
                        m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
                        if m:
                            title = html.unescape(m.group(1)).strip()

                    cleaned = _XML_TAG_RE.sub(" ", raw)
                    cleaned = html.unescape(cleaned)
                    clean_para = clean_text(cleaned)
                    if clean_para:
                        parts.append(clean_para)
                        total_len += len(clean_para)
                        if total_len >= max_chars:
                            break
                except Exception:
                    continue

            text = clean_text("\n\n".join(parts))[:max_chars]
            if not text:
                raise ParseError("epub contains no readable text")
            return ParsedDocument(text=text, title=title or path.stem)
    except zipfile.BadZipFile as exc:
        raise ParseError(f"corrupt epub file: {exc}") from exc
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError(f"epub extraction failed: {exc}") from exc
