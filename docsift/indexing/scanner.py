"""Walk folders and yield candidate files.

Uses os.scandir directly rather than Path.rglob: it's noticeably faster on
big trees because the dir-entry type and stat come back from one syscall.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Iterable, Iterator

from ..models import FileEntry


def scan(
    roots: Iterable[Path],
    extensions: frozenset[str] | set[str],
    excluded_dirs: set[str],
    should_stop: Callable[[], bool] = lambda: False,
) -> Iterator[FileEntry]:
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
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
