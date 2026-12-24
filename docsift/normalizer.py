"""Persian/Arabic text normalization & variant expansion powered by Rust `docsift_core`."""
from __future__ import annotations

from ._native import CORE

PERSIAN_STOPWORDS = frozenset("""
از به در با که این آن برای است بود شد یک تا بر هم نیز می دیگر اما اگر یا چون چه هر پس
شدند خواهد شد بر سر روی زیر بین بی بدون خود مانند مثل دارند دارندگان چنین چنان هرگز بسیار خیلی
فقط تنها بلکه ولی حتی شاید باید نباید باشد باشند بوده کرد کرده کردند کرده‌اند کننده
شدن بودن داشتن گفتن رفتن آمدن دیدن دادن گرفتن توانستن دانستن
درباره ضمن میان علیه علی رغم یعنی چند همواره همیشه هیچ
""".split())


def normalize_text(text: str) -> str:
    return CORE.normalize_text(text) if text else ""


def expand_persian_variants(word: str) -> list[str]:
    return CORE.expand_persian(word) if word else []


def to_flexible_regex(term_text: str, is_phrase: bool = False, whole_word: bool = False) -> str:
    return CORE.to_flexible_regex(term_text, is_phrase=is_phrase, whole_word=whole_word) if term_text else ""
