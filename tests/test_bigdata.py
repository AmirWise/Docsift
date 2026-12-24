from pathlib import Path

from docsift.bigdata import open_big_file, read_big_rows, search_big_files


def test_bigdata_csv_index_cache_and_search(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    p1 = tmp_path / "db1.csv"
    p2 = tmp_path / "db2.csv"

    rows1 = ["ID,FULL_NAME,CITY,AGE,MOBILE"]
    for i in range(6000):
        if i == 4200:
            rows1.append('4501200308,"افسانه جابريان, خانم",ايلام,38,09216527994')
        else:
            rows1.append(f"{i},کاربر {i},تهران,{20 + (i % 40)},0912{i:07d}")
    p1.write_text("\r\n".join(rows1) + "\r\n", encoding="utf-8")

    p2.write_text(
        "ID,FULL_NAME,CITY,AGE,MOBILE\r\n"
        "9999,رضا محمدي,شيراز,45,09171112233\r\n",
        encoding="utf-8",
    )

    m1 = open_big_file(p1, build_full=True)
    assert m1.fully_indexed is True
    assert m1.total_rows == 6000
    assert m1.headers == ["ID", "FULL_NAME", "CITY", "AGE", "MOBILE"]

    # Re-open hits disk `.didx` cache immediately
    m1_cached = open_big_file(p1, build_full=False)
    assert m1_cached.fully_indexed is True
    assert m1_cached.total_rows == 6000

    # Random access jump to quoted row 4200
    fetched = read_big_rows(p1, 4200, 2)
    assert fetched[0][0] == 4200
    assert fetched[0][1][1] == "افسانه جابريان, خانم"

    # Multi-file search with Persian/Arabic normalization + exclusion + comparison
    res = search_big_files([str(p1), str(p2)], "CITY:ایلام OR CITY:شیراز -کاربر")
    assert len(res.hits) == 2

    res_age = search_big_files([str(p1), str(p2)], "AGE>44 رضا")
    assert len(res_age.hits) == 1
    assert res_age.hits[0].file_name == "db2.csv"

    # Regex mode
    res_rx = search_big_files([str(p1)], r"0921\d+", col_filter="MOBILE", regex_mode=True)
    assert len(res_rx.hits) == 1
    assert res_rx.hits[0].row_number == 4200


def test_bigdata_jsonl_and_win1256(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    jl = tmp_path / "events.jsonl"
    jl.write_text(
        '{"id": 1, "user": "Ali", "city": "Tehran"}\n'
        '{"id": 2, "user": "Sara", "city": "Shiraz"}\n',
        encoding="utf-8",
    )
    meta = open_big_file(jl, build_full=True)
    assert meta.is_jsonl is True
    assert meta.headers == ["id", "user", "city"]
    rows = read_big_rows(jl, 1, 1)
    assert rows[0][1] == ["2", "Sara", "Shiraz"]

    # Legacy Windows-1256 Persian CSV (cp1256 uses Arabic Yeh 0xEC)
    wcsv = tmp_path / "legacy.csv"
    wcsv.write_bytes("کد,نام\r\n1,سلام ايران\r\n".encode("cp1256"))
    wmeta = open_big_file(wcsv, build_full=True)
    assert wmeta.headers == ["کد", "نام"]
    wrows = read_big_rows(wcsv, 0, 1)
    assert wrows[0][1][1] == "سلام ايران"
    wres = search_big_files([str(wcsv)], "ایران")
    assert len(wres.hits) == 1


def test_bigdata_bloom_and_multifile_fairness(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from docsift.bigdata import poll_big_search

    paths_list = []
    for f_idx in range(3):
        fp = tmp_path / f"shard_{f_idx}.csv"
        lines = ["ID,FULL_NAME,CITY,MOBILE"]
        # >1.2 MB each so Block-Bloom produces multiple 512 KB blocks
        for r in range(18000):
            if r == 14000 + f_idx:
                lines.append(f"{r},نرگس رادمهر,کرمانشاه,0999888{f_idx:04d}")
            elif r % 10 == 0:
                lines.append(f"{r},کاربر مشترک تست {r},تهران,0912000{f_idx:04d}")
            else:
                lines.append(f"{r},رکورد عادی شماره {r} با متن طولانی برای تست بلوک,اصفهان,09131112233")
        fp.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
        paths_list.append(str(fp))

    # Build sparse + Block-Bloom (.dblm) index on all 3 shards
    for p in paths_list:
        meta = open_big_file(p, build_full=True, build_bloom=True)
        assert meta.fully_indexed is True
        assert meta.has_bloom is True

    # Bloom search skips non-matching blocks and finds hits across all 3 shards with max_results=0 (Unlimited)
    resp = search_big_files(paths_list, "رادمهر 0999888", max_results=0)
    assert len(resp.hits) == 3
    assert resp.bloom_used is True
    assert resp.blocks_skipped > 0
    assert resp.per_file_hits == [1, 1, 1]

    snap = poll_big_search(paths_list, 0)
    assert snap["active"] is False
    assert snap["total_hits"] == 3

    # Round-robin fairness: common term with max_results=30 across 3 files represents all 3 files
    fair = search_big_files(paths_list, "کاربر مشترک", max_results=30)
    assert len(fair.hits) == 30
    assert all(c > 0 for c in fair.per_file_hits)


def test_themes_fonts_and_unlimited_settings(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication
    from docsift import paths
    from docsift.settings import Settings, VALID_THEMES
    from docsift.ui import fonts as ui_fonts, theme
    from docsift.ui.widgets.folders_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    loaded = ui_fonts.load_project_fonts(paths.fonts_dir())
    clean = ui_fonts.clean_font_families(loaded)
    assert "Vazirmatn" in clean
    assert ui_fonts.pick_family("", loaded) == "Vazirmatn"

    s = Settings()
    assert s.font_family == "Vazirmatn"
    assert s.max_file_size_mb == 0
    assert s.max_file_bytes == 0
    assert len(VALID_THEMES) == 8

    for name in VALID_THEMES:
        theme.apply(app, name, "Vazirmatn", 10, accent_color="#22d3ee", density="compact")
        assert theme.current().accent == "#22d3ee"

    dlg = SettingsDialog(s)
    assert dlg.theme_combo.count() == 8
    assert dlg.font_combo.count() <= 5
    assert dlg.max_size.value() == 0
    assert clean == ["Sahel", "Shabnam", "Vazirmatn"]
    dlg.close()


def test_bigdata_ui_smoke(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from docsift.settings import Settings
    from docsift.ui import theme
    from docsift.ui.main_window import MainWindow

    sample = tmp_path / "sample.csv"
    sample.write_text("ID,NAME,CITY\n1,Amir,Tehran\n2,Sara,Shiraz\n", encoding="utf-8")

    app = QApplication.instance() or QApplication([])
    settings = Settings(update_on_launch=False, auto_watch=False, theme="emerald")
    theme.apply(app, settings.theme, settings.font_family, settings.font_size)
    win = MainWindow(settings)
    # Main-screen toggle switches strictly Light <-> Dark
    win.toggle_theme()
    assert win.settings.theme == "light"
    win.toggle_theme()
    assert win.settings.theme == "dark"

    win._switch_app_mode(1)
    win.bigdata_view.add_paths([str(sample)])
    if win.bigdata_view._open_worker is not None:
        win.bigdata_view._open_worker.wait(5000)
    app.processEvents()
    if win.bigdata_view._index_worker is not None:
        win.bigdata_view._index_worker.wait(5000)
    app.processEvents()
    assert win.bigdata_view.browse_model.rowCount() == 2
    win.bigdata_view.jump_to_row(1)

    # Interactive DB edit + Undo + Redo + Rust save_edits
    win.bigdata_view._enter_edit_mode()
    idx = win.bigdata_view.browse_model.index(0, 1)
    assert win.bigdata_view.browse_model.setData(idx, "Reza", Qt.ItemDataRole.EditRole)
    assert win.bigdata_view.browse_model.data(idx) == "Reza"
    win.bigdata_view.undo_edit()
    assert win.bigdata_view.browse_model.data(idx) == "Amir"
    win.bigdata_view.redo_edit()
    assert win.bigdata_view.browse_model.data(idx) == "Reza"
    win.bigdata_view.save_edits()
    assert win.bigdata_view.browse_model.data(idx) == "Reza"
    assert "Reza" in sample.read_text(encoding="utf-8")
    win.close()


def test_rust_batch_regex_and_snippet():
    from docsift._native import CORE

    docs = [
        (1, "notes.txt", "Persian search test with 09123456789 inside body."),
        (2, "other.txt", "No phone numbers here."),
    ]
    supported, hits = CORE.batch_regex_search(r"0912\d+", False, False, 10, docs)
    assert supported is True
    assert len(hits) == 1
    assert hits[0][0] == 1
    assert hits[0][1] == 1

    c_hits = CORE.batch_count_and_snippet([("Persian", False, False)], True, 40, [(1, docs[0][2])])
    assert len(c_hits) == 1
    assert c_hits[0][1] == 1


def test_v080_batch_open_and_build_all(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from docsift.bigdata import build_all_indexes, open_big_files_batch

    files = []
    for idx in range(2):
        p = tmp_path / f"v080_{idx}.csv"
        lines = ["ID,NAME,PHONE"] + [f"{r},کاربر_{r},0912000{idx}{r:04d}" for r in range(5000)]
        lines[2500 + 1] = f"2500,نازنین فرهادی_{idx},091277788{idx:02d}"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        files.append(str(p))

    metas, errs = open_big_files_batch(files)
    assert errs == []
    assert len(metas) == 2

    # Unindexed SWAR jump search before Bloom build
    cold = search_big_files(files, "نازنین فرهادی_1", max_results=50)
    assert len(cold.hits) == 1

    # Single-batch Rust parallel Bloom + Sparse builder
    built = build_all_indexes(files, build_bloom=True)
    assert len(built) == 2
    assert all(m.fully_indexed and m.has_bloom and m.total_rows == 5000 for m in built)

    warm = search_big_files(files, "09127778801", max_results=50)
    assert len(warm.hits) == 1
    assert warm.hits[0].row_number == 2500
