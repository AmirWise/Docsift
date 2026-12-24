"""'Related files': TF-IDF similarity scoring delegated to Rust `docsift_core`."""
from __future__ import annotations

from .._native import CORE
from ..normalizer import PERSIAN_STOPWORDS
from ..storage import Database

_ENGLISH_STOPWORDS = frozenset("""
a about above after again against all also am an and any are aren't as at be because been before being
below between both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during
each few for from further had hadn't has hasn't have haven't having he he'd he'll he's her here here's hers
herself him himself his how how's i i'd i'll i'm i've if in into is isn't it it's its itself let's me more
most mustn't my myself no nor not of off on once only or other ought our ours ourselves out over own same
shan't she she'd she'll she's should shouldn't so some such than that that's the their theirs them themselves
then there there's these they they'd they'll they're they've this those through to too under until up very
was wasn't we we'd we'll we're we've were weren't what what's when when's where where's which while who who's
whom why why's with won't would wouldn't you you'd you'll you're you've your yours yourself yourselves
will just like get got one two also may might must shall still even much many new use used using make made
""".split())

STOPWORDS = _ENGLISH_STOPWORDS | PERSIAN_STOPWORDS


def key_terms(text: str, db: Database, count: int = 12, candidates: int = 80) -> list[str]:
    top = CORE.term_freq(text, STOPWORDS, candidates)
    if not top:
        return []
    doc_counts = db.term_doc_counts([w for w, _ in top])
    total_docs = max(db.document_count(), 1)
    return CORE.extract_key_terms(text, STOPWORDS, doc_counts, total_docs, count)
