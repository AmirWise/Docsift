"""High-level Big Data / Multi-GB Database service and data types backed by Rust `docsift_core`."""
from __future__ import annotations

import csv
import gzip
import hashlib
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import paths
from ._native import CORE

BIGDATA_TEXT_EXTENSIONS = frozenset({".csv", ".tsv", ".jsonl", ".ndjson", ".log", ".txt", ".sql"})
BIGDATA_CONTAINER_EXTENSIONS = frozenset({".xlsx", ".db", ".sqlite", ".sqlite3", ".gz", ".mdf"})
BIGDATA_EXTENSIONS = BIGDATA_TEXT_EXTENSIONS | BIGDATA_CONTAINER_EXTENSIONS

ENCODING_LABELS = {
    0: "",
    1: "Win-1256 → Decoded",
    2: "UTF-16LE → Decoded",
    3: "UTF-16BE → Decoded",
    4: "Auto-Decoded",
    5: "Blob → Decoded",
    6: "SQL MDF → Decoded",
}

_SKIP_DIR_NAMES = frozenset({".git", "__pycache__", "bigdata_cache", "$recycle.bin", "system volume information"})


def bigdata_cache_dir() -> str:
    d = paths.data_dir() / "bigdata_cache"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


@dataclass(slots=True)
class BigFileMeta:
    path: str
    name: str
    file_size: int
    total_rows: int
    delimiter: str
    is_jsonl: bool
    fully_indexed: bool
    has_bloom: bool = False
    encoding_code: int = 0
    encoding_label: str = ""
    display_name: str = ""
    orig_path: str = ""
    headers: list[str] = field(default_factory=list)


@dataclass(slots=True)
class BigSearchHit:
    file_path: str
    file_name: str
    row_number: int
    byte_offset: int
    cells: list[str]


@dataclass(slots=True)
class BigSearchResponse:
    query: str
    hits: list[BigSearchHit]
    bytes_scanned: int
    elapsed_ms: float
    truncated: bool = False
    bloom_used: bool = False
    blocks_skipped: int = 0
    blocks_total: int = 0
    per_file_hits: list[int] = field(default_factory=list)


def _meta_from_info(
    p: str,
    info: dict,
    display_name: str = "",
    orig_path: str = "",
    container_label: str = "",
) -> BigFileMeta:
    enc_code = int(info.get("encoding_code", 0))
    rust_label = ENCODING_LABELS.get(enc_code, "")
    if container_label and rust_label:
        enc_label = f"{container_label} · {rust_label}"
    else:
        enc_label = container_label or rust_label
    return BigFileMeta(
        path=p,
        name=Path(orig_path or p).name,
        file_size=info["file_size"],
        total_rows=info["total_rows"],
        delimiter=info["delimiter"],
        is_jsonl=info["is_jsonl"],
        fully_indexed=info["fully_indexed"],
        has_bloom=info.get("has_bloom", False),
        encoding_code=enc_code,
        encoding_label=enc_label,
        display_name=display_name or Path(orig_path or p).name,
        orig_path=orig_path or p,
        headers=info["headers"],
    )


def _col_ref_to_idx(ref: str) -> int:
    col = 0
    for ch in ref:
        if "A" <= ch <= "Z":
            col = col * 26 + (ord(ch) - 64)
        elif "a" <= ch <= "z":
            col = col * 26 + (ord(ch) - 96)
        else:
            break
    return max(0, col - 1)


def _container_cache_path(orig_path: str, tag: str, ext: str = ".csv") -> Path:
    st = os.stat(orig_path)
    key = hashlib.sha1(f"{orig_path}|{st.st_size}|{int(st.st_mtime)}|{tag}".encode("utf-8", "replace")).hexdigest()[:24]
    return Path(bigdata_cache_dir()) / f"{key}{ext}"


def _materialize_xlsx(path: str) -> tuple[str, str]:
    dst = _container_cache_path(path, "xlsx_v1", ".csv")
    if dst.exists() and dst.stat().st_size > 0:
        return str(dst), "XLSX → CSV"

    tmp = dst.with_suffix(".tmp")
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            with zf.open("xl/sharedStrings.xml") as sf:
                in_si = False
                parts: list[str] = []
                for event, elem in ET.iterparse(sf, events=("start", "end")):
                    tag = elem.tag.rsplit("}", 1)[-1]
                    if event == "start" and tag == "si":
                        in_si = True
                        parts.clear()
                    elif event == "end":
                        if tag == "t" and in_si and elem.text:
                            parts.append(elem.text)
                        elif tag == "si":
                            shared.append("".join(parts))
                            in_si = False
                            elem.clear()

        sheet_entries = sorted(
            [n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")],
            key=lambda x: int(m.group(0)) if (m := re.search(r"\d+", x)) else 0,
        )
        if not sheet_entries:
            raise RuntimeError("No worksheets found inside XLSX")

        multi_sheet = len(sheet_entries) > 1
        rows_written = 0
        with tmp.open("w", newline="", encoding="utf-8-sig") as out_f:
            writer = csv.writer(out_f)
            for s_idx, entry in enumerate(sheet_entries):
                sheet_tag = Path(entry).stem
                with zf.open(entry) as xf:
                    cur_row: list[str] = []
                    c_idx = -1
                    c_type = ""
                    c_val = ""
                    in_c = False
                    for event, elem in ET.iterparse(xf, events=("start", "end")):
                        tag = elem.tag.rsplit("}", 1)[-1]
                        if event == "start":
                            if tag == "row":
                                cur_row = []
                                c_idx = -1
                            elif tag == "c":
                                in_c = True
                                c_type = elem.attrib.get("t", "")
                                c_val = ""
                                ref = elem.attrib.get("r", "")
                                c_idx = _col_ref_to_idx(ref) if ref else (c_idx + 1)
                        elif event == "end":
                            if tag == "v" and in_c:
                                c_val = elem.text or ""
                            elif tag == "t" and in_c and c_type == "inlineStr":
                                c_val += elem.text or ""
                            elif tag == "c":
                                if c_type == "s" and c_val:
                                    try:
                                        text_val = shared[int(c_val)]
                                    except (ValueError, IndexError):
                                        text_val = c_val
                                else:
                                    text_val = c_val
                                while len(cur_row) <= c_idx:
                                    cur_row.append("")
                                cur_row[c_idx] = text_val
                                in_c = False
                            elif tag == "row":
                                if any(cell != "" for cell in cur_row):
                                    if multi_sheet:
                                        writer.writerow(["Sheet" if rows_written == 0 else sheet_tag] + cur_row)
                                    else:
                                        writer.writerow(cur_row)
                                    rows_written += 1
                                elem.clear()
        if multi_sheet and rows_written > 0:
            pass
    tmp.replace(dst)
    return str(dst), "XLSX → CSV"


def _materialize_sqlite(path: str) -> list[tuple[str, str, str]]:
    """Extract all non-system SQLite tables to cached UTF-8 CSVs cleanly."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        if not tables:
            raise RuntimeError("SQLite database contains no tables")

        results: list[tuple[str, str, str]] = []
        multi = len(tables) > 1
        for tbl in tables:
            dst = _container_cache_path(path, f"sqlite_{tbl}", ".csv")
            if not dst.exists() or dst.stat().st_size == 0:
                tmp = dst.with_suffix(".tmp")
                cur = conn.execute(f'SELECT * FROM "{tbl.replace(chr(34), chr(34)*2)}"')
                headers = [d[0] for d in (cur.description or [])]
                with tmp.open("w", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    if headers:
                        w.writerow(headers)
                    while True:
                        batch = cur.fetchmany(4096)
                        if not batch:
                            break
                        for row in batch:
                            clean_row = []
                            for val in row:
                                if val is None:
                                    clean_row.append("")
                                elif isinstance(val, (bytes, bytearray, memoryview)):
                                    raw_b = bytes(val)
                                    try:
                                        clean_row.append(raw_b.decode("utf-8"))
                                    except UnicodeDecodeError:
                                        clean_row.append(raw_b.decode("cp1256", errors="replace"))
                                else:
                                    clean_row.append(str(val))
                            w.writerow(clean_row)
                tmp.replace(dst)
            suffix = f" [{tbl}]" if multi else ""
            results.append((str(dst), suffix, "SQLite → CSV"))
        return results
    finally:
        conn.close()


def _materialize_gzip(path: str) -> tuple[str, str]:
    stem_name = Path(path).stem
    inner_ext = Path(stem_name).suffix.lower()
    if inner_ext not in BIGDATA_TEXT_EXTENSIONS:
        inner_ext = ".csv"
    dst = _container_cache_path(path, "gzip_v1", inner_ext)
    if dst.exists() and dst.stat().st_size > 0:
        return str(dst), "GZip → Decoded"
    tmp = dst.with_suffix(".tmp")
    with gzip.open(path, "rb") as src, tmp.open("wb") as out:
        while True:
            chunk = src.read(2 * 1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
    tmp.replace(dst)
    return str(dst), "GZip → Decoded"


def collect_bigdata_files(paths_in: list[str | Path]) -> list[tuple[str, str]]:
    """Collect all supported database files from files and nested folder trees recursively."""
    found: list[tuple[str, str]] = []
    seen_real: set[str] = set()

    for raw in paths_in:
        p = Path(raw)
        if p.is_file():
            rp = os.path.realpath(p)
            if rp not in seen_real:
                seen_real.add(rp)
                found.append((str(p), p.name))
        elif p.is_dir():
            visited_dirs: set[str] = set()
            for root, dirs, files in os.walk(p, followlinks=False):
                r_dir = os.path.realpath(root)
                if r_dir in visited_dirs:
                    dirs[:] = []
                    continue
                visited_dirs.add(r_dir)
                dirs[:] = sorted(d for d in dirs if d.lower() not in _SKIP_DIR_NAMES and not d.startswith("."))
                for fname in sorted(files):
                    fp = Path(root) / fname
                    if fp.suffix.lower() not in BIGDATA_EXTENSIONS:
                        continue
                    rp = os.path.realpath(fp)
                    if rp in seen_real:
                        continue
                    seen_real.add(rp)
                    try:
                        rel = str(fp.relative_to(p)).replace("\\", "/")
                    except ValueError:
                        rel = fp.name
                    found.append((str(fp), rel))
    return found


def open_big_file(path: str | Path, build_full: bool = False, build_bloom: bool = False) -> BigFileMeta:
    p = str(path)
    ext = Path(p).suffix.lower()
    c_label = ""
    if ext == ".xlsx":
        p, c_label = _materialize_xlsx(p)
    elif ext in (".db", ".sqlite", ".sqlite3"):
        items = _materialize_sqlite(p)
        p, _, c_label = items[0]
    elif ext == ".gz":
        p, c_label = _materialize_gzip(p)
    info = CORE.big_open(p, bigdata_cache_dir(), build_full=build_full, build_bloom=build_bloom)
    return _meta_from_info(p, info, orig_path=str(path), container_label=c_label)


def prepare_and_open_batch(
    paths_in: list[str | Path],
    already_loaded_orig: set[str] | None = None,
) -> tuple[list[BigFileMeta], list[tuple[str, str]]]:
    """Walk nested folders, unpack Excel/SQLite/GZip DBs, and open everything in parallel in Rust."""
    already = already_loaded_orig or set()
    candidates = collect_bigdata_files(paths_in)

    rust_paths: list[str] = []
    meta_hints: list[tuple[str, str, str]] = []  # (orig_path, display_name, container_label)
    mdf_metas: list[BigFileMeta] = []
    errors: list[tuple[str, str]] = []

    for orig_p, disp_name in candidates:
        if orig_p in already:
            continue
        ext = Path(orig_p).suffix.lower()
        try:
            if ext == ".mdf":
                tbls = CORE.mdf_list_tables(orig_p, bigdata_cache_dir())
                for ti in tbls:
                    vp = ti["path"]
                    if vp in already:
                        continue
                    tname = ti.get("table_name", "")
                    mdf_metas.append(_meta_from_info(
                        vp, ti, display_name=f"{disp_name} :: {tname}", orig_path=vp, container_label=""
                    ))
            elif ext == ".xlsx":
                mat_p, lbl = _materialize_xlsx(orig_p)
                rust_paths.append(mat_p)
                meta_hints.append((orig_p, disp_name, lbl))
            elif ext in (".db", ".sqlite", ".sqlite3"):
                for mat_p, suffix, lbl in _materialize_sqlite(orig_p):
                    rust_paths.append(mat_p)
                    meta_hints.append((f"{orig_p}{suffix}", f"{disp_name}{suffix}", lbl))
            elif ext == ".gz":
                mat_p, lbl = _materialize_gzip(orig_p)
                rust_paths.append(mat_p)
                meta_hints.append((orig_p, disp_name, lbl))
            else:
                rust_paths.append(orig_p)
                meta_hints.append((orig_p, disp_name, ""))
        except Exception as exc:
            errors.append((orig_p, str(exc)))

    metas: list[BigFileMeta] = list(mdf_metas)
    if not rust_paths:
        return metas, errors

    rows = CORE.big_open_batch(rust_paths, bigdata_cache_dir())
    for idx, (p, info, err) in enumerate(rows):
        orig_p, disp_name, c_label = meta_hints[idx] if idx < len(meta_hints) else (p, Path(p).name, "")
        if info is not None:
            metas.append(_meta_from_info(p, info, display_name=disp_name, orig_path=orig_p, container_label=c_label))
        else:
            errors.append((orig_p, err or "open failed"))
    return metas, errors


def open_big_files_batch(
    paths_list: list[str | Path],
) -> tuple[list[BigFileMeta], list[tuple[str, str]]]:
    """Open multiple massive files (including subfolders/containers) in parallel natively in Rust."""
    return prepare_and_open_batch(paths_list)


def build_all_indexes(
    paths_list: list[str | Path], build_bloom: bool = True
) -> list[BigFileMeta]:
    """Build Sparse + Block-Bloom indexes across all provided files natively in Rust."""
    strs = [str(p) for p in paths_list]
    if not strs:
        return []
    infos = CORE.big_build_all(strs, bigdata_cache_dir(), build_bloom=build_bloom)
    return [_meta_from_info(info["path"], info) for info in infos]


def read_big_rows(path: str | Path, start_row: int, count: int = 200) -> list[tuple[int, list[str]]]:
    return CORE.big_read_rows(str(path), start_row, count)


def search_big_files(
    paths_list: list[str],
    query: str,
    col_filter: str = "",
    case_sensitive: bool = False,
    whole_word: bool = False,
    regex_mode: bool = False,
    max_results: int = 5000,
) -> BigSearchResponse:
    t0 = time.perf_counter()
    bytes_scanned, raw_hits = CORE.big_search(
        paths_list,
        bigdata_cache_dir(),
        query,
        col_filter=col_filter,
        case_sensitive=case_sensitive,
        whole_word=whole_word,
        regex_mode=regex_mode,
        max_results=max(0, int(max_results)),
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    snap = CORE.big_search_poll(0x7FFF_FFFF)
    names = [Path(p).name for p in paths_list]
    hits = [
        BigSearchHit(
            file_path=paths_list[f_idx],
            file_name=names[f_idx],
            row_number=rnum,
            byte_offset=boff,
            cells=cells,
        )
        for f_idx, rnum, boff, cells in raw_hits
    ]
    return BigSearchResponse(
        query=query,
        hits=hits,
        bytes_scanned=bytes_scanned,
        elapsed_ms=elapsed_ms,
        truncated=(max_results > 0 and len(hits) >= max_results),
        bloom_used=snap["bloom_used"],
        blocks_skipped=snap["blocks_skipped"],
        blocks_total=snap["blocks_total"],
        per_file_hits=snap["per_file_hits"] or [0] * len(paths_list),
    )


def poll_big_search(paths_list: list[str], since_idx: int = 0) -> dict:
    snap = CORE.big_search_poll(since_idx)
    names = [Path(p).name for p in paths_list]
    new_hits = [
        BigSearchHit(
            file_path=paths_list[f_idx] if f_idx < len(paths_list) else "",
            file_name=names[f_idx] if f_idx < len(names) else "",
            row_number=rnum,
            byte_offset=boff,
            cells=cells,
        )
        for f_idx, rnum, boff, cells in snap["new_hits"]
    ]
    snap["new_hits"] = new_hits
    return snap


def cancel_big_search() -> None:
    CORE.big_cancel_search()


def cancel_big_index() -> None:
    CORE.big_cancel_index()


def save_big_edits(path: str | Path, edits: list[tuple[int, list[str]]]) -> int:
    return CORE.big_save_edits(str(path), bigdata_cache_dir(), edits)


def export_decoded_file(path: str | Path, out_path: str | Path) -> int:
    return CORE.big_export_decoded(str(path), bigdata_cache_dir(), str(out_path))


def big_index_progress() -> tuple[int, int, int]:
    return CORE.big_index_progress()
