"""Walk folders via parallel Rust `CORE.scan_roots`."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, Iterator

from .._native import CORE
from ..models import FileEntry


def scan(
    roots: Iterable[Path],
    extensions: frozenset[str] | set[str],
    excluded_dirs: set[str],
    should_stop: Callable[[], bool] = lambda: False,
) -> Iterator[FileEntry]:
    root_list = [Path(r) for r in roots if Path(r).is_dir()]
    if not root_list or should_stop():
        return
    raw_entries = CORE.scan_roots([str(r) for r in root_list], list(extensions), list(excluded_dirs), 0)
    for path_str, root_str, size, mtime in raw_entries:
        if should_stop():
            return
        yield FileEntry(path=Path(path_str), root=Path(root_str), size=size, mtime=mtime)
