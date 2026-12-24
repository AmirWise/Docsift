from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator, Sequence, TypeVar

from ._native import CORE
from .i18n import tr

T = TypeVar("T")


def clean_text(text: str) -> str:
    return CORE.clean_text(text) if text else ""


def word_count(text: str) -> int:
    return CORE.word_count(text) if text else 0


def content_hash(data: bytes) -> str:
    return CORE.content_hash(data)


def human_size(num: float) -> str:
    if num < 1024:
        return f"{int(num)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        num /= 1024
        if num < 1024 or unit == "TB":
            return f"{num:.1f} {unit}" if num < 10 else f"{num:.0f} {unit}"
    return f"{num:.0f} TB"


def format_date(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d %b %Y, %H:%M")


def relative_time(ts: float, now: float | None = None) -> str:
    diff = (now if now is not None else time.time()) - ts
    if diff < 45:
        return tr("just_now")
    if diff < 3600:
        return tr("min_ago", min=int(diff // 60))
    if diff < 86400:
        hours = int(diff // 3600)
        return tr("hours_ago", hours=hours, plural="" if hours == 1 else "s")
    if diff < 7 * 86400:
        days = int(diff // 86400)
        return tr("days_ago", days=days, plural="" if days == 1 else "s")
    if diff < 30 * 86400:
        weeks = int(diff // (7 * 86400))
        return tr("weeks_ago", weeks=weeks, plural="" if weeks == 1 else "s")
    return datetime.fromtimestamp(ts).strftime("%d %b %Y")


def shorten_home(path: str | Path) -> str:
    text = str(path)
    home = str(Path.home())
    if text.startswith(home):
        return "~" + text[len(home):]
    return text


def chunked(items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


def prune_nested(paths: Iterable[Path]) -> list[Path]:
    ordered = sorted({p.resolve() for p in paths}, key=lambda p: len(p.parts))
    kept: list[Path] = []
    for p in ordered:
        if any(p == k or k in p.parents for k in kept):
            continue
        kept.append(p)
    return kept
