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


def test_bigdata_ui_smoke(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCSIFT_HOME", str(tmp_path / "home"))
    from PySide6.QtWidgets import QApplication
    from docsift.settings import Settings
    from docsift.ui import theme
    from docsift.ui.main_window import MainWindow

    sample = tmp_path / "sample.csv"
    sample.write_text("ID,NAME,CITY\n1,Amir,Tehran\n2,Sara,Shiraz\n", encoding="utf-8")

    app = QApplication.instance() or QApplication([])
    settings = Settings(update_on_launch=False, auto_watch=False)
    theme.apply(app, settings.theme)
    win = MainWindow(settings)
    win._switch_app_mode(1)
    win.bigdata_view.add_paths([str(sample)])
    assert win.bigdata_view.browse_model.rowCount() == 2
    win.bigdata_view.jump_to_row(1)
    win.close()
