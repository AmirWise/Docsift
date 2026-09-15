from __future__ import annotations

import codecs
from pathlib import Path


class ParseError(Exception):
    """Raised when a file can't be turned into text. The message is stored in the index."""


_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def read_text(path: Path, max_bytes: int) -> str:
    """Read a text file with a tolerant encoding strategy.

    UTF-8 covers nearly everything; cp1252 is a reasonable last resort for
    old notes exported from Windows tools.
    """
    with path.open("rb") as fh:
        raw = fh.read(max_bytes)

    for bom, encoding in _BOMS:
        if raw.startswith(bom):
            return raw.decode(encoding, errors="replace")

    if b"\x00" in raw[:8192]:
        raise ParseError("looks like a binary file")

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def guess_title(text: str, max_len: int = 90) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= max_len else ""
    return ""
