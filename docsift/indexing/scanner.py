"""Walk folders and yield candidate files.

Uses the multi-threaded Rust scanner (`CORE.scan_roots`) when available,
falling back to `os.scandir` in pure Python.
"""
from __future__ import annotations

import os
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
    if not root_list:
        return

    if CORE is not None and not should_stop():
        raw_entries = CORE.scan_roots(
            [str(r) for r in root_list],
            list(extensions),
            list(excluded_dirs),
            0,  # let Indexer track skipped (empty / oversized) files accurately
        )
        for path_str, root_str, size, mtime in raw_entries:
            if should_stop():
                return
            yield FileEntry(path=Path(path_str), root=Path(root_str), size=size, mtime=mtime)
        return

    for root in root_list:
        stack = [str(root)]
        while stack:
            current = stack.pop()
            try:
                it = os.scandir(current)
            except OSError:
                continue
            with it:
                for entry in it:
                    if should_stop():
                        return
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name.startswith(".") or name in excluded_dirs:
                                continue
                            stack.append(entry.path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in extensions or name.startswith(("~$", ".")):
                            continue
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    yield FileEntry(path=Path(entry.path), root=root, size=st.st_size, mtime=st.st_mtime)
