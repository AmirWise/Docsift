use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::UNIX_EPOCH;

use crate::text::normalize_text;

const DEFAULT_STRIDE: u64 = 4096;
const SCAN_CHUNK_BYTES: usize = 4 * 1024 * 1024;
const SEARCH_CHUNK_BYTES: u64 = 8 * 1024 * 1024;

// Windows-1256 mapping for 0x80..0xFF (legacy Persian/Arabic Windows CSVs)
const WIN1256_80_FF: [char; 128] = [
    '\u{20AC}', '\u{067E}', '\u{201A}', '\u{0192}', '\u{201E}', '\u{2026}', '\u{2020}', '\u{2021}',
    '\u{02C6}', '\u{2030}', '\u{0679}', '\u{2039}', '\u{0152}', '\u{0686}', '\u{0698}', '\u{0688}',
    '\u{06AF}', '\u{2018}', '\u{2019}', '\u{201C}', '\u{201D}', '\u{2022}', '\u{2013}', '\u{2014}',
    '\u{06A9}', '\u{2122}', '\u{0691}', '\u{203A}', '\u{0153}', '\u{200C}', '\u{200D}', '\u{06BA}',
    '\u{00A0}', '\u{060C}', '\u{00A2}', '\u{00A3}', '\u{00A4}', '\u{00A5}', '\u{00A6}', '\u{00A7}',
    '\u{00A8}', '\u{00A9}', '\u{06BE}', '\u{00AB}', '\u{00AC}', '\u{00AD}', '\u{00AE}', '\u{00AF}',
    '\u{00B0}', '\u{00B1}', '\u{00B2}', '\u{00B3}', '\u{00B4}', '\u{00B5}', '\u{00B6}', '\u{00B7}',
    '\u{00B8}', '\u{00B9}', '\u{061B}', '\u{00BB}', '\u{00BC}', '\u{00BD}', '\u{00BE}', '\u{061F}',
    '\u{06C1}', '\u{0621}', '\u{0622}', '\u{0623}', '\u{0624}', '\u{0625}', '\u{0626}', '\u{0627}',
    '\u{0628}', '\u{0629}', '\u{062A}', '\u{062B}', '\u{062C}', '\u{062D}', '\u{062E}', '\u{062F}',
    '\u{0630}', '\u{0631}', '\u{0632}', '\u{0633}', '\u{0634}', '\u{0635}', '\u{0636}', '\u{00D7}',
    '\u{0637}', '\u{0638}', '\u{0639}', '\u{063A}', '\u{0640}', '\u{0641}', '\u{0642}', '\u{0643}',
    '\u{00E0}', '\u{0644}', '\u{00E2}', '\u{0645}', '\u{0646}', '\u{0647}', '\u{0648}', '\u{00E7}',
    '\u{00E8}', '\u{00E9}', '\u{00EA}', '\u{00EB}', '\u{0649}', '\u{064A}', '\u{00EE}', '\u{00EF}',
    '\u{064B}', '\u{064C}', '\u{064D}', '\u{064E}', '\u{00F4}', '\u{064F}', '\u{0650}', '\u{00F7}',
    '\u{0651}', '\u{00F9}', '\u{0652}', '\u{00FB}', '\u{00FC}', '\u{200E}', '\u{200F}', '\u{06D2}',
];

#[inline]
fn decode_bytes_smart(raw: &[u8], prefer_win1256: bool) -> String {
    if !prefer_win1256 {
        if let Ok(s) = std::str::from_utf8(raw) {
            return s.to_owned();
        }
    }
    // Check if valid UTF-8 when not forced win1256
    if prefer_win1256 {
        let mut out = String::with_capacity(raw.len());
        for &b in raw {
            if b < 0x80 {
                out.push(b as char);
            } else {
                out.push(WIN1256_80_FF[(b - 0x80) as usize]);
            }
        }
        return out;
    }
    // Fallback to Windows-1256 on invalid UTF-8
    let mut out = String::with_capacity(raw.len());
    for &b in raw {
        if b < 0x80 {
            out.push(b as char);
        } else {
            out.push(WIN1256_80_FF[(b - 0x80) as usize]);
        }
    }
    out
}

#[derive(Debug, Clone)]
pub struct BigFileIndex {
    pub path: String,
    pub file_size: u64,
    pub mtime_secs: u64,
    pub delimiter: u8, // b',' b'\t' b';' b'|' or 0 for raw line mode
    pub is_jsonl: bool,
    pub is_win1256: bool,
    pub headers: Vec<String>,
    pub data_start_offset: u64,
    pub stride: u64,
    pub checkpoints: Vec<u64>,
    pub total_rows: u64,
    pub fully_indexed: bool,
}

static INDEX_STORE: OnceLock<Mutex<HashMap<String, Arc<BigFileIndex>>>> = OnceLock::new();
static CANCEL_SEARCH: AtomicBool = AtomicBool::new(false);
static CANCEL_INDEX: AtomicBool = AtomicBool::new(false);
static IDX_BYTES_DONE: AtomicU64 = AtomicU64::new(0);
static IDX_BYTES_TOTAL: AtomicU64 = AtomicU64::new(0);
static IDX_ROWS_DONE: AtomicU64 = AtomicU64::new(0);

fn store() -> &'static Mutex<HashMap<String, Arc<BigFileIndex>>> {
    INDEX_STORE.get_or_init(|| Mutex::new(HashMap::new()))
}

pub fn cancel_big_search() {
    CANCEL_SEARCH.store(true, Ordering::SeqCst);
}

pub fn cancel_big_index() {
    CANCEL_INDEX.store(true, Ordering::SeqCst);
}

pub fn big_index_progress() -> (u64, u64, u64) {
    (
        IDX_BYTES_DONE.load(Ordering::Relaxed),
        IDX_BYTES_TOTAL.load(Ordering::Relaxed),
        IDX_ROWS_DONE.load(Ordering::Relaxed),
    )
}

/// Detect CSV delimiter from the first 64 KB sample.
fn detect_format(path: &Path, sample: &[u8]) -> (u8, bool, bool, u64) {
    let mut start_off = 0u64;
    if sample.starts_with(&[0xEF, 0xBB, 0xBF]) {
        start_off = 3;
    }
    let slice = &sample[start_off as usize..];
    let is_win1256 = match std::str::from_utf8(slice) {
        Ok(_) => false,
        Err(e) => e.error_len().is_some() || e.valid_up_to() + 4 < slice.len(),
    };

    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();

    if matches!(ext.as_str(), "jsonl" | "ndjson") {
        return (0, true, is_win1256, start_off);
    }
    if matches!(ext.as_str(), "log" | "sql" | "txt") {
        return (0, false, is_win1256, start_off);
    }
    if ext == "tsv" {
        return (b'\t', false, is_win1256, start_off);
    }

    // Count delimiter occurrences across up to first 10 non-empty lines
    let first_lines: Vec<&[u8]> = slice
        .split(|&b| b == b'\n')
        .filter(|l| !l.trim_ascii().is_empty())
        .take(10)
        .collect();

    if first_lines.is_empty() {
        return (b',', false, is_win1256, start_off);
    }

    let candidates = [b',', b';', b'\t', b'|'];
    let mut best_delim = if ext == "csv" { b',' } else { 0 };
    let mut best_score = 0usize;

    for &d in &candidates {
        let counts: Vec<usize> = first_lines
            .iter()
            .map(|l| count_unquoted_delim(l, d))
            .collect();
        let first_c = counts[0];
        if first_c == 0 {
            continue;
        }
        let consistent = counts.iter().filter(|&&c| c == first_c).count();
        let score = consistent * 100 + first_c;
        if score > best_score {
            best_score = score;
            best_delim = d;
        }
    }

    (best_delim, false, is_win1256, start_off)
}

#[inline]
fn count_unquoted_delim(line: &[u8], delim: u8) -> usize {
    let mut in_q = false;
    let mut count = 0usize;
    for &b in line {
        if b == b'"' {
            in_q = !in_q;
        } else if b == delim && !in_q {
            count += 1;
        }
    }
    count
}

/// Parse one RFC-4180 CSV line (raw bytes without trailing \r\n) into decoded cell strings.
pub fn parse_csv_row(line: &[u8], delim: u8, is_win1256: bool) -> Vec<String> {
    let mut trimmed = line;
    while trimmed.ends_with(b"\r") {
        trimmed = &trimmed[..trimmed.len() - 1];
    }
    if delim == 0 {
        return vec![decode_bytes_smart(trimmed, is_win1256)];
    }

    let mut cells = Vec::with_capacity(16);
    let mut cur = Vec::with_capacity(64);
    let mut i = 0usize;
    let n = trimmed.len();

    while i <= n {
        cur.clear();
        if i < n && trimmed[i] == b'"' {
            i += 1;
            while i < n {
                if trimmed[i] == b'"' {
                    if i + 1 < n && trimmed[i + 1] == b'"' {
                        cur.push(b'"');
                        i += 2;
                    } else {
                        i += 1;
                        break;
                    }
                } else {
                    cur.push(trimmed[i]);
                    i += 1;
                }
            }
            while i < n && trimmed[i] != delim {
                i += 1;
            }
            cells.push(decode_bytes_smart(&cur, is_win1256));
            if i < n && trimmed[i] == delim {
                i += 1;
                if i == n {
                    cells.push(String::new());
                    break;
                }
            } else {
                break;
            }
        } else {
            let start = i;
            while i < n && trimmed[i] != delim {
                i += 1;
            }
            cells.push(decode_bytes_smart(&trimmed[start..i], is_win1256));
            if i < n && trimmed[i] == delim {
                i += 1;
                if i == n {
                    cells.push(String::new());
                    break;
                }
            } else {
                break;
            }
        }
    }

    cells
}

/// Extract JSONL keys / values cleanly for flat JSON objects.
fn parse_jsonl_object(line: &str) -> Vec<(String, String)> {
    let trimmed = line.trim();
    if !trimmed.starts_with('{') {
        return vec![("Line".to_string(), trimmed.to_string())];
    }
    let bytes = trimmed.as_bytes();
    let mut pairs = Vec::new();
    let mut i = 1usize;
    while i < bytes.len() {
        while i < bytes.len() && (bytes[i].is_ascii_whitespace() || bytes[i] == b',') {
            i += 1;
        }
        if i >= bytes.len() || bytes[i] == b'}' {
            break;
        }
        if bytes[i] != b'"' {
            break;
        }
        let (key, next_i) = read_json_string(trimmed, i);
        i = next_i;
        while i < bytes.len() && bytes[i] != b':' {
            i += 1;
        }
        if i >= bytes.len() {
            break;
        }
        i += 1;
        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        if i >= bytes.len() {
            break;
        }
        let (val, next_v) = if bytes[i] == b'"' {
            read_json_string(trimmed, i)
        } else {
            let start = i;
            let mut depth = 0i32;
            let mut in_s = false;
            while i < bytes.len() {
                let b = bytes[i];
                if b == b'"' && (i == 0 || bytes[i - 1] != b'\\') {
                    in_s = !in_s;
                } else if !in_s {
                    if b == b'{' || b == b'[' {
                        depth += 1;
                    } else if b == b'}' || b == b']' {
                        if depth == 0 {
                            break;
                        }
                        depth -= 1;
                    } else if b == b',' && depth == 0 {
                        break;
                    }
                }
                i += 1;
            }
            (trimmed[start..i].trim().to_string(), i)
        };
        i = next_v;
        pairs.push((key, val));
    }
    if pairs.is_empty() {
        vec![("JSON".to_string(), trimmed.to_string())]
    } else {
        pairs
    }
}

fn read_json_string(s: &str, quote_pos: usize) -> (String, usize) {
    let bytes = s.as_bytes();
    let mut i = quote_pos + 1;
    let mut out = String::new();
    while i < bytes.len() {
        if bytes[i] == b'\\' && i + 1 < bytes.len() {
            let esc = bytes[i + 1];
            match esc {
                b'"' => out.push('"'),
                b'\\' => out.push('\\'),
                b'/' => out.push('/'),
                b'n' => out.push('\n'),
                b'r' => out.push('\r'),
                b't' => out.push('\t'),
                b'u' if i + 5 < bytes.len() => {
                    if let Ok(code) = u16::from_str_radix(&s[i + 2..i + 6], 16) {
                        if let Some(ch) = char::from_u32(code as u32) {
                            out.push(ch);
                        }
                    }
                    i += 6;
                    continue;
                }
                _ => out.push(esc as char),
            }
            i += 2;
        } else if bytes[i] == b'"' {
            return (out, i + 1);
        } else {
            let ch = s[i..].chars().next().unwrap();
            out.push(ch);
            i += ch.len_utf8();
        }
    }
    (out, i)
}

fn cache_file_path(cache_dir: &str, path: &str, size: u64, mtime: u64) -> PathBuf {
    let key = crate::text::content_hash_hex(format!("{path}|{size}|{mtime}").as_bytes());
    Path::new(cache_dir).join(format!("{key}.didx"))
}

fn load_cached_index(cache_path: &Path, path: &str, size: u64, mtime: u64) -> Option<BigFileIndex> {
    let raw = fs::read(cache_path).ok()?;
    if raw.len() < 32 || &raw[0..6] != b"DIDX01" {
        return None;
    }
    let mut off = 6usize;
    let rd_u64 = |b: &[u8], o: &mut usize| -> Option<u64> {
        if *o + 8 > b.len() { return None; }
        let v = u64::from_le_bytes(b[*o..*o + 8].try_into().ok()?);
        *o += 8;
        Some(v)
    };
    let rd_u32 = |b: &[u8], o: &mut usize| -> Option<u32> {
        if *o + 4 > b.len() { return None; }
        let v = u32::from_le_bytes(b[*o..*o + 4].try_into().ok()?);
        *o += 4;
        Some(v)
    };

    let c_size = rd_u64(&raw, &mut off)?;
    let c_mtime = rd_u64(&raw, &mut off)?;
    if c_size != size || c_mtime != mtime {
        return None;
    }
    let delim = raw.get(off).copied()?;
    let is_jsonl = raw.get(off + 1).copied()? != 0;
    let is_win1256 = raw.get(off + 2).copied()? != 0;
    off += 3;
    let data_start_offset = rd_u64(&raw, &mut off)?;
    let stride = rd_u64(&raw, &mut off)?;
    let total_rows = rd_u64(&raw, &mut off)?;
    let n_headers = rd_u32(&raw, &mut off)? as usize;
    let mut headers = Vec::with_capacity(n_headers);
    for _ in 0..n_headers {
        let slen = rd_u32(&raw, &mut off)? as usize;
        if off + slen > raw.len() { return None; }
        headers.push(String::from_utf8_lossy(&raw[off..off + slen]).into_owned());
        off += slen;
    }
    let n_cp = rd_u32(&raw, &mut off)? as usize;
    let mut checkpoints = Vec::with_capacity(n_cp);
    for _ in 0..n_cp {
        checkpoints.push(rd_u64(&raw, &mut off)?);
    }
    Some(BigFileIndex {
        path: path.to_string(),
        file_size: size,
        mtime_secs: mtime,
        delimiter: delim,
        is_jsonl,
        is_win1256,
        headers,
        data_start_offset,
        stride,
        checkpoints,
        total_rows,
        fully_indexed: true,
    })
}

fn save_cached_index(cache_path: &Path, idx: &BigFileIndex) {
    if let Some(parent) = cache_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let mut out = Vec::with_capacity(64 + idx.checkpoints.len() * 8);
    out.extend_from_slice(b"DIDX01");
    out.extend_from_slice(&idx.file_size.to_le_bytes());
    out.extend_from_slice(&idx.mtime_secs.to_le_bytes());
    out.push(idx.delimiter);
    out.push(u8::from(idx.is_jsonl));
    out.push(u8::from(idx.is_win1256));
    out.extend_from_slice(&idx.data_start_offset.to_le_bytes());
    out.extend_from_slice(&idx.stride.to_le_bytes());
    out.extend_from_slice(&idx.total_rows.to_le_bytes());
    out.extend_from_slice(&(idx.headers.len() as u32).to_le_bytes());
    for h in &idx.headers {
        out.extend_from_slice(&(h.len() as u32).to_le_bytes());
        out.extend_from_slice(h.as_bytes());
    }
    out.extend_from_slice(&(idx.checkpoints.len() as u32).to_le_bytes());
    for &cp in &idx.checkpoints {
        out.extend_from_slice(&cp.to_le_bytes());
    }
    if let Ok(mut f) = File::create(cache_path) {
        let _ = f.write_all(&out);
    }
}

/// Quickly open a massive file (reads only first 128 KB or loads `.didx` cache) so the UI renders in <5ms.
pub fn open_big_file(path_str: &str, cache_dir: &str) -> Result<Arc<BigFileIndex>, String> {
    let path = Path::new(path_str);
    let meta = fs::metadata(path).map_err(|e| format!("open failed: {e}"))?;
    let file_size = meta.len();
    let mtime_secs = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0);

    // Check in-memory store
    {
        let guard = store().lock().unwrap();
        if let Some(existing) = guard.get(path_str) {
            if existing.file_size == file_size && existing.mtime_secs == mtime_secs {
                return Ok(Arc::clone(existing));
            }
        }
    }

    // Check disk `.didx` cache
    if !cache_dir.is_empty() {
        let cp = cache_file_path(cache_dir, path_str, file_size, mtime_secs);
        if let Some(cached) = load_cached_index(&cp, path_str, file_size, mtime_secs) {
            let arc = Arc::new(cached);
            store().lock().unwrap().insert(path_str.to_string(), Arc::clone(&arc));
            return Ok(arc);
        }
    }

    // Quick sample of first 128 KB
    let mut f = File::open(path).map_err(|e| format!("open failed: {e}"))?;
    let mut sample = vec![0u8; (file_size.min(131_072)) as usize];
    f.read_exact(&mut sample).map_err(|e| format!("read failed: {e}"))?;

    let (delim, is_jsonl, is_win1256, bom_off) = detect_format(path, &sample);
    let slice = &sample[bom_off as usize..];

    let mut headers = Vec::new();
    let mut data_start_offset = bom_off;
    let mut initial_rows = 0u64;

    if delim != 0 {
        if let Some(nl) = slice.iter().position(|&b| b == b'\n') {
            headers = parse_csv_row(&slice[..nl], delim, is_win1256);
            data_start_offset = bom_off + nl as u64 + 1;
            initial_rows = slice[nl + 1..].iter().filter(|&&b| b == b'\n').count() as u64;
        } else if !slice.is_empty() {
            headers = parse_csv_row(slice, delim, is_win1256);
            data_start_offset = file_size;
        }
    } else if is_jsonl {
        if let Some(nl) = slice.iter().position(|&b| b == b'\n') {
            let first_line = decode_bytes_smart(&slice[..nl], is_win1256);
            headers = parse_jsonl_object(&first_line).into_iter().map(|(k, _)| k).collect();
            initial_rows = slice.iter().filter(|&&b| b == b'\n').count() as u64;
        }
    } else {
        headers = vec!["Line".to_string()];
        initial_rows = slice.iter().filter(|&&b| b == b'\n').count() as u64;
    }

    if headers.is_empty() {
        headers.push("Column 1".to_string());
    }

    // Estimate rows initially if file > sample so scrollbar works immediately before full scan finishes
    let est_rows = if file_size <= sample.len() as u64 {
        initial_rows.max(1)
    } else {
        let sample_data = (sample.len() as u64).saturating_sub(data_start_offset).max(1);
        let avg_row_bytes = (sample_data / initial_rows.max(1)).max(24);
        ((file_size.saturating_sub(data_start_offset)) / avg_row_bytes).max(initial_rows)
    };

    let idx = Arc::new(BigFileIndex {
        path: path_str.to_string(),
        file_size,
        mtime_secs,
        delimiter: delim,
        is_jsonl,
        is_win1256,
        headers,
        data_start_offset,
        stride: DEFAULT_STRIDE,
        checkpoints: vec![data_start_offset],
        total_rows: est_rows,
        fully_indexed: file_size <= sample.len() as u64,
    });
    store().lock().unwrap().insert(path_str.to_string(), Arc::clone(&idx));
    Ok(idx)
}

/// Stream the entire file in 4 MB chunks to build the exact sparse row->byte-offset index.
pub fn build_sparse_index(path_str: &str, cache_dir: &str) -> Result<Arc<BigFileIndex>, String> {
    CANCEL_INDEX.store(false, Ordering::SeqCst);
    let base = open_big_file(path_str, cache_dir)?;
    if base.fully_indexed {
        return Ok(base);
    }

    let mut f = File::open(path_str).map_err(|e| format!("open failed: {e}"))?;
    f.seek(SeekFrom::Start(base.data_start_offset))
        .map_err(|e| format!("seek failed: {e}"))?;

    IDX_BYTES_TOTAL.store(base.file_size, Ordering::Relaxed);
    IDX_BYTES_DONE.store(base.data_start_offset, Ordering::Relaxed);
    IDX_ROWS_DONE.store(0, Ordering::Relaxed);

    let mut buf = vec![0u8; SCAN_CHUNK_BYTES];
    let mut checkpoints = vec![base.data_start_offset];
    let mut row_count = 0u64;
    let mut abs_offset = base.data_start_offset;
    let mut in_quotes = false;
    let mut last_byte_was_content = false;
    let check_quotes = base.delimiter != 0;

    loop {
        if CANCEL_INDEX.load(Ordering::Relaxed) {
            return Err("cancelled".to_string());
        }
        let n = f.read(&mut buf).map_err(|e| format!("read failed: {e}"))?;
        if n == 0 {
            break;
        }
        let slice = &buf[..n];

        if !check_quotes || !slice.contains(&b'"') {
            // Fast path: no quotes in this 4MB block!
            if !in_quotes {
                for (i, &b) in slice.iter().enumerate() {
                    if b == b'\n' {
                        row_count += 1;
                        if row_count % base.stride == 0 {
                            checkpoints.push(abs_offset + i as u64 + 1);
                        }
                        last_byte_was_content = false;
                    } else if b != b'\r' {
                        last_byte_was_content = true;
                    }
                }
            } else {
                for (i, &b) in slice.iter().enumerate() {
                    if b == b'\n' && !in_quotes {
                        row_count += 1;
                        if row_count % base.stride == 0 {
                            checkpoints.push(abs_offset + i as u64 + 1);
                        }
                    }
                }
            }
        } else {
            for (i, &b) in slice.iter().enumerate() {
                if b == b'"' {
                    in_quotes = !in_quotes;
                    last_byte_was_content = true;
                } else if b == b'\n' && !in_quotes {
                    row_count += 1;
                    if row_count % base.stride == 0 {
                        checkpoints.push(abs_offset + i as u64 + 1);
                    }
                    last_byte_was_content = false;
                } else if b != b'\r' {
                    last_byte_was_content = true;
                }
            }
        }

        abs_offset += n as u64;
        IDX_BYTES_DONE.store(abs_offset, Ordering::Relaxed);
        IDX_ROWS_DONE.store(row_count, Ordering::Relaxed);
    }

    if last_byte_was_content {
        row_count += 1;
    }

    let finished = BigFileIndex {
        path: base.path.clone(),
        file_size: base.file_size,
        mtime_secs: base.mtime_secs,
        delimiter: base.delimiter,
        is_jsonl: base.is_jsonl,
        is_win1256: base.is_win1256,
        headers: base.headers.clone(),
        data_start_offset: base.data_start_offset,
        stride: base.stride,
        checkpoints,
        total_rows: row_count,
        fully_indexed: true,
    };

    if !cache_dir.is_empty() {
        let cp = cache_file_path(cache_dir, &finished.path, finished.file_size, finished.mtime_secs);
        save_cached_index(&cp, &finished);
    }

    let arc = Arc::new(finished);
    store().lock().unwrap().insert(path_str.to_string(), Arc::clone(&arc));
    Ok(arc)
}

/// Read `count` rows starting at `start_row` in O(1) seek + tiny local scan.
pub fn read_big_rows(path_str: &str, start_row: u64, count: usize) -> Result<Vec<(u64, Vec<String>)>, String> {
    let idx = {
        let guard = store().lock().unwrap();
        guard.get(path_str).cloned()
    }
    .ok_or_else(|| "file not opened".to_string())?;

    if count == 0 || start_row >= idx.total_rows {
        return Ok(Vec::new());
    }

    let cp_idx = ((start_row / idx.stride) as usize).min(idx.checkpoints.len().saturating_sub(1));
    let seek_off = idx.checkpoints[cp_idx];
    let mut cur_row = cp_idx as u64 * idx.stride;

    let mut f = File::open(path_str).map_err(|e| format!("open failed: {e}"))?;
    f.seek(SeekFrom::Start(seek_off))
        .map_err(|e| format!("seek failed: {e}"))?;

    let mut buf = vec![0u8; 256 * 1024];
    let mut carry: Vec<u8> = Vec::with_capacity(4096);
    let mut in_quotes = false;
    let check_quotes = idx.delimiter != 0;
    let mut rows = Vec::with_capacity(count);
    let end_row = (start_row + count as u64).min(idx.total_rows);

    'outer: loop {
        let n = f.read(&mut buf).map_err(|e| format!("read failed: {e}"))?;
        if n == 0 {
            if !carry.is_empty() && cur_row >= start_row && cur_row < end_row {
                rows.push((cur_row, format_row_cells(&carry, &idx)));
            }
            break;
        }
        let chunk = &buf[..n];
        let mut line_start = 0usize;

        for (i, &b) in chunk.iter().enumerate() {
            if check_quotes && b == b'"' {
                in_quotes = !in_quotes;
            } else if b == b'\n' && !in_quotes {
                if cur_row >= start_row {
                    let line_bytes = if carry.is_empty() {
                        &chunk[line_start..i]
                    } else {
                        carry.extend_from_slice(&chunk[line_start..i]);
                        carry.as_slice()
                    };
                    rows.push((cur_row, format_row_cells(line_bytes, &idx)));
                    if !carry.is_empty() {
                        carry.clear();
                    }
                }
                cur_row += 1;
                line_start = i + 1;
                if cur_row >= end_row || rows.len() >= count {
                    break 'outer;
                }
            }
        }

        if line_start < n {
            if cur_row >= start_row || check_quotes {
                carry.extend_from_slice(&chunk[line_start..]);
            }
        }
    }

    Ok(rows)
}

fn format_row_cells(line_bytes: &[u8], idx: &BigFileIndex) -> Vec<String> {
    if idx.is_jsonl {
        let raw_line = decode_bytes_smart(line_bytes, idx.is_win1256);
        let pairs = parse_jsonl_object(&raw_line);
        let mut out = vec![String::new(); idx.headers.len()];
        for (k, v) in pairs {
            if let Some(pos) = idx.headers.iter().position(|h| h == &k) {
                out[pos] = v;
            }
        }
        out
    } else {
        let mut cells = parse_csv_row(line_bytes, idx.delimiter, idx.is_win1256);
        if cells.len() < idx.headers.len() {
            cells.resize(idx.headers.len(), String::new());
        }
        cells
    }
}

// ---------------------------------------------------------------------------
// Ultra-fast multi-threaded search across multi-GB databases
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
enum SearchAtom {
    Term {
        raw: String,
        norm: String,
        col_idx: Option<usize>,
        negated: bool,
        ascii_needle: Option<Vec<u8>>,
        utf8_anchor: Option<Vec<u8>>,
    },
    Compare {
        col_idx: usize,
        op: u8, // b'>' or b'<'
        val_num: Option<f64>,
        val_str: String,
    },
    Regex {
        pattern: String,
        col_idx: Option<usize>,
        negated: bool,
    },
}

#[derive(Debug, Clone)]
pub struct BigSearchHit {
    pub file_idx: usize,
    pub row_number: u64,
    pub byte_offset: u64,
    pub cells: Vec<String>,
}

#[inline]
fn find_subslice_icase(haystack: &[u8], needle_lower: &[u8]) -> bool {
    if needle_lower.is_empty() {
        return true;
    }
    if needle_lower.len() > haystack.len() {
        return false;
    }
    let first = needle_lower[0];
    let first_upper = first.to_ascii_uppercase();
    let nlen = needle_lower.len();
    let limit = haystack.len() - nlen + 1;

    for i in 0..limit {
        let b = haystack[i];
        if b == first || b == first_upper {
            let mut ok = true;
            for j in 1..nlen {
                if haystack[i + j].to_ascii_lowercase() != needle_lower[j] {
                    ok = false;
                    break;
                }
            }
            if ok {
                return true;
            }
        }
    }
    false
}

#[inline]
fn find_subslice_exact(haystack: &[u8], needle: &[u8]) -> bool {
    if needle.is_empty() {
        return true;
    }
    if needle.len() > haystack.len() {
        return false;
    }
    let first = needle[0];
    let nlen = needle.len();
    let limit = haystack.len() - nlen + 1;
    for i in 0..limit {
        if haystack[i] == first && haystack[i..i + nlen] == needle[..] {
            return true;
        }
    }
    false
}

/// Extract the longest UTF-8 byte sequence of invariant Persian/Arabic/ASCII chars for fast raw-byte prefiltering.
fn extract_fast_anchor(norm: &str) -> (Option<Vec<u8>>, Option<Vec<u8>>) {
    if norm.is_ascii() {
        return (Some(norm.to_ascii_lowercase().into_bytes()), None);
    }
    // Characters that have variants in Persian/Arabic documents (skip them as raw byte anchors)
    let is_invariant = |ch: char| -> bool {
        !matches!(
            ch,
            'ی' | 'ک' | 'ه' | 'ا' | 'و' | '0'..='9' | ' '
        ) && !ch.is_ascii_alphabetic()
    };
    let mut best = String::new();
    let mut cur = String::new();
    for ch in norm.chars() {
        if is_invariant(ch) {
            cur.push(ch);
            if cur.len() > best.len() {
                best = cur.clone();
            }
        } else {
            cur.clear();
        }
    }
    if best.len() >= 2 {
        (None, Some(best.into_bytes()))
    } else {
        (None, None)
    }
}

/// Simple panic-free wildcard/regex matcher for Big-Data regex mode (`*`, `?`, `.`, `.*`, `\d`, `\w`, `^`, `$`, `|`).
fn regex_matches_text(pattern: &str, text: &str, case_sensitive: bool) -> bool {
    for alt in pattern.split('|') {
        if single_regex_match(alt, text, case_sensitive) {
            return true;
        }
    }
    false
}

fn single_regex_match(pat: &str, text: &str, case_sensitive: bool) -> bool {
    let p_str = if case_sensitive { pat.to_string() } else { pat.to_lowercase() };
    let t_str = if case_sensitive { text.to_string() } else { text.to_lowercase() };
    let anchored_start = p_str.starts_with('^');
    let anchored_end = p_str.ends_with('$');
    let p_trim = p_str.trim_start_matches('^').trim_end_matches('$');
    let p_chars: Vec<char> = p_trim.chars().collect();
    let t_chars: Vec<char> = t_str.chars().collect();

    if anchored_start {
        return match_here(&p_chars, &t_chars, anchored_end);
    }
    for i in 0..=t_chars.len() {
        if match_here(&p_chars, &t_chars[i..], anchored_end) {
            return true;
        }
    }
    false
}

fn char_matches_atom(pc: char, escaped: bool, tc: char) -> bool {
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

fn match_here(pat: &[char], text: &[char], anchored_end: bool) -> bool {
    if pat.is_empty() {
        return !anchored_end || text.is_empty();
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
            if !text.is_empty() && char_matches_atom(atom_c, escaped, text[0])
                && match_here(rest_pat, &text[1..], anchored_end)
            {
                return true;
            }
            return match_here(rest_pat, text, anchored_end);
        }
        // '*' or '+'
        let min_rep = usize::from(quant == '+');
        let mut count = 0usize;
        while count < text.len() && char_matches_atom(atom_c, escaped, text[count]) {
            count += 1;
        }
        for k in (min_rep..=count).rev() {
            if match_here(rest_pat, &text[k..], anchored_end) {
                return true;
            }
        }
        return false;
    }

    if !text.is_empty() && char_matches_atom(atom_c, escaped, text[0]) {
        return match_here(&pat[step..], &text[1..], anchored_end);
    }
    false
}

fn parse_big_query(
    query: &str,
    headers: &[String],
    col_filter: &str,
    regex_mode: bool,
) -> Vec<Vec<SearchAtom>> {
    let default_col_idx = if col_filter.is_empty() {
        None
    } else {
        headers.iter().position(|h| h.eq_ignore_ascii_case(col_filter))
    };

    if regex_mode {
        return vec![vec![SearchAtom::Regex {
            pattern: query.trim().to_string(),
            col_idx: default_col_idx,
            negated: false,
        }]];
    }

    // Split into OR branches, each branch containing AND atoms
    let mut branches: Vec<Vec<SearchAtom>> = vec![Vec::new()];
    let chars: Vec<char> = query.trim().chars().collect();
    let mut i = 0usize;

    while i < chars.len() {
        while i < chars.len() && chars[i].is_whitespace() {
            i += 1;
        }
        if i >= chars.len() {
            break;
        }
        let mut negated = false;
        if chars[i] == '-' && i + 1 < chars.len() && !chars[i + 1].is_whitespace() {
            negated = true;
            i += 1;
        }
        let token: String = if chars[i] == '"' {
            i += 1;
            let start = i;
            while i < chars.len() && chars[i] != '"' {
                i += 1;
            }
            let s: String = chars[start..i].iter().collect();
            if i < chars.len() {
                i += 1;
            }
            s
        } else {
            let start = i;
            while i < chars.len() && !chars[i].is_whitespace() {
                if chars[i] == '"' {
                    i += 1;
                    while i < chars.len() && chars[i] != '"' {
                        i += 1;
                    }
                    if i < chars.len() {
                        i += 1;
                    }
                } else {
                    i += 1;
                }
            }
            chars[start..i].iter().collect::<String>().replace('"', "")
        };

        if token == "OR" && !negated {
            if !branches.last().unwrap().is_empty() {
                branches.push(Vec::new());
            }
            continue;
        }

        // Check COL:val, COL=val, COL>val, COL<val
        let mut col_idx = default_col_idx;
        let mut val_part = token.as_str();
        let mut cmp_op: Option<u8> = None;

        for sep in [':', '=', '>', '<'] {
            if let Some(pos) = token.find(sep) {
                let cname = &token[..pos];
                if let Some(ci) = headers.iter().position(|h| h.eq_ignore_ascii_case(cname)) {
                    col_idx = Some(ci);
                    val_part = &token[pos + 1..];
                    if sep == '>' || sep == '<' {
                        cmp_op = Some(sep as u8);
                    }
                    break;
                }
            }
        }

        if let Some(op) = cmp_op {
            let val_num = val_part.trim().parse::<f64>().ok();
            branches.last_mut().unwrap().push(SearchAtom::Compare {
                col_idx: col_idx.unwrap(),
                op,
                val_num,
                val_str: normalize_text(&val_part.to_lowercase()),
            });
            continue;
        }

        let norm = normalize_text(&val_part.to_lowercase());
        if norm.is_empty() {
            continue;
        }
        let (ascii_needle, utf8_anchor) = extract_fast_anchor(&norm);
        branches.last_mut().unwrap().push(SearchAtom::Term {
            raw: val_part.to_string(),
            norm,
            col_idx,
            negated,
            ascii_needle,
            utf8_anchor,
        });
    }

    branches.into_iter().filter(|b| !b.is_empty()).collect()
}

fn line_matches_atoms(
    line_bytes: &[u8],
    delim: u8,
    is_win1256: bool,
    branches: &[Vec<SearchAtom>],
    case_sensitive: bool,
    whole_word: bool,
) -> Option<Vec<String>> {
    // 1. Raw-byte prefilter per OR-branch (only if file is UTF-8; skip raw prefilter for Win1256)
    let mut any_branch_possible = is_win1256;
    if !is_win1256 {
        for branch in branches {
            let mut possible = true;
            for atom in branch {
                if let SearchAtom::Term {
                    negated: false,
                    ascii_needle,
                    utf8_anchor,
                    ..
                } = atom
                {
                    if let Some(needle) = ascii_needle {
                        if !find_subslice_icase(line_bytes, needle) {
                            possible = false;
                            break;
                        }
                    } else if let Some(anchor) = utf8_anchor {
                        if !find_subslice_exact(line_bytes, anchor) {
                            possible = false;
                            break;
                        }
                    }
                }
            }
            if possible {
                any_branch_possible = true;
                break;
            }
        }
    }

    if !any_branch_possible {
        return None;
    }

    // 2. Parse cells once
    let cells = parse_csv_row(line_bytes, delim, is_win1256);
    let cells_norm: Vec<String> = cells
        .iter()
        .map(|c| {
            if case_sensitive {
                normalize_text(c)
            } else {
                normalize_text(&c.to_lowercase())
            }
        })
        .collect();

    for branch in branches {
        let mut branch_ok = true;
        for atom in branch {
            match atom {
                SearchAtom::Term {
                    raw,
                    norm,
                    col_idx,
                    negated,
                    ..
                } => {
                    let target = if case_sensitive {
                        normalize_text(raw)
                    } else {
                        norm.clone()
                    };
                    let check_cell = |c: &str| -> bool {
                        if whole_word {
                            c == target || c.split_whitespace().any(|w| w == target)
                        } else {
                            c.contains(&target)
                        }
                    };
                    let matched = match col_idx {
                        Some(ci) => cells_norm.get(*ci).is_some_and(|c| check_cell(c)),
                        None => cells_norm.iter().any(|c| check_cell(c)),
                    };
                    if (*negated && matched) || (!*negated && !matched) {
                        branch_ok = false;
                        break;
                    }
                }
                SearchAtom::Compare {
                    col_idx,
                    op,
                    val_num,
                    val_str,
                } => {
                    let Some(cell) = cells_norm.get(*col_idx) else {
                        branch_ok = false;
                        break;
                    };
                    let ok = if let (Some(vn), Ok(cn)) = (val_num, cell.trim().parse::<f64>()) {
                        if *op == b'>' { cn > *vn } else { cn < *vn }
                    } else if *op == b'>' {
                        cell.as_str() > val_str.as_str()
                    } else {
                        cell.as_str() < val_str.as_str()
                    };
                    if !ok {
                        branch_ok = false;
                        break;
                    }
                }
                SearchAtom::Regex {
                    pattern,
                    col_idx,
                    negated,
                } => {
                    let matched = match col_idx {
                        Some(ci) => cells.get(*ci).is_some_and(|c| regex_matches_text(pattern, c, case_sensitive)),
                        None => cells.iter().any(|c| regex_matches_text(pattern, c, case_sensitive)),
                    };
                    if (*negated && matched) || (!*negated && !matched) {
                        branch_ok = false;
                        break;
                    }
                }
            }
        }
        if branch_ok {
            return Some(cells);
        }
    }

    None
}

/// Resolve exact row number from byte offset using sparse checkpoints.
fn resolve_row_number(idx: &BigFileIndex, target_byte_offset: u64) -> u64 {
    let pos = idx.checkpoints.partition_point(|&cp| cp <= target_byte_offset);
    let cp_idx = pos.saturating_sub(1);
    let start_off = idx.checkpoints[cp_idx];
    let base_row = cp_idx as u64 * idx.stride;

    if target_byte_offset <= start_off {
        return base_row;
    }

    let Ok(mut f) = File::open(&idx.path) else {
        return base_row;
    };
    if f.seek(SeekFrom::Start(start_off)).is_err() {
        return base_row;
    }
    let to_read = (target_byte_offset - start_off) as usize;
    let mut buf = vec![0u8; to_read];
    if f.read_exact(&mut buf).is_err() {
        return base_row;
    }
    let mut rows = 0u64;
    let mut in_q = false;
    let check_q = idx.delimiter != 0;
    for &b in &buf {
        if check_q && b == b'"' {
            in_q = !in_q;
        } else if b == b'\n' && !in_q {
            rows += 1;
        }
    }
    base_row + rows
}

/// Parallel multi-threaded search across one or multiple multi-GB files!
pub fn search_big_files(
    paths: &[String],
    cache_dir: &str,
    query: &str,
    col_filter: &str,
    case_sensitive: bool,
    whole_word: bool,
    regex_mode: bool,
    max_results: usize,
) -> Result<(Vec<BigSearchHit>, u64), String> {
    CANCEL_SEARCH.store(false, Ordering::SeqCst);
    if query.trim().is_empty() || paths.is_empty() {
        return Ok((Vec::new(), 0));
    }

    let mut indexes = Vec::with_capacity(paths.len());
    for p in paths {
        indexes.push(open_big_file(p, cache_dir)?);
    }

    // Build chunk list across all selected files: (file_idx, chunk_start, chunk_end)
    let mut chunks: Vec<(usize, u64, u64)> = Vec::new();
    for (f_idx, idx) in indexes.iter().enumerate() {
        let mut off = idx.data_start_offset;
        while off < idx.file_size {
            let end = (off + SEARCH_CHUNK_BYTES).min(idx.file_size);
            chunks.push((f_idx, off, end));
            off = end;
        }
    }

    let branches_per_file: Vec<Vec<Vec<SearchAtom>>> = indexes
        .iter()
        .map(|idx| parse_big_query(query, &idx.headers, col_filter, regex_mode))
        .collect();

    if branches_per_file.iter().all(|b| b.is_empty()) {
        return Ok((Vec::new(), 0));
    }

    let next_chunk = AtomicUsize::new(0);
    let hit_counter = AtomicUsize::new(0);
    let bytes_scanned = AtomicU64::new(0);
    let all_hits: Mutex<Vec<BigSearchHit>> = Mutex::new(Vec::with_capacity(max_results.min(2048)));
    let workers = thread::available_parallelism()
        .map(|n| n.get().clamp(2, 12))
        .unwrap_or(4);

    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| {
                let mut local_hits: Vec<BigSearchHit> = Vec::new();
                let mut buf = Vec::with_capacity(SEARCH_CHUNK_BYTES as usize + 65536);

                loop {
                    if CANCEL_SEARCH.load(Ordering::Relaxed)
                        || hit_counter.load(Ordering::Relaxed) >= max_results
                    {
                        break;
                    }
                    let c_idx = next_chunk.fetch_add(1, Ordering::Relaxed);
                    if c_idx >= chunks.len() {
                        break;
                    }
                    let (f_idx, raw_start, raw_end) = chunks[c_idx];
                    let idx = &indexes[f_idx];
                    let branches = &branches_per_file[f_idx];
                    if branches.is_empty() {
                        continue;
                    }

                    let Ok(mut f) = File::open(&idx.path) else { continue };
                    let mut start = raw_start;
                    // Align chunk start: if not at data_start_offset, skip partial first line
                    if start > idx.data_start_offset {
                        if f.seek(SeekFrom::Start(start - 1)).is_err() {
                            continue;
                        }
                        let mut skip_buf = [0u8; 4096];
                        let mut found_nl = false;
                        loop {
                            let Ok(n) = f.read(&mut skip_buf) else { break };
                            if n == 0 {
                                start = idx.file_size;
                                break;
                            }
                            if let Some(pos) = skip_buf[..n].iter().position(|&b| b == b'\n') {
                                start = (start - 1) + pos as u64 + 1;
                                found_nl = true;
                                break;
                            }
                            start += n as u64;
                            if start >= raw_end {
                                break;
                            }
                        }
                        if !found_nl && start >= raw_end {
                            continue;
                        }
                    }

                    if start >= raw_end {
                        continue;
                    }

                    if f.seek(SeekFrom::Start(start)).is_err() {
                        continue;
                    }
                    // Read chunk + up to 64KB tail to finish last line cleanly
                    let read_len = ((raw_end - start) as usize) + 65536;
                    buf.resize(read_len, 0);
                    let mut total_read = 0usize;
                    while total_read < read_len {
                        match f.read(&mut buf[total_read..]) {
                            Ok(0) => break,
                            Ok(n) => total_read += n,
                            Err(_) => break,
                        }
                    }
                    if total_read == 0 {
                        continue;
                    }
                    let slice = &buf[..total_read];
                    let target_local_end = (raw_end - start) as usize;
                    let effective_end = if target_local_end >= total_read {
                        total_read
                    } else {
                        match slice[target_local_end..].iter().position(|&b| b == b'\n') {
                            Some(pos) => target_local_end + pos + 1,
                            None => total_read,
                        }
                    };

                    bytes_scanned.fetch_add(effective_end as u64, Ordering::Relaxed);
                    let scan_slice = &slice[..effective_end];
                    let mut pos = 0usize;

                    while pos < scan_slice.len() {
                        if CANCEL_SEARCH.load(Ordering::Relaxed)
                            || hit_counter.load(Ordering::Relaxed) >= max_results
                        {
                            break;
                        }
                        let line_end = match scan_slice[pos..].iter().position(|&b| b == b'\n') {
                            Some(rel) => pos + rel,
                            None => scan_slice.len(),
                        };
                        let line_bytes = &scan_slice[pos..line_end];
                        if !line_bytes.is_empty() {
                            if let Some(mut cells) = line_matches_atoms(
                                line_bytes,
                                idx.delimiter,
                                idx.is_win1256,
                                branches,
                                case_sensitive,
                                whole_word,
                            ) {
                                if idx.is_jsonl {
                                    cells = format_row_cells(line_bytes, idx);
                                } else if cells.len() < idx.headers.len() {
                                    cells.resize(idx.headers.len(), String::new());
                                }
                                let prev = hit_counter.fetch_add(1, Ordering::Relaxed);
                                if prev < max_results {
                                    let abs_byte = start + pos as u64;
                                    let row_num = if idx.fully_indexed {
                                        resolve_row_number(idx, abs_byte)
                                    } else {
                                        // Approximate row number if sparse index isn't built yet
                                        let rel_bytes = abs_byte.saturating_sub(idx.data_start_offset);
                                        let avg = (idx.file_size.saturating_sub(idx.data_start_offset) / idx.total_rows.max(1)).max(24);
                                        rel_bytes / avg
                                    };
                                    local_hits.push(BigSearchHit {
                                        file_idx: f_idx,
                                        row_number: row_num,
                                        byte_offset: abs_byte,
                                        cells,
                                    });
                                } else {
                                    break;
                                }
                            }
                        }
                        pos = line_end + 1;
                    }
                }

                if !local_hits.is_empty() {
                    all_hits.lock().unwrap().append(&mut local_hits);
                }
            });
        }
    });

    let mut hits = all_hits.into_inner().unwrap();
    hits.sort_by(|a, b| a.file_idx.cmp(&b.file_idx).then(a.byte_offset.cmp(&b.byte_offset)));
    hits.truncate(max_results);

    Ok((hits, bytes_scanned.load(Ordering::Relaxed)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_big_csv_open_index_read_and_search() {
        let dir = std::env::temp_dir().join("docsift_bigdata_test");
        let _ = fs::create_dir_all(&dir);
        let csv_path = dir.join("test_bank.csv");
        let mut content = String::from("NATIONAL_CODE,FULL_NAME,CITY,MOBILE\r\n");
        for i in 0..5000 {
            if i == 3456 {
                content.push_str("4501200308,افسانه جابريان,ايلام,09216527994\r\n");
            } else {
                content.push_str(&format!("{:010},کاربر تست {},تهران,0912{:07}\r\n", 1000000 + i, i, i));
            }
        }
        fs::write(&csv_path, content.as_bytes()).unwrap();
        let p_str = csv_path.to_string_lossy().into_owned();
        let c_str = dir.to_string_lossy().into_owned();

        let idx = build_sparse_index(&p_str, &c_str).unwrap();
        assert_eq!(idx.total_rows, 5000);
        assert_eq!(idx.headers, vec!["NATIONAL_CODE", "FULL_NAME", "CITY", "MOBILE"]);

        let rows = read_big_rows(&p_str, 3456, 2).unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0].0, 3456);
        assert_eq!(rows[0].1[1], "افسانه جابريان");

        // Search Persian with Persian Yeh on Arabic Yeh row!
        let (hits, _) = search_big_files(
            &[p_str.clone()],
            &c_str,
            "CITY:ایلام",
            "",
            false,
            false,
            false,
            50,
        )
        .unwrap();
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].row_number, 3456);
        assert_eq!(hits[0].cells[0], "4501200308");

        // Regex search
        let (rhits, _) = search_big_files(
            &[p_str],
            &c_str,
            r"0921\d+",
            "MOBILE",
            false,
            false,
            true,
            10,
        )
        .unwrap();
        assert_eq!(rhits.len(), 1);
        assert_eq!(rhits[0].row_number, 3456);

        let _ = fs::remove_dir_all(&dir);
    }
}
