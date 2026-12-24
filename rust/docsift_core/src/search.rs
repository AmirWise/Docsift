use rayon::prelude::*;
use regex::{Regex, RegexBuilder};

use crate::text::normalize_text;

/// Convert a UTF-8 byte offset in `text` to a Python character (Unicode scalar) index.
#[inline]
fn build_byte_to_char(text: &str, max_byte: usize) -> Vec<usize> {
    let limit = max_byte.min(text.len());
    let mut map = vec![0usize; limit + 1];
    let mut char_idx = 0usize;
    for (byte_idx, ch) in text.char_indices() {
        if byte_idx > limit {
            break;
        }
        let end = (byte_idx + ch.len_utf8()).min(limit);
        for slot in &mut map[byte_idx..end] {
            *slot = char_idx;
        }
        char_idx += 1;
    }
    map[limit] = char_idx;
    map
}

/// Find non-overlapping highlight spans `(char_start, char_end)` in `text` for the given regex patterns.
pub fn find_highlight_spans(
    text: &str,
    patterns: &[String],
    max_spans: usize,
    case_sensitive: bool,
) -> Vec<(usize, usize)> {
    if text.is_empty() || patterns.is_empty() || max_spans == 0 {
        return Vec::new();
    }

    let mut byte_spans: Vec<(usize, usize)> = Vec::new();
    for pat_str in patterns {
        if pat_str.is_empty() {
            continue;
        }
        let Ok(re) = RegexBuilder::new(pat_str)
            .case_insensitive(!case_sensitive)
            .build()
        else {
            continue;
        };
        for m in re.find_iter(text) {
            if m.start() < m.end() {
                byte_spans.push((m.start(), m.end()));
                if byte_spans.len() >= max_spans * 2 {
                    break;
                }
            }
        }
        if byte_spans.len() >= max_spans * 2 {
            break;
        }
    }

    if byte_spans.is_empty() {
        return Vec::new();
    }

    byte_spans.sort_unstable();
    let mut merged: Vec<(usize, usize)> = Vec::with_capacity(byte_spans.len().min(max_spans));
    for (s, e) in byte_spans {
        if let Some(last) = merged.last_mut() {
            if s < last.1 {
                if e > last.1 {
                    last.1 = e;
                }
                continue;
            }
        }
        merged.push((s, e));
        if merged.len() >= max_spans {
            break;
        }
    }

    let max_byte = merged.iter().map(|&(_, e)| e).max().unwrap_or(0);
    let b2c = build_byte_to_char(text, max_byte);

    merged
        .into_iter()
        .map(|(s, e)| (b2c[s], b2c[e]))
        .collect()
}

/// Extract a snippet around the first match using `\x01...\x02` markers, plus total hit count.
pub fn count_and_snippet(
    text: &str,
    patterns: &[String],
    case_sensitive: bool,
    snippet_radius: usize,
) -> (usize, String) {
    if text.is_empty() {
        return (0, String::new());
    }
    let compiled: Vec<Regex> = patterns
        .iter()
        .filter(|p| !p.is_empty())
        .filter_map(|p| {
            RegexBuilder::new(p)
                .case_insensitive(!case_sensitive)
                .build()
                .ok()
        })
        .collect();

    if compiled.is_empty() {
        let preview: String = text.chars().take(200).collect();
        return (0, preview);
    }

    let mut spans: Vec<(usize, usize)> = Vec::new();
    for re in &compiled {
        for m in re.find_iter(text) {
            if m.start() < m.end() {
                spans.push((m.start(), m.end()));
                if spans.len() >= 1000 {
                    break;
                }
            }
        }
    }

    if spans.is_empty() {
        let preview: String = text.chars().take(200).collect();
        return (0, preview);
    }

    spans.sort_unstable();
    let mut merged: Vec<(usize, usize)> = Vec::new();
    for (s, e) in spans {
        if let Some(last) = merged.last_mut() {
            if s < last.1 {
                if e > last.1 {
                    last.1 = e;
                }
                continue;
            }
        }
        merged.push((s, e));
    }

    let hits = merged.len();
    let (first_s, first_e) = merged[0];

    // Window around first match on valid char boundaries
    let mut win_start = first_s.saturating_sub(snippet_radius);
    while win_start > 0 && !text.is_char_boundary(win_start) {
        win_start -= 1;
    }
    let mut win_end = (first_e + snippet_radius * 2).min(text.len());
    while win_end < text.len() && !text.is_char_boundary(win_end) {
        win_end += 1;
    }

    let mut snippet = String::new();
    if win_start > 0 {
        snippet.push_str("… ");
    }
    let mut cursor = win_start;
    for &(s, e) in &merged {
        if e <= win_start {
            continue;
        }
        if s >= win_end {
            break;
        }
        let s_clamped = s.max(win_start);
        let e_clamped = e.min(win_end);
        if s_clamped > cursor {
            snippet.push_str(&text[cursor..s_clamped]);
        }
        snippet.push('\x01');
        snippet.push_str(&text[s_clamped..e_clamped]);
        snippet.push('\x02');
        cursor = e_clamped;
    }
    if cursor < win_end {
        snippet.push_str(&text[cursor..win_end]);
    }
    if win_end < text.len() {
        snippet.push_str(" …");
    }

    (hits, snippet)
}

/// Parallel regex search across indexed `(doc_id, name, body)` tuples.
pub fn regex_search_docs(
    docs: &[(i64, String, String)],
    pattern: &str,
    case_sensitive: bool,
    whole_word: bool,
    max_matches: usize,
) -> Result<Vec<(i64, usize, String)>, String> {
    let final_pat = if whole_word {
        format!(r"\b(?:{pattern})\b")
    } else {
        pattern.to_string()
    };
    let re = RegexBuilder::new(&final_pat)
        .case_insensitive(!case_sensitive)
        .build()
        .map_err(|e| format!("Invalid regex: {e}"))?;

    let pat_vec = vec![final_pat];
    let mut results: Vec<(i64, usize, String)> = docs
        .par_iter()
        .filter_map(|(id, name, body)| {
            let name_hits = re.find_iter(name).count();
            let (body_hits, snip) = if re.is_match(body) {
                count_and_snippet(body, &pat_vec, case_sensitive, 70)
            } else {
                (0, String::new())
            };
            let total_hits = name_hits + body_hits;
            if total_hits == 0 {
                return None;
            }
            let final_snip = if !snip.is_empty() {
                snip
            } else {
                let norm_preview: String = normalize_text(body).chars().take(180).collect();
                norm_preview
            };
            Some((*id, total_hits, final_snip))
        })
        .collect();

    results.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    results.truncate(max_matches);
    Ok(results)
}
