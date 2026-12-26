mod bigdata;
mod bloom;
mod docsearch;
mod mdf;
mod parsers;
mod query;
mod scanner;
mod similarity;
mod text;

use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::slice;
use std::sync::{OnceLock, RwLock};

#[repr(C)]
pub struct RustBuf {
    pub ptr: *mut u8,
    pub len: usize,
    pub cap: usize,
}

impl RustBuf {
    fn from_vec(mut v: Vec<u8>) -> Self {
        let ptr = v.as_mut_ptr();
        let len = v.len();
        let cap = v.capacity();
        std::mem::forget(v);
        Self { ptr, len, cap }
    }

    fn from_string(s: String) -> Self {
        Self::from_vec(s.into_bytes())
    }
}

#[no_mangle]
pub unsafe extern "C" fn docsift_free_buf(ptr: *mut u8, len: usize, cap: usize) {
    if !ptr.is_null() && cap > 0 {
        drop(Vec::from_raw_parts(ptr, len, cap));
    }
}

#[inline]
unsafe fn read_str<'a>(ptr: *const u8, len: usize) -> &'a str {
    if ptr.is_null() || len == 0 {
        return "";
    }
    let bytes = slice::from_raw_parts(ptr, len);
    std::str::from_utf8(bytes).unwrap_or("")
}

#[inline]
fn write_u32(out: &mut Vec<u8>, v: u32) {
    out.extend_from_slice(&v.to_le_bytes());
}

#[inline]
fn write_u64(out: &mut Vec<u8>, v: u64) {
    out.extend_from_slice(&v.to_le_bytes());
}

#[inline]
fn write_i64(out: &mut Vec<u8>, v: i64) {
    out.extend_from_slice(&v.to_le_bytes());
}

#[inline]
fn write_f64(out: &mut Vec<u8>, v: f64) {
    out.extend_from_slice(&v.to_le_bytes());
}

#[inline]
fn write_str(out: &mut Vec<u8>, s: &str) {
    write_u32(out, s.len() as u32);
    out.extend_from_slice(s.as_bytes());
}

#[inline]
fn read_packed_u32(buf: &[u8], off: &mut usize) -> Option<u32> {
    if *off + 4 > buf.len() {
        return None;
    }
    let v = u32::from_le_bytes([buf[*off], buf[*off + 1], buf[*off + 2], buf[*off + 3]]);
    *off += 4;
    Some(v)
}

#[inline]
fn read_packed_i64(buf: &[u8], off: &mut usize) -> Option<i64> {
    if *off + 8 > buf.len() {
        return None;
    }
    let v = i64::from_le_bytes([
        buf[*off], buf[*off + 1], buf[*off + 2], buf[*off + 3],
        buf[*off + 4], buf[*off + 5], buf[*off + 6], buf[*off + 7],
    ]);
    *off += 8;
    Some(v)
}

#[inline]
fn read_packed_u64(buf: &[u8], off: &mut usize) -> Option<u64> {
    read_packed_i64(buf, off).map(|v| v as u64)
}

#[inline]
fn read_packed_str<'a>(buf: &'a [u8], off: &mut usize) -> Option<&'a str> {
    let n = read_packed_u32(buf, off)? as usize;
    if *off + n > buf.len() {
        return None;
    }
    let s = std::str::from_utf8(&buf[*off..*off + n]).ok()?;
    *off += n;
    Some(s)
}

#[no_mangle]
pub extern "C" fn docsift_version() -> RustBuf {
    RustBuf::from_string(env!("CARGO_PKG_VERSION").to_string())
}

#[no_mangle]
pub unsafe extern "C" fn docsift_normalize_text(ptr: *const u8, len: usize) -> RustBuf {
    let s = read_str(ptr, len);
    RustBuf::from_string(text::normalize_text(s))
}

#[no_mangle]
pub unsafe extern "C" fn docsift_clean_text(ptr: *const u8, len: usize) -> RustBuf {
    let s = read_str(ptr, len);
    RustBuf::from_string(text::clean_text(s))
}

#[no_mangle]
pub unsafe extern "C" fn docsift_word_count(ptr: *const u8, len: usize) -> usize {
    text::word_count(read_str(ptr, len))
}

#[no_mangle]
pub unsafe extern "C" fn docsift_content_hash(ptr: *const u8, len: usize) -> RustBuf {
    let bytes = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    RustBuf::from_string(text::content_hash_hex(bytes))
}

/// Input packed: u32 n_roots, [str], u32 n_exts, [str], u32 n_excl, [str], u64 max_bytes
/// Output packed: u32 count, [str path, str root, u64 size, f64 mtime]
#[no_mangle]
pub unsafe extern "C" fn docsift_scan_roots(ptr: *const u8, len: usize, max_bytes: u64) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;

    let mut read_vec = || -> Vec<String> {
        let count = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
        let mut v = Vec::with_capacity(count);
        for _ in 0..count {
            if let Some(s) = read_packed_str(buf, &mut off) {
                v.push(s.to_string());
            }
        }
        v
    };

    let roots = read_vec();
    let exts = read_vec();
    let excl = read_vec();

    let entries = scanner::scan_roots(&roots, &exts, &excl, max_bytes);
    let mut out = Vec::with_capacity(entries.len() * 64 + 4);
    write_u32(&mut out, entries.len() as u32);
    for e in entries {
        write_str(&mut out, &e.path);
        write_str(&mut out, &e.root);
        write_u64(&mut out, e.size);
        write_f64(&mut out, e.mtime);
    }
    RustBuf::from_vec(out)
}

/// Parse single text/code/md/html/json/csv file.
/// Output packed: u8 ok (1/0), if ok: [str title, str text, str hash, u64 wc], else: [str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_parse_text_file(ptr: *const u8, len: usize, max_chars: usize) -> RustBuf {
    let path_str = read_str(ptr, len);
    let mut out = Vec::new();
    match parsers::parse_text_file(Path::new(path_str), max_chars) {
        Ok(doc) => {
            out.push(1);
            write_str(&mut out, &doc.title);
            write_str(&mut out, &doc.text);
            write_str(&mut out, &doc.content_hash);
            write_u64(&mut out, doc.word_count as u64);
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}

/// Parse a batch of text files in parallel.
/// Input packed: u32 count, [str path]
/// Output packed: u32 count, [u8 ok, if ok: str title, str text, str hash, u64 wc else: str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_parse_text_batch(ptr: *const u8, len: usize, max_chars: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let count = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut paths = Vec::with_capacity(count);
    for _ in 0..count {
        if let Some(s) = read_packed_str(buf, &mut off) {
            paths.push(s.to_string());
        }
    }

    let parsed = parsers::parse_text_files_batch(&paths, max_chars);
    let mut out = Vec::with_capacity(parsed.len() * 256 + 4);
    write_u32(&mut out, parsed.len() as u32);
    for (_path, doc_opt, err_opt) in parsed {
        if let Some(doc) = doc_opt {
            out.push(1);
            write_str(&mut out, &doc.title);
            write_str(&mut out, &doc.text);
            write_str(&mut out, &doc.content_hash);
            write_u64(&mut out, doc.word_count as u64);
        } else {
            out.push(0);
            write_str(&mut out, &err_opt.unwrap_or_default());
        }
    }
    RustBuf::from_vec(out)
}

/// Extract text and title from Office XML (`kind`: 0=docx, 1=pptx, 2=xlsx, 3=odt) or HTML (`kind=4`).
/// Output packed: [str title, str text]
#[no_mangle]
pub unsafe extern "C" fn docsift_extract_markup(ptr: *const u8, len: usize, kind: u8, max_chars: usize) -> RustBuf {
    let raw = read_str(ptr, len);
    let (text, title) = if kind == 4 {
        let (t, ttl) = parsers::strip_html_to_text(raw);
        let limited: String = t.chars().take(max_chars).collect();
        (limited, ttl)
    } else {
        parsers::extract_office_xml(raw, kind, max_chars)
    };
    let mut out = Vec::with_capacity(title.len() + text.len() + 8);
    write_str(&mut out, &title);
    write_str(&mut out, &text);
    RustBuf::from_vec(out)
}

// Cached vocabulary in Rust memory for <1ms fuzzy lookups
static VOCAB_CACHE: OnceLock<RwLock<Vec<(String, i64)>>> = OnceLock::new();

fn vocab_store() -> &'static RwLock<Vec<(String, i64)>> {
    VOCAB_CACHE.get_or_init(|| RwLock::new(Vec::new()))
}

/// Input packed: u32 count, [str term, i64 doc_count]
#[no_mangle]
pub unsafe extern "C" fn docsift_set_vocab(ptr: *const u8, len: usize) -> usize {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let count = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut vocab = Vec::with_capacity(count);
    for _ in 0..count {
        let Some(term) = read_packed_str(buf, &mut off) else { break };
        let Some(dc) = read_packed_i64(buf, &mut off) else { break };
        vocab.push((term.to_string(), dc));
    }
    let n = vocab.len();
    *vocab_store().write().unwrap() = vocab;
    n
}

/// Fuzzy match against the cached vocabulary (if `vocab_len == 0`) or passed packed vocab.
/// Output packed: u32 count, [str term]
#[no_mangle]
pub unsafe extern "C" fn docsift_fuzzy_match(
    word_ptr: *const u8,
    word_len: usize,
    vocab_ptr: *const u8,
    vocab_len: usize,
    limit: usize,
) -> RustBuf {
    let word = read_str(word_ptr, word_len);
    let matches = if vocab_ptr.is_null() || vocab_len == 0 {
        let guard = vocab_store().read().unwrap();
        text::fuzzy_match(word, &guard, limit)
    } else {
        let buf = slice::from_raw_parts(vocab_ptr, vocab_len);
        let mut off = 0usize;
        let count = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
        let mut vocab = Vec::with_capacity(count);
        for _ in 0..count {
            let Some(term) = read_packed_str(buf, &mut off) else { break };
            let Some(dc) = read_packed_i64(buf, &mut off) else { break };
            vocab.push((term.to_string(), dc));
        }
        text::fuzzy_match(word, &vocab, limit)
    };

    let mut out = Vec::with_capacity(64);
    write_u32(&mut out, matches.len() as u32);
    for m in matches {
        write_str(&mut out, &m);
    }
    RustBuf::from_vec(out)
}

/// Packed terms input: u32 count, [str term, u8 is_phrase, u8 whole_word]
/// Output packed: u32 count, [u32 start, u32 end]
#[no_mangle]
pub unsafe extern "C" fn docsift_find_spans(
    text_ptr: *const u8,
    text_len: usize,
    terms_ptr: *const u8,
    terms_len: usize,
    max_spans: usize,
    case_sensitive: u8,
) -> RustBuf {
    let body = read_str(text_ptr, text_len);
    let tbuf = if terms_ptr.is_null() || terms_len == 0 {
        &[]
    } else {
        slice::from_raw_parts(terms_ptr, terms_len)
    };
    let mut off = 0usize;
    let count = read_packed_u32(tbuf, &mut off).unwrap_or(0) as usize;
    let mut terms: Vec<(&str, bool, bool)> = Vec::with_capacity(count);
    for _ in 0..count {
        let Some(t) = read_packed_str(tbuf, &mut off) else { break };
        if off + 2 > tbuf.len() {
            break;
        }
        let is_phrase = tbuf[off] != 0;
        let whole_word = tbuf[off + 1] != 0;
        off += 2;
        terms.push((t, is_phrase, whole_word));
    }

    let spans = text::find_flexible_spans(body, &terms, max_spans, case_sensitive != 0);
    let mut out = Vec::with_capacity(4 + spans.len() * 8);
    write_u32(&mut out, spans.len() as u32);
    for (s, e) in spans {
        write_u32(&mut out, s as u32);
        write_u32(&mut out, e as u32);
    }
    RustBuf::from_vec(out)
}

/// Output packed: u32 hits, str snippet
#[no_mangle]
pub unsafe extern "C" fn docsift_count_and_snippet(
    text_ptr: *const u8,
    text_len: usize,
    terms_ptr: *const u8,
    terms_len: usize,
    case_sensitive: u8,
    radius: usize,
) -> RustBuf {
    let body = read_str(text_ptr, text_len);
    let tbuf = if terms_ptr.is_null() || terms_len == 0 {
        &[]
    } else {
        slice::from_raw_parts(terms_ptr, terms_len)
    };
    let mut off = 0usize;
    let count = read_packed_u32(tbuf, &mut off).unwrap_or(0) as usize;
    let mut terms: Vec<(&str, bool, bool)> = Vec::with_capacity(count);
    for _ in 0..count {
        let Some(t) = read_packed_str(tbuf, &mut off) else { break };
        if off + 2 > tbuf.len() {
            break;
        }
        let is_phrase = tbuf[off] != 0;
        let whole_word = tbuf[off + 1] != 0;
        off += 2;
        terms.push((t, is_phrase, whole_word));
    }

    let (hits, snip) = text::count_and_snippet_flexible(body, &terms, case_sensitive != 0, radius);
    let mut out = Vec::with_capacity(8 + snip.len());
    write_u32(&mut out, hits as u32);
    write_str(&mut out, &snip);
    RustBuf::from_vec(out)
}

/// Tokenize normalized text into `(word, freq)` pairs excluding stopwords, for fast TF-IDF similarity.
/// Input: text + packed stopwords (u32 n, [str])
/// Output packed: u32 n, [str word, u32 freq]
#[no_mangle]
pub unsafe extern "C" fn docsift_term_freq(
    text_ptr: *const u8,
    text_len: usize,
    sw_ptr: *const u8,
    sw_len: usize,
    top_n: usize,
) -> RustBuf {
    let raw = read_str(text_ptr, text_len);
    let sw_buf = if sw_ptr.is_null() || sw_len == 0 {
        &[]
    } else {
        slice::from_raw_parts(sw_ptr, sw_len)
    };
    let mut off = 0usize;
    let sw_count = read_packed_u32(sw_buf, &mut off).unwrap_or(0) as usize;
    let mut stopwords: HashSet<&str> = HashSet::with_capacity(sw_count);
    for _ in 0..sw_count {
        if let Some(s) = read_packed_str(sw_buf, &mut off) {
            stopwords.insert(s);
        }
    }

    let norm = text::normalize_text(raw).to_lowercase();
    let mut counts: std::collections::HashMap<String, u32> = std::collections::HashMap::new();
    let mut cur = String::new();
    for ch in norm.chars().chain(std::iter::once(' ')) {
        if ch.is_alphanumeric() {
            cur.push(ch);
        } else if !cur.is_empty() {
            let clen = cur.chars().count();
            if (3..=30).contains(&clen) && !cur.chars().all(|c| c.is_ascii_digit()) && !stopwords.contains(cur.as_str()) {
                *counts.entry(cur.clone()).or_insert(0) += 1;
            }
            cur.clear();
        }
    }

    let mut vec: Vec<(String, u32)> = counts.into_iter().collect();
    vec.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    vec.truncate(top_n);

    let mut out = Vec::with_capacity(vec.len() * 16 + 4);
    write_u32(&mut out, vec.len() as u32);
    for (w, c) in vec {
        write_str(&mut out, &w);
        write_u32(&mut out, c);
    }
    RustBuf::from_vec(out)
}

/// Parse user query into packed `QueryTerm` items.
/// Output packed: u32 count, [str text, str raw_text, u8 phrase, u8 negated, u8 is_or, str column, i32 near_dist]
#[no_mangle]
pub unsafe extern "C" fn docsift_parse_query(ptr: *const u8, len: usize) -> RustBuf {
    let raw = read_str(ptr, len);
    let terms = query::parse_query_rs(raw);
    let mut out = Vec::with_capacity(terms.len() * 32 + 4);
    write_u32(&mut out, terms.len() as u32);
    for t in terms {
        write_str(&mut out, &t.text);
        write_str(&mut out, &t.raw_text);
        out.push(u8::from(t.phrase));
        out.push(u8::from(t.negated));
        out.push(u8::from(t.is_or));
        write_str(&mut out, &t.column);
        out.extend_from_slice(&t.near_dist.to_le_bytes());
    }
    RustBuf::from_vec(out)
}

/// Build an FTS5 MATCH string directly in Rust.
/// Input packed: u32 n_terms, [str text, str raw_text, u8 phrase, u8 negated, u8 is_or, str column, i32 near_dist],
///               u32 n_exp, [str key, u32 n_alts, [str alt]], u8 whole_word, u8 persian_expand
#[no_mangle]
pub unsafe extern "C" fn docsift_build_match(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let n_terms = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut terms = Vec::with_capacity(n_terms);
    for _ in 0..n_terms {
        let Some(text) = read_packed_str(buf, &mut off) else { break };
        let Some(raw_text) = read_packed_str(buf, &mut off) else { break };
        if off + 3 > buf.len() { break; }
        let phrase = buf[off] != 0;
        let negated = buf[off + 1] != 0;
        let is_or = buf[off + 2] != 0;
        off += 3;
        let Some(column) = read_packed_str(buf, &mut off) else { break };
        if off + 4 > buf.len() { break; }
        let near_dist = i32::from_le_bytes([buf[off], buf[off + 1], buf[off + 2], buf[off + 3]]);
        off += 4;
        terms.push(query::QueryTerm {
            text: text.to_string(),
            raw_text: raw_text.to_string(),
            phrase,
            negated,
            is_or,
            column: column.to_string(),
            near_dist,
        });
    }

    let n_exp = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut exps = Vec::with_capacity(n_exp);
    for _ in 0..n_exp {
        let Some(k) = read_packed_str(buf, &mut off) else { break };
        let n_alts = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
        let mut alts = Vec::with_capacity(n_alts);
        for _ in 0..n_alts {
            if let Some(a) = read_packed_str(buf, &mut off) {
                alts.push(a.to_string());
            }
        }
        exps.push((k.to_string(), alts));
    }

    let whole_word = buf.get(off).copied().unwrap_or(0) != 0;
    let persian_expand = buf.get(off + 1).copied().unwrap_or(0) != 0;
    let expr = query::build_match_rs(&terms, &exps, whole_word, persian_expand);
    RustBuf::from_string(expr)
}

#[no_mangle]
pub unsafe extern "C" fn docsift_to_flexible_regex(
    ptr: *const u8,
    len: usize,
    is_phrase: u8,
    whole_word: u8,
) -> RustBuf {
    let s = read_str(ptr, len);
    RustBuf::from_string(query::to_flexible_regex_rs(s, is_phrase != 0, whole_word != 0))
}

#[no_mangle]
pub unsafe extern "C" fn docsift_expand_persian(ptr: *const u8, len: usize) -> RustBuf {
    let s = read_str(ptr, len);
    let vars = text::expand_persian_variants_rs(s);
    let mut out = Vec::with_capacity(64);
    write_u32(&mut out, vars.len() as u32);
    for v in vars {
        write_str(&mut out, &v);
    }
    RustBuf::from_vec(out)
}

/// Extract TF-IDF key terms in Rust given text + stopwords + doc_counts.
/// Input packed: str text, u32 n_sw, [str], u32 n_dc, [str term, i64 df], i64 total_docs, u32 count
#[no_mangle]
pub unsafe extern "C" fn docsift_extract_key_terms(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let text_str = read_packed_str(buf, &mut off).unwrap_or("");
    let n_sw = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut sw = HashSet::with_capacity(n_sw);
    for _ in 0..n_sw {
        if let Some(s) = read_packed_str(buf, &mut off) {
            sw.insert(s);
        }
    }
    let n_dc = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut dc: HashMap<&str, i64> = HashMap::with_capacity(n_dc);
    for _ in 0..n_dc {
        let Some(k) = read_packed_str(buf, &mut off) else { break };
        let Some(v) = read_packed_i64(buf, &mut off) else { break };
        dc.insert(k, v);
    }
    let total_docs = read_packed_i64(buf, &mut off).unwrap_or(1);
    let count = read_packed_u32(buf, &mut off).unwrap_or(12) as usize;

    let res = similarity::extract_key_terms_rs(text_str, &sw, &dc, total_docs, count);
    let mut out = Vec::with_capacity(res.len() * 16 + 4);
    write_u32(&mut out, res.len() as u32);
    for w in res {
        write_str(&mut out, &w);
    }
    RustBuf::from_vec(out)
}

/// Fast index diffing in Rust.
/// Input packed: u32 n_found, [str path, u64 size, f64 mtime], u32 n_known, [str path, i64 id, f64 mtime, u64 size]
/// Output packed: u32 n_pending, [u32 found_idx], u32 n_stale, [i64 doc_id]
#[no_mangle]
pub unsafe extern "C" fn docsift_diff_signatures(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let n_found = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut found = Vec::with_capacity(n_found);
    for _ in 0..n_found {
        let Some(p) = read_packed_str(buf, &mut off) else { break };
        if off + 16 > buf.len() { break; }
        let size = u64::from_le_bytes([
            buf[off], buf[off + 1], buf[off + 2], buf[off + 3],
            buf[off + 4], buf[off + 5], buf[off + 6], buf[off + 7],
        ]);
        let mtime = f64::from_le_bytes([
            buf[off + 8], buf[off + 9], buf[off + 10], buf[off + 11],
            buf[off + 12], buf[off + 13], buf[off + 14], buf[off + 15],
        ]);
        off += 16;
        found.push((p, size, mtime));
    }

    let n_known = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut known = Vec::with_capacity(n_known);
    for _ in 0..n_known {
        let Some(p) = read_packed_str(buf, &mut off) else { break };
        let Some(id) = read_packed_i64(buf, &mut off) else { break };
        if off + 16 > buf.len() { break; }
        let mtime = f64::from_le_bytes([
            buf[off], buf[off + 1], buf[off + 2], buf[off + 3],
            buf[off + 4], buf[off + 5], buf[off + 6], buf[off + 7],
        ]);
        let size = u64::from_le_bytes([
            buf[off + 8], buf[off + 9], buf[off + 10], buf[off + 11],
            buf[off + 12], buf[off + 13], buf[off + 14], buf[off + 15],
        ]);
        off += 16;
        known.push((p, id, mtime, size));
    }

    let (pending, stale) = similarity::diff_signatures_rs(&found, &known);
    let mut out = Vec::with_capacity(8 + pending.len() * 4 + stale.len() * 8);
    write_u32(&mut out, pending.len() as u32);
    for idx in pending {
        write_u32(&mut out, idx as u32);
    }
    write_u32(&mut out, stale.len() as u32);
    for id in stale {
        out.extend_from_slice(&id.to_le_bytes());
    }
    RustBuf::from_vec(out)
}

// ---------------------------------------------------------------------------
// Big Data / Multi-GB Database C-ABI Exports
// ---------------------------------------------------------------------------

#[no_mangle]
pub extern "C" fn docsift_big_cancel_search() {
    bigdata::cancel_big_search();
}

#[no_mangle]
pub extern "C" fn docsift_big_cancel_index() {
    bigdata::cancel_big_index();
}

/// Output packed: u64 bytes_done, u64 bytes_total, u64 rows_done
#[no_mangle]
pub extern "C" fn docsift_big_index_progress() -> RustBuf {
    let (bd, bt, rd) = bigdata::big_index_progress();
    let mut out = Vec::with_capacity(24);
    write_u64(&mut out, bd);
    write_u64(&mut out, bt);
    write_u64(&mut out, rd);
    RustBuf::from_vec(out)
}

fn write_big_meta(out: &mut Vec<u8>, idx: &bigdata::BigFileIndex) {
    write_u64(out, idx.file_size);
    write_u64(out, idx.total_rows);
    out.push(idx.delimiter);
    out.push(u8::from(idx.is_jsonl));
    out.push(u8::from(idx.fully_indexed));
    out.push(u8::from(idx.has_bloom));
    out.push(idx.encoding_code);
    write_u32(out, idx.headers.len() as u32);
    for h in &idx.headers {
        write_str(out, h);
    }
}

/// Input packed: str path, str cache_dir, u8 build_mode (0=quick open, 1=sparse index, 2=sparse + bloom fast index)
/// Output packed: u8 ok, if ok: [u64 file_size, u64 total_rows, u8 delim, u8 is_jsonl, u8 fully_indexed, u8 has_bloom, u8 encoding_code, u32 n_headers, [str]] else [str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_big_open(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let path = read_packed_str(buf, &mut off).unwrap_or("");
    let cache_dir = read_packed_str(buf, &mut off).unwrap_or("");
    let build_mode = buf.get(off).copied().unwrap_or(0);

    let res = match build_mode {
        2 => bigdata::build_sparse_and_bloom(path, cache_dir),
        1 => bigdata::build_sparse_index(path, cache_dir),
        _ => bigdata::open_big_file(path, cache_dir),
    };

    let mut out = Vec::with_capacity(256);
    match res {
        Ok(idx) => {
            out.push(1);
            write_big_meta(&mut out, &idx);
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}

/// Parallel batch open of multiple massive files (headers/samples + `.didx`/`.dblm` checks).
#[no_mangle]
pub unsafe extern "C" fn docsift_big_open_batch(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let n_paths = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut paths = Vec::with_capacity(n_paths);
    for _ in 0..n_paths {
        if let Some(p) = read_packed_str(buf, &mut off) {
            paths.push(p.to_string());
        }
    }
    let cache_dir = read_packed_str(buf, &mut off).unwrap_or("");
    let results = bigdata::open_big_files_batch(&paths, cache_dir);

    let mut out = Vec::with_capacity(results.len() * 256 + 16);
    write_u32(&mut out, results.len() as u32);
    for (_, res) in results {
        match res {
            Ok(idx) => {
                out.push(1);
                write_big_meta(&mut out, &idx);
            }
            Err(err) => {
                out.push(0);
                write_str(&mut out, &err);
            }
        }
    }
    RustBuf::from_vec(out)
}

/// Build Sparse + Block-Bloom fast indexes across multiple massive files in Rust.
#[no_mangle]
pub unsafe extern "C" fn docsift_big_build_all(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let n_paths = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut paths = Vec::with_capacity(n_paths);
    for _ in 0..n_paths {
        if let Some(p) = read_packed_str(buf, &mut off) {
            paths.push(p.to_string());
        }
    }
    let cache_dir = read_packed_str(buf, &mut off).unwrap_or("");
    let build_bloom = buf.get(off).copied().unwrap_or(1) != 0;

    let mut out = Vec::with_capacity(paths.len() * 256 + 16);
    match bigdata::build_all_indexes(&paths, cache_dir, build_bloom) {
        Ok(list) => {
            out.push(1);
            write_u32(&mut out, list.len() as u32);
            for idx in list {
                write_big_meta(&mut out, &idx);
            }
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}

/// Export an encoded/legacy Big-Data file into a clean readable UTF-8 (BOM) CSV/TSV/JSONL file.
/// Input packed: str path, str cache_dir, str out_path
/// Output packed: u8 ok, if ok: [u64 rows_written] else [str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_big_export_decoded(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let path = read_packed_str(buf, &mut off).unwrap_or("");
    let cache_dir = read_packed_str(buf, &mut off).unwrap_or("");
    let out_path = read_packed_str(buf, &mut off).unwrap_or("");
    let mut out = Vec::with_capacity(32);
    match bigdata::export_decoded_utf8(path, cache_dir, out_path) {
        Ok(rows) => {
            out.push(1);
            write_u64(&mut out, rows);
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}

/// Poll live streaming search hits and progress while docsift_big_search runs in background.
/// Output packed: u64 gen_id, u8 active, u8 bloom_used, u64 bytes_done, u64 bytes_total, u64 blocks_skipped, u64 blocks_total,
///                u32 n_files, [u64 per_file_hits], u32 total_hits_so_far, u32 n_new_hits, [u32 file_idx, u64 row_num, u64 byte_offset, u32 n_cells, [str]]
#[no_mangle]
pub extern "C" fn docsift_big_search_poll(since_idx: u32) -> RustBuf {
    let snap = bigdata::poll_big_search(since_idx as usize);
    let mut out = Vec::with_capacity(1024);
    write_u64(&mut out, snap.gen_id);
    out.push(u8::from(snap.active));
    out.push(u8::from(snap.bloom_used));
    write_u64(&mut out, snap.bytes_done);
    write_u64(&mut out, snap.bytes_total);
    write_u64(&mut out, snap.blocks_skipped);
    write_u64(&mut out, snap.blocks_total);
    write_u32(&mut out, snap.per_file_hits.len() as u32);
    for c in snap.per_file_hits {
        write_u64(&mut out, c);
    }
    write_u32(&mut out, snap.total_hits as u32);
    write_u32(&mut out, snap.new_hits.len() as u32);
    for h in snap.new_hits {
        write_u32(&mut out, h.file_idx as u32);
        write_u64(&mut out, h.row_number);
        write_u64(&mut out, h.byte_offset);
        write_u32(&mut out, h.cells.len() as u32);
        for c in h.cells {
            write_str(&mut out, &c);
        }
    }
    RustBuf::from_vec(out)
}

/// Read rows from opened big file.
/// Output packed: u8 ok, if ok: [u32 n_rows, [u64 row_num, u32 n_cells, [str]]] else [str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_big_read_rows(
    ptr: *const u8,
    len: usize,
    start_row: u64,
    count: usize,
) -> RustBuf {
    let path = read_str(ptr, len);
    let mut out = Vec::with_capacity(count * 128 + 16);
    match bigdata::read_big_rows(path, start_row, count) {
        Ok(rows) => {
            out.push(1);
            write_u32(&mut out, rows.len() as u32);
            for (rnum, cells) in rows {
                write_u64(&mut out, rnum);
                write_u32(&mut out, cells.len() as u32);
                for c in cells {
                    write_str(&mut out, &c);
                }
            }
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}

/// Search one or more multi-GB files in parallel.
/// Input packed: u32 n_paths, [str path], str cache_dir, str query, str col_filter, u8 case, u8 whole, u8 regex, u32 max_results
/// Output packed: u8 ok, if ok: [u64 bytes_scanned, u32 n_hits, [u32 file_idx, u64 row_num, u64 byte_offset, u32 n_cells, [str]]] else [str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_big_search(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let n_paths = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut paths = Vec::with_capacity(n_paths);
    for _ in 0..n_paths {
        if let Some(p) = read_packed_str(buf, &mut off) {
            paths.push(p.to_string());
        }
    }
    let cache_dir = read_packed_str(buf, &mut off).unwrap_or("");
    let query = read_packed_str(buf, &mut off).unwrap_or("");
    let col_filter = read_packed_str(buf, &mut off).unwrap_or("");
    let case_sensitive = buf.get(off).copied().unwrap_or(0) != 0;
    let whole_word = buf.get(off + 1).copied().unwrap_or(0) != 0;
    let regex_mode = buf.get(off + 2).copied().unwrap_or(0) != 0;
    off += 3;
    let max_results = read_packed_u32(buf, &mut off).unwrap_or(500) as usize;

    let mut out = Vec::with_capacity(4096);
    match bigdata::search_big_files(
        &paths, cache_dir, query, col_filter, case_sensitive, whole_word, regex_mode, max_results,
    ) {
        Ok((hits, scanned)) => {
            out.push(1);
            write_u64(&mut out, scanned);
            write_u32(&mut out, hits.len() as u32);
            for h in hits {
                write_u32(&mut out, h.file_idx as u32);
                write_u64(&mut out, h.row_number);
                write_u64(&mut out, h.byte_offset);
                write_u32(&mut out, h.cells.len() as u32);
                for c in h.cells {
                    write_str(&mut out, &c);
                }
            }
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}

/// Apply edited rows `(row_number, cells)` to a Big Data CSV/TSV/JSONL/Log file natively in Rust.
/// Input packed: str path, str cache_dir, u32 n_edits, [u64 row_num, u32 n_cells, [str cell]]
/// Output packed: u8 ok, if ok: [u64 edited_count] else [str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_big_save_edits(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let path = read_packed_str(buf, &mut off).unwrap_or("");
    let cache_dir = read_packed_str(buf, &mut off).unwrap_or("");
    let n_edits = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut edits: Vec<(u64, Vec<String>)> = Vec::with_capacity(n_edits);
    for _ in 0..n_edits {
        let Some(rnum) = read_packed_u64(buf, &mut off) else { break };
        let Some(ncells) = read_packed_u32(buf, &mut off) else { break };
        let mut cells = Vec::with_capacity(ncells as usize);
        for _ in 0..ncells {
            cells.push(read_packed_str(buf, &mut off).unwrap_or("").to_string());
        }
        edits.push((rnum, cells));
    }

    let mut out = Vec::with_capacity(32);
    match bigdata::apply_big_edits(path, cache_dir, &edits) {
        Ok(cnt) => {
            out.push(1);
            write_u64(&mut out, cnt);
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}

/// Multi-core Rust batch regex search across documents.
/// Input packed: str pattern, u8 case_sensitive, u8 whole_word, u32 limit, u32 n_docs, [i64 doc_id, str name, str body]
/// Output packed: u8 supported, u32 n_hits, [i64 doc_id, u32 hits, str snippet]
#[no_mangle]
pub unsafe extern "C" fn docsift_batch_regex_search(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let pattern = read_packed_str(buf, &mut off).unwrap_or("");
    let case_sensitive = buf.get(off).copied().unwrap_or(0) != 0;
    let whole_word = buf.get(off + 1).copied().unwrap_or(0) != 0;
    off += 2;
    let limit = read_packed_u32(buf, &mut off).unwrap_or(200) as usize;

    let mut out = Vec::with_capacity(1024);
    if !docsearch::is_fast_regex(pattern) {
        out.push(0);
        write_u32(&mut out, 0);
        return RustBuf::from_vec(out);
    }

    let n_docs = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut docs = Vec::with_capacity(n_docs);
    for _ in 0..n_docs {
        let Some(doc_id) = read_packed_i64(buf, &mut off) else { break };
        let name = read_packed_str(buf, &mut off).unwrap_or("").to_string();
        let body = read_packed_str(buf, &mut off).unwrap_or("").to_string();
        docs.push(docsearch::DocRegexInput { doc_id, name, body });
    }

    let hits = docsearch::batch_regex_search(pattern, case_sensitive, whole_word, limit, &docs);
    out.push(1);
    write_u32(&mut out, hits.len() as u32);
    for h in hits {
        write_i64(&mut out, h.doc_id);
        write_u32(&mut out, h.hits as u32);
        write_str(&mut out, &h.snippet);
    }
    RustBuf::from_vec(out)
}

/// Multi-core Rust batch hit counter & snippet builder for case-sensitive document queries.
/// Input packed: u8 case_sensitive, u32 max_words, u32 n_specs, [str text, u8 phrase, u8 whole], u32 n_docs, [i64 doc_id, str text]
/// Output packed: u32 n_hits, [i64 doc_id, u32 hits, str snippet]
#[no_mangle]
pub unsafe extern "C" fn docsift_batch_count_and_snippet(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let case_sensitive = buf.get(off).copied().unwrap_or(0) != 0;
    off += 1;
    let max_words = read_packed_u32(buf, &mut off).unwrap_or(70) as usize;
    let n_specs = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut specs = Vec::with_capacity(n_specs);
    for _ in 0..n_specs {
        let t = read_packed_str(buf, &mut off).unwrap_or("").to_string();
        let ph = buf.get(off).copied().unwrap_or(0) != 0;
        let wh = buf.get(off + 1).copied().unwrap_or(0) != 0;
        off += 2;
        specs.push((t, ph, wh));
    }
    let n_docs = read_packed_u32(buf, &mut off).unwrap_or(0) as usize;
    let mut docs = Vec::with_capacity(n_docs);
    for _ in 0..n_docs {
        let Some(doc_id) = read_packed_i64(buf, &mut off) else { break };
        let txt = read_packed_str(buf, &mut off).unwrap_or("").to_string();
        docs.push((doc_id, txt));
    }

    let res = docsearch::batch_count_and_snippet(&specs, case_sensitive, max_words, &docs);
    let mut out = Vec::with_capacity(res.len() * 128 + 8);
    write_u32(&mut out, res.len() as u32);
    for (did, cnt, snip) in res {
        write_i64(&mut out, did);
        write_u32(&mut out, cnt as u32);
        write_str(&mut out, &snip);
    }
    RustBuf::from_vec(out)
}

/// Enumerate all non-empty tables inside a Microsoft SQL Server `.mdf` database file.
/// Input packed: str mdf_path, str cache_dir
/// Output packed: u8 ok, if ok: [u32 n_tables, [str virtual_path, str table_name, u64 file_size, u64 total_rows, u8 delim, u8 is_jsonl, u8 fully_indexed, u8 has_bloom, u8 encoding_code, u32 n_headers, [str]]] else [str err]
#[no_mangle]
pub unsafe extern "C" fn docsift_mdf_list_tables(ptr: *const u8, len: usize) -> RustBuf {
    let buf = if ptr.is_null() || len == 0 { &[] } else { slice::from_raw_parts(ptr, len) };
    let mut off = 0usize;
    let mdf_path = read_packed_str(buf, &mut off).unwrap_or("");
    let cache_dir = read_packed_str(buf, &mut off).unwrap_or("");

    let mut out = Vec::with_capacity(16384);
    match mdf::open_mdf_catalog(mdf_path, cache_dir) {
        Ok(tables) => {
            out.push(1);
            write_u32(&mut out, tables.len() as u32);
            for t in tables {
                let idx = mdf::mdf_table_to_big_index(&t);
                write_str(&mut out, &t.virtual_path);
                write_str(&mut out, &t.table_name);
                write_big_meta(&mut out, &idx);
            }
        }
        Err(err) => {
            out.push(0);
            write_str(&mut out, &err);
        }
    }
    RustBuf::from_vec(out)
}
