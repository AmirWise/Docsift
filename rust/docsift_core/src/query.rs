use crate::text::{expand_persian_variants_rs, normalize_text};

#[derive(Debug, Clone)]
pub struct QueryTerm {
    pub text: String,
    pub raw_text: String,
    pub phrase: bool,
    pub negated: bool,
    pub is_or: bool,
    pub column: String,
    pub near_dist: i32, // -1 if not NEAR
}

fn is_word_tok_char(c: char) -> bool {
    c.is_alphanumeric()
}

fn normalise_words(raw: &str, keep_case: bool) -> String {
    let input = if keep_case {
        raw.to_string()
    } else {
        raw.to_lowercase()
    };
    let norm = normalize_text(&input);
    let mut words = Vec::new();
    let mut cur = String::new();
    for ch in norm.chars() {
        if is_word_tok_char(ch) {
            cur.push(ch);
        } else if !cur.is_empty() {
            words.push(std::mem::take(&mut cur));
        }
    }
    if !cur.is_empty() {
        words.push(cur);
    }
    words.join(" ")
}

/// Parse user search input into structured `QueryTerm` items.
pub fn parse_query_rs(raw: &str) -> Vec<QueryTerm> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Vec::new();
    }

    let chars: Vec<char> = trimmed.chars().collect();
    let n = chars.len();
    let mut i = 0usize;
    let mut terms: Vec<QueryTerm> = Vec::new();

    while i < n {
        while i < n && chars[i].is_whitespace() {
            i += 1;
        }
        if i >= n {
            break;
        }

        // Check NEAR(...) safely on UTF-8 byte boundary
        let rem: String = chars[i..].iter().collect();
        if rem.as_bytes().len() >= 5 && rem.as_bytes()[..5].eq_ignore_ascii_case(b"NEAR(") {
            if let Some(close_rel) = rem[5..].find(')') {
                let inner = &rem[5..5 + close_rel];
                let mut parts = inner.splitn(2, ',');
                let p0 = parts.next().unwrap_or("").trim();
                let p1 = parts.next().unwrap_or("").trim();
                let words = normalise_words(p0, false);
                let raw_words = normalise_words(p0, true);
                let dist = p1.parse::<i32>().unwrap_or(10).clamp(1, 100);
                if !words.is_empty() {
                    let is_multi = words.contains(' ');
                    terms.push(QueryTerm {
                        text: words,
                        raw_text: raw_words,
                        phrase: false,
                        negated: false,
                        is_or: false,
                        column: String::new(),
                        near_dist: if is_multi { dist } else { -1 },
                    });
                }
                i += 5 + close_rel + 1;
                continue;
            }
        }

        // Quoted phrase "..."
        if chars[i] == '"' {
            let start = i + 1;
            let mut end = start;
            while end < n && chars[end] != '"' {
                end += 1;
            }
            if end < n {
                let phrase_raw: String = chars[start..end].iter().collect();
                let text = normalise_words(&phrase_raw, false);
                if !text.is_empty() {
                    terms.push(QueryTerm {
                        text,
                        raw_text: normalise_words(&phrase_raw, true),
                        phrase: true,
                        negated: false,
                        is_or: false,
                        column: String::new(),
                        near_dist: -1,
                    });
                }
                i = end + 1;
                continue;
            }
        }

        // Bare token until whitespace
        let start = i;
        while i < n && !chars[i].is_whitespace() {
            i += 1;
        }
        let mut bare: String = chars[start..i].iter().collect();

        if bare == "OR" {
            if terms.last().is_some_and(|t| !t.is_or) {
                terms.push(QueryTerm {
                    text: String::new(),
                    raw_text: String::new(),
                    phrase: false,
                    negated: false,
                    is_or: true,
                    column: String::new(),
                    near_dist: -1,
                });
            }
            continue;
        }

        let negated = bare.starts_with('-') && bare.len() > 1;
        if negated {
            bare = bare[1..].to_string();
        }

        let mut column = String::new();
        for prefix in ["name:", "title:", "body:"] {
            if bare.as_bytes().len() >= prefix.len()
                && bare.as_bytes()[..prefix.len()].eq_ignore_ascii_case(prefix.as_bytes())
            {
                column = prefix[..prefix.len() - 1].to_string();
                bare = bare[prefix.len()..].to_string();
                break;
            }
        }

        bare = bare.trim_matches('"').to_string();
        let text = normalise_words(&bare, false);
        if !text.is_empty() {
            terms.push(QueryTerm {
                text,
                raw_text: normalise_words(&bare, true),
                phrase: false,
                negated,
                is_or: false,
                column,
                near_dist: -1,
            });
        }
    }

    while terms.last().is_some_and(|t| t.is_or) {
        terms.pop();
    }
    terms
}

#[inline]
fn quote_fts(s: &str) -> String {
    format!("\"{}\"", s.replace('"', "\"\""))
}

pub fn build_match_rs(
    terms: &[QueryTerm],
    expansions: &[(String, Vec<String>)],
    whole_word: bool,
    persian_expand: bool,
) -> String {
    let mut positive: Vec<String> = Vec::new();
    let mut negative: Vec<String> = Vec::new();
    let mut pending_or = false;

    for term in terms {
        if term.is_or {
            pending_or = true;
            continue;
        }
        let col = if term.column.is_empty() {
            String::new()
        } else {
            format!("{}:", term.column)
        };
        if term.negated {
            negative.push(format!("{col}{}", quote_fts(&term.text)));
            continue;
        }
        if !positive.is_empty() {
            positive.push(if pending_or { "OR" } else { "AND" }.to_string());
        }

        let expr = if term.near_dist >= 0 {
            let toks: Vec<String> = term.text.split_whitespace().map(quote_fts).collect();
            format!("{col}NEAR({}, {})", toks.join(" "), term.near_dist)
        } else if term.phrase {
            format!("{col}{}", quote_fts(&term.text))
        } else {
            let mut base = format!("{col}{}", quote_fts(&term.text));
            if !whole_word && term.text.chars().count() >= 2 {
                base.push('*');
            }
            let mut extras: Vec<String> = Vec::new();
            if persian_expand && !term.phrase && term.near_dist < 0 && !term.text.contains(' ') {
                for v in expand_persian_variants_rs(&term.text) {
                    extras.push(format!("{col}{}", quote_fts(&v)));
                }
            }
            if let Some((_, alts)) = expansions.iter().find(|(k, _)| k == &term.text) {
                for a in alts {
                    extras.push(format!("{col}{}", quote_fts(a)));
                }
            }
            if extras.is_empty() {
                base
            } else {
                let mut all = vec![base];
                all.extend(extras);
                format!("({})", all.join(" OR "))
            }
        };

        positive.push(expr);
        pending_or = false;
    }

    if positive.is_empty() {
        return String::new();
    }
    let m = positive.join(" ");
    if negative.is_empty() {
        m
    } else {
        format!("({m}) NOT {}", negative.join(" NOT "))
    }
}

/// Build flexible Python-compatible regex pattern for highlighting Persian/Arabic/Latin variants.
pub fn to_flexible_regex_rs(term_text: &str, is_phrase: bool, whole_word: bool) -> String {
    let words: Vec<&str> = term_text.split_whitespace().collect();
    if words.is_empty() {
        return String::new();
    }
    let mut word_pats = Vec::with_capacity(words.len());
    for w in words {
        let mut pat = String::new();
        for ch in w.chars() {
            match ch {
                'ی' | 'ي' | 'ى' | 'ئ' | 'ې' => pat.push_str("[یيىئې]"),
                'ک' | 'ك' | 'ګ' => pat.push_str("[کكګ]"),
                'ه' | 'ة' | 'ۀ' | 'ھ' => pat.push_str("[هةۀھ]"),
                'ا' | 'آ' | 'أ' | 'إ' | 'ٱ' => pat.push_str("[اآأإٱ]"),
                'و' | 'ؤ' => pat.push_str("[وؤ]"),
                '0'..='9' => {
                    let idx = (ch as u32 - '0' as u32) as usize;
                    let p = char::from_u32(0x06F0 + idx as u32).unwrap();
                    let a = char::from_u32(0x0660 + idx as u32).unwrap();
                    pat.push('[');
                    pat.push(ch);
                    pat.push(p);
                    pat.push(a);
                    pat.push(']');
                }
                '\\' | '.' | '+' | '*' | '?' | '(' | ')' | '|' | '[' | ']' | '{' | '}' | '^' | '$' | '-' => {
                    pat.push('\\');
                    pat.push(ch);
                }
                _ => pat.push(ch),
            }
        }
        word_pats.push(pat);
    }

    let joined = word_pats.join(r"[\s\u200c]+");
    if is_phrase || whole_word {
        format!(r"(?<!\w){joined}(?!\w)")
    } else if term_text.chars().count() >= 2 {
        format!(r"(?<!\w){joined}\w*")
    } else {
        format!(r"(?<!\w){joined}(?!\w)")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_query_parse_and_build() {
        let t = parse_query_rs("sqlite index");
        assert_eq!(build_match_rs(&t, &[], false, false), "\"sqlite\"* AND \"index\"*");

        let t2 = parse_query_rs("python -snake");
        assert_eq!(build_match_rs(&t2, &[], false, false), "(\"python\"*) NOT \"snake\"");

        let t3 = parse_query_rs("NEAR(cat dog, 4)");
        assert_eq!(build_match_rs(&t3, &[], false, false), "NEAR(\"cat\" \"dog\", 4)");

        let t4 = parse_query_rs("بانکی");
        assert_eq!(build_match_rs(&t4, &[], false, true), "\"بانکی\"*");
    }
}
