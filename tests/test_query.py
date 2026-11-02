import re

from docsift.search.query import build_match, highlight_patterns, parse_query


def match(text: str) -> str:
    return build_match(parse_query(text))


def test_words_become_prefix_terms():
    assert match("sqlite index") == '"sqlite"* AND "index"*'


def test_phrase_is_kept_exact():
    assert match('"full text" search') == '"full text" AND "search"*'


def test_negation_uses_binary_not():
    assert match("python -snake") == '("python"*) NOT "snake"'


def test_or_between_terms():
    assert match("cat OR dog") == '"cat"* OR "dog"*'


def test_only_negations_gives_empty_match():
    assert match("-nothing") == ""


def test_punctuation_is_split_like_the_tokenizer():
    # "e-mail" should behave like the phrase "e mail" with a prefix on the last token
    assert match("e-mail") == '"e mail"*'


def test_unbalanced_quote_while_typing():
    assert match('"half typed') == '"half"* AND "typed"*'


def test_single_char_has_no_prefix():
    assert match("a") == '"a"'


def test_expansions_are_ored_in():
    terms = parse_query("recieve")
    assert build_match(terms, {"recieve": ["receive"]}) == '("recieve"* OR "receive")'


def test_highlight_patterns_match_prefixes_and_phrases():
    terms = parse_query('"exit code" index')
    patterns = [re.compile(p, re.I) for p in highlight_patterns(terms)]
    text = "The exit   code was 1 while indexing."
    hits = sorted(m.group(0).lower() for p in patterns for m in p.finditer(text))
    assert hits == ["exit   code", "indexing"]
