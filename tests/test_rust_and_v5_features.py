import os
import zipfile
from pathlib import Path

from docsift._native import CORE, has_rust_core
from docsift.indexing import Indexer
from docsift.models import SearchFilters
from docsift.normalizer import normalize_text
from docsift.parsers import parse_file
from docsift.search import SearchEngine
from docsift.search.query import extract_all_directives, parse_query
from docsift.settings import Settings
from docsift.storage import Database


def test_rust_core_loaded_and_presentation_forms():
    assert has_rust_core()
    assert normalize_text("ﬁle ﬂow ﺳﻼﻡ") == "file flow سلام"
    spans = CORE.find_spans("بررسی حساب‌های بانكي", [("حساب های", True, False), ("بانکی", False, False)], 50, False)
    assert len(spans) == 2


def test_damerau_transposition_fuzzy():
    vocab = [("receive", 10), ("receipt", 5), ("banana", 3)]
    matches = CORE.fuzzy_match("recieve", vocab, 2)
    assert matches[0] == "receive"


def test_persian_compound_and_zwnj_accuracy(tmp_path: Path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "ketab.txt").write_text("فهرست کتاب‌های علمی و برنامه‌نویسی مدرن", encoding="utf-8")

    db_path = tmp_path / "idx.sqlite3"
    Indexer(db_path, Settings(roots=[str(docs)], worker_threads=1)).run("rebuild")

    with Database(db_path) as db:
        engine = SearchEngine(db)
        assert engine.search("کتابها", SearchFilters()).total == 1
        assert engine.search("برنامه نویسی", SearchFilters()).total == 1


def test_regex_whole_word_case_and_near(tmp_path: Path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "alpha.txt").write_text("The Cat sat near the quick brown Fox.\nindex indexing", encoding="utf-8")
    (docs / "beta.txt").write_text("the cat is far away from anything else\n", encoding="utf-8")

    db_path = tmp_path / "idx.sqlite3"
    Indexer(db_path, Settings(roots=[str(docs)], worker_threads=1)).run("rebuild")

    with Database(db_path) as db:
        engine = SearchEngine(db)
        # Regex mode via slash literal
        resp = engine.search(r"/quick\s+brown\s+Fox/", SearchFilters())
        assert resp.total == 1 and resp.results[0].doc.name == "alpha.txt"

        # Case-sensitive search
        resp_cs = engine.search("Cat", SearchFilters(case_sensitive=True))
        assert resp_cs.total == 1 and resp_cs.results[0].doc.name == "alpha.txt"

        # Whole word disables prefix matching ("index" should not match "indexing" only)
        resp_ww = engine.search("indexi", SearchFilters(whole_word=True))
        assert resp_ww.total == 0

        # Proximity NEAR()
        resp_near = engine.search("NEAR(Cat Fox, 6)", SearchFilters())
        assert resp_near.total == 1 and resp_near.results[0].doc.name == "alpha.txt"


def test_size_and_date_directives():
    q, d = extract_all_directives("report size:>2mb size:<10mb after:2026-01-01 before:2026-12-31")
    assert q == "report"
    assert d.min_size == 2 * 1024 * 1024
    assert d.max_size == 10 * 1024 * 1024
    assert d.modified_after is not None and d.modified_before is not None and d.modified_before > d.modified_after


def test_pins_saved_searches_and_duplicates(tmp_path: Path):
    docs = tmp_path / "docs"
    docs.mkdir()
    content = "Identical contract text for duplicate detection."
    (docs / "copy1.txt").write_text(content, encoding="utf-8")
    (docs / "copy2.txt").write_text(content, encoding="utf-8")
    (docs / "unique.txt").write_text("Completely unique specification note.", encoding="utf-8")

    db_path = tmp_path / "idx.sqlite3"
    Indexer(db_path, Settings(roots=[str(docs)], worker_threads=1)).run("rebuild")

    with Database(db_path) as db:
        groups = db.duplicate_groups()
        assert len(groups) == 1
        assert len(groups[0].docs) == 2

        doc_id = groups[0].docs[0].id
        assert db.toggle_pin(doc_id) is True
        engine = SearchEngine(db)
        pinned = engine.search("", SearchFilters(pinned_only=True))
        assert pinned.total == 1 and pinned.results[0].doc.pinned is True

        db.save_search("Contracts", "contract", "{}")
        saved = db.list_saved_searches()
        assert len(saved) == 1 and saved[0].name == "Contracts"
        db.delete_saved_search(saved[0].id)
        assert db.list_saved_searches() == []


def test_office_docx_with_header_and_xlsx(tmp_path: Path):
    docx_path = tmp_path / "sample.docx"
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr("docProps/core.xml", '<cp:coreProperties xmlns:cp="x" xmlns:dc="y"><dc:title>Q4 Plan</dc:title></cp:coreProperties>')
        zf.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Main body text</w:t></w:r></w:p></w:body></w:document>')
        zf.writestr("word/header1.xml", '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>Confidential Header</w:t></w:r></w:p></w:hdr>')

    parsed = parse_file(docx_path, 10_000)
    assert parsed.title == "Q4 Plan"
    assert "Main body text" in parsed.text
    assert "Confidential Header" in parsed.text

    xlsx_path = tmp_path / "sheet.xlsx"
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>Revenue</t></si><si><t>Q4</t></si></sst>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row><c t="inlineStr"><is><t>InlineNote</t></is></c></row></sheetData></worksheet>')

    x_parsed = parse_file(xlsx_path, 10_000)
    assert "Revenue" in x_parsed.text
    assert "InlineNote" in x_parsed.text


def test_ui_main_window_smoke(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication
    from docsift.ui import theme
    from docsift.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    settings = Settings(update_on_launch=False, auto_watch=False)
    theme.apply(app, settings.theme)
    win = MainWindow(settings)
    win.toggle_theme()
    assert win.settings.theme == "light"
    win.settings.language = "fa"
    win.apply_language()
    assert win.layoutDirection() is not None
    win.close()
