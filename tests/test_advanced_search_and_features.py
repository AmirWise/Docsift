import csv
import json
import zipfile
from pathlib import Path

import pytest

from docsift.indexing import Indexer
from docsift.models import SearchFilters
from docsift.normalizer import normalize_text, to_flexible_regex
from docsift.parsers import parse_file, supported_extensions
from docsift.search import SearchEngine
from docsift.search.query import extract_directives, parse_query
from docsift.settings import Settings
from docsift.storage import Database


def test_persian_arabic_normalization():
    # Arabic Yeh -> Persian Yeh
    assert normalize_text("بانكي") == "بانکی"
    # Arabic Kaf -> Persian Keheh
    assert normalize_text("كتاب") == "کتاب"
    # Teh Marbuta -> Heh
    assert normalize_text("نامة") == "نامه"
    # Alef variants -> Alef
    assert normalize_text("آموزش إداري أصول") == "اموزش اداری اصول"
    # Persian digits -> English digits
    assert normalize_text("شماره ۱۲۳۴۵") == "شماره 12345"
    # Arabic digits -> English digits
    assert normalize_text("رقم ٦٧٨٩٠") == "رقم 67890"
    # Tatweel / Kashida stripping
    assert normalize_text("مـتـن") == "متن"
    # ZWNJ (half-space) converted to space
    assert normalize_text("می‌شود") == "می شود"


def test_query_directives_extraction():
    q, exts, folder = extract_directives("annual report 2024 ext:pdf,docx folder:finance -draft")
    assert q == "annual report 2024 -draft"
    assert exts == {".pdf", ".docx"}
    assert folder == "finance"

    q2, exts2, folder2 = extract_directives("simple search")
    assert q2 == "simple search"
    assert exts2 is None
    assert folder2 is None


def test_field_specific_query():
    terms = parse_query("name:financial title:q4 body:revenue")
    assert len(terms) == 3
    assert terms[0].column == "name"
    assert terms[0].text == "financial"
    assert terms[1].column == "title"
    assert terms[1].text == "q4"
    assert terms[2].column == "body"
    assert terms[2].text == "revenue"


def test_new_parsers(tmp_path: Path):
    # 1. HTML
    html_f = tmp_path / "page.html"
    html_f.write_text("<html><head><title>Test Page</title></head><body><h1>Hello World</h1><p>Doc content.</p></body></html>", encoding="utf-8")
    doc = parse_file(html_f, 10_000)
    assert doc.title == "Test Page"
    assert "Hello World" in doc.text
    assert "Doc content." in doc.text

    # 2. JSON
    json_f = tmp_path / "data.json"
    json_f.write_text('{"title": "Config Spec", "server": "localhost", "port": 8080}', encoding="utf-8")
    doc = parse_file(json_f, 10_000)
    assert doc.title == "Config Spec"
    assert "localhost" in doc.text

    # 3. CSV
    csv_f = tmp_path / "table.csv"
    csv_f.write_text("id,name,role\n1,Alice,Engineer\n2,Bob,Designer\n", encoding="utf-8")
    doc = parse_file(csv_f, 10_000)
    assert doc.title == "table"
    assert "Alice" in doc.text

    # 4. Code file (.py)
    py_f = tmp_path / "script.py"
    py_f.write_text("# Automation script\ndef process_items():\n    return 42\n", encoding="utf-8")
    doc = parse_file(py_f, 10_000)
    assert "Automation script" in doc.title or "script" in doc.title
    assert "process_items" in doc.text


def test_persian_indexing_and_searching(tmp_path: Path):
    docs = tmp_path / "docs"
    docs.mkdir()

    # Document written with Arabic characters, ZWNJ, and Persian digits
    f1 = docs / "صورتجلسه_مالی.txt"
    f1.write_text("بررسی حساب‌های بانكي مشتریان محترم با شماره ۱۲۳۴۵۶ در سال ۱۴۰۳", encoding="utf-8")

    f2 = docs / "project_roadmap.md"
    f2.write_text("# Project Roadmap\n\nDeliver core search features in Q3.", encoding="utf-8")

    settings = Settings(roots=[str(docs)], worker_threads=1)
    db_path = tmp_path / "test.db"

    summary = Indexer(db_path, settings).run("rebuild")
    assert summary.added == 2

    with Database(db_path) as db:
        engine = SearchEngine(db)

        # 1. Search with Persian Yeh on Arabic Yeh doc
        res = engine.search("بانکی", SearchFilters())
        assert res.total == 1
        assert res.results[0].doc.name == "صورتجلسه_مالی.txt"

        # 2. Search with normal space on ZWNJ doc
        res = engine.search("حساب های بانکی", SearchFilters())
        assert res.total == 1

        # 3. Search English digits on Persian digits doc
        res = engine.search("123456", SearchFilters())
        assert res.total == 1

        # 4. Search by filename
        res = engine.search("roadmap", SearchFilters())
        assert res.total == 1
        assert res.results[0].doc.name == "project_roadmap.md"

        # 5. Search with ext directive
        res = engine.search("roadmap ext:md", SearchFilters())
        assert res.total == 1

        res_none = engine.search("roadmap ext:txt", SearchFilters())
        assert res_none.total == 0

        # 6. Typo tolerance in first character
        res_fuzzy = engine.search("roadnap", SearchFilters())
        assert res_fuzzy.total == 1
