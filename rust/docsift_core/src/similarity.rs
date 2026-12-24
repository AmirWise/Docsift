use std::collections::{HashMap, HashSet};

use crate::text::normalize_text;

/// Compute TF-IDF key terms in pure Rust given `(term, doc_freq)` collection counts.
pub fn extract_key_terms_rs(
    text: &str,
    stopwords: &HashSet<&str>,
    doc_counts: &HashMap<&str, i64>,
    total_docs: i64,
    count: usize,
) -> Vec<String> {
    if text.is_empty() || count == 0 {
        return Vec::new();
    }

    let norm = normalize_text(text).to_lowercase();
    let mut tf_map: HashMap<String, usize> = HashMap::new();
    let mut cur = String::new();
    for ch in norm.chars().chain(std::iter::once(' ')) {
        if ch.is_alphanumeric() {
            cur.push(ch);
        } else if !cur.is_empty() {
            let clen = cur.chars().count();
            if (3..=30).contains(&clen)
                && !cur.chars().all(|c| c.is_ascii_digit())
                && !stopwords.contains(cur.as_str())
            {
                *tf_map.entry(cur.clone()).or_insert(0) += 1;
            }
            cur.clear();
        }
    }

    if tf_map.is_empty() {
        return Vec::new();
    }

    let total_f = (total_docs.max(1)) as f64;
    let mut scored: Vec<(f64, String)> = Vec::new();
    for (word, tf) in tf_map {
        let df = doc_counts.get(word.as_str()).copied().unwrap_or(0);
        if df <= 0 {
            continue;
        }
        if total_docs > 10 && (df as f64) > total_f * 0.5 {
            continue;
        }
        let idf = (1.0 + total_f / (1.0 + df as f64)).ln();
        let score = (1.0 + (tf as f64).ln()) * idf;
        scored.push((score, word));
    }

    scored.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1)));
    scored.into_iter().take(count).map(|(_, w)| w).collect()
}

/// Fast index diffing: given `found = [(path, size, mtime)]` and `known = [(path, id, mtime, size)]`,
/// returns `(pending_indices_into_found, stale_doc_ids)`.
pub fn diff_signatures_rs(
    found: &[(&str, u64, f64)],
    known: &[(&str, i64, f64, u64)],
) -> (Vec<usize>, Vec<i64>) {
    let mut known_map: HashMap<&str, (i64, f64, u64)> = HashMap::with_capacity(known.len());
    for &(path, id, mtime, size) in known {
        known_map.insert(path, (id, mtime, size));
    }

    let mut seen: HashSet<&str> = HashSet::with_capacity(found.len());
    let mut pending = Vec::new();

    for (idx, &(path, size, mtime)) in found.iter().enumerate() {
        seen.insert(path);
        match known_map.get(path) {
            Some(&(_, km, ks)) if (km - mtime).abs() < 1e-6 && ks == size => {}
            _ => pending.push(idx),
        }
    }

    let mut stale = Vec::new();
    for &(path, id, _, _) in known {
        if !seen.contains(path) {
            stale.push(id);
        }
    }
    (pending, stale)
}
