use std::cmp::Reverse;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use std::thread;

use crate::text::count_and_snippet_flexible;

/// Check whether a pattern uses only the fast panic-free subset supported natively in Rust.
pub fn is_fast_regex(pattern: &str) -> bool {
    !pattern.is_empty()
        && !pattern.contains('[')
        && !pattern.contains(']')
        && !pattern.contains('(')
        && !pattern.contains(')')
        && !pattern.contains('{')
        && !pattern.contains('}')
}

#[inline]
fn char_matches(pc: char, escaped: bool, tc: char) -> bool {
    if escaped {
        return match pc {
            'd' => tc.is_ascii_digit(),
            'w' => tc.is_alphanumeric() || tc == '_',
            's' => tc.is_whitespace(),
            _ => pc == tc,
        };
    }
    if pc == '.' {
        return tc != '\n';
    }
    pc == tc
}

fn match_len(pat: &[char], text: &[char], anchored_end: bool) -> Option<usize> {
    if pat.is_empty() {
        return if !anchored_end || text.is_empty() {
            Some(0)
        } else {
            None
        };
    }
    let (escaped, atom_c, step) = if pat[0] == '\\' && pat.len() >= 2 {
        (true, pat[1], 2)
    } else {
        (false, pat[0], 1)
    };

    if pat.len() > step && matches!(pat[step], '*' | '+' | '?') {
        let quant = pat[step];
        let rest_pat = &pat[step + 1..];
        if quant == '?' {
            if !text.is_empty() && char_matches(atom_c, escaped, text[0]) {
                if let Some(sub) = match_len(rest_pat, &text[1..], anchored_end) {
                    return Some(1 + sub);
                }
            }
            return match_len(rest_pat, text, anchored_end);
        }
        let min_rep = usize::from(quant == '+');
        let mut count = 0usize;
        while count < text.len() && char_matches(atom_c, escaped, text[count]) {
            count += 1;
        }
        for k in (min_rep..=count).rev() {
            if let Some(sub) = match_len(rest_pat, &text[k..], anchored_end) {
                return Some(k + sub);
            }
        }
        return None;
    }

    if !text.is_empty() && char_matches(atom_c, escaped, text[0]) {
        return match_len(&pat[step..], &text[1..], anchored_end).map(|s| 1 + s);
    }
    None
}

/// Find `(char_start, char_end)` spans for fast regex pattern across `text`.
fn find_regex_spans(pattern: &str, text: &str, case_sensitive: bool) -> Vec<(usize, usize)> {
    let t_str = if case_sensitive {
        text.to_string()
    } else {
        text.to_lowercase()
    };
    let t_chars: Vec<char> = t_str.chars().collect();
    let mut alts: Vec<(bool, bool, Vec<char>)> = Vec::new();
    for raw_alt in pattern.split('|') {
        let p_str = if case_sensitive {
            raw_alt.to_string()
        } else {
            raw_alt.to_lowercase()
        };
        let a_s = p_str.starts_with('^');
        let a_e = p_str.ends_with('$');
        let trim = p_str.trim_start_matches('^').trim_end_matches('$');
        let p_chars: Vec<char> = trim.chars().collect();
        if !p_chars.is_empty() {
            alts.push((a_s, a_e, p_chars));
        }
    }
    if alts.is_empty() || t_chars.is_empty() {
        return Vec::new();
    }

    let mut spans = Vec::new();
    let mut i = 0usize;
    while i < t_chars.len() {
        let mut matched: Option<usize> = None;
        for (a_s, a_e, p_chars) in &alts {
            if *a_s && i > 0 {
                continue;
            }
            if let Some(len) = match_len(p_chars, &t_chars[i..], *a_e) {
                if len > 0 {
                    matched = Some(len);
                    break;
                }
            }
        }
        if let Some(len) = matched {
            spans.push((i, i + len));
            i += len;
        } else {
            i += 1;
        }
    }
    spans
}

fn build_regex_snippet(orig: &str, spans: &[(usize, usize)], max_words: usize) -> String {
    if spans.is_empty() {
        return orig.split_whitespace().take(max_words).collect::<Vec<_>>().join(" ");
    }
    let chars: Vec<char> = orig.chars().collect();
    let (fs, fe) = spans[0];
    let win_start = fs.saturating_sub(70);
    let win_end = (fe + 140).min(chars.len());

    let mut out = String::new();
    if win_start > 0 {
        out.push_str("…");
    }
    let mut cur = win_start;
    for &(s, e) in spans {
        if e <= win_start || s >= win_end {
            continue;
        }
        let cs = s.max(win_start);
        let ce = e.min(win_end);
        if cs > cur {
            out.extend(&chars[cur..cs]);
        }
        out.push('\x01');
        out.extend(&chars[cs..ce]);
        out.push('\x02');
        cur = ce;
    }
    if cur < win_end {
        out.extend(&chars[cur..win_end]);
    }
    if win_end < chars.len() {
        out.push_str("…");
    }
    out
}

pub struct DocRegexInput {
    pub doc_id: i64,
    pub name: String,
    pub body: String,
}

pub struct DocRegexHit {
    pub doc_id: i64,
    pub hits: usize,
    pub snippet: String,
}

/// Parallel multi-threaded batch regex search over pre-filtered documents.
pub fn batch_regex_search(
    pattern: &str,
    case_sensitive: bool,
    whole_word: bool,
    limit: usize,
    docs: &[DocRegexInput],
) -> Vec<DocRegexHit> {
    if docs.is_empty() || pattern.is_empty() {
        return Vec::new();
    }
    let next_i = AtomicUsize::new(0);
    let hits_mutex: Mutex<Vec<DocRegexHit>> = Mutex::new(Vec::new());
    let workers = thread::available_parallelism()
        .map(|n| n.get().clamp(2, 8))
        .unwrap_or(4)
        .min(docs.len());

    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| {
                let mut local = Vec::new();
                loop {
                    let i = next_i.fetch_add(1, Ordering::Relaxed);
                    if i >= docs.len() {
                        break;
                    }
                    let d = &docs[i];
                    let name_spans = find_regex_spans(pattern, &d.name, case_sensitive);
                    let mut body_spans = find_regex_spans(pattern, &d.body, case_sensitive);
                    if whole_word {
                        let bchars: Vec<char> = d.body.chars().collect();
                        body_spans.retain(|&(s, e)| {
                            let left_ok = s == 0 || !(bchars[s - 1].is_alphanumeric() || bchars[s - 1] == '_');
                            let right_ok = e >= bchars.len() || !(bchars[e].is_alphanumeric() || bchars[e] == '_');
                            left_ok && right_ok
                        });
                    }
                    let total = name_spans.len() + body_spans.len();
                    if total > 0 {
                        let snippet = build_regex_snippet(&d.body, &body_spans, 40);
                        local.push(DocRegexHit {
                            doc_id: d.doc_id,
                            hits: total,
                            snippet,
                        });
                    }
                }
                if !local.is_empty() {
                    hits_mutex.lock().unwrap().append(&mut local);
                }
            });
        }
    });

    let mut out = hits_mutex.into_inner().unwrap();
    out.sort_by_key(|h| Reverse(h.hits));
    if limit > 0 && out.len() > limit {
        out.truncate(limit);
    }
    out
}

/// Parallel batch term-hit counting and snippet generation (used for case-sensitive filtering).
pub fn batch_count_and_snippet(
    specs: &[(String, bool, bool)],
    case_sensitive: bool,
    max_words: usize,
    docs: &[(i64, String)],
) -> Vec<(i64, usize, String)> {
    if docs.is_empty() || specs.is_empty() {
        return Vec::new();
    }
    let term_refs: Vec<(&str, bool, bool)> = specs
        .iter()
        .map(|(s, p, w)| (s.as_str(), *p, *w))
        .collect();
    let next_i = AtomicUsize::new(0);
    let results: Mutex<Vec<(i64, usize, String)>> = Mutex::new(Vec::new());
    let workers = thread::available_parallelism()
        .map(|n| n.get().clamp(2, 8))
        .unwrap_or(4)
        .min(docs.len());

    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| {
                let mut local = Vec::new();
                loop {
                    let i = next_i.fetch_add(1, Ordering::Relaxed);
                    if i >= docs.len() {
                        break;
                    }
                    let (doc_id, ref text) = docs[i];
                    let (cnt, snip) = count_and_snippet_flexible(
                        text,
                        &term_refs,
                        case_sensitive,
                        max_words,
                    );
                    if cnt > 0 {
                        local.push((doc_id, cnt, snip));
                    }
                }
                if !local.is_empty() {
                    results.lock().unwrap().append(&mut local);
                }
            });
        }
    });

    results.into_inner().unwrap()
}
