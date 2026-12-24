"""Re-export from docsift.normalizer to prevent circular imports."""
from ..normalizer import (
    PERSIAN_STOPWORDS,
    expand_persian_variants,
    normalize_text,
    to_flexible_regex,
)

__all__ = [
    "PERSIAN_STOPWORDS",
    "expand_persian_variants",
    "normalize_text",
    "to_flexible_regex",
]
