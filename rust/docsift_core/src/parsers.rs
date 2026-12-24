use std::fs::File;
use std::io::Read;
use std::path::Path;
use std::thread;

use crate::text::{clean_text, content_hash_hex, word_count};

#[derive(Debug, Clone)]
pub struct ParsedDoc {
    pub text: String,
    pub title: String,
    pub content_hash: String,
    pub word_count: usize,
}

const CP1252_80_9F: [char; 32] = [
    '\u{20AC}', '\u{FFFD}', '\u{201A}', '\u{0192}', '\u{201E}', '\u{2026}', '\u{2020}', '\u{2021}',
    '\u{02C6}', '\u{2030}', '\u{0160}', '\u{2039}', '\u{0152}', '\u{FFFD}', '\u{017D}', '\u{FFFD}',
    '\u{FFFD}', '\u{2018}', '\u{2019}', '\u{201C}', '\u{201D}', '\u{2022}', '\u{2013}', '\u{2014}',
    '\u{02DC}', '\u{2122}', '\u{0161}', '\u{203A}', '\u{0153}', '\u{FFFD}', '\u{017E}', '\u{0178}',
];

fn decode_cp1252(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len());
    for &b in bytes {
        match b {
            0x00..=0x7F => out.push(b as char),
            0x80..=0x9F => out.push(CP1252_80_9F[(b - 0x80) as usize]),
            0xA0..=0xFF => out.push(char::from_u32(b as u32).unwrap_or('\u{FFFD}')),
        }
    }
    out
}

fn decode_utf16(bytes: &[u8], le: bool) -> String {
    let units: Vec<u16> = bytes
        .chunks_exact(2)
        .map(|c| if le { u16::from_le_bytes([c[0], c[1]]) } else { u16::from_be_bytes([c[0], c[1]]) })
        .collect();
    String::from_utf16_lossy(&units)
}

fn decode_utf32(bytes: &[u8], le: bool) -> String {
    let mut out = String::with_capacity(bytes.len() / 4);
    for c in bytes.chunks_exact(4) {
        let code = if le {
            u32::from_le_bytes([c[0], c[1], c[2], c[3]])
        } else {
            u32::from_be_bytes([c[0], c[1], c[2], c[3]])
        };
        out.push(char::from_u32(code).unwrap_or('\u{FFFD}'));
    }
    out
}

pub fn decode_text_bytes(raw: &[u8]) -> Result<String, String> {
    if raw.starts_with(&[0xEF, 0xBB, 0xBF]) {
        return Ok(String::from_utf8_lossy(&raw[3..]).into_owned());
    }
    if raw.starts_with(&[0xFF, 0xFE, 0x00, 0x00]) {
        return Ok(decode_utf32(&raw[4..], true));
    }
    if raw.starts_with(&[0x00, 0x00, 0xFE, 0xFF]) {
        return Ok(decode_utf32(&raw[4..], false));
    }
    if raw.starts_with(&[0xFF, 0xFE]) {
        return Ok(decode_utf16(&raw[2..], true));
    }
    if raw.starts_with(&[0xFE, 0xFF]) {
        return Ok(decode_utf16(&raw[2..], false));
    }
    let check_len = raw.len().min(8192);
    if raw[..check_len].contains(&0) {
        return Err("looks like a binary file".to_string());
    }
    match std::str::from_utf8(raw) {
        Ok(s) => Ok(s.to_owned()),
        Err(_) => Ok(decode_cp1252(raw)),
    }
}

fn truncate_chars(s: String, max_chars: usize) -> String {
    if max_chars == 0 {
        return String::new();
    }
    match s.char_indices().nth(max_chars) {
        Some((idx, _)) => s[..idx].to_string(),
        None => s,
    }
}

fn guess_title(text: &str, max_len: usize) -> String {
    for line in text.lines() {
        let t = line.trim();
        if !t.is_empty() {
            return if t.chars().count() <= max_len { t.to_string() } else { String::new() };
        }
    }
    String::new()
}

pub fn unescape_html(input: &str) -> String {
    if !input.contains('&') {
        return input.to_string();
    }
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while let Some(amp) = rest.find('&') {
        out.push_str(&rest[..amp]);
        let after = &rest[amp + 1..];
        if let Some(semi) = after.find(';').filter(|&i| i <= 12) {
            let entity = &after[..semi];
            let decoded: Option<char> = match entity {
                "amp" => Some('&'),
                "lt" => Some('<'),
                "gt" => Some('>'),
                "quot" => Some('"'),
                "apos" => Some('\''),
                "#39" => Some('\''),
                "nbsp" => Some(' '),
                "ndash" => Some('–'),
                "mdash" => Some('—'),
                "hellip" => Some('…'),
                "zwnj" => Some('\u{200C}'),
                "zwj" => Some('\u{200D}'),
                _ if entity.starts_with("#x") || entity.starts_with("#X") => {
                    u32::from_str_radix(&entity[2..], 16).ok().and_then(char::from_u32)
                }
                _ if entity.starts_with('#') => entity[1..].parse::<u32>().ok().and_then(char::from_u32),
                _ => None,
            };
            if let Some(ch) = decoded {
                out.push(ch);
                rest = &after[semi + 1..];
                continue;
            }
        }
        out.push('&');
        rest = after;
    }
    out.push_str(rest);
    out
}

pub fn strip_html_to_text(raw: &str) -> (String, String) {
    let lower = raw.to_ascii_lowercase();
    let mut title = String::new();
    if let Some(ts) = lower.find("<title") {
        if let Some(gt) = lower[ts..].find('>') {
            let content_start = ts + gt + 1;
            if let Some(te) = lower[content_start..].find("</title>") {
                title = clean_text(&unescape_html(&raw[content_start..content_start + te]));
            }
        }
    }

    let mut out = String::with_capacity(raw.len());
    let mut i = 0usize;
    let bytes = raw.as_bytes();
    while i < bytes.len() {
        if bytes[i] == b'<' {
            // Skip script / style blocks
            let rem_lower = &lower[i..];
            if rem_lower.starts_with("<script") {
                if let Some(end) = rem_lower.find("</script>") {
                    i += end + 9;
                    out.push(' ');
                    continue;
                }
            } else if rem_lower.starts_with("<style") {
                if let Some(end) = rem_lower.find("</style>") {
                    i += end + 8;
                    out.push(' ');
                    continue;
                }
            }
            if let Some(gt) = raw[i..].find('>') {
                i += gt + 1;
                out.push(' ');
                continue;
            }
        }
        let ch = raw[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }

    (clean_text(&unescape_html(&out)), title)
}

fn strip_inline_md(s: &str) -> String {
    // Strip links/images [alt](url) -> alt, [alt][ref] -> alt, emphasis markers ** * __ _ ~~ `
    let mut res = String::with_capacity(s.len());
    let chars: Vec<char> = s.chars().collect();
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] == '!' && i + 1 < chars.len() && chars[i + 1] == '[' {
            i += 1; // skip '!'
        }
        if chars[i] == '[' {
            if let Some(close_br) = chars[i + 1..].iter().position(|&c| c == ']').map(|p| i + 1 + p) {
                let next_i = close_br + 1;
                if next_i < chars.len() && chars[next_i] == '(' {
                    if let Some(close_p) = chars[next_i + 1..].iter().position(|&c| c == ')').map(|p| next_i + 1 + p) {
                        for &c in &chars[i + 1..close_br] {
                            res.push(c);
                        }
                        i = close_p + 1;
                        continue;
                    }
                } else if next_i < chars.len() && chars[next_i] == '[' {
                    if let Some(close_b2) = chars[next_i + 1..].iter().position(|&c| c == ']').map(|p| next_i + 1 + p) {
                        for &c in &chars[i + 1..close_br] {
                            res.push(c);
                        }
                        i = close_b2 + 1;
                        continue;
                    }
                }
            }
        }
        if chars[i] == '<' {
            // Strip inline HTML tag if short
            if let Some(gt) = chars[i + 1..].iter().take(80).position(|&c| c == '>') {
                let inner: String = chars[i + 1..i + 1 + gt].iter().collect();
                if inner.starts_with('/') || inner.chars().next().is_some_and(|c| c.is_ascii_alphabetic()) {
                    res.push(' ');
                    i += gt + 2;
                    continue;
                }
            }
        }
        if matches!(chars[i], '*' | '_' | '~' | '`') {
            // Only strip if paired or inline formatting, keep underscores inside identifiers!
            let ch = chars[i];
            if ch == '_' {
                let prev_word = i > 0 && chars[i - 1].is_alphanumeric();
                let next_word = i + 1 < chars.len() && chars[i + 1].is_alphanumeric();
                if prev_word && next_word {
                    res.push(ch);
                    i += 1;
                    continue;
                }
            }
            i += 1;
            continue;
        }
        if chars[i] == '|' {
            res.push(' ');
            i += 1;
            continue;
        }
        res.push(chars[i]);
        i += 1;
    }
    res
}

fn is_table_rule_line(line: &str) -> bool {
    let t = line.trim();
    if !t.contains('-') {
        return false;
    }
    t.chars().all(|c| matches!(c, '|' | '-' | ':' | ' ' | '\t')) && t.matches('-').count() >= 2
}

pub fn parse_markdown_str(raw: &str, max_chars: usize) -> (String, String) {
    let norm = raw.replace("\r\n", "\n");
    let lines: Vec<&str> = norm.lines().collect();
    let mut title = String::new();
    let mut start_idx = 0usize;

    // Front-matter --- ... ---
    if lines.first().is_some_and(|l| l.trim() == "---") {
        if let Some(end_idx) = lines.iter().skip(1).position(|l| l.trim() == "---") {
            for fm_line in &lines[1..=end_idx] {
                let trimmed = fm_line.trim();
                if let Some(rest) = trimmed.strip_prefix("title:") {
                    title = rest.trim().trim_matches('"').trim_matches('\'').to_string();
                }
            }
            start_idx = end_idx + 2;
        }
    }

    let mut out_lines: Vec<String> = Vec::with_capacity(lines.len());
    for &line in &lines[start_idx..] {
        let trimmed_start = line.trim_start();
        if trimmed_start.starts_with("```") || trimmed_start.starts_with("~~~") {
            continue;
        }
        if is_table_rule_line(line) {
            continue;
        }

        let mut cur = trimmed_start;
        // Heading
        let hash_count = cur.chars().take_while(|&c| c == '#').count();
        if (1..=6).contains(&hash_count) && cur.chars().nth(hash_count) == Some(' ') {
            let heading_text = strip_inline_md(cur[hash_count + 1..].trim_end_matches('#').trim());
            if title.is_empty() && !heading_text.is_empty() {
                title = heading_text.clone();
            }
            out_lines.push(heading_text);
            continue;
        }

        // Blockquote
        if let Some(bq) = cur.strip_prefix("> ") {
            cur = bq;
        } else if let Some(bq) = cur.strip_prefix('>') {
            cur = bq;
        }

        // List marker (- , * , + , 1. , [ ] )
        let cur_trim = cur.trim_start();
        if let Some(rest) = cur_trim.strip_prefix("- ").or_else(|| cur_trim.strip_prefix("* ")).or_else(|| cur_trim.strip_prefix("+ ")) {
            cur = rest;
        } else {
            let digits = cur_trim.chars().take_while(|c| c.is_ascii_digit()).count();
            if digits > 0 && cur_trim[digits..].starts_with(". ") {
                cur = &cur_trim[digits + 2..];
            }
        }
        if let Some(cb) = cur.strip_prefix("[ ] ").or_else(|| cur.strip_prefix("[x] ")).or_else(|| cur.strip_prefix("[X] ")) {
            cur = cb;
        }

        out_lines.push(strip_inline_md(cur));
    }

    let joined = out_lines.join("\n");
    let text = truncate_chars(clean_text(&joined), max_chars);
    if title.is_empty() {
        title = guess_title(&text, 90);
    }
    (text, title)
}

fn extract_json_title(raw: &str) -> String {
    for key in ["\"title\"", "\"name\""] {
        if let Some(pos) = raw.find(key) {
            let rest = raw[pos + key.len()..].trim_start();
            if let Some(after_colon) = rest.strip_prefix(':') {
                let after = after_colon.trim_start();
                if let Some(inner) = after.strip_prefix('"') {
                    if let Some(end) = inner.find('"') {
                        let val = inner[..end].trim();
                        if !val.is_empty() && val.len() <= 160 && !val.contains('\\') {
                            return val.to_string();
                        }
                    }
                }
            }
        }
    }
    String::new()
}

fn strip_rtf_to_text(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len() / 2);
    let bytes = raw.as_bytes();
    let mut i = 0usize;
    let mut skip_group_depth: Option<usize> = None;
    let mut depth = 0usize;

    while i < bytes.len() {
        let b = bytes[i];
        match b {
            b'{' => {
                depth += 1;
                if skip_group_depth.is_none() {
                    let rem = &raw[i + 1..];
                    for kw in ["\\fonttbl", "\\colortbl", "\\stylesheet", "\\info", "\\pict", "\\object", "\\*\\"] {
                        if rem.starts_with(kw) {
                            skip_group_depth = Some(depth);
                            break;
                        }
                    }
                }
                i += 1;
            }
            b'}' => {
                if skip_group_depth == Some(depth) {
                    skip_group_depth = None;
                }
                depth = depth.saturating_sub(1);
                i += 1;
            }
            b'\\' => {
                if i + 1 >= bytes.len() {
                    break;
                }
                let next = bytes[i + 1];
                if next == b'\''
                    && i + 3 < bytes.len()
                    && bytes[i + 2].is_ascii_hexdigit()
                    && bytes[i + 3].is_ascii_hexdigit()
                {
                    if skip_group_depth.is_none() {
                        if let Ok(byte_val) = u8::from_str_radix(&raw[i + 2..i + 4], 16) {
                            out.push(byte_val as char);
                        }
                    }
                    i += 4;
                    continue;
                }
                if matches!(next, b'\\' | b'{' | b'}') {
                    if skip_group_depth.is_none() {
                        out.push(next as char);
                    }
                    i += 2;
                    continue;
                }
                // Parse control word
                let mut j = i + 1;
                while j < bytes.len() && bytes[j].is_ascii_alphabetic() {
                    j += 1;
                }
                let kw = &raw[i + 1..j];
                if j < bytes.len() && (bytes[j] == b'-' || bytes[j].is_ascii_digit()) {
                    j += 1;
                    while j < bytes.len() && bytes[j].is_ascii_digit() {
                        j += 1;
                    }
                }
                if j < bytes.len() && bytes[j] == b' ' {
                    j += 1;
                }
                if skip_group_depth.is_none() {
                    if kw == "par" || kw == "line" {
                        out.push('\n');
                    } else if kw == "tab" {
                        out.push(' ');
                    } else if kw == "u" {
                        // Unicode escape \uN
                        let num_str: String = raw[i + 2..j].chars().take_while(|c| *c == '-' || c.is_ascii_digit()).collect();
                        if let Ok(code) = num_str.parse::<i32>() {
                            let u = if code < 0 { (code + 65536) as u32 } else { code as u32 };
                            if let Some(ch) = char::from_u32(u) {
                                out.push(ch);
                            }
                        }
                    }
                }
                i = j;
            }
            b'\r' | b'\n' => {
                i += 1;
            }
            _ => {
                let ch = raw[i..].chars().next().unwrap();
                if skip_group_depth.is_none() {
                    out.push(ch);
                }
                i += ch.len_utf8();
            }
        }
    }
    clean_text(&out)
}

pub fn parse_text_file(path: &Path, max_chars: usize) -> Result<ParsedDoc, String> {
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| format!(".{}", s.to_ascii_lowercase()))
        .unwrap_or_default();

    let limit_bytes = (max_chars.saturating_mul(4)).max(64 * 1024);
    let mut f = File::open(path).map_err(|e| format!("open error: {e}"))?;
    let mut buf = Vec::new();
    f.by_ref().take(limit_bytes as u64).read_to_end(&mut buf).map_err(|e| format!("read error: {e}"))?;

    let hash = content_hash_hex(&buf);
    let raw = decode_text_bytes(&buf)?;
    let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or("").to_string();
    let fname = path.file_name().and_then(|s| s.to_str()).unwrap_or("").to_string();

    let (text, title) = match ext.as_str() {
        ".txt" | ".text" => {
            let t = truncate_chars(clean_text(&raw), max_chars);
            let title = guess_title(&t, 90);
            (t, title)
        }
        ".rtf" => {
            let t = truncate_chars(strip_rtf_to_text(&raw), max_chars);
            let title = guess_title(&t, 90);
            (t, if title.is_empty() { stem } else { title })
        }
        ".md" | ".markdown" => parse_markdown_str(&raw, max_chars),
        ".html" | ".htm" => {
            let (t, title) = strip_html_to_text(&raw);
            let t = truncate_chars(t, max_chars);
            (t, if title.is_empty() { stem } else { title })
        }
        ".json" => {
            let title = extract_json_title(&raw);
            let t = truncate_chars(clean_text(&raw), max_chars);
            (t, if title.is_empty() { stem } else { title })
        }
        ".csv" | ".tsv" => (truncate_chars(clean_text(&raw), max_chars), stem),
        _ => {
            let g = guess_title(&raw, 90);
            let t = truncate_chars(clean_text(&raw), max_chars);
            let title = if !g.is_empty() { g } else if !fname.is_empty() { fname } else { stem };
            (t, title)
        }
    };

    let wc = word_count(&text);
    Ok(ParsedDoc { text, title, content_hash: hash, word_count: wc })
}

/// Fast zero-dependency parallel batch parser for text/code/markdown/html/json/csv files.
pub fn parse_text_files_batch(paths: &[String], max_chars: usize) -> Vec<(String, Option<ParsedDoc>, Option<String>)> {
    let workers = thread::available_parallelism()
        .map(|n| n.get().clamp(2, 8))
        .unwrap_or(4);
    if paths.len() <= 4 {
        return paths
            .iter()
            .map(|p| match parse_text_file(Path::new(p), max_chars) {
                Ok(d) => (p.clone(), Some(d), None),
                Err(e) => (p.clone(), None, Some(e)),
            })
            .collect();
    }

    let chunk_size = (paths.len() + workers - 1) / workers;
    let mut results = Vec::with_capacity(paths.len());
    thread::scope(|s| {
        let mut handles = Vec::new();
        for chunk in paths.chunks(chunk_size) {
            handles.push(s.spawn(move || {
                chunk
                    .iter()
                    .map(|p| match parse_text_file(Path::new(p), max_chars) {
                        Ok(d) => (p.clone(), Some(d), None),
                        Err(e) => (p.clone(), None, Some(e)),
                    })
                    .collect::<Vec<_>>()
            }));
        }
        for h in handles {
            results.extend(h.join().unwrap());
        }
    });
    results
}

/// Fast XML text extractor for Office OpenXML (`docx`, `pptx`, `xlsx`) and OpenDocument (`odt`).
/// `kind`: 0 = docx, 1 = pptx/generic `<t>`, 2 = xlsx (skip pure numeric `<v>`), 3 = odt (`<text:h>`, `<text:p>`).
pub fn extract_office_xml(xml: &str, kind: u8, max_chars: usize) -> (String, String) {
    let mut out = String::with_capacity(xml.len() / 4);
    let mut title = String::new();
    let mut i = 0usize;
    let bytes = xml.as_bytes();
    let mut in_text_tag = false;
    let mut in_numeric_v = false;
    let mut is_heading = false;
    let mut current_para = String::new();

    while i < bytes.len() && out.len() < max_chars * 2 {
        if bytes[i] == b'<' {
            let Some(gt) = xml[i..].find('>') else { break };
            let tag = &xml[i + 1..i + gt];
            let self_closing = tag.ends_with('/');
            let is_end = tag.starts_with('/');
            let tag_name = tag
                .trim_start_matches('/')
                .trim_end_matches('/')
                .split_whitespace()
                .next()
                .unwrap_or("");
            let local = tag_name.rsplit(':').next().unwrap_or(tag_name);

            if !is_end {
                match kind {
                    0 => {
                        // DOCX
                        if local == "p" {
                            current_para.clear();
                            is_heading = false;
                        } else if local == "pStyle" && (tag.contains("Heading") || tag.contains("Title")) {
                            is_heading = true;
                        } else if local == "t" {
                            in_text_tag = true;
                        } else if local == "tab" {
                            current_para.push(' ');
                        } else if local == "br" || local == "cr" {
                            current_para.push('\n');
                        }
                    }
                    1 => {
                        if local == "t" {
                            in_text_tag = true;
                        }
                    }
                    2 => {
                        if local == "t" {
                            in_text_tag = true;
                            in_numeric_v = false;
                        } else if local == "v" {
                            in_text_tag = true;
                            in_numeric_v = true;
                        }
                    }
                    3 => {
                        if local == "h" || local == "p" {
                            in_text_tag = true;
                            is_heading = local == "h";
                            current_para.clear();
                        } else if local == "s" && in_text_tag {
                            current_para.push(' ');
                        }
                    }
                    _ => {}
                }
            }
            if is_end || self_closing {
                match kind {
                    0 => {
                        if local == "t" {
                            in_text_tag = false;
                        } else if local == "p" {
                            let t = current_para.trim();
                            if !t.is_empty() {
                                if title.is_empty() && is_heading && t.chars().count() < 120 {
                                    title = t.to_string();
                                }
                                out.push_str(t);
                                out.push('\n');
                            }
                        } else if local == "tc" {
                            if !out.ends_with("  ") {
                                out.push_str("  ");
                            }
                        }
                    }
                    1 | 2 => {
                        if local == "t" || local == "v" {
                            let t = current_para.trim();
                            if !t.is_empty() && (!in_numeric_v || t.parse::<f64>().is_err()) {
                                if title.is_empty() && kind == 1 {
                                    title = t.to_string();
                                }
                                out.push_str(t);
                                out.push(' ');
                            }
                            current_para.clear();
                            in_text_tag = false;
                            in_numeric_v = false;
                        }
                    }
                    3 => {
                        if local == "h" || local == "p" {
                            let t = current_para.trim();
                            if !t.is_empty() {
                                if title.is_empty() && is_heading {
                                    title = t.to_string();
                                }
                                out.push_str(t);
                                out.push_str("\n\n");
                            }
                            in_text_tag = false;
                        }
                    }
                    _ => {}
                }
            }
            i += gt + 1;
            continue;
        }

        let next_lt = xml[i..].find('<').map(|p| i + p).unwrap_or(xml.len());
        if in_text_tag {
            let segment = unescape_html(&xml[i..next_lt]);
            current_para.push_str(&segment);
        }
        i = next_lt;
    }

    (truncate_chars(clean_text(&out), max_chars), title)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_markdown_strip() {
        let md = "---\ntitle: Hello world\n---\n# Heading\n\nSome **bold** text and a [link](http://x.y).\n\n```python\nprint('code')\n```\n- item one\n";
        let (text, title) = parse_markdown_str(md, 10_000);
        assert_eq!(title, "Hello world");
        assert!(!text.contains("**"));
        assert!(!text.contains("http://x.y"));
        assert!(text.contains("link"));
        assert!(text.contains("item one"));
        assert!(!text.contains("```"));
    }
}
