"""Persian and Arabic text normalization, flexible regex generation, and stopwords."""
from __future__ import annotations

import re

# Character translation mapping for Persian/Arabic standardization
_TRANS_TABLE = str.maketrans({
    # Arabic letters to Persian equivalents
    "ي": "ی",  # Arabic Yeh -> Persian Yeh
    "ى": "ی",  # Alef Maksura -> Persian Yeh
    "ئ": "ی",  # Yeh with Hamza -> Persian Yeh
    "ك": "ک",  # Arabic Kaf -> Persian Keheh
    "ة": "ه",  # Teh Marbuta -> Heh
    "ۀ": "ه",  # Heh with Yeh above -> Heh
    "آ": "ا",  # Alef with Madda -> Alef
    "أ": "ا",  # Alef with Hamza Above -> Alef
    "إ": "ا",  # Alef with Hamza Below -> Alef
    "ٱ": "ا",  # Alef Wasla -> Alef
    # Typography and invisible characters
    "ـ": "",   # Tatweel / Kashida -> strip
    "‌": " ",  # ZWNJ (نیم‌فاصله) -> space so tokens match cleanly
    "‍": "",   # ZWJ -> strip
    "‎": "",   # LRM -> strip
    "‏": "",   # RLM -> strip
    "﻿": "",   # Zero-width no-break space -> strip
    # Persian digits to ASCII digits
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    # Arabic digits to ASCII digits
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
})

# Arabic / Persian diacritics (Harakat / Tanween / Tashdid)
_DIACRITICS_RE = re.compile(r"[ً-ٰٟ]")
_SPACES_RE = re.compile(r"[ \t ]+")

# Comprehensive Persian stopwords
PERSIAN_STOPWORDS = frozenset("""
از به در با که این آن برای است بود شد یک تا بر هم نیز می دیگر اما اگر یا چون چه هر پس
شدند خواهد شد بر سر روی زیر بین بی بدون خود مانند مثل دارند دارندگان چنین چنان هرگز بسیار خیلی
فقط تنها بلکه ولی حتی شاید باید نباید باشد باشند بوده کرد کرده کردند کرده‌اند کننده
شدن بودن داشتن گفتن رفتن آمدن دیدن دادن گرفتن توانستن دانستن
درباره ضمن میان علیه علی رغم یعنی چند همواره همیشه هیچ
""".split())


def normalize_text(text: str) -> str:
    """Normalize Persian and Arabic text for consistent search indexing and queries.

    Leaves English letters, numbers, and punctuation intact while folding
    Arabic letter variants (ي/ك/ة/أ/إ) into standard Persian forms, removing
    diacritics and tatweel, and normalizing digits.
    """
    if not text:
        return ""
    translated = text.translate(_TRANS_TABLE)
    cleaned = _DIACRITICS_RE.sub("", translated)
    return _SPACES_RE.sub(" ", cleaned).strip()


def to_flexible_regex(term_text: str, is_phrase: bool = False) -> str:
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
            if ch in "یيىئ":
                chars.append("[یيىئ]")
            elif ch in "کك":
                chars.append("[کك]")
            elif ch in "هةۀ":
                chars.append("[هةۀ]")
            elif ch in "اآأإٱ":
                chars.append("[اآأإٱ]")
            elif ch in "0123456789":
                p_d = "۰۱۲۳۴۵۶۷۸۹"[int(ch)]
                a_d = "٠١٢٣٤٥٦٧٨٩"[int(ch)]
                chars.append(f"[{ch}{p_d}{a_d}]")
            else:
                chars.append(re.escape(ch))
        word_pats.append("".join(chars))

    sep = r"[\s‌]+"  # Match whitespace or ZWNJ
    joined = sep.join(word_pats)
    if is_phrase:
        return r"(?<!\w)" + joined + r"(?!\w)"
    return r"(?<!\w)" + joined + (r"\w*" if len(term_text) >= 2 else r"(?!\w)")
