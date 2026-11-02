"""Re-export from docsift.normalizer to prevent circular imports."""
from ..normalizer import PERSIAN_STOPWORDS, normalize_text, to_flexible_regex

__all__ = ["PERSIAN_STOPWORDS", "normalize_text", "to_flexible_regex"]
