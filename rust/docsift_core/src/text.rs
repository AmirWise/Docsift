use std::collections::HashSet;

/// Fold Arabic Presentation Forms-A/B (`U+FB50..FDFF`, `U+FE70..FEFF`),
/// Latin ligatures (`U+FB00..FB06`), fullwidth ASCII, and Persian/Arabic variants
/// into canonical characters without external crates.
#[inline]
pub fn fold_presentation_and_ligature(ch: char, out: &mut String) {
    match ch {
        // Latin typographic ligatures (common in PDFs)
        '\u{FB00}' => out.push_str("ff"),
        '\u{FB01}' => out.push_str("fi"),
        '\u{FB02}' => out.push_str("fl"),
        '\u{FB03}' => out.push_str("ffi"),
        '\u{FB04}' => out.push_str("ffl"),
        '\u{FB05}' | '\u{FB06}' => out.push_str("st"),

        // Fullwidth ASCII -> ASCII
        '\u{FF01}'..='\u{FF5E}' => {
            if let Some(c) = char::from_u32(ch as u32 - 0xFEE0) {
                out.push(c);
            }
        }
        '\u{3000}' => out.push(' '),

        // Arabic Presentation Forms Lam-Alef ligatures (isolated/final)
        '\u{FEF5}'..='\u{FEFC}' => out.push_str("لا"),

        // Arabic Presentation Forms-B (U+FE70..U+FEFF)
        '\u{FE70}'..='\u{FE7F}' => {} // tatweel/diacritic presentation forms -> strip
        '\u{FE80}' => out.push('ء'),
        '\u{FE81}'..='\u{FE8E}' => out.push('ا'), // Alef Madda/Hamza/Plain forms
        '\u{FE8F}'..='\u{FE92}' => out.push('ب'),
        '\u{FE93}'..='\u{FE94}' => out.push('ه'), // Teh Marbuta -> ه
        '\u{FE95}'..='\u{FE98}' => out.push('ت'),
        '\u{FE99}'..='\u{FE9C}' => out.push('ث'),
        '\u{FE9D}'..='\u{FEA0}' => out.push('ج'),
        '\u{FEA1}'..='\u{FEA4}' => out.push('ح'),
        '\u{FEA5}'..='\u{FEA8}' => out.push('خ'),
        '\u{FEA9}'..='\u{FEAA}' => out.push('د'),
        '\u{FEAB}'..='\u{FEAC}' => out.push('ذ'),
        '\u{FEAD}'..='\u{FEAE}' => out.push('ر'),
        '\u{FEAF}'..='\u{FEB0}' => out.push('ز'),
        '\u{FEB1}'..='\u{FEB4}' => out.push('س'),
        '\u{FEB5}'..='\u{FEB8}' => out.push('ش'),
        '\u{FEB9}'..='\u{FEBC}' => out.push('ص'),
        '\u{FEBD}'..='\u{FEC0}' => out.push('ض'),
        '\u{FEC1}'..='\u{FEC4}' => out.push('ط'),
        '\u{FEC5}'..='\u{FEC8}' => out.push('ظ'),
        '\u{FEC9}'..='\u{FECC}' => out.push('ع'),
        '\u{FECD}'..='\u{FED0}' => out.push('غ'),
        '\u{FED1}'..='\u{FED4}' => out.push('ف'),
        '\u{FED5}'..='\u{FED8}' => out.push('ق'),
        '\u{FED9}'..='\u{FEDC}' => out.push('ک'), // Kaf forms -> ک
        '\u{FEDD}'..='\u{FEE0}' => out.push('ل'),
        '\u{FEE1}'..='\u{FEE4}' => out.push('م'),
        '\u{FEE5}'..='\u{FEE8}' => out.push('ن'),
        '\u{FEE9}'..='\u{FEEC}' => out.push('ه'),
        '\u{FEED}'..='\u{FEEE}' => out.push('و'),
        '\u{FEEF}'..='\u{FEF4}' => out.push('ی'), // Alef Maksura / Yeh forms -> ی

        // Arabic Presentation Forms-A common Persian letters (Peh, Tcheh, Jeh, Gaf, Keheh, Farsi Yeh)
        '\u{FB56}'..='\u{FB59}' => out.push('پ'),
        '\u{FB7A}'..='\u{FB7D}' => out.push('چ'),
        '\u{FB8A}'..='\u{FB8B}' => out.push('ژ'),
        '\u{FB8E}'..='\u{FB91}' => out.push('ک'),
        '\u{FB92}'..='\u{FB95}' => out.push('گ'),
        '\u{FBAA}'..='\u{FBAD}' => out.push('ه'),
        '\u{FBAE}'..='\u{FBB1}' => out.push('ه'),
        '\u{FBFC}'..='\u{FBFF}' => out.push('ی'),
        '\u{FBE4}'..='\u{FBE7}' => out.push('ی'),

        // Standard Persian/Arabic normalization
        '\u{064A}' | '\u{0649}' | '\u{0626}' | '\u{06D0}' | '\u{06CE}' | '\u{06CD}' => out.push('ی'),
        '\u{0643}' | '\u{06AB}' | '\u{06AA}' => out.push('ک'),
        '\u{0629}' | '\u{06C0}' | '\u{06C1}' | '\u{06BE}' | '\u{06D5}' => out.push('ه'),
        '\u{0622}' | '\u{0623}' | '\u{0625}' | '\u{0671}' | '\u{0672}' | '\u{0673}' => out.push('ا'),
        '\u{0624}' => out.push('و'),

        // Strip tatweel, ZWJ, directional marks, BOM, soft hyphen, diacritics
        '\u{0640}' | '\u{200D}' | '\u{200E}' | '\u{200F}' | '\u{FEFF}' | '\u{00AD}' => {}
        '\u{064B}'..='\u{065F}' | '\u{0670}' | '\u{0610}'..='\u{061A}' | '\u{06D6}'..='\u{06ED}' => {}

        // ZWNJ (half-space) -> space
        '\u{200C}' => out.push(' '),

        // Persian & Arabic digits -> ASCII
        '\u{06F0}'..='\u{06F9}' => {
            if let Some(d) = char::from_u32('0' as u32 + (ch as u32 - 0x06F0)) {
                out.push(d);
            }
        }
        '\u{0660}'..='\u{0669}' => {
            if let Some(d) = char::from_u32('0' as u32 + (ch as u32 - 0x0660)) {
                out.push(d);
            }
        }

        // Common Latin compatibility/diacritic variants
        '\u{00A0}' | '\u{2000}'..='\u{200B}' | '\u{202F}' | '\u{205F}' => out.push(' '),
        _ => out.push(ch),
    }
}

/// Normalize Persian, Arabic, and PDF-extracted text in a single pass.
pub fn normalize_text(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut raw_mapped = String::with_capacity(text.len());
    for ch in text.chars() {
        fold_presentation_and_ligature(ch, &mut raw_mapped);
    }

    // Collapse horizontal spaces ([ \t\u00A0]+) while keeping newlines, then trim.
    let mut out = String::with_capacity(raw_mapped.len());
    let mut prev_space = false;
    for ch in raw_mapped.chars() {
        if ch == ' ' || ch == '\t' {
            if !prev_space {
                out.push(' ');
                prev_space = true;
            }
        } else {
            prev_space = false;
            out.push(ch);
        }
    }
    out.trim().to_string()
}

/// Clean extracted text: remove NULs, normalize CRLF/CR, collapse horizontal spaces,
/// and collapse 3+ newlines into double newlines.
pub fn clean_text(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut out = String::with_capacity(text.len());
    let mut prev_space = false;
    let mut newline_run = 0usize;
    let mut chars = text.chars().peekable();

    while let Some(ch) = chars.next() {
        match ch {
            '\0' => continue,
            '\r' => {
                if chars.peek() == Some(&'\n') {
                    chars.next();
                }
                if prev_space && out.ends_with(' ') {
                    out.pop();
                }
                prev_space = false;
                newline_run += 1;
                if newline_run <= 2 {
                    out.push('\n');
                }
            }
            '\n' => {
                if prev_space && out.ends_with(' ') {
                    out.pop();
                }
                prev_space = false;
                newline_run += 1;
                if newline_run <= 2 {
                    out.push('\n');
                }
            }
            ' ' | '\t' | '\x0B' | '\x0C' | '\u{00A0}' => {
                if newline_run > 0 && out.ends_with('\n') {
                    continue;
                }
                if !prev_space {
                    out.push(' ');
                    prev_space = true;
                }
            }
            _ => {
                newline_run = 0;
                prev_space = false;
                out.push(ch);
            }
        }
    }

    out.trim().to_string()
}

#[inline]
pub fn word_count(text: &str) -> usize {
    text.split_whitespace().count()
}

/// Fast 128-bit FNV-1a content hash formatted as 32-char hex string.
pub fn content_hash_hex(data: &[u8]) -> String {
    const FNV_OFFSET_1: u64 = 0xcbf29ce484222325;
    const FNV_PRIME_1: u64 = 0x100000001b3;
    const FNV_OFFSET_2: u64 = 0x84222325cbf29ce4;
    const FNV_PRIME_2: u64 = 0x100000001b5;

    let mut h1 = FNV_OFFSET_1 ^ (data.len() as u64);
    let mut h2 = FNV_OFFSET_2 ^ ((data.len() as u64).rotate_left(17));
    for &b in data {
        h1 ^= b as u64;
        h1 = h1.wrapping_mul(FNV_PRIME_1);
        h2 ^= (b as u64).wrapping_add(0x9e);
        h2 = h2.wrapping_mul(FNV_PRIME_2);
    }
    format!("{h1:016x}{h2:016x}")
}

/// Damerau-Levenshtein (Optimal String Alignment) distance with early bailout above `limit`.
#[inline]
pub fn damerau_osa(a: &[char], b: &[char], limit: usize) -> usize {
    let la = a.len();
    let lb = b.len();
    if la.abs_diff(lb) > limit {
        return limit + 1;
    }
    if la == 0 {
        return lb;
    }
    if lb == 0 {
        return la;
    }

    let mut prev2 = vec![0usize; lb + 1];
    let mut prev: Vec<usize> = (0..=lb).collect();
    let mut curr = vec![0usize; lb + 1];

    for i in 1..=la {
        curr[0] = i;
        let mut row_min = i;
        let ai = a[i - 1];

        for j in 1..=lb {
            let bj = b[j - 1];
            let cost = usize::from(ai != bj);
            let mut val = (prev[j] + 1)
                .min(curr[j - 1] + 1)
                .min(prev[j - 1] + cost);

            if i > 1 && j > 1 && ai == b[j - 2] && a[i - 2] == bj {
                val = val.min(prev2[j - 2] + 1);
            }

            curr[j] = val;
            if val < row_min {
                row_min = val;
            }
        }

        if row_min > limit {
            return limit + 1;
        }
        std::mem::swap(&mut prev2, &mut prev);
        std::mem::swap(&mut prev, &mut curr);
    }

    prev[lb]
}

/// Jaro-Winkler similarity in [0.0, 1.0].
pub fn jaro_winkler(a: &[char], b: &[char]) -> f64 {
    let la = a.len();
    let lb = b.len();
    if la == 0 && lb == 0 {
        return 1.0;
    }
    if la == 0 || lb == 0 {
        return 0.0;
    }

    let match_dist = (la.max(lb) / 2).saturating_sub(1);
    let mut a_matched = vec![false; la];
    let mut b_matched = vec![false; lb];
    let mut matches = 0usize;

    for i in 0..la {
        let start = i.saturating_sub(match_dist);
        let end = (i + match_dist + 1).min(lb);
        for j in start..end {
            if !b_matched[j] && a[i] == b[j] {
                a_matched[i] = true;
                b_matched[j] = true;
                matches += 1;
                break;
            }
        }
    }

    if matches == 0 {
        return 0.0;
    }

    let mut k = 0usize;
    let mut transpositions = 0usize;
    for i in 0..la {
        if !a_matched[i] {
            continue;
        }
        while !b_matched[k] {
            k += 1;
        }
        if a[i] != b[k] {
            transpositions += 1;
        }
        k += 1;
    }

    let m = matches as f64;
    let jaro = (m / la as f64 + m / lb as f64 + (m - transpositions as f64 / 2.0) / m) / 3.0;
    let prefix = a.iter().zip(b.iter()).take(4).take_while(|(x, y)| x == y).count();
    jaro + (prefix as f64 * 0.1 * (1.0 - jaro))
}

pub fn fuzzy_match(word: &str, vocab: &[(String, i64)], limit: usize) -> Vec<String> {
    let norm = normalize_text(&word.to_lowercase());
    let target: Vec<char> = norm.chars().collect();
    if target.len() < 3 || limit == 0 {
        return Vec::new();
    }

    let max_dist = if target.len() <= 5 { 1 } else { 2 };
    let min_len = target.len().saturating_sub(max_dist).max(1);
    let max_len = target.len() + max_dist;

    let mut scored: Vec<(usize, i64, i64, String)> = Vec::new();
    let mut seen: HashSet<&str> = HashSet::new();

    for (term, doc_count) in vocab {
        if term == &norm || !seen.insert(term.as_str()) {
            continue;
        }
        let tc: Vec<char> = term.chars().collect();
        if tc.len() < min_len || tc.len() > max_len {
            continue;
        }
        let dist = damerau_osa(&target, &tc, max_dist);
        if dist <= max_dist {
            let jw = -(jaro_winkler(&target, &tc) * 1000.0) as i64;
            scored.push((dist, jw, -(*doc_count), term.clone()));
        }
    }

    scored.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.cmp(&b.1)).then(a.2.cmp(&b.2)).then(a.3.cmp(&b.3)));
    scored.into_iter().take(limit).map(|x| x.3).collect()
}

/// Normalize a single character to its canonical comparison key for flexible span matching.
#[inline]
pub fn canonical_char(ch: char, case_sensitive: bool) -> Option<char> {
    match ch {
        '\u{064A}' | '\u{0649}' | '\u{0626}' | '\u{06D0}' | '\u{06CE}' | '\u{06CD}'
        | '\u{FEEF}'..='\u{FEF4}' | '\u{FBFC}'..='\u{FBFF}' | '\u{FBE4}'..='\u{FBE7}' => Some('ی'),
        '\u{0643}' | '\u{06AB}' | '\u{06AA}' | '\u{FED9}'..='\u{FEDC}' | '\u{FB8E}'..='\u{FB91}' => Some('ک'),
        '\u{0629}' | '\u{06C0}' | '\u{06C1}' | '\u{06BE}' | '\u{06D5}'
        | '\u{FE93}'..='\u{FE94}' | '\u{FEE9}'..='\u{FEEC}' | '\u{FBAA}'..='\u{FBB1}' => Some('ه'),
        '\u{0622}' | '\u{0623}' | '\u{0625}' | '\u{0671}' | '\u{0672}' | '\u{0673}'
        | '\u{FE81}'..='\u{FE8E}' => Some('ا'),
        '\u{0624}' | '\u{FEED}'..='\u{FEEE}' => Some('و'),
        '\u{0640}' | '\u{200D}' | '\u{200E}' | '\u{200F}' | '\u{FEFF}' | '\u{00AD}'
        | '\u{064B}'..='\u{065F}' | '\u{0670}' | '\u{0610}'..='\u{061A}' | '\u{06D6}'..='\u{06ED}'
        | '\u{FE70}'..='\u{FE7F}' => None,
        '\u{200C}' | '\u{00A0}' | '\t' | '\n' | '\r' => Some(' '),
        '\u{06F0}'..='\u{06F9}' => char::from_u32('0' as u32 + (ch as u32 - 0x06F0)),
        '\u{0660}'..='\u{0669}' => char::from_u32('0' as u32 + (ch as u32 - 0x0660)),
        _ => {
            if case_sensitive {
                Some(ch)
            } else {
                Some(ch.to_lowercase().next().unwrap_or(ch))
            }
        }
    }
}

#[inline]
fn is_word_char(ch: char) -> bool {
    ch.is_alphanumeric() || ch == '_'
}

/// Find flexible Persian/Arabic/Latin highlight spans in `text` for normalized search terms.
/// Each entry in `terms` is `(term_text, is_phrase, whole_word)`.
/// Returns `(char_start, char_end)` indices in `text`.
pub fn find_flexible_spans(
    text: &str,
    terms: &[(&str, bool, bool)],
    max_spans: usize,
    case_sensitive: bool,
) -> Vec<(usize, usize)> {
    if text.is_empty() || terms.is_empty() || max_spans == 0 {
        return Vec::new();
    }

    // Build mapping of canonical characters -> original Python char index in `text`.
    let mut canon_chars: Vec<char> = Vec::with_capacity(text.len());
    let mut orig_char_idx: Vec<usize> = Vec::with_capacity(text.len());
    let mut orig_chars: Vec<char> = Vec::with_capacity(text.len());

    let mut prev_space = false;
    for (ci, ch) in text.chars().enumerate() {
        orig_chars.push(ch);
        if let Some(c) = canonical_char(ch, case_sensitive) {
            if c == ' ' {
                if !prev_space {
                    canon_chars.push(' ');
                    orig_char_idx.push(ci);
                    prev_space = true;
                }
            } else {
                prev_space = false;
                canon_chars.push(c);
                orig_char_idx.push(ci);
            }
        }
    }
    let total_orig_chars = orig_chars.len();
    let clen = canon_chars.len();
    if clen == 0 {
        return Vec::new();
    }

    let mut spans: Vec<(usize, usize)> = Vec::new();

    for &(raw_term, is_phrase, whole_word) in terms {
        let norm_t: Vec<char> = raw_term
            .chars()
            .filter_map(|c| canonical_char(c, case_sensitive))
            .collect();
        if norm_t.is_empty() || norm_t.len() > clen {
            continue;
        }
        let tlen = norm_t.len();
        let allow_prefix = !is_phrase && !whole_word && tlen >= 2;

        let mut i = 0usize;
        while i + tlen <= clen {
            if canon_chars[i..i + tlen] == norm_t[..] {
                let start_orig = orig_char_idx[i];
                // Check left word boundary
                let left_ok = start_orig == 0 || !is_word_char(orig_chars[start_orig - 1]);
                if left_ok {
                    // Find end in original chars (covering any trailing stripped diacritics on last matched char)
                    let last_canon_idx = i + tlen - 1;
                    let mut end_orig = if last_canon_idx + 1 < clen {
                        orig_char_idx[last_canon_idx + 1]
                    } else {
                        total_orig_chars
                    };
                    // Don't swallow trailing spaces into highlight
                    while end_orig > start_orig + 1 && matches!(orig_chars[end_orig - 1], ' ' | '\t' | '\n' | '\r' | '\u{00A0}') {
                        end_orig -= 1;
                    }

                    if allow_prefix {
                        while end_orig < total_orig_chars && is_word_char(orig_chars[end_orig]) {
                            end_orig += 1;
                        }
                        spans.push((start_orig, end_orig));
                    } else {
                        let right_ok = end_orig >= total_orig_chars || !is_word_char(orig_chars[end_orig]);
                        if right_ok {
                            spans.push((start_orig, end_orig));
                        }
                    }

                    if spans.len() >= max_spans * 2 {
                        break;
                    }
                }
            }
            i += 1;
        }
        if spans.len() >= max_spans * 2 {
            break;
        }
    }

    if spans.is_empty() {
        return Vec::new();
    }

    spans.sort_unstable();
    let mut merged: Vec<(usize, usize)> = Vec::with_capacity(spans.len().min(max_spans));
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
        if merged.len() >= max_spans {
            break;
        }
    }
    merged
}

/// Extract a highlighted snippet with `\x01...\x02` markers and total match count.
pub fn count_and_snippet_flexible(
    text: &str,
    terms: &[(&str, bool, bool)],
    case_sensitive: bool,
    snippet_radius: usize,
) -> (usize, String) {
    if text.is_empty() {
        return (0, String::new());
    }
    let spans = find_flexible_spans(text, terms, 500, case_sensitive);
    if spans.is_empty() {
        let preview: String = text.chars().take(200).collect();
        return (0, preview);
    }

    let chars: Vec<char> = text.chars().collect();
    let (first_s, first_e) = spans[0];
    let win_start = first_s.saturating_sub(snippet_radius);
    let win_end = (first_e + snippet_radius * 2).min(chars.len());

    let mut out = String::new();
    if win_start > 0 {
        out.push_str("… ");
    }
    let mut cursor = win_start;
    for &(s, e) in &spans {
        if e <= win_start {
            continue;
        }
        if s >= win_end {
            break;
        }
        let sc = s.max(win_start);
        let ec = e.min(win_end);
        for &ch in &chars[cursor..sc] {
            out.push(ch);
        }
        out.push('\x01');
        for &ch in &chars[sc..ec] {
            out.push(ch);
        }
        out.push('\x02');
        cursor = ec;
    }
    for &ch in &chars[cursor..win_end] {
        out.push(ch);
    }
    if win_end < chars.len() {
        out.push_str(" …");
    }

    (spans.len(), out)
}

/// Generate spaced/ZWNJ compound variants for a normalized Persian word.
pub fn expand_persian_variants_rs(word: &str) -> Vec<String> {
    let chars: Vec<char> = word.chars().collect();
    if chars.len() < 4 || !chars.iter().any(|&c| ('\u{0600}'..='\u{06FF}').contains(&c)) {
        return Vec::new();
    }
    let mut variants = Vec::new();
    for suffix in ["هایی", "هایم", "هایت", "هایش", "های", "ها"] {
        if let Some(stem) = word.strip_suffix(suffix) {
            if stem.chars().count() >= 2 {
                variants.push(format!("{stem} {suffix}"));
                break;
            }
        }
    }
    for prefix in ["نمی", "می"] {
        if let Some(rest) = word.strip_prefix(prefix) {
            if rest.chars().count() >= 3 {
                variants.push(format!("{prefix} {rest}"));
                break;
            }
        }
    }
    variants
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_persian_arabic_and_ligatures() {
        assert_eq!(normalize_text("بانكي"), "بانکی");
        assert_eq!(normalize_text("كتاب"), "کتاب");
        assert_eq!(normalize_text("نامة"), "نامه");
        assert_eq!(normalize_text("آموزش إداري أصول"), "اموزش اداری اصول");
        assert_eq!(normalize_text("شماره ۱۲۳۴۵"), "شماره 12345");
        assert_eq!(normalize_text("رقم ٦٧٨٩٠"), "رقم 67890");
        assert_eq!(normalize_text("مـتـن"), "متن");
        assert_eq!(normalize_text("می‌شود"), "می شود");
        assert_eq!(normalize_text("ﬁle ﬂow"), "file flow");
        assert_eq!(normalize_text("ﺳﻼﻡ"), "سلام");
    }

    #[test]
    fn test_damerau_osa() {
        let a: Vec<char> = "recieve".chars().collect();
        let b: Vec<char> = "receive".chars().collect();
        assert_eq!(damerau_osa(&a, &b, 2), 1);
    }

    #[test]
    fn test_flexible_spans_persian() {
        let text = "بررسی حساب‌های بانكي مشتریان";
        let spans = find_flexible_spans(text, &[("حساب های", true, false), ("بانکی", false, false)], 50, false);
        assert_eq!(spans.len(), 2);
        let chars: Vec<char> = text.chars().collect();
        let s1: String = chars[spans[0].0..spans[0].1].iter().collect();
        let s2: String = chars[spans[1].0..spans[1].1].iter().collect();
        assert_eq!(s1, "حساب‌های");
        assert_eq!(s2, "بانكي");
    }
}
