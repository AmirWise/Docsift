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


def _make_minimal_xlsx(path: Path, rows: list[list[str]]) -> None:
    import html
    import zipfile

    ss_items = []
    ss_map = {}

    def intern(s: str) -> int:
        if s not in ss_map:
            ss_map[s] = len(ss_items)
            ss_items.append(s)
        return ss_map[s]

    row_xml = []
    for r_i, row in enumerate(rows, 1):
        cells_xml = []
        for c_i, val in enumerate(row):
            col_let = chr(ord("A") + c_i)
            idx = intern(val)
            cells_xml.append(f'<c r="{col_let}{r_i}" t="s"><v>{idx}</v></c>')
        row_xml.append(f'<row r="{r_i}">{"".join(cells_xml)}</row>')

    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{html.escape(s)}</t></si>" for s in ss_items)
        + "</sst>"
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData>'
        "</worksheet>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def test_v081_recursive_folders_containers_and_auto_decode(tmp_path: Path, monkeypatch):
    import gzip
    import sqlite3

    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from docsift.bigdata import (
        build_all_indexes, collect_bigdata_files, export_decoded_file,
        prepare_and_open_batch, read_big_rows,
    )

    root = tmp_path / "company_leaks"
    nested_csv_dir = root / "Banks" / "2025"
    nested_xlsx_dir = root / "ENamad"
    nested_sql_dir = root / "Archive"
    nested_gz_dir = root / "Compressed"
    for d in (nested_csv_dir, nested_xlsx_dir, nested_sql_dir, nested_gz_dir):
        d.mkdir(parents=True)

    # Non-DB file should be skipped safely during recursive scan
    (root / "backup.rar").write_bytes(b"Rar!\x1a\x07\x00")

    # 1) Encoded nested CSV (Mojibake + Base64 + \uXXXX + %XX + 0xHex)
    enc_csv = nested_csv_dir / "encoded_nested.csv"
    enc_csv.write_text(
        "ID,NAME,CITY,HASH\n"
        "1,Ø¹Ù„ÛŒ,2KrZh9ix2KfZhg==,e99a18c428cb38d5f260853678922e03\n"
        "2,\\u0633\\u0627\\u0631\\u0627,%D8%B4%DB%8C%D8%B1%D8%A7%D8%B2,0xD8A7D8B5D981D987D8A7D986\n",
        encoding="utf-8",
    )

    # 2) UTF-16LE CSV inside another nested folder
    u16_csv = root / "Sharif" / "u16_students.csv"
    u16_csv.parent.mkdir(parents=True)
    u16_csv.write_bytes("ID,NAME\r\n10,مریم حسینی\r\n".encode("utf-16"))

    # 3) Excel XLSX inside subfolder
    xlsx_path = nested_xlsx_dir / "leads.xlsx"
    _make_minimal_xlsx(xlsx_path, [["ID", "COMPANY"], ["100", "فناوری البرز"]])

    # 4) SQLite DB inside subfolder
    db_path = nested_sql_dir / "customers.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE users (id INTEGER, full_name TEXT)")
    conn.execute("INSERT INTO users VALUES (50, 'رضوانه کاظمی')")
    conn.commit()
    conn.close()

    # 5) GZip compressed CSV inside subfolder
    gz_path = nested_gz_dir / "logs.csv.gz"
    with gzip.open(gz_path, "wb") as gf:
        gf.write("ID,EVENT\n7,ورود موفق\n".encode("utf-8"))

    # Recursive walk collects all 5 nested DB files and ignores .rar
    collected = collect_bigdata_files([root])
    rels = {disp for _, disp in collected}
    assert "Banks/2025/encoded_nested.csv" in rels
    assert "Sharif/u16_students.csv" in rels
    assert "ENamad/leads.xlsx" in rels
    assert "Archive/customers.sqlite" in rels
    assert "Compressed/logs.csv.gz" in rels
    assert len(collected) == 5

    metas, errs = prepare_and_open_batch([root])
    assert errs == []
    assert len(metas) == 5

    by_disp = {m.display_name: m for m in metas}
    enc_meta = by_disp["Banks/2025/encoded_nested.csv"]
    assert enc_meta.encoding_code == 4
    rows_enc = read_big_rows(enc_meta.path, 0, 5)
    assert rows_enc[0][1] == ["1", "علی", "تهران", "e99a18c428cb38d5f260853678922e03"]
    assert rows_enc[1][1] == ["2", "سارا", "شیراز", "اصفهان"]

    assert read_big_rows(by_disp["ENamad/leads.xlsx"].path, 0, 5)[0][1] == ["100", "فناوری البرز"]
    assert read_big_rows(by_disp["Archive/customers.sqlite"].path, 0, 5)[0][1] == ["50", "رضوانه کاظمی"]
    assert read_big_rows(by_disp["Compressed/logs.csv.gz"].path, 0, 5)[0][1] == ["7", "ورود موفق"]
    assert read_big_rows(by_disp["Sharif/u16_students.csv"].path, 0, 5)[0][1] == ["10", "مریم حسینی"]

    # Build Bloom + search Persian terms natively across all nested & encoded DBs
    build_all_indexes([m.path for m in metas], build_bloom=True)
    resp = search_big_files([m.path for m in metas], "تهران", max_results=50)
    assert len(resp.hits) == 1
    assert resp.hits[0].cells[1] == "علی"

    resp_xlsx = search_big_files([m.path for m in metas], "البرز", max_results=50)
    assert len(resp_xlsx.hits) == 1

    # Export clean decoded UTF-8 copy
    out_dec = tmp_path / "clean_export.csv"
    exported_rows = export_decoded_file(enc_meta.path, out_dec)
    assert exported_rows == 2
    txt = out_dec.read_text(encoding="utf-8-sig")
    assert "علی,تهران" in txt
    assert "سارا,شیراز,اصفهان" in txt


def test_v082_mdf_discovery_and_ui_filter(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication
    from docsift.bigdata import BIGDATA_EXTENSIONS, collect_bigdata_files
    from docsift.settings import Settings
    from docsift.ui.widgets.bigdata_view import BigDataView

    assert ".mdf" in BIGDATA_EXTENSIONS
    sub = tmp_path / "sql_dump"
    sub.mkdir()
    (sub / "KDB.mdf").write_bytes(b"\x00" * 64)
    (sub / "KDB.ldf").write_bytes(b"\x00" * 64)
    found = [disp for _, disp in collect_bigdata_files([tmp_path])]
    assert found == ["sql_dump/KDB.mdf"]

    _app = QApplication.instance() or QApplication([])
    _ = Settings()
    view = BigDataView()
    p1 = tmp_path / "alpha.csv"
    p2 = tmp_path / "customer_list.csv"
    p1.write_text("ID,V\n1,a\n", encoding="utf-8")
    p2.write_text("ID,V\n2,b\n", encoding="utf-8")
    view.add_paths([str(p1), str(p2)])
    if view._open_worker is not None:
        view._open_worker.wait(5000)
    _app.processEvents()
    view.files_filter.setText("customer")
    assert view.files_list.item(0).isHidden() is True
    assert view.files_list.item(1).isHidden() is False
    view.shutdown()
    view.close()
