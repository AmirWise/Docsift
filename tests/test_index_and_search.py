import os
import shutil
import time
from pathlib import Path

import pytest

from docsift.indexing import Indexer
from docsift.models import SearchFilters, SortOrder
from docsift.search import SearchEngine
from docsift.settings import Settings
from docsift.storage import Database

SAMPLE = Path(__file__).resolve().parent.parent / "sample_data"


@pytest.fixture
def workspace(tmp_path: Path):
    docs = tmp_path / "docs"
    shutil.copytree(SAMPLE, docs)
    settings = Settings(roots=[str(docs)], worker_threads=2)
    db_path = tmp_path / "index.sqlite3"
    return docs, db_path, settings


def run(db_path, settings, mode="update"):
    return Indexer(db_path, settings).run(mode)


def test_full_round_trip(workspace):
    docs, db_path, settings = workspace

    summary = run(db_path, settings, "rebuild")
    assert summary.added >= 5
    assert summary.failed == 0

    with Database(db_path) as db:
        engine = SearchEngine(db)

        resp = engine.search("sourdough", SearchFilters())
        assert resp.total == 1
        assert resp.results[0].doc.name == "sourdough.txt"
        assert "\x01" in resp.results[0].snippet  # highlighted

        # phrase, prefix and filters
        assert engine.search('"exit code"', SearchFilters()).total == 1
        assert engine.search("invoic", SearchFilters()).total >= 1
        assert engine.search("sourdough", SearchFilters(extensions={".md"})).total == 0

        # fuzzy fallback kicks in on a typo
        resp = engine.search("sourdogh", SearchFilters())
        assert resp.total == 1
        assert "sourdogh" in resp.fuzzy_terms

        # negation
        assert engine.search("git -receipt", SearchFilters()).total == 0

        # browse with only a filter
        resp = engine.search("", SearchFilters(extensions={".md"}, sort=SortOrder.NAME))
        names = [r.doc.name for r in resp.results]
        assert names == sorted(names) and all(n.endswith(".md") for n in names)

        # related files: the FTS cheatsheet should relate to the reading list (both mention FTS/BM25)
        cheatsheet = next(r.doc for r in engine.search("fts5", SearchFilters()).results
                          if r.doc.name.startswith("sqlite"))
        related = engine.related(cheatsheet.id)
        assert cheatsheet.id not in {r.doc.id for r in related.results}
        assert related.results


def test_incremental_update_and_removal(workspace):
    docs, db_path, settings = workspace
    run(db_path, settings, "rebuild")

    # nothing changed -> nothing re-indexed
    summary = run(db_path, settings)
    assert summary.changed == 0

    # modify one, add one, delete one
    target = docs / "recipes" / "sourdough.txt"
    target.write_text(target.read_text() + "\nAdded a pinch of caraway.\n")
    future = time.time() + 5
    os.utime(target, (future, future))
    (docs / "notes" / "new.txt").write_text("Brand new zebra note.\n")
    (docs / "reference" / "git-aliases.txt").unlink()

    summary = run(db_path, settings)
    assert (summary.added, summary.updated, summary.removed) == (1, 1, 1)

    with Database(db_path) as db:
        engine = SearchEngine(db)
        assert engine.search("caraway", SearchFilters()).total == 1
        assert engine.search("zebra", SearchFilters()).total == 1
        assert engine.search("reflog", SearchFilters()).total == 0


def test_removing_a_root_drops_its_documents(workspace):
    docs, db_path, settings = workspace
    run(db_path, settings, "rebuild")
    settings.roots = []
    run(db_path, settings)
    with Database(db_path) as db:
        assert db.document_count() == 0


def test_search_history(tmp_path: Path):
    with Database(tmp_path / "h.sqlite3") as db:
        for q in ("alpha", "beta", "alpha"):
            db.add_history(q, keep=5)
        assert db.recent_searches() == ["alpha", "beta"]
        db.clear_history()
        assert db.recent_searches() == []
