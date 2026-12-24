"""High-level Big Data / Multi-GB Database service and data types backed by Rust `docsift_core`."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from . import paths
from ._native import CORE

BIGDATA_EXTENSIONS = frozenset({".csv", ".tsv", ".jsonl", ".ndjson", ".log", ".txt", ".sql"})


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


def _meta_from_info(p: str, info: dict) -> BigFileMeta:
    return BigFileMeta(
        path=p,
        name=Path(p).name,
        file_size=info["file_size"],
        total_rows=info["total_rows"],
        delimiter=info["delimiter"],
        is_jsonl=info["is_jsonl"],
        fully_indexed=info["fully_indexed"],
        has_bloom=info.get("has_bloom", False),
        headers=info["headers"],
    )


def open_big_file(path: str | Path, build_full: bool = False, build_bloom: bool = False) -> BigFileMeta:
    p = str(path)
    info = CORE.big_open(p, bigdata_cache_dir(), build_full=build_full, build_bloom=build_bloom)
    return _meta_from_info(p, info)


def open_big_files_batch(
    paths_list: list[str | Path],
) -> tuple[list[BigFileMeta], list[tuple[str, str]]]:
    """Open multiple massive files in parallel natively in Rust."""
    strs = [str(p) for p in paths_list]
    if not strs:
        return [], []
    rows = CORE.big_open_batch(strs, bigdata_cache_dir())
    metas: list[BigFileMeta] = []
    errors: list[tuple[str, str]] = []
    for p, info, err in rows:
        if info is not None:
            metas.append(_meta_from_info(p, info))
        else:
            errors.append((p, err or "open failed"))
    return metas, errors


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


def big_index_progress() -> tuple[int, int, int]:
    return CORE.big_index_progress()
