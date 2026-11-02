from pathlib import Path

import pytest

from docsift.parsers import ParseError, parse_file, supported_extensions
from docsift.parsers import markdown, plaintext


def test_supported_extensions_cover_the_basics():
    assert {".txt", ".md", ".pdf", ".docx"} <= supported_extensions()


def test_plaintext_title_is_first_line(tmp_path: Path):
    f = tmp_path / "note.txt"
    f.write_text("Shopping\n\nmilk\neggs\n", encoding="utf-8")
    doc = plaintext.parse(f, 10_000)
    assert doc.title == "Shopping"
    assert "eggs" in doc.text


def test_plaintext_falls_back_for_legacy_encodings(tmp_path: Path):
    f = tmp_path / "old.txt"
    f.write_bytes("caf\xe9 au lait".encode("cp1252"))
    assert "café" in plaintext.parse(f, 10_000).text


def test_binary_files_are_rejected(tmp_path: Path):
    f = tmp_path / "blob.txt"
    f.write_bytes(b"\x00\x01\x02binary")
    with pytest.raises(ParseError):
        parse_file(f, 10_000)


def test_markdown_strips_syntax_and_reads_front_matter(tmp_path: Path):
    f = tmp_path / "post.md"
    f.write_text(
        "---\ntitle: Hello world\n---\n# Heading\n\nSome **bold** text and a [link](http://x.y).\n\n"
        "```python\nprint('code')\n```\n- item one\n",
        encoding="utf-8",
    )
    doc = markdown.parse(f, 10_000)
    assert doc.title == "Hello world"
    assert "**" not in doc.text
    assert "http://x.y" not in doc.text
    assert "link" in doc.text
    assert "item one" in doc.text
    assert "```" not in doc.text


def test_text_is_capped(tmp_path: Path):
    f = tmp_path / "big.txt"
    f.write_text("word " * 10_000, encoding="utf-8")
    assert len(parse_file(f, 1_000).text) <= 1_000


def test_unsupported_extension(tmp_path: Path):
    f = tmp_path / "image.png"
    f.write_bytes(b"\x89PNG")
    with pytest.raises(ParseError):
        parse_file(f, 10)
