"""Persian and Arabic text normalization, compound expansion, flexible regex, and stopwords."""
from __future__ import annotations

import re
import unicodedata

from ._native import CORE

# Character translation mapping for Persian/Arabic standardization (Python fallback)
_TRANS_TABLE = str.maketrans({
    # Arabic letters to Persian equivalents
    "ي": "ی",  # Arabic Yeh -> Persian Yeh
    "ى": "ی",  # Alef Maksura -> Persian Yeh
    "ئ": "ی",  # Yeh with Hamza -> Persian Yeh
    "ې": "ی",
    "ك": "ک",  # Arabic Kaf -> Persian Keheh
    "ګ": "ک",
    "ة": "ه",  # Teh Marbuta -> Heh
    "ۀ": "ه",  # Heh with Yeh above -> Heh
    "ھ": "ه",  # Heh Doachashmee -> Heh
    "آ": "ا",  # Alef with Madda -> Alef
    "أ": "ا",  # Alef with Hamza Above -> Alef
    "إ": "ا",  # Alef with Hamza Below -> Alef
    "ٱ": "ا",  # Alef Wasla -> Alef
    "ؤ": "و",  # Waw with Hamza -> Waw
    # Typography and invisible characters
    "ـ": "",   # Tatweel / Kashida -> strip
    "‌": " ",  # ZWNJ (نیم‌فاصله) -> space so tokens match cleanly
    "‍": "",   # ZWJ -> strip
    "‎": "",   # LRM -> strip
    "‏": "",   # RLM -> strip
    "﻿": "",   # Zero-width no-break space -> strip
    "\u00ad": "",  # Soft hyphen -> strip
    # Persian digits to ASCII digits
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    # Arabic digits to ASCII digits
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
})

# Arabic / Persian diacritics (Harakat / Tanween / Tashdid)
_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0610-\u061A\u06D6-\u06ED]")
_SPACES_RE = re.compile(r"[ \t\u00A0]+")
_PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF]")

# Comprehensive Persian stopwords
PERSIAN_STOPWORDS = frozenset("""
از به در با که این آن برای است بود شد یک تا بر هم نیز می دیگر اما اگر یا چون چه هر پس
شدند خواهد شد بر سر روی زیر بین بی بدون خود مانند مثل دارند دارندگان چنین چنان هرگز بسیار خیلی
فقط تنها بلکه ولی حتی شاید باید نباید باشد باشند بوده کرد کرده کردند کرده‌اند کننده
شدن بودن داشتن گفتن رفتن آمدن دیدن دادن گرفتن توانستن دانستن
درباره ضمن میان علیه علی رغم یعنی چند همواره همیشه هیچ
""".split())


def normalize_text(text: str) -> str:
    """Normalize Persian, Arabic, and PDF ligature text for consistent indexing and queries."""
    if not text:
        return ""
    if CORE is not None:
        return CORE.normalize_text(text)
    folded = unicodedata.normalize("NFKC", text)
    translated = folded.translate(_TRANS_TABLE)
    cleaned = _DIACRITICS_RE.sub("", translated)
    return _SPACES_RE.sub(" ", cleaned).strip()


def expand_persian_variants(word: str) -> list[str]:
    """Generate spaced/ZWNJ compound variants for a normalized Persian word.

    Examples:
        "کتابها" -> ["کتاب ها"]
        "میخواهم" -> ["می خواهم"]
    """
    if len(word) < 4 or not _PERSIAN_CHAR_RE.search(word):
        return []
    variants: list[str] = []
    # Common Persian plural / inflection suffixes written without ZWNJ
    for suffix in ("هایی", "هایم", "هایت", "هایش", "های", "ها"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 2:
            stem = word[: -len(suffix)]
            variants.append(f"{stem} {suffix}")
            break
    # Common Persian verbal prefixes written without ZWNJ
    for prefix in ("نمی", "می"):
        if word.startswith(prefix) and len(word) - len(prefix) >= 3:
            rest = word[len(prefix):]
            variants.append(f"{prefix} {rest}")
            break
    return variants


def to_flexible_regex(term_text: str, is_phrase: bool = False, whole_word: bool = False) -> str:
    """Build a regex pattern that matches both original and normalized forms.

    Allows preview highlighting to find words regardless of whether the document
    used Arabic Yeh (ي), Persian Yeh (ی), Arabic Kaf (ك), Persian Keheh (ک),
    half-space (ZWNJ), or regular space.
    """
    words = term_text.split()
    if not words:
        return ""
    word_pats: list[str] = []
    for w in words:
        chars: list[str] = []
        for ch in w:
            if ch in "یيىئې":
                chars.append("[یيىئې]")
            elif ch in "کكګ":
                chars.append("[کكګ]")
            elif ch in "هةۀھ":
                chars.append("[هةۀھ]")
            elif ch in "اآأإٱ":
                chars.append("[اآأإٱ]")
            elif ch in "وؤ":
                chars.append("[وؤ]")
            elif ch in "0123456789":
                p_d = "۰۱۲۳۴۵۶۷۸۹"[int(ch)]
                a_d = "٠١٢٣٤٥٦٧٨٩"[int(ch)]
                chars.append(f"[{ch}{p_d}{a_d}]")
            else:
                chars.append(re.escape(ch))
        word_pats.append("".join(chars))

    sep = r"[\s\u200c]+"  # Match whitespace or ZWNJ
    joined = sep.join(word_pats)
    if is_phrase or whole_word:
        return r"(?<!\w)" + joined + r"(?!\w)"
    return r"(?<!\w)" + joined + (r"\w*" if len(term_text) >= 2 else r"(?!\w)")
