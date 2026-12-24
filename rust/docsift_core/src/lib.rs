mod parsers;
mod scanner;
mod text;

use std::collections::HashSet;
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
