use std::collections::HashMap;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::UNIX_EPOCH;

use crate::bloom::{
    self, BlockBitset, BLOOM_BLOCK_BYTES, BLOOM_SEG_BLOCKS, BLOOM_WORDS,
};
use crate::text::normalize_text;

const DEFAULT_STRIDE: u64 = 1024;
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
    /// `(row_number, byte_offset)` checkpoints sorted ascending for O(log N) binary search.
    pub checkpoints: Vec<(u64, u64)>,
    pub total_rows: u64,
    pub fully_indexed: bool,
    pub has_bloom: bool,
}

#[derive(Debug, Clone)]
pub struct BigSearchSnapshot {
    pub gen_id: u64,
    pub active: bool,
    pub bloom_used: bool,
    pub bytes_done: u64,
    pub bytes_total: u64,
    pub blocks_skipped: u64,
    pub blocks_total: u64,
    pub per_file_hits: Vec<u64>,
    pub total_hits: usize,
    pub new_hits: Vec<BigSearchHit>,
}

struct LiveSearchState {
    gen_id: u64,
    bloom_used: bool,
    blocks_skipped: u64,
    blocks_total: u64,
    per_file_hits: Vec<u64>,
    hits: Vec<BigSearchHit>,
}

impl LiveSearchState {
    fn new() -> Self {
        Self {
            gen_id: 0,
            bloom_used: false,
            blocks_skipped: 0,
            blocks_total: 0,
            per_file_hits: Vec::new(),
            hits: Vec::new(),
        }
    }
}

static INDEX_STORE: OnceLock<Mutex<HashMap<String, Arc<BigFileIndex>>>> = OnceLock::new();
static LIVE_SEARCH: OnceLock<Mutex<LiveSearchState>> = OnceLock::new();
static CANCEL_SEARCH: AtomicBool = AtomicBool::new(false);
static CANCEL_INDEX: AtomicBool = AtomicBool::new(false);
static SEARCH_ACTIVE: AtomicBool = AtomicBool::new(false);
static SEARCH_GEN: AtomicU64 = AtomicU64::new(0);
static SEARCH_BYTES_DONE: AtomicU64 = AtomicU64::new(0);
static SEARCH_BYTES_TOTAL: AtomicU64 = AtomicU64::new(0);
static IDX_BYTES_DONE: AtomicU64 = AtomicU64::new(0);
static IDX_BYTES_TOTAL: AtomicU64 = AtomicU64::new(0);
static IDX_ROWS_DONE: AtomicU64 = AtomicU64::new(0);

fn store() -> &'static Mutex<HashMap<String, Arc<BigFileIndex>>> {
    INDEX_STORE.get_or_init(|| Mutex::new(HashMap::new()))
}

fn live_state() -> &'static Mutex<LiveSearchState> {
    LIVE_SEARCH.get_or_init(|| Mutex::new(LiveSearchState::new()))
}

pub fn poll_big_search(since_idx: usize) -> BigSearchSnapshot {
    let guard = live_state().lock().unwrap();
    let total_hits = guard.hits.len();
    let new_hits = if since_idx < total_hits {
        guard.hits[since_idx..].to_vec()
    } else {
        Vec::new()
    };
    BigSearchSnapshot {
        gen_id: guard.gen_id,
        active: SEARCH_ACTIVE.load(Ordering::Relaxed),
        bloom_used: guard.bloom_used,
        bytes_done: SEARCH_BYTES_DONE.load(Ordering::Relaxed),
        bytes_total: SEARCH_BYTES_TOTAL.load(Ordering::Relaxed),
        blocks_skipped: guard.blocks_skipped,
        blocks_total: guard.blocks_total,
        per_file_hits: guard.per_file_hits.clone(),
        total_hits,
        new_hits,
    }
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
    if raw.len() < 32 {
        return None;
    }
    let magic = &raw[0..6];
    let is_v2 = if magic == b"DIDX02" {
        true
    } else if magic == b"DIDX01" {
        false
    } else {
        return None;
    };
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
    if is_v2 {
        for _ in 0..n_cp {
            let r = rd_u64(&raw, &mut off)?;
            let cp = rd_u64(&raw, &mut off)?;
            checkpoints.push((r, cp));
        }
    } else {
        for i in 0..n_cp {
            checkpoints.push((i as u64 * stride, rd_u64(&raw, &mut off)?));
        }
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
        has_bloom: false,
    })
}

fn save_cached_index(cache_path: &Path, idx: &BigFileIndex) {
    if let Some(parent) = cache_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let mut out = Vec::with_capacity(64 + idx.checkpoints.len() * 16);
    out.extend_from_slice(b"DIDX02");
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
    for &(r, cp) in &idx.checkpoints {
        out.extend_from_slice(&r.to_le_bytes());
        out.extend_from_slice(&cp.to_le_bytes());
    }
    if let Ok(mut f) = File::create(cache_path) {
        let _ = f.write_all(&out);
    }
}

#[inline]
fn lookup_cp_by_row(idx: &BigFileIndex, target_row: u64) -> (u64, u64) {
    if idx.checkpoints.is_empty() {
        return (0, idx.data_start_offset);
    }
    let pos = idx.checkpoints.partition_point(|&(r, _)| r <= target_row);
    idx.checkpoints[pos.saturating_sub(1)]
}

#[inline]
fn lookup_cp_by_offset(idx: &BigFileIndex, target_offset: u64) -> (u64, u64) {
    if idx.checkpoints.is_empty() {
        return (0, idx.data_start_offset);
    }
    let pos = idx.checkpoints.partition_point(|&(_, off)| off <= target_offset);
    idx.checkpoints[pos.saturating_sub(1)]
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
                if !existing.has_bloom && bloom::has_valid_bloom(cache_dir, path_str, file_size, mtime_secs) {
                    let mut cloned = (**existing).clone();
                    cloned.has_bloom = true;
                    let arc = Arc::new(cloned);
                    drop(guard);
                    store().lock().unwrap().insert(path_str.to_string(), Arc::clone(&arc));
                    return Ok(arc);
                }
                return Ok(Arc::clone(existing));
            }
        }
    }

    // Check disk `.didx` cache
    if !cache_dir.is_empty() {
        let cp = cache_file_path(cache_dir, path_str, file_size, mtime_secs);
        if let Some(mut cached) = load_cached_index(&cp, path_str, file_size, mtime_secs) {
            cached.has_bloom = bloom::has_valid_bloom(cache_dir, path_str, file_size, mtime_secs);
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
        checkpoints: vec![(0, data_start_offset)],
        total_rows: est_rows,
        fully_indexed: file_size <= sample.len() as u64,
        has_bloom: bloom::has_valid_bloom(cache_dir, path_str, file_size, mtime_secs),
    });
    store().lock().unwrap().insert(path_str.to_string(), Arc::clone(&idx));
    Ok(idx)
}

/// Open dozens of multi-GB DB files in parallel across CPU cores in milliseconds.
pub fn open_big_files_batch(
    paths: &[String],
    cache_dir: &str,
) -> Vec<(String, Result<Arc<BigFileIndex>, String>)> {
    if paths.len() <= 1 {
        return paths
            .iter()
            .map(|p| (p.clone(), open_big_file(p, cache_dir)))
            .collect();
    }
    let workers = thread::available_parallelism()
        .map(|p| p.get().clamp(2, 12))
        .unwrap_or(4)
        .min(paths.len());
    let next_i = AtomicUsize::new(0);
    let results: Mutex<Vec<Option<Result<Arc<BigFileIndex>, String>>>> =
        Mutex::new((0..paths.len()).map(|_| None).collect());

    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| loop {
                let i = next_i.fetch_add(1, Ordering::Relaxed);
                if i >= paths.len() {
                    break;
                }
                let r = open_big_file(&paths[i], cache_dir);
                results.lock().unwrap()[i] = Some(r);
            });
        }
    });

    results
        .into_inner()
        .unwrap()
        .into_iter()
        .enumerate()
        .map(|(i, opt)| (paths[i].clone(), opt.unwrap()))
        .collect()
}

/// Build sparse + Bloom indexes sequentially over multiple files (each file uses all cores internally).
pub fn build_all_indexes(
    paths: &[String],
    cache_dir: &str,
    build_bloom: bool,
) -> Result<Vec<Arc<BigFileIndex>>, String> {
    CANCEL_INDEX.store(false, Ordering::SeqCst);
    let opened = open_big_files_batch(paths, cache_dir);
    let mut base_list = Vec::with_capacity(opened.len());
    let mut total_bytes = 0u64;
    for (_p, res) in opened {
        let idx = res?;
        if !idx.fully_indexed || (build_bloom && !idx.has_bloom) {
            total_bytes += idx.file_size;
        }
        base_list.push(idx);
    }

    IDX_BYTES_TOTAL.store(total_bytes, Ordering::Relaxed);
    IDX_BYTES_DONE.store(0, Ordering::Relaxed);
    IDX_ROWS_DONE.store(0, Ordering::Relaxed);

    let mut out = Vec::with_capacity(base_list.len());
    let mut base_done = 0u64;
    let mut base_rows = 0u64;
    for idx in base_list {
        if idx.fully_indexed && (!build_bloom || idx.has_bloom) {
            out.push(idx);
            continue;
        }
        let finished = build_index_with_progress_base(&idx.path, cache_dir, build_bloom, base_done, base_rows, Some(total_bytes))?;
        base_done += finished.file_size;
        base_rows += finished.total_rows;
        out.push(finished);
    }
    Ok(out)
}

/// Stream the entire file in 4 MB chunks to build the exact sparse row->byte-offset index.
pub fn build_sparse_index(path_str: &str, cache_dir: &str) -> Result<Arc<BigFileIndex>, String> {
    build_index_internal(path_str, cache_dir, false)
}

/// Build BOTH the sparse `.didx` index and the bit-sliced Block-Bloom `.dblm` accelerator in one sequential pass.
pub fn build_sparse_and_bloom(path_str: &str, cache_dir: &str) -> Result<Arc<BigFileIndex>, String> {
    build_index_internal(path_str, cache_dir, true)
}

fn flush_bloom_batch(
    raw_batch: &mut Vec<Vec<u8>>,
    delim: u8,
    is_win1256: bool,
    seg_bitsets: &mut Vec<BlockBitset>,
    bloom_file: &mut File,
) -> Result<(), String> {
    if raw_batch.is_empty() {
        return Ok(());
    }
    let batch = std::mem::take(raw_batch);
    let n = batch.len();
    let workers = thread::available_parallelism()
        .map(|p| p.get().clamp(2, 8))
        .unwrap_or(4)
        .min(n.max(1));

    let results: Mutex<Vec<Option<BlockBitset>>> = Mutex::new((0..n).map(|_| None).collect());
    let next_i = AtomicUsize::new(0);
    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| loop {
                let idx = next_i.fetch_add(1, Ordering::Relaxed);
                if idx >= n {
                    break;
                }
                let bs = bloom::hash_block_bytes(&batch[idx], delim, is_win1256);
                results.lock().unwrap()[idx] = Some(bs);
            });
        }
    });

    for item in results.into_inner().unwrap() {
        if let Some(bs) = item {
            seg_bitsets.push(bs);
            if seg_bitsets.len() == BLOOM_SEG_BLOCKS {
                bloom::write_transposed_segment(bloom_file, seg_bitsets)?;
                seg_bitsets.clear();
            }
        }
    }
    Ok(())
}

/// Lock-free multi-core parallel index + Block-Bloom v3 builder (for files >= 2 MB without cross-boundary multi-line quotes).
fn build_index_parallel_fast(
    base: &BigFileIndex,
    cache_dir: &str,
    build_bloom: bool,
    global_bytes_base: u64,
    global_rows_base: u64,
) -> Result<Option<Arc<BigFileIndex>>, String> {
    let workers = thread::available_parallelism()
        .map(|p| p.get().clamp(2, 10))
        .unwrap_or(4);
    let num_bloom_blocks = ((base.file_size + BLOOM_BLOCK_BYTES - 1) / BLOOM_BLOCK_BYTES).max(1);

    let mut bloom_paths: Option<(PathBuf, PathBuf)> = None;
    let mut bloom_file: Option<File> = None;
    if build_bloom && !cache_dir.is_empty() {
        let (tmp_p, final_p) = bloom::bloom_atomic_save_temp_path(
            cache_dir,
            &base.path,
            base.file_size,
            base.mtime_secs,
        );
        let mut bf = File::create(&tmp_p).map_err(|e| format!("bloom create failed: {e}"))?;
        bloom::write_bloom_header(&mut bf, base.file_size, base.mtime_secs, num_bloom_blocks)?;
        bloom_paths = Some((tmp_p, final_p));
        bloom_file = Some(bf);
    }

    let cleanup_tmp = |paths: &Option<(PathBuf, PathBuf)>| {
        if let Some((tmp_p, _)) = paths {
            let _ = fs::remove_file(tmp_p);
        }
    };

    let mut all_checkpoints: Vec<(u64, u64)> = vec![(0, base.data_start_offset)];
    let mut total_rows = 0u64;
    let mut seg_start_blk = 0u64;

    let max_seg_cnt = (num_bloom_blocks as usize).min(BLOOM_SEG_BLOCKS);
    let mut flat_words: Vec<u64> = if bloom_file.is_some() {
        vec![0u64; max_seg_cnt * BLOOM_WORDS]
    } else {
        Vec::new()
    };
    let mut seg_transpose_buf: Vec<u8> = Vec::new();
    let check_quotes = base.delimiter != 0;

    while seg_start_blk < num_bloom_blocks {
        if CANCEL_INDEX.load(Ordering::Relaxed) {
            drop(bloom_file);
            cleanup_tmp(&bloom_paths);
            return Err("cancelled".to_string());
        }
        let seg_cnt = ((num_bloom_blocks - seg_start_blk) as usize).min(BLOOM_SEG_BLOCKS);
        let seg_workers = workers.min(seg_cnt.max(1));
        let blks_per_w = (seg_cnt + seg_workers - 1) / seg_workers;

        if bloom_file.is_some() {
            flat_words[..seg_cnt * BLOOM_WORDS].fill(0);
        }

        struct WorkerRes {
            rows: u64,
            local_cps: Vec<(u64, u64)>, // (local_row_idx, abs_byte_off)
        }

        let mut worker_ranges: Vec<(u64, u64, u64, usize, usize)> = Vec::with_capacity(seg_workers);
        for w in 0..seg_workers {
            let lb0 = w * blks_per_w;
            if lb0 >= seg_cnt {
                break;
            }
            let lb1 = ((w + 1) * blks_per_w).min(seg_cnt);
            let b0 = seg_start_blk + lb0 as u64;
            let b1 = seg_start_blk + lb1 as u64;
            let raw_start = (b0 * BLOOM_BLOCK_BYTES).max(base.data_start_offset);
            let raw_end = (b1 * BLOOM_BLOCK_BYTES).min(base.file_size);
            worker_ranges.push((b0, raw_start, raw_end, lb0, lb1));
        }

        let actual_w = worker_ranges.len();
        let mut worker_results: Vec<Option<WorkerRes>> = (0..actual_w).map(|_| None).collect();
        let odd_quote_hit = AtomicBool::new(false);
        let err_flag: Mutex<Option<String>> = Mutex::new(None);

        // Prepare disjoint `&mut [u64]` slices safely for zero-lock worker hashing
        let mut seg_slices: Vec<&mut [u64]> = Vec::with_capacity(actual_w);
        if bloom_file.is_some() {
            let mut rem = &mut flat_words[..seg_cnt * BLOOM_WORDS];
            for &(_, _, _, lb0, lb1) in &worker_ranges {
                let take_words = (lb1 - lb0) * BLOOM_WORDS;
                let (head, tail) = rem.split_at_mut(take_words);
                seg_slices.push(head);
                rem = tail;
            }
        }

        let result_slots: Vec<Mutex<Option<WorkerRes>>> =
            worker_results.iter_mut().map(|_| Mutex::new(None)).collect();

        thread::scope(|s| {
            let mut slice_iter = seg_slices.into_iter();
            for (w_idx, &(w_b0, raw_start, raw_end, _, _)) in worker_ranges.iter().enumerate() {
                let w_slice_opt = slice_iter.next();
                let res_slot = &result_slots[w_idx];
                let odd_flag = &odd_quote_hit;
                let err_box = &err_flag;

                s.spawn(move || {
                    let mut w_slice = w_slice_opt;
                    if raw_start >= raw_end {
                        *res_slot.lock().unwrap() = Some(WorkerRes {
                            rows: 0,
                            local_cps: Vec::new(),
                        });
                        return;
                    }
                    let Ok(mut wf) = File::open(&base.path) else {
                        *err_box.lock().unwrap() = Some("open failed".to_string());
                        return;
                    };

                    let mut start = raw_start;
                    if start > base.data_start_offset {
                        if wf.seek(SeekFrom::Start(start - 1)).is_err() {
                            *err_box.lock().unwrap() = Some("seek failed".to_string());
                            return;
                        }
                        let mut skip_buf = [0u8; 4096];
                        let mut found_nl = false;
                        loop {
                            let Ok(n) = wf.read(&mut skip_buf) else { break };
                            if n == 0 {
                                start = base.file_size;
                                break;
                            }
                            if let Some(p) = skip_buf[..n].iter().position(|&b| b == b'\n') {
                                start = (start - 1) + p as u64 + 1;
                                found_nl = true;
                                break;
                            }
                            start += n as u64;
                            if start >= raw_end {
                                break;
                            }
                        }
                        if !found_nl && start >= raw_end {
                            *res_slot.lock().unwrap() = Some(WorkerRes {
                                rows: 0,
                                local_cps: Vec::new(),
                            });
                            return;
                        }
                    }

                    if start >= raw_end || wf.seek(SeekFrom::Start(start)).is_err() {
                        *res_slot.lock().unwrap() = Some(WorkerRes {
                            rows: 0,
                            local_cps: Vec::new(),
                        });
                        return;
                    }

                    let mut buf = vec![0u8; 2 * 1024 * 1024 + 65536];
                    let mut carry = Vec::<u8>::with_capacity(4096);
                    let mut cursor = start;
                    let mut w_rows = 0u64;
                    let mut w_quotes = 0u64;
                    let mut local_cps = Vec::<(u64, u64)>::new();
                    let mut reached_end = false;

                    while !reached_end && cursor < raw_end {
                        if CANCEL_INDEX.load(Ordering::Relaxed) || odd_flag.load(Ordering::Relaxed) {
                            break;
                        }
                        let mut read_target = (2 * 1024 * 1024usize).min((raw_end - cursor) as usize + 65536);
                        if raw_end - cursor <= 2 * 1024 * 1024 {
                            read_target = ((raw_end - cursor) as usize) + 65536;
                        }
                        read_target = read_target.min(buf.len());
                        let mut n_tot = 0usize;
                        while n_tot < read_target {
                            match wf.read(&mut buf[n_tot..read_target]) {
                                Ok(0) => break,
                                Ok(n) => n_tot += n,
                                Err(_) => break,
                            }
                        }
                        if n_tot == 0 {
                            break;
                        }

                        // Find end of scan region: stop right after the newline covering `raw_end`
                        let rem_to_end = (raw_end - cursor) as usize;
                        let scan_len = if n_tot <= rem_to_end {
                            if n_tot < read_target {
                                reached_end = true;
                                n_tot
                            } else {
                                // Process complete lines up to last \n in chunk
                                match buf[..n_tot].iter().rposition(|&b| b == b'\n') {
                                    Some(p) => p + 1,
                                    None => n_tot,
                                }
                            }
                        } else {
                            reached_end = true;
                            match buf[rem_to_end..n_tot].iter().position(|&b| b == b'\n') {
                                Some(p) => rem_to_end + p + 1,
                                None => n_tot,
                            }
                        };

                        let chunk = &buf[..scan_len];
                        if check_quotes && chunk.contains(&b'"') {
                            w_quotes += chunk.iter().filter(|&&b| b == b'"').count() as u64;
                        }

                        // Single pass: count lines + coalesce Bloom hashing per block!
                        let mut pos = 0usize;
                        let mut blk_run_start = 0usize;
                        let mut cur_run_blk = (cursor + if carry.is_empty() { 0 } else { 0 }) / BLOOM_BLOCK_BYTES;
                        let _ = &mut cur_run_blk;

                        if !carry.is_empty() {
                            if let Some(rel_nl) = chunk.iter().position(|&b| b == b'\n') {
                                let line_abs = cursor - carry.len() as u64;
                                carry.extend_from_slice(&chunk[..rel_nl + 1]);
                                if let Some(ref mut flat) = w_slice {
                                    let b_id = (line_abs / BLOOM_BLOCK_BYTES).saturating_sub(w_b0) as usize;
                                    if (b_id + 1) * BLOOM_WORDS <= flat.len() {
                                        let dst: &mut [u64; BLOOM_WORDS] = (&mut flat
                                            [b_id * BLOOM_WORDS..(b_id + 1) * BLOOM_WORDS])
                                            .try_into()
                                            .unwrap();
                                        bloom::hash_block_into(&carry, base.delimiter, base.is_win1256, dst);
                                    }
                                }
                                carry.clear();
                                w_rows += 1;
                                if w_rows % base.stride == 0 {
                                    local_cps.push((w_rows, cursor + rel_nl as u64 + 1));
                                }
                                pos = rel_nl + 1;
                                blk_run_start = pos;
                            } else {
                                carry.extend_from_slice(chunk);
                                cursor += scan_len as u64;
                                if reached_end && !carry.is_empty() {
                                    let line_abs = cursor - carry.len() as u64;
                                    if let Some(ref mut flat) = w_slice {
                                        let b_id = (line_abs / BLOOM_BLOCK_BYTES).saturating_sub(w_b0) as usize;
                                        if (b_id + 1) * BLOOM_WORDS <= flat.len() {
                                            let dst: &mut [u64; BLOOM_WORDS] = (&mut flat
                                                [b_id * BLOOM_WORDS..(b_id + 1) * BLOOM_WORDS])
                                                .try_into()
                                                .unwrap();
                                            bloom::hash_block_into(&carry, base.delimiter, base.is_win1256, dst);
                                        }
                                    }
                                    w_rows += 1;
                                    carry.clear();
                                }
                                continue;
                            }
                        }

                        if pos < scan_len {
                            cur_run_blk = (cursor + pos as u64) / BLOOM_BLOCK_BYTES;
                        }
                        let mut lines_added_batch = 0u64;
                        let tail_slice = &chunk[pos..];
                        // Fast `\n` iteration via slice search (LLVM compiles `.position` to SIMD `pcmpeqb`!)
                        let mut rel = 0usize;
                        while rel < tail_slice.len() {
                            if let Some(nl_off) = tail_slice[rel..].iter().position(|&b| b == b'\n') {
                                let line_end_abs_in_chunk = pos + rel + nl_off + 1;
                                let next_line_abs = cursor + line_end_abs_in_chunk as u64;
                                let next_blk = next_line_abs / BLOOM_BLOCK_BYTES;
                                w_rows += 1;
                                lines_added_batch += 1;
                                if w_rows % base.stride == 0 {
                                    local_cps.push((w_rows, next_line_abs));
                                }
                                if next_blk > cur_run_blk && line_end_abs_in_chunk > blk_run_start {
                                    if let Some(ref mut flat) = w_slice {
                                        let b_id = cur_run_blk.saturating_sub(w_b0) as usize;
                                        if (b_id + 1) * BLOOM_WORDS <= flat.len() {
                                            let dst: &mut [u64; BLOOM_WORDS] = (&mut flat
                                                [b_id * BLOOM_WORDS..(b_id + 1) * BLOOM_WORDS])
                                                .try_into()
                                                .unwrap();
                                            bloom::hash_block_into(
                                                &chunk[blk_run_start..line_end_abs_in_chunk],
                                                base.delimiter,
                                                base.is_win1256,
                                                dst,
                                            );
                                        }
                                    }
                                    blk_run_start = line_end_abs_in_chunk;
                                    cur_run_blk = next_blk;
                                }
                                rel += nl_off + 1;
                            } else {
                                // Partial line or trailing EOF bytes without \n
                                let rem_start = pos + rel;
                                if rem_start < scan_len {
                                    if reached_end {
                                        if chunk[rem_start..scan_len].iter().any(|&b| b != b'\r') {
                                            if let Some(ref mut flat) = w_slice {
                                                let b_id = ((cursor + rem_start as u64) / BLOOM_BLOCK_BYTES)
                                                    .saturating_sub(w_b0) as usize;
                                                if (b_id + 1) * BLOOM_WORDS <= flat.len() {
                                                    let dst: &mut [u64; BLOOM_WORDS] = (&mut flat
                                                        [b_id * BLOOM_WORDS..(b_id + 1) * BLOOM_WORDS])
                                                        .try_into()
                                                        .unwrap();
                                                    bloom::hash_block_into(
                                                        &chunk[blk_run_start..scan_len],
                                                        base.delimiter,
                                                        base.is_win1256,
                                                        dst,
                                                    );
                                                }
                                            }
                                            w_rows += 1;
                                            lines_added_batch += 1;
                                            blk_run_start = scan_len;
                                        }
                                    } else {
                                        if blk_run_start < rem_start {
                                            if let Some(ref mut flat) = w_slice {
                                                let b_id = cur_run_blk.saturating_sub(w_b0) as usize;
                                                if (b_id + 1) * BLOOM_WORDS <= flat.len() {
                                                    let dst: &mut [u64; BLOOM_WORDS] = (&mut flat
                                                        [b_id * BLOOM_WORDS..(b_id + 1) * BLOOM_WORDS])
                                                        .try_into()
                                                        .unwrap();
                                                    bloom::hash_block_into(
                                                        &chunk[blk_run_start..rem_start],
                                                        base.delimiter,
                                                        base.is_win1256,
                                                        dst,
                                                    );
                                                }
                                            }
                                            blk_run_start = rem_start;
                                        }
                                        carry.extend_from_slice(&chunk[rem_start..scan_len]);
                                    }
                                }
                                break;
                            }
                        }

                        if blk_run_start < scan_len && carry.is_empty() {
                            if let Some(ref mut flat) = w_slice {
                                let b_id = cur_run_blk.saturating_sub(w_b0) as usize;
                                if (b_id + 1) * BLOOM_WORDS <= flat.len() {
                                    let dst: &mut [u64; BLOOM_WORDS] = (&mut flat
                                        [b_id * BLOOM_WORDS..(b_id + 1) * BLOOM_WORDS])
                                        .try_into()
                                        .unwrap();
                                    bloom::hash_block_into(
                                        &chunk[blk_run_start..scan_len],
                                        base.delimiter,
                                        base.is_win1256,
                                        dst,
                                    );
                                }
                            }
                        }

                        // Seek forward if chunk ended early on un-split line (never moves backwards!)
                        if scan_len < n_tot && !reached_end {
                            let new_pos = cursor + scan_len as u64;
                            let _ = wf.seek(SeekFrom::Start(new_pos));
                        }
                        cursor += scan_len as u64;
                        IDX_BYTES_DONE.fetch_add(scan_len as u64, Ordering::Relaxed);
                        IDX_ROWS_DONE.fetch_add(lines_added_batch, Ordering::Relaxed);
                    }

                    let is_odd = (w_quotes & 1) != 0;
                    if is_odd {
                        odd_flag.store(true, Ordering::Relaxed);
                    }
                    *res_slot.lock().unwrap() = Some(WorkerRes {
                        rows: w_rows,
                        local_cps,
                    });
                });
            }
        });

        if CANCEL_INDEX.load(Ordering::Relaxed) {
            drop(bloom_file);
            cleanup_tmp(&bloom_paths);
            return Err("cancelled".to_string());
        }
        if let Some(err) = err_flag.into_inner().unwrap() {
            drop(bloom_file);
            cleanup_tmp(&bloom_paths);
            return Err(err);
        }
        if odd_quote_hit.load(Ordering::Relaxed) {
            drop(bloom_file);
            cleanup_tmp(&bloom_paths);
            IDX_BYTES_DONE.store(global_bytes_base + base.data_start_offset, Ordering::Relaxed);
            IDX_ROWS_DONE.store(global_rows_base, Ordering::Relaxed);
            return Ok(None); // Trigger clean quote-aware sequential fallback
        }

        for slot in &result_slots {
            if let Some(wr) = slot.lock().unwrap().take() {
                for (lr, off) in wr.local_cps {
                    all_checkpoints.push((total_rows + lr, off));
                }
                total_rows += wr.rows;
            }
        }

        if let Some(ref mut bf) = bloom_file {
            bloom::write_transposed_flat_segment(
                bf,
                &flat_words[..seg_cnt * BLOOM_WORDS],
                seg_cnt,
                &mut seg_transpose_buf,
            )?;
        }

        seg_start_blk += seg_cnt as u64;
    }

    let mut has_bloom = base.has_bloom;
    if let Some(mut bf) = bloom_file {
        let _ = bf.flush();
        drop(bf);
        if let Some((tmp_p, final_p)) = bloom_paths {
            let _ = fs::remove_file(&final_p);
            if fs::rename(&tmp_p, &final_p).is_ok() {
                has_bloom = true;
            }
        }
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
        checkpoints: all_checkpoints,
        total_rows,
        fully_indexed: true,
        has_bloom,
    };
    if !cache_dir.is_empty() {
        let cp = cache_file_path(cache_dir, &finished.path, finished.file_size, finished.mtime_secs);
        save_cached_index(&cp, &finished);
    }
    let arc = Arc::new(finished);
    store().lock().unwrap().insert(base.path.clone(), Arc::clone(&arc));
    Ok(Some(arc))
}

fn build_index_internal(
    path_str: &str,
    cache_dir: &str,
    build_bloom: bool,
) -> Result<Arc<BigFileIndex>, String> {
    build_index_with_progress_base(path_str, cache_dir, build_bloom, 0, 0, None)
}

fn build_index_with_progress_base(
    path_str: &str,
    cache_dir: &str,
    build_bloom: bool,
    global_bytes_base: u64,
    global_rows_base: u64,
    global_total_bytes: Option<u64>,
) -> Result<Arc<BigFileIndex>, String> {
    CANCEL_INDEX.store(false, Ordering::SeqCst);
    let base = open_big_file(path_str, cache_dir)?;
    if base.fully_indexed && (!build_bloom || base.has_bloom || cache_dir.is_empty()) {
        return Ok(base);
    }

    if let Some(gtot) = global_total_bytes {
        IDX_BYTES_TOTAL.store(gtot, Ordering::Relaxed);
    } else {
        IDX_BYTES_TOTAL.store(base.file_size, Ordering::Relaxed);
    }
    IDX_BYTES_DONE.store(global_bytes_base + base.data_start_offset, Ordering::Relaxed);
    IDX_ROWS_DONE.store(global_rows_base, Ordering::Relaxed);

    if base.file_size >= 2 * 1024 * 1024 {
        if let Some(fast_done) =
            build_index_parallel_fast(&base, cache_dir, build_bloom, global_bytes_base, global_rows_base)?
        {
            return Ok(fast_done);
        }
    }

    let mut f = File::open(path_str).map_err(|e| format!("open failed: {e}"))?;
    f.seek(SeekFrom::Start(base.data_start_offset))
        .map_err(|e| format!("seek failed: {e}"))?;

    let num_bloom_blocks = ((base.file_size + BLOOM_BLOCK_BYTES - 1) / BLOOM_BLOCK_BYTES).max(1);
    let mut bloom_paths: Option<(PathBuf, PathBuf)> = None;
    let mut bloom_file: Option<File> = None;
    if build_bloom && !cache_dir.is_empty() {
        let (tmp_p, final_p) = bloom::bloom_atomic_save_temp_path(
            cache_dir,
            &base.path,
            base.file_size,
            base.mtime_secs,
        );
        let mut bf = File::create(&tmp_p).map_err(|e| format!("bloom create failed: {e}"))?;
        bloom::write_bloom_header(&mut bf, base.file_size, base.mtime_secs, num_bloom_blocks)?;
        bloom_paths = Some((tmp_p, final_p));
        bloom_file = Some(bf);
    }

    let mut buf = vec![0u8; SCAN_CHUNK_BYTES];
    let mut checkpoints = vec![(0u64, base.data_start_offset)];
    let mut row_count = 0u64;
    let mut abs_offset = base.data_start_offset;
    let mut in_quotes = false;
    let mut last_byte_was_content = false;
    let check_quotes = base.delimiter != 0;

    // Bloom line-aligned block accumulator
    let mut cur_bloom_blk: u64 = base.data_start_offset / BLOOM_BLOCK_BYTES;
    let mut blocks_pushed: u64 = 0;
    let mut cur_blk_buf: Vec<u8> = if bloom_file.is_some() {
        Vec::with_capacity(BLOOM_BLOCK_BYTES as usize + 4096)
    } else {
        Vec::new()
    };
    let mut raw_batch: Vec<Vec<u8>> = Vec::with_capacity(32);
    let mut seg_bitsets: Vec<BlockBitset> = Vec::new();
    let mut line_start_blk: u64 = base.data_start_offset / BLOOM_BLOCK_BYTES;

    let cleanup_tmp = |paths: &Option<(PathBuf, PathBuf)>| {
        if let Some((tmp_p, _)) = paths {
            let _ = fs::remove_file(tmp_p);
        }
    };

    loop {
        if CANCEL_INDEX.load(Ordering::Relaxed) {
            drop(bloom_file);
            cleanup_tmp(&bloom_paths);
            return Err("cancelled".to_string());
        }
        let n = match f.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => n,
            Err(e) => {
                drop(bloom_file);
                cleanup_tmp(&bloom_paths);
                return Err(format!("read failed: {e}"));
            }
        };
        let slice = &buf[..n];

        if let Some(ref mut bf) = bloom_file {
            let mut pos = 0usize;
            while pos < slice.len() {
                if cur_blk_buf.is_empty() {
                    while blocks_pushed < line_start_blk {
                        raw_batch.push(Vec::new());
                        blocks_pushed += 1;
                        if raw_batch.len() >= 32 {
                            flush_bloom_batch(
                                &mut raw_batch,
                                base.delimiter,
                                base.is_win1256,
                                &mut seg_bitsets,
                                bf,
                            )?;
                        }
                    }
                    cur_bloom_blk = line_start_blk;
                }
                if let Some(rel_nl) = slice[pos..].iter().position(|&b| b == b'\n') {
                    let end = pos + rel_nl + 1;
                    if line_start_blk > cur_bloom_blk && !cur_blk_buf.is_empty() {
                        raw_batch.push(std::mem::take(&mut cur_blk_buf));
                        blocks_pushed += 1;
                        while blocks_pushed < line_start_blk {
                            raw_batch.push(Vec::new());
                            blocks_pushed += 1;
                            if raw_batch.len() >= 32 {
                                flush_bloom_batch(
                                    &mut raw_batch,
                                    base.delimiter,
                                    base.is_win1256,
                                    &mut seg_bitsets,
                                    bf,
                                )?;
                            }
                        }
                        if raw_batch.len() >= 32 {
                            flush_bloom_batch(
                                &mut raw_batch,
                                base.delimiter,
                                base.is_win1256,
                                &mut seg_bitsets,
                                bf,
                            )?;
                        }
                        cur_bloom_blk = line_start_blk;
                    }
                    cur_blk_buf.extend_from_slice(&slice[pos..end]);
                    let next_abs = abs_offset + end as u64;
                    line_start_blk = next_abs / BLOOM_BLOCK_BYTES;
                    pos = end;
                } else {
                    if line_start_blk > cur_bloom_blk && !cur_blk_buf.is_empty() {
                        raw_batch.push(std::mem::take(&mut cur_blk_buf));
                        blocks_pushed += 1;
                        while blocks_pushed < line_start_blk {
                            raw_batch.push(Vec::new());
                            blocks_pushed += 1;
                            if raw_batch.len() >= 32 {
                                flush_bloom_batch(
                                    &mut raw_batch,
                                    base.delimiter,
                                    base.is_win1256,
                                    &mut seg_bitsets,
                                    bf,
                                )?;
                            }
                        }
                        if raw_batch.len() >= 32 {
                            flush_bloom_batch(
                                &mut raw_batch,
                                base.delimiter,
                                base.is_win1256,
                                &mut seg_bitsets,
                                bf,
                            )?;
                        }
                        cur_bloom_blk = line_start_blk;
                    }
                    cur_blk_buf.extend_from_slice(&slice[pos..]);
                    break;
                }
            }
        }

        if !check_quotes || !slice.contains(&b'"') {
            if !in_quotes {
                for (i, &b) in slice.iter().enumerate() {
                    if b == b'\n' {
                        row_count += 1;
                        if row_count % base.stride == 0 {
                            checkpoints.push((row_count, abs_offset + i as u64 + 1));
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
                            checkpoints.push((row_count, abs_offset + i as u64 + 1));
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
                        checkpoints.push((row_count, abs_offset + i as u64 + 1));
                    }
                    last_byte_was_content = false;
                } else if b != b'\r' {
                    last_byte_was_content = true;
                }
            }
        }

        abs_offset += n as u64;
        IDX_BYTES_DONE.store(global_bytes_base + abs_offset, Ordering::Relaxed);
        IDX_ROWS_DONE.store(global_rows_base + row_count, Ordering::Relaxed);
    }

    if last_byte_was_content {
        row_count += 1;
    }

    let mut has_bloom = base.has_bloom;
    if let Some(mut bf) = bloom_file {
        if !cur_blk_buf.is_empty() {
            raw_batch.push(cur_blk_buf);
            blocks_pushed += 1;
        }
        while blocks_pushed < num_bloom_blocks {
            raw_batch.push(Vec::new());
            blocks_pushed += 1;
            if raw_batch.len() >= 32 {
                flush_bloom_batch(
                    &mut raw_batch,
                    base.delimiter,
                    base.is_win1256,
                    &mut seg_bitsets,
                    &mut bf,
                )?;
            }
        }
        flush_bloom_batch(
            &mut raw_batch,
            base.delimiter,
            base.is_win1256,
            &mut seg_bitsets,
            &mut bf,
        )?;
        if !seg_bitsets.is_empty() {
            bloom::write_transposed_segment(&mut bf, &seg_bitsets)?;
            seg_bitsets.clear();
        }
        let _ = bf.flush();
        drop(bf);
        if let Some((tmp_p, final_p)) = bloom_paths {
            let _ = fs::remove_file(&final_p);
            if fs::rename(&tmp_p, &final_p).is_ok() {
                has_bloom = true;
            }
        }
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
        has_bloom,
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

    let (mut cur_row, seek_off) = lookup_cp_by_row(&idx, start_row);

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
                }
                if !carry.is_empty() {
                    carry.clear();
                }
                cur_row += 1;
                line_start = i + 1;
                if cur_row >= end_row || rows.len() >= count {
                    break 'outer;
                }
            }
        }

        if line_start < n && cur_row >= start_row {
            carry.extend_from_slice(&chunk[line_start..]);
        }
    }

    Ok(rows)
}

fn encode_bytes_smart(text: &str, prefer_win1256: bool) -> Vec<u8> {
    if !prefer_win1256 {
        return text.as_bytes().to_vec();
    }
    let mut out = Vec::with_capacity(text.len());
    for ch in text.chars() {
        if (ch as u32) < 0x80 {
            out.push(ch as u8);
        } else if let Some(pos) = WIN1256_80_FF.iter().position(|&c| c == ch) {
            out.push((0x80 + pos) as u8);
        } else {
            out.push(b'?');
        }
    }
    out
}

fn format_edited_row_bytes(idx: &BigFileIndex, cells: &[String]) -> Vec<u8> {
    if idx.is_jsonl {
        let mut s = String::from("{");
        for (i, h) in idx.headers.iter().enumerate() {
            if i > 0 {
                s.push(',');
            }
            s.push('"');
            for ch in h.chars() {
                match ch {
                    '"' => s.push_str("\\\""),
                    '\\' => s.push_str("\\\\"),
                    '\n' => s.push_str("\\n"),
                    '\r' => s.push_str("\\r"),
                    '\t' => s.push_str("\\t"),
                    _ => s.push(ch),
                }
            }
            s.push_str("\":\"");
            if let Some(val) = cells.get(i) {
                for ch in val.chars() {
                    match ch {
                        '"' => s.push_str("\\\""),
                        '\\' => s.push_str("\\\\"),
                        '\n' => s.push_str("\\n"),
                        '\r' => s.push_str("\\r"),
                        '\t' => s.push_str("\\t"),
                        _ => s.push(ch),
                    }
                }
            }
            s.push('"');
        }
        s.push('}');
        return encode_bytes_smart(&s, idx.is_win1256);
    }

    if idx.delimiter == 0 {
        let raw = cells.first().map(|s| s.as_str()).unwrap_or("");
        return encode_bytes_smart(raw, idx.is_win1256);
    }

    let delim_ch = idx.delimiter as char;
    let mut line = String::with_capacity(cells.iter().map(|c| c.len() + 2).sum());
    for (i, c) in cells.iter().enumerate() {
        if i > 0 {
            line.push(delim_ch);
        }
        let needs_quote = c.contains(delim_ch) || c.contains('"') || c.contains('\n') || c.contains('\r');
        if needs_quote {
            line.push('"');
            for ch in c.chars() {
                if ch == '"' {
                    line.push_str("\"\"");
                } else {
                    line.push(ch);
                }
            }
            line.push('"');
        } else {
            line.push_str(c);
        }
    }
    encode_bytes_smart(&line, idx.is_win1256)
}

/// Resolve exact `(line_start_abs, content_end_before_crlf_abs)` byte offsets of `target_row`.
fn resolve_row_span(idx: &BigFileIndex, target_row: u64) -> Result<(u64, u64), String> {
    if target_row >= idx.total_rows {
        return Err(format!("row {} out of range", target_row));
    }
    let (mut cur_row, mut abs_pos) = lookup_cp_by_row(idx, target_row);
    let mut f = File::open(&idx.path).map_err(|e| format!("open failed: {e}"))?;
    f.seek(SeekFrom::Start(abs_pos)).map_err(|e| format!("seek failed: {e}"))?;

    let mut buf = vec![0u8; 256 * 1024];
    let mut in_quotes = false;
    let check_quotes = idx.delimiter != 0;
    let mut line_start_abs = abs_pos;
    let mut last_byte_was_cr = false;

    loop {
        let n = f.read(&mut buf).map_err(|e| format!("read failed: {e}"))?;
        if n == 0 {
            if cur_row == target_row && line_start_abs <= abs_pos {
                let end = if last_byte_was_cr { abs_pos.saturating_sub(1) } else { abs_pos };
                return Ok((line_start_abs, end));
            }
            return Err(format!("row {} not found", target_row));
        }
        for &b in &buf[..n] {
            if check_quotes && b == b'"' {
                in_quotes = !in_quotes;
                last_byte_was_cr = false;
            } else if b == b'\n' && !in_quotes {
                if cur_row == target_row {
                    let content_end = if last_byte_was_cr { abs_pos.saturating_sub(1) } else { abs_pos };
                    return Ok((line_start_abs, content_end));
                }
                cur_row += 1;
                abs_pos += 1;
                line_start_abs = abs_pos;
                last_byte_was_cr = false;
                continue;
            } else {
                last_byte_was_cr = b == b'\r';
            }
            abs_pos += 1;
        }
    }
}

/// Apply row edits `(row_number, new_cells)` directly in Rust:
/// - In-place seek+write (`< 1 ms` even on multi-GB files) when all edited rows keep identical byte length.
/// - High-speed 8 MB streaming atomic rewrite when any row grows/shrinks.
pub fn apply_big_edits(
    path_str: &str,
    cache_dir: &str,
    edits: &[(u64, Vec<String>)],
) -> Result<u64, String> {
    if edits.is_empty() {
        return Ok(0);
    }

    // Deduplicate edits per row_number (keep latest value) & sort ascending
    let mut dedup: HashMap<u64, Vec<String>> = HashMap::new();
    for (rnum, cells) in edits {
        dedup.insert(*rnum, cells.clone());
    }
    let mut sorted: Vec<(u64, Vec<String>)> = dedup.into_iter().collect();
    sorted.sort_by_key(|(r, _)| *r);

    // Ensure full sparse index so resolve_row_span is exact even on huge files
    let idx = build_sparse_index(path_str, cache_dir)?;

    struct ResolvedEdit {
        start: u64,
        end: u64,
        new_bytes: Vec<u8>,
    }
    let mut resolved = Vec::with_capacity(sorted.len());
    let mut all_same_len = true;
    for (rnum, cells) in &sorted {
        let (start, end) = resolve_row_span(&idx, *rnum)?;
        let new_bytes = format_edited_row_bytes(&idx, cells);
        if new_bytes.len() as u64 != end.saturating_sub(start) {
            all_same_len = false;
        }
        resolved.push(ResolvedEdit { start, end, new_bytes });
    }
    resolved.sort_by_key(|e| e.start);

    // Always remove stale Bloom index because row contents changed
    if !cache_dir.is_empty() {
        let bp = bloom::bloom_file_path(cache_dir, &idx.path, idx.file_size, idx.mtime_secs);
        let _ = fs::remove_file(&bp);
    }

    if all_same_len {
        let mut wf = OpenOptions::new()
            .write(true)
            .open(path_str)
            .map_err(|e| format!("open for write failed: {e}"))?;
        for e in &resolved {
            wf.seek(SeekFrom::Start(e.start)).map_err(|err| format!("seek failed: {err}"))?;
            wf.write_all(&e.new_bytes).map_err(|err| format!("write failed: {err}"))?;
        }
        wf.flush().map_err(|e| format!("flush failed: {e}"))?;
        drop(wf);

        // Keep sparse checkpoints valid, just refresh has_bloom=false & mtime in store
        store().lock().unwrap().remove(path_str);
        return Ok(resolved.len() as u64);
    }

    // Length-changing atomic streaming rewrite (multi-GB safe)
    if !cache_dir.is_empty() {
        let dp = cache_file_path(cache_dir, &idx.path, idx.file_size, idx.mtime_secs);
        let _ = fs::remove_file(&dp);
    }
    store().lock().unwrap().remove(path_str);

    let orig_path = Path::new(path_str);
    let tmp_path = orig_path.with_extension(format!(
        "{}.docsift_edit_tmp",
        orig_path.extension().and_then(|s| s.to_str()).unwrap_or("dat")
    ));
    let bak_path = orig_path.with_extension(format!(
        "{}.docsift_edit_bak",
        orig_path.extension().and_then(|s| s.to_str()).unwrap_or("dat")
    ));

    let copy_res: Result<(), String> = (|| {
        let mut src = File::open(orig_path).map_err(|e| format!("open source failed: {e}"))?;
        let mut dst = File::create(&tmp_path).map_err(|e| format!("create temp failed: {e}"))?;
        let mut buf = vec![0u8; 8 * 1024 * 1024];
        let mut cursor = 0u64;

        let copy_range = |src: &mut File, dst: &mut File, buf: &mut [u8], mut len: u64| -> Result<(), String> {
            while len > 0 {
                let to_read = (len as usize).min(buf.len());
                let n = src.read(&mut buf[..to_read]).map_err(|e| format!("read failed: {e}"))?;
                if n == 0 {
                    break;
                }
                dst.write_all(&buf[..n]).map_err(|e| format!("write failed: {e}"))?;
                len -= n as u64;
            }
            Ok(())
        };

        for e in &resolved {
            if e.start > cursor {
                src.seek(SeekFrom::Start(cursor)).map_err(|err| format!("seek failed: {err}"))?;
                copy_range(&mut src, &mut dst, &mut buf, e.start - cursor)?;
            }
            dst.write_all(&e.new_bytes).map_err(|err| format!("write failed: {err}"))?;
            cursor = e.end;
        }
        if idx.file_size > cursor {
            src.seek(SeekFrom::Start(cursor)).map_err(|err| format!("seek failed: {err}"))?;
            copy_range(&mut src, &mut dst, &mut buf, idx.file_size - cursor)?;
        }
        dst.flush().map_err(|e| format!("flush failed: {e}"))?;
        Ok(())
    })();

    if let Err(err) = copy_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }

    let _ = fs::remove_file(&bak_path);
    fs::rename(orig_path, &bak_path).map_err(|e| {
        let _ = fs::remove_file(&tmp_path);
        format!("swap backup failed: {e}")
    })?;
    if let Err(e) = fs::rename(&tmp_path, orig_path) {
        let _ = fs::rename(&bak_path, orig_path);
        let _ = fs::remove_file(&tmp_path);
        return Err(format!("swap final failed: {e}"));
    }
    let _ = fs::remove_file(&bak_path);

    Ok(resolved.len() as u64)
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
        ascii_has_digits: bool,
        utf8_anchor: Option<Vec<u8>>,
        req_2byte: Vec<[u8; 2]>,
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

#[derive(Default)]
struct SearchScratch {
    norm_line: String,
    cell_norm: String,
}

#[derive(Debug, Clone)]
pub struct BigSearchHit {
    pub file_idx: usize,
    pub row_number: u64,
    pub byte_offset: u64,
    pub cells: Vec<String>,
}

#[inline(always)]
const fn has_zero_byte_u64(x: u64) -> bool {
    x.wrapping_sub(0x0101_0101_0101_0101) & !x & 0x8080_8080_8080_8080 != 0
}

/// Fast 8-byte SWAR forward byte search.
#[inline]
fn find_byte_swar(haystack: &[u8], needle: u8) -> Option<usize> {
    let mask = (needle as u64) * 0x0101_0101_0101_0101;
    let n = haystack.len();
    let mut i = 0usize;
    while i + 8 <= n {
        let w = u64::from_le_bytes(haystack[i..i + 8].try_into().unwrap());
        let x = w ^ mask;
        let z = x.wrapping_sub(0x0101_0101_0101_0101) & !x & 0x8080_8080_8080_8080;
        if z != 0 {
            return Some(i + (z.trailing_zeros() as usize >> 3));
        }
        i += 8;
    }
    while i < n {
        if haystack[i] == needle {
            return Some(i);
        }
        i += 1;
    }
    None
}

/// Fast 8-byte SWAR backward byte search.
#[inline]
fn rfind_byte_swar(haystack: &[u8], needle: u8) -> Option<usize> {
    let mask = (needle as u64) * 0x0101_0101_0101_0101;
    let mut end = haystack.len();
    while end >= 8 {
        let start = end - 8;
        let w = u64::from_le_bytes(haystack[start..end].try_into().unwrap());
        if has_zero_byte_u64(w ^ mask) {
            for k in (start..end).rev() {
                if haystack[k] == needle {
                    return Some(k);
                }
            }
        }
        end = start;
    }
    while end > 0 {
        end -= 1;
        if haystack[end] == needle {
            return Some(end);
        }
    }
    None
}

/// Exact borrow-free Mycroft SWAR newline counter (processes 32 bytes per iteration).
#[inline]
fn count_newlines_swar(buf: &[u8]) -> u64 {
    const LO7: u64 = 0x7f7f_7f7f_7f7f_7f7f;
    const NL_MASK: u64 = (b'\n' as u64) * 0x0101_0101_0101_0101;
    let mut count = 0u64;
    let mut i = 0usize;
    let n = buf.len();
    while i + 32 <= n {
        for off in [0usize, 8, 16, 24] {
            let v = u64::from_ne_bytes(buf[i + off..i + off + 8].try_into().unwrap()) ^ NL_MASK;
            let eq = !(((v & LO7) + LO7) | v | LO7);
            count += eq.count_ones() as u64;
        }
        i += 32;
    }
    while i + 8 <= n {
        let v = u64::from_ne_bytes(buf[i..i + 8].try_into().unwrap()) ^ NL_MASK;
        let eq = !(((v & LO7) + LO7) | v | LO7);
        count += eq.count_ones() as u64;
        i += 8;
    }
    while i < n {
        if buf[i] == b'\n' {
            count += 1;
        }
        i += 1;
    }
    count
}

#[inline]
fn find_subslice_icase_pos(haystack: &[u8], needle_lower: &[u8]) -> Option<usize> {
    if needle_lower.is_empty() {
        return Some(0);
    }
    if needle_lower.len() > haystack.len() {
        return None;
    }
    let first = needle_lower[0];
    let first_upper = first.to_ascii_uppercase();
    let nlen = needle_lower.len();
    let limit = haystack.len() - nlen + 1;

    let mut i = 0usize;
    if first == first_upper {
        // Non-alphabetic (e.g. digits): SWAR 8-byte fast skip
        let mask = (first as u64) * 0x0101_0101_0101_0101;
        while i + 8 <= limit {
            let w = u64::from_ne_bytes(haystack[i..i + 8].try_into().unwrap());
            if !has_zero_byte_u64(w ^ mask) {
                i += 8;
                continue;
            }
            for k in i..i + 8 {
                if haystack[k] == first && haystack[k + 1..k + nlen].eq_ignore_ascii_case(&needle_lower[1..]) {
                    return Some(k);
                }
            }
            i += 8;
        }
    } else {
        let mask_lo = (first as u64) * 0x0101_0101_0101_0101;
        let mask_hi = (first_upper as u64) * 0x0101_0101_0101_0101;
        while i + 8 <= limit {
            let w = u64::from_ne_bytes(haystack[i..i + 8].try_into().unwrap());
            if !has_zero_byte_u64(w ^ mask_lo) && !has_zero_byte_u64(w ^ mask_hi) {
                i += 8;
                continue;
            }
            for k in i..i + 8 {
                let b = haystack[k];
                if (b == first || b == first_upper)
                    && haystack[k + 1..k + nlen].eq_ignore_ascii_case(&needle_lower[1..])
                {
                    return Some(k);
                }
            }
            i += 8;
        }
    }

    while i < limit {
        let b = haystack[i];
        if (b == first || b == first_upper)
            && haystack[i + 1..i + nlen].eq_ignore_ascii_case(&needle_lower[1..])
        {
            return Some(i);
        }
        i += 1;
    }
    None
}

#[inline]
fn find_subslice_icase(haystack: &[u8], needle_lower: &[u8]) -> bool {
    find_subslice_icase_pos(haystack, needle_lower).is_some()
}

#[inline]
fn find_subslice_exact_pos(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    let nlen = needle.len();
    if nlen == 0 {
        return Some(0);
    }
    if nlen > haystack.len() {
        return None;
    }
    // Probe the rarest byte (prefer non-0xD8/0xD9 UTF-8 Persian lead bytes!)
    let mut probe_pos = 0usize;
    for (idx, &b) in needle.iter().enumerate() {
        if !matches!(b, 0xD8 | 0xD9 | 0xDA | 0xDB | b' ') {
            probe_pos = idx;
            break;
        }
    }
    let probe = needle[probe_pos];
    let mask = (probe as u64) * 0x0101_0101_0101_0101;
    let max_start = haystack.len() - nlen;

    let mut p = probe_pos;
    let end_p = max_start + probe_pos;
    while p + 8 <= end_p + 1 {
        let w = u64::from_ne_bytes(haystack[p..p + 8].try_into().unwrap());
        if !has_zero_byte_u64(w ^ mask) {
            p += 8;
            continue;
        }
        for k in p..p + 8 {
            if haystack[k] == probe {
                let start = k - probe_pos;
                if haystack[start..start + nlen] == needle[..] {
                    return Some(start);
                }
            }
        }
        p += 8;
    }
    while p <= end_p {
        if haystack[p] == probe {
            let start = p - probe_pos;
            if haystack[start..start + nlen] == needle[..] {
                return Some(start);
            }
        }
        p += 1;
    }
    None
}

#[inline]
fn find_subslice_exact(haystack: &[u8], needle: &[u8]) -> bool {
    find_subslice_exact_pos(haystack, needle).is_some()
}

#[inline]
fn find_2byte_exact_pos(haystack: &[u8], pair: [u8; 2]) -> Option<usize> {
    if haystack.len() < 2 {
        return None;
    }
    let b0 = pair[0];
    let b1 = pair[1];
    // Scan for second byte (UTF-8 payload byte is ~10x rarer than lead byte 0xD8/0xD9) using 8-byte SWAR!
    let mask1 = (b1 as u64) * 0x0101_0101_0101_0101;
    let mut i = 1usize;
    let n = haystack.len();
    while i + 8 <= n {
        let w = u64::from_ne_bytes(haystack[i..i + 8].try_into().unwrap());
        if !has_zero_byte_u64(w ^ mask1) {
            i += 8;
            continue;
        }
        for k in i..i + 8 {
            if haystack[k] == b1 && haystack[k - 1] == b0 {
                return Some(k - 1);
            }
        }
        i += 8;
    }
    while i < n {
        if haystack[i] == b1 && haystack[i - 1] == b0 {
            return Some(i - 1);
        }
        i += 1;
    }
    None
}

#[inline]
fn find_2byte_exact(haystack: &[u8], pair: [u8; 2]) -> bool {
    find_2byte_exact_pos(haystack, pair).is_some()
}

#[inline]
fn has_persian_or_arabic_digits(haystack: &[u8]) -> bool {
    // Persian digits 0..9: DB B0..B9, Arabic-Indic 0..9: D9 A0..A9
    // Scan 8 bytes at a time via SWAR for 0xDB / 0xD9 lead bytes.
    const MASK_DB: u64 = 0xDBDB_DBDB_DBDB_DBDB;
    const MASK_D9: u64 = 0xD9D9_D9D9_D9D9_D9D9;
    let limit = haystack.len().saturating_sub(1);
    let mut i = 0usize;
    while i + 8 <= limit {
        let w = u64::from_ne_bytes(haystack[i..i + 8].try_into().unwrap());
        if has_zero_byte_u64(w ^ MASK_DB) || has_zero_byte_u64(w ^ MASK_D9) {
            for k in i..i + 8 {
                let b = haystack[k];
                if (b == 0xDB && (0xB0..=0xB9).contains(&haystack[k + 1]))
                    || (b == 0xD9 && (0xA0..=0xA9).contains(&haystack[k + 1]))
                {
                    return true;
                }
            }
        }
        i += 8;
    }
    while i < limit {
        let b = haystack[i];
        if (b == 0xDB && (0xB0..=0xB9).contains(&haystack[i + 1]))
            || (b == 0xD9 && (0xA0..=0xA9).contains(&haystack[i + 1]))
        {
            return true;
        }
        i += 1;
    }
    false
}

/// Extract fast raw-byte prefilters: ASCII needle, longest invariant UTF-8 anchor,
/// and up to 4 exact 2-byte invariant Persian/Arabic consonants.
fn extract_fast_anchor(norm: &str) -> (Option<Vec<u8>>, bool, Option<Vec<u8>>, Vec<[u8; 2]>) {
    if norm.is_ascii() {
        let lower = norm.to_ascii_lowercase().into_bytes();
        let has_digits = lower.iter().any(|b| b.is_ascii_digit());
        return (Some(lower), has_digits, None, Vec::new());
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
    let mut req_2byte: Vec<[u8; 2]> = Vec::new();
    for ch in norm.chars() {
        if is_invariant(ch) {
            let mut enc = [0u8; 4];
            let bytes = ch.encode_utf8(&mut enc).as_bytes();
            if bytes.len() == 2 && req_2byte.len() < 4 {
                let p = [bytes[0], bytes[1]];
                if !req_2byte.contains(&p) {
                    req_2byte.push(p);
                }
            }
            cur.push(ch);
            if cur.len() > best.len() {
                best = cur.clone();
            }
        } else {
            cur.clear();
        }
    }
    let anchor = if best.len() >= 2 {
        Some(best.into_bytes())
    } else {
        None
    };
    (None, false, anchor, req_2byte)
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
        let (ascii_needle, ascii_has_digits, utf8_anchor, req_2byte) = extract_fast_anchor(&norm);
        branches.last_mut().unwrap().push(SearchAtom::Term {
            raw: val_part.to_string(),
            norm,
            col_idx,
            negated,
            ascii_needle,
            ascii_has_digits,
            utf8_anchor,
            req_2byte,
        });
    }

    branches.into_iter().filter(|b| !b.is_empty()).collect()
}

#[inline]
fn find_unquoted_col_slice(line: &[u8], delim: u8, target_col: usize) -> Option<&[u8]> {
    let mut col = 0usize;
    let mut start = 0usize;
    for (i, &b) in line.iter().enumerate() {
        if b == delim {
            if col == target_col {
                let mut slice = &line[start..i];
                while slice.ends_with(b"\r") {
                    slice = &slice[..slice.len() - 1];
                }
                return Some(slice);
            }
            col += 1;
            start = i + 1;
        }
    }
    if col == target_col {
        let mut slice = &line[start..];
        while slice.ends_with(b"\r") {
            slice = &slice[..slice.len() - 1];
        }
        return Some(slice);
    }
    None
}

#[inline]
fn normalize_into_buf(s: &str, case_sensitive: bool, out: &mut String) {
    out.clear();
    let lower_owned;
    let src = if case_sensitive {
        s
    } else {
        lower_owned = s.to_lowercase();
        lower_owned.as_str()
    };
    let mut prev_space = false;
    for ch in src.chars() {
        // Fast ASCII pass inside normalize loop
        if ch.is_ascii() {
            if ch == ' ' || ch == '\t' {
                if !prev_space && !out.is_empty() {
                    out.push(' ');
                    prev_space = true;
                }
            } else if ch != '\r' {
                prev_space = false;
                out.push(ch);
            }
            continue;
        }
        let before = out.len();
        crate::text::fold_presentation_and_ligature(ch, out);
        if out.len() > before {
            // Check if folded to single space
            if &out[before..] == " " {
                if prev_space || before == 0 {
                    out.truncate(before);
                } else {
                    prev_space = true;
                }
            } else {
                prev_space = false;
            }
        }
    }
    while out.ends_with(' ') {
        out.pop();
    }
}

fn line_matches_atoms(
    line_bytes: &[u8],
    delim: u8,
    is_win1256: bool,
    branches: &[Vec<SearchAtom>],
    case_sensitive: bool,
    whole_word: bool,
    scratch: &mut SearchScratch,
) -> Option<Vec<String>> {
    // 1. Ultra-fast zero-alloc raw-byte prefilter per OR-branch (UTF-8 files)
    let can_utf8_prefilter = !is_win1256;
    let mut any_branch_possible = !can_utf8_prefilter;
    let mut line_checked_utf8_digits: Option<bool> = None;

    if can_utf8_prefilter {
        for branch in branches {
            let mut possible = true;
            for atom in branch {
                if let SearchAtom::Term {
                    negated: false,
                    ascii_needle,
                    ascii_has_digits,
                    utf8_anchor,
                    req_2byte,
                    ..
                } = atom
                {
                    if let Some(needle) = ascii_needle {
                        if *ascii_has_digits {
                            let has_non_ascii_d = *line_checked_utf8_digits
                                .get_or_insert_with(|| has_persian_or_arabic_digits(line_bytes));
                            if !has_non_ascii_d && !find_subslice_icase(line_bytes, needle) {
                                possible = false;
                                break;
                            }
                        } else if !find_subslice_icase(line_bytes, needle) {
                            possible = false;
                            break;
                        }
                    } else {
                        if let Some(anchor) = utf8_anchor {
                            if !find_subslice_exact(line_bytes, anchor) {
                                possible = false;
                                break;
                            }
                        }
                        for &pair in req_2byte {
                            if !find_2byte_exact(line_bytes, pair) {
                                possible = false;
                                break;
                            }
                        }
                        if !possible {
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

    // 2. Zero-alloc column / line normalized precheck on unquoted UTF-8 CSV lines
    if !is_win1256 && delim != 0 && !line_bytes.contains(&b'"') {
        if let Ok(line_str) = std::str::from_utf8(line_bytes) {
            let has_non_term = branches.iter().any(|b| {
                b.iter().any(|a| !matches!(a, SearchAtom::Term { .. }))
            });
            if !has_non_term {
                let mut any_fast_ok = false;
                for branch in branches {
                    // Quick column-only fast check or whole-line norm check
                    let has_only_pos = branch
                        .iter()
                        .all(|a| matches!(a, SearchAtom::Term { negated: false, .. }));
                    if has_only_pos {
                        let mut br_ok = true;
                        for atom in branch {
                            if let SearchAtom::Term { norm, raw, col_idx, .. } = atom {
                                let target_s = if case_sensitive {
                                    normalize_text(raw)
                                } else {
                                    norm.clone()
                                };
                                let t = target_s.as_str();
                                if let Some(ci) = col_idx {
                                    if let Some(cbytes) = find_unquoted_col_slice(line_bytes, delim, *ci) {
                                        if let Ok(cs) = std::str::from_utf8(cbytes) {
                                            normalize_into_buf(cs, case_sensitive, &mut scratch.cell_norm);
                                            let c = scratch.cell_norm.as_str();
                                            let m = if whole_word {
                                                c == t || c.split_whitespace().any(|w| w == t)
                                            } else {
                                                c.contains(t)
                                            };
                                            if !m {
                                                br_ok = false;
                                                break;
                                            }
                                            continue;
                                        }
                                    }
                                    br_ok = false;
                                    break;
                                } else {
                                    if scratch.norm_line.is_empty() {
                                        normalize_into_buf(line_str, case_sensitive, &mut scratch.norm_line);
                                    }
                                    if !scratch.norm_line.contains(t) {
                                        br_ok = false;
                                        break;
                                    }
                                }
                            }
                        }
                        if br_ok {
                            any_fast_ok = true;
                            break;
                        }
                    } else {
                        any_fast_ok = true;
                        break;
                    }
                }
                scratch.norm_line.clear();
                if !any_fast_ok {
                    return None;
                }
            }
        }
    }

    // 3. Full cell parsing (reached only for matching candidates or complex queries)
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

/// Resolve exact row number from byte offset using sparse `(row, byte_offset)` checkpoints
/// and an optional reusable file handle + scratch buffer (zero extra `File::open` calls!).
fn resolve_row_number_with_handle(
    idx: &BigFileIndex,
    file_opt: Option<&mut File>,
    target_byte_offset: u64,
    cp_buf: &mut Vec<u8>,
) -> u64 {
    let (base_row, start_off) = lookup_cp_by_offset(idx, target_byte_offset);
    if target_byte_offset <= start_off {
        return base_row;
    }
    let to_read = (target_byte_offset - start_off) as usize;
    cp_buf.resize(to_read, 0);

    let ok = match file_opt {
        Some(f) => f.seek(SeekFrom::Start(start_off)).is_ok() && f.read_exact(&mut cp_buf[..to_read]).is_ok(),
        None => match File::open(&idx.path) {
            Ok(mut f) => f.seek(SeekFrom::Start(start_off)).is_ok() && f.read_exact(&mut cp_buf[..to_read]).is_ok(),
            Err(_) => false,
        },
    };
    if !ok {
        return base_row;
    }

    let slice = &cp_buf[..to_read];
    let check_q = idx.delimiter != 0;
    if !check_q || find_byte_swar(slice, b'"').is_none() {
        return base_row + count_newlines_swar(slice);
    }

    let mut rows = 0u64;
    let mut in_q = false;
    for &b in slice {
        if b == b'"' {
            in_q = !in_q;
        } else if b == b'\n' && !in_q {
            rows += 1;
        }
    }
    base_row + rows
}

#[derive(Clone)]
enum JumpAnchor<'a> {
    Exact(&'a [u8]),
    IcaseAscii(&'a [u8]),
    TwoByte([u8; 2]),
}

/// Build one guaranteed-necessary SWAR byte anchor per OR branch.
/// Returns `None` if any branch lacks a raw-byte anchor (e.g., pure regex or very short variant-only Persian term).
fn build_jump_anchors<'a>(branches: &'a [Vec<SearchAtom>]) -> Option<(Vec<JumpAnchor<'a>>, bool)> {
    if branches.is_empty() {
        return None;
    }
    let mut out = Vec::with_capacity(branches.len());
    let mut any_digits = false;

    for branch in branches {
        let mut best: Option<(usize, JumpAnchor<'a>, bool)> = None;
        for atom in branch {
            if let SearchAtom::Term {
                negated: false,
                ascii_needle,
                ascii_has_digits,
                utf8_anchor,
                req_2byte,
                ..
            } = atom
            {
                if let Some(needle) = ascii_needle {
                    if !needle.is_empty() {
                        // Prefer non-digit ASCII or long ASCII needles
                        let score = needle.len() * 10 + if *ascii_has_digits { 0 } else { 5 };
                        if best.as_ref().is_none_or(|b| score > b.0) {
                            best = Some((
                                score,
                                JumpAnchor::IcaseAscii(needle.as_slice()),
                                *ascii_has_digits,
                            ));
                        }
                    }
                } else {
                    if let Some(anchor) = utf8_anchor {
                        let score = anchor.len() * 8;
                        if best.as_ref().is_none_or(|b| score > b.0) {
                            best = Some((score, JumpAnchor::Exact(anchor.as_slice()), false));
                        }
                    } else if let Some(&pair) = req_2byte.first() {
                        let score = 12usize;
                        if best.as_ref().is_none_or(|b| score > b.0) {
                            best = Some((score, JumpAnchor::TwoByte(pair), false));
                        }
                    }
                }
            }
        }
        let (_, anchor, has_dig) = best?;
        if has_dig {
            any_digits = true;
        }
        out.push(anchor);
    }
    Some((out, any_digits))
}

#[inline]
fn find_earliest_jump_match(haystack: &[u8], anchors: &[JumpAnchor<'_>]) -> Option<usize> {
    let mut earliest: Option<usize> = None;
    for anchor in anchors {
        let pos = match anchor {
            JumpAnchor::Exact(bytes) => find_subslice_exact_pos(haystack, bytes),
            JumpAnchor::IcaseAscii(needle) => find_subslice_icase_pos(haystack, needle),
            JumpAnchor::TwoByte(pair) => find_2byte_exact_pos(haystack, *pair),
        };
        if let Some(p) = pos {
            earliest = Some(match earliest {
                Some(cur) => cur.min(p),
                None => p,
            });
            if earliest == Some(0) {
                return Some(0);
            }
        }
    }
    earliest
}

struct SearchActiveGuard;
impl Drop for SearchActiveGuard {
    fn drop(&mut self) {
        SEARCH_ACTIVE.store(false, Ordering::SeqCst);
    }
}

fn merge_bloom_blocks_to_chunks(
    blocks: &[u64],
    data_start: u64,
    file_size: u64,
) -> Vec<(u64, u64)> {
    let mut spans = Vec::with_capacity(blocks.len());
    let mut i = 0usize;
    while i < blocks.len() {
        let b_start = (blocks[i] * BLOOM_BLOCK_BYTES).max(data_start);
        if b_start >= file_size {
            i += 1;
            continue;
        }
        let mut last_b = blocks[i];
        while i + 1 < blocks.len() {
            let next_b = blocks[i + 1];
            let next_end = ((next_b + 1) * BLOOM_BLOCK_BYTES).min(file_size);
            if next_b == last_b + 1 && next_end.saturating_sub(b_start) <= SEARCH_CHUNK_BYTES {
                last_b = next_b;
                i += 1;
            } else {
                break;
            }
        }
        let b_end = ((last_b + 1) * BLOOM_BLOCK_BYTES).min(file_size);
        if b_end > b_start {
            spans.push((b_start, b_end));
        }
        i += 1;
    }
    spans
}

#[allow(clippy::too_many_arguments)]
fn execute_chunk_list(
    chunk_list: &[(usize, u64, u64)],
    indexes: &[Arc<BigFileIndex>],
    branches_per_file: &[Vec<Vec<SearchAtom>>],
    case_sensitive: bool,
    whole_word: bool,
    effective_limit: usize,
    per_file_cap: usize,
    global_hits: &AtomicUsize,
    file_hit_counts: &[AtomicUsize],
    bytes_scanned: &AtomicU64,
    all_hits: &Mutex<Vec<BigSearchHit>>,
    deferred: Option<&Mutex<Vec<(usize, u64, u64)>>>,
) {
    if chunk_list.is_empty() {
        return;
    }
    let next_chunk = AtomicUsize::new(0);
    let workers = thread::available_parallelism()
        .map(|n| n.get().clamp(2, 12))
        .unwrap_or(4)
        .min(chunk_list.len().max(1));

    let jump_plans: Vec<Option<(Vec<JumpAnchor<'_>>, bool)>> = branches_per_file
        .iter()
        .enumerate()
        .map(|(f_idx, branches)| {
            if indexes[f_idx].is_win1256 {
                None
            } else {
                build_jump_anchors(branches)
            }
        })
        .collect();

    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| {
                let mut buf = Vec::with_capacity(SEARCH_CHUNK_BYTES as usize + 65536);
                let mut cp_buf = Vec::with_capacity(262_144);
                let mut scratch = SearchScratch::default();
                let mut open_files: Vec<Option<File>> = (0..indexes.len()).map(|_| None).collect();

                loop {
                    if CANCEL_SEARCH.load(Ordering::Relaxed)
                        || global_hits.load(Ordering::Relaxed) >= effective_limit
                    {
                        break;
                    }
                    let c_idx = next_chunk.fetch_add(1, Ordering::Relaxed);
                    if c_idx >= chunk_list.len() {
                        break;
                    }
                    let (f_idx, raw_start, raw_end) = chunk_list[c_idx];
                    if file_hit_counts[f_idx].load(Ordering::Relaxed) >= per_file_cap {
                        if let Some(def) = deferred {
                            def.lock().unwrap().push((f_idx, raw_start, raw_end));
                        }
                        continue;
                    }

                    let idx = &indexes[f_idx];
                    let branches = &branches_per_file[f_idx];
                    if branches.is_empty() {
                        continue;
                    }

                    if open_files[f_idx].is_none() {
                        match File::open(&idx.path) {
                            Ok(fh) => open_files[f_idx] = Some(fh),
                            Err(_) => continue,
                        }
                    }
                    let f = open_files[f_idx].as_mut().unwrap();

                    let mut start = raw_start;
                    // Align chunk start: if not at data_start_offset, skip partial first line
                    if start > idx.data_start_offset {
                        if f.seek(SeekFrom::Start(start - 1)).is_err() {
                            continue;
                        }
                        let mut skip_buf = [0u8; 4096];
                        let mut found_nl = false;
                        loop {
                            let Ok(n) = f.read(&mut skip_buf) else {
                                break;
                            };
                            if n == 0 {
                                start = idx.file_size;
                                break;
                            }
                            if let Some(pos) = find_byte_swar(&skip_buf[..n], b'\n') {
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
                        match find_byte_swar(&slice[target_local_end..], b'\n') {
                            Some(pos) => target_local_end + pos + 1,
                            None => total_read,
                        }
                    };

                    let scan_slice = &slice[..effective_end];
                    let mut pos = 0usize;
                    let mut chunk_hits: Vec<BigSearchHit> = Vec::new();
                    let mut paused_at: Option<u64> = None;

                    // Zero-IO row resolution state within this chunk
                    let has_quotes = idx.delimiter != 0 && find_byte_swar(scan_slice, b'"').is_some();
                    let mut chunk_base_row: Option<u64> = None;
                    let mut counted_to = 0usize;
                    let mut cum_newlines = 0u64;

                    let jump_anchors_opt = jump_plans[f_idx].as_ref().and_then(|(anchors, has_dig)| {
                        if !*has_dig || !has_persian_or_arabic_digits(scan_slice) {
                            Some(anchors.as_slice())
                        } else {
                            None
                        }
                    });

                    if let Some(anchors) = jump_anchors_opt {
                        // Whole-Chunk SWAR Jump-to-Match across full 8 MB buffer!
                        while pos < scan_slice.len() {
                            if CANCEL_SEARCH.load(Ordering::Relaxed)
                                || global_hits.load(Ordering::Relaxed) >= effective_limit
                            {
                                break;
                            }
                            if file_hit_counts[f_idx].load(Ordering::Relaxed) >= per_file_cap {
                                let abs_pause = start + pos as u64;
                                if abs_pause < raw_end {
                                    paused_at = Some(abs_pause);
                                }
                                break;
                            }
                            let Some(rel) = find_earliest_jump_match(&scan_slice[pos..], anchors) else {
                                pos = scan_slice.len();
                                break;
                            };
                            let match_abs = pos + rel;
                            let line_start = match rfind_byte_swar(&scan_slice[pos..match_abs], b'\n') {
                                Some(nl) => pos + nl + 1,
                                None => pos,
                            };
                            let line_end = match find_byte_swar(&scan_slice[match_abs..], b'\n') {
                                Some(nl) => match_abs + nl,
                                None => scan_slice.len(),
                            };
                            let line_bytes = &scan_slice[line_start..line_end];
                            if !line_bytes.is_empty() {
                                if let Some(mut cells) = line_matches_atoms(
                                    line_bytes,
                                    idx.delimiter,
                                    idx.is_win1256,
                                    branches,
                                    case_sensitive,
                                    whole_word,
                                    &mut scratch,
                                ) {
                                    let prev_file = file_hit_counts[f_idx].fetch_add(1, Ordering::Relaxed);
                                    if prev_file >= per_file_cap {
                                        file_hit_counts[f_idx].fetch_sub(1, Ordering::Relaxed);
                                        let abs_pause = start + line_start as u64;
                                        if abs_pause < raw_end {
                                            paused_at = Some(abs_pause);
                                        }
                                        break;
                                    }
                                    let prev = global_hits.fetch_add(1, Ordering::Relaxed);
                                    if prev < effective_limit {
                                        if idx.is_jsonl {
                                            cells = format_row_cells(line_bytes, idx);
                                        } else if cells.len() < idx.headers.len() {
                                            cells.resize(idx.headers.len(), String::new());
                                        }
                                        let abs_byte = start + line_start as u64;
                                        let row_num = if idx.fully_indexed {
                                            if !has_quotes {
                                                let base = *chunk_base_row.get_or_insert_with(|| {
                                                    resolve_row_number_with_handle(
                                                        idx,
                                                        Some(f),
                                                        start,
                                                        &mut cp_buf,
                                                    )
                                                });
                                                if line_start > counted_to {
                                                    cum_newlines += count_newlines_swar(
                                                        &scan_slice[counted_to..line_start],
                                                    );
                                                    counted_to = line_start;
                                                }
                                                base + cum_newlines
                                            } else {
                                                resolve_row_number_with_handle(
                                                    idx,
                                                    Some(f),
                                                    abs_byte,
                                                    &mut cp_buf,
                                                )
                                            }
                                        } else {
                                            let rel_bytes = abs_byte.saturating_sub(idx.data_start_offset);
                                            let avg = (idx.file_size.saturating_sub(idx.data_start_offset)
                                                / idx.total_rows.max(1))
                                            .max(24);
                                            rel_bytes / avg
                                        };
                                        chunk_hits.push(BigSearchHit {
                                            file_idx: f_idx,
                                            row_number: row_num,
                                            byte_offset: abs_byte,
                                            cells,
                                        });
                                    } else {
                                        global_hits.fetch_sub(1, Ordering::Relaxed);
                                        file_hit_counts[f_idx].fetch_sub(1, Ordering::Relaxed);
                                        break;
                                    }
                                }
                            }
                            pos = (line_end + 1).min(scan_slice.len());
                        }
                    } else {
                        while pos < scan_slice.len() {
                            if CANCEL_SEARCH.load(Ordering::Relaxed)
                                || global_hits.load(Ordering::Relaxed) >= effective_limit
                            {
                                break;
                            }
                            if file_hit_counts[f_idx].load(Ordering::Relaxed) >= per_file_cap {
                                let abs_pause = start + pos as u64;
                                if abs_pause < raw_end {
                                    paused_at = Some(abs_pause);
                                }
                                break;
                            }
                            let line_end = match find_byte_swar(&scan_slice[pos..], b'\n') {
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
                                    &mut scratch,
                                ) {
                                    let prev_file = file_hit_counts[f_idx].fetch_add(1, Ordering::Relaxed);
                                    if prev_file >= per_file_cap {
                                        file_hit_counts[f_idx].fetch_sub(1, Ordering::Relaxed);
                                        let abs_pause = start + pos as u64;
                                        if abs_pause < raw_end {
                                            paused_at = Some(abs_pause);
                                        }
                                        break;
                                    }
                                    let prev = global_hits.fetch_add(1, Ordering::Relaxed);
                                    if prev < effective_limit {
                                        if idx.is_jsonl {
                                            cells = format_row_cells(line_bytes, idx);
                                        } else if cells.len() < idx.headers.len() {
                                            cells.resize(idx.headers.len(), String::new());
                                        }
                                        let abs_byte = start + pos as u64;
                                        let row_num = if idx.fully_indexed {
                                            if !has_quotes {
                                                let base = *chunk_base_row.get_or_insert_with(|| {
                                                    resolve_row_number_with_handle(
                                                        idx,
                                                        Some(f),
                                                        start,
                                                        &mut cp_buf,
                                                    )
                                                });
                                                if pos > counted_to {
                                                    cum_newlines += count_newlines_swar(
                                                        &scan_slice[counted_to..pos],
                                                    );
                                                    counted_to = pos;
                                                }
                                                base + cum_newlines
                                            } else {
                                                resolve_row_number_with_handle(
                                                    idx,
                                                    Some(f),
                                                    abs_byte,
                                                    &mut cp_buf,
                                                )
                                            }
                                        } else {
                                            let rel_bytes = abs_byte.saturating_sub(idx.data_start_offset);
                                            let avg = (idx.file_size.saturating_sub(idx.data_start_offset)
                                                / idx.total_rows.max(1))
                                            .max(24);
                                            rel_bytes / avg
                                        };
                                        chunk_hits.push(BigSearchHit {
                                            file_idx: f_idx,
                                            row_number: row_num,
                                            byte_offset: abs_byte,
                                            cells,
                                        });
                                    } else {
                                        global_hits.fetch_sub(1, Ordering::Relaxed);
                                        file_hit_counts[f_idx].fetch_sub(1, Ordering::Relaxed);
                                        break;
                                    }
                                }
                            }
                            pos = (line_end + 1).min(scan_slice.len());
                        }
                    }

                    let consumed = if paused_at.is_some() {
                        pos as u64
                    } else {
                        effective_end as u64
                    };
                    bytes_scanned.fetch_add(consumed, Ordering::Relaxed);
                    SEARCH_BYTES_DONE.fetch_add(consumed, Ordering::Relaxed);

                    if let (Some(abs_p), Some(def)) = (paused_at, deferred) {
                        def.lock().unwrap().push((f_idx, abs_p, raw_end));
                    }

                    if !chunk_hits.is_empty() {
                        let add_cnt = chunk_hits.len() as u64;
                        {
                            let mut live = live_state().lock().unwrap();
                            if f_idx < live.per_file_hits.len() {
                                live.per_file_hits[f_idx] += add_cnt;
                            }
                            live.hits.extend(chunk_hits.iter().cloned());
                        }
                        all_hits.lock().unwrap().append(&mut chunk_hits);
                    }
                }
            });
        }
    });
}

/// Parallel multi-threaded search across one or multiple multi-GB files!
/// Searches all files concurrently in round-robin order with Block-Bloom pruning & live hit streaming.
/// `max_results == 0` searches without limit (Unlimited).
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
    SEARCH_BYTES_DONE.store(0, Ordering::Relaxed);
    SEARCH_BYTES_TOTAL.store(0, Ordering::Relaxed);

    if query.trim().is_empty() || paths.is_empty() {
        return Ok((Vec::new(), 0));
    }

    let effective_limit = if max_results == 0 { usize::MAX } else { max_results };
    let gen_id = SEARCH_GEN.fetch_add(1, Ordering::SeqCst) + 1;
    SEARCH_ACTIVE.store(true, Ordering::SeqCst);
    let _active_guard = SearchActiveGuard;

    {
        let mut live = live_state().lock().unwrap();
        live.gen_id = gen_id;
        live.bloom_used = false;
        live.blocks_skipped = 0;
        live.blocks_total = 0;
        live.per_file_hits = vec![0; paths.len()];
        live.hits.clear();
    }

    let opened = open_big_files_batch(paths, cache_dir);
    let mut indexes = Vec::with_capacity(paths.len());
    for (_, res) in opened {
        indexes.push(res?);
    }

    let branches_per_file: Vec<Vec<Vec<SearchAtom>>> = indexes
        .iter()
        .map(|idx| parse_big_query(query, &idx.headers, col_filter, regex_mode))
        .collect();

    if branches_per_file.iter().all(|b| b.is_empty()) {
        return Ok((Vec::new(), 0));
    }

    // Build chunk list per file (Bloom-pruned when .dblm exists & query allows, otherwise 8 MB chunks)
    let mut file_chunks: Vec<Vec<(u64, u64)>> = Vec::with_capacity(indexes.len());
    let mut bloom_used = false;
    let mut total_blocks_all = 0u64;
    let mut skipped_blocks_all = 0u64;
    let mut total_bytes_to_scan = 0u64;

    for (f_idx, idx) in indexes.iter().enumerate() {
        let branches = &branches_per_file[f_idx];
        if branches.is_empty() {
            file_chunks.push(Vec::new());
            continue;
        }

        let mut pruned_spans: Option<Vec<(u64, u64)>> = None;
        if !regex_mode && idx.has_bloom && !cache_dir.is_empty() {
            let mut branch_slots: Vec<Vec<u16>> = Vec::with_capacity(branches.len());
            for br in branches {
                let mut slots = Vec::new();
                for atom in br {
                    if let SearchAtom::Term {
                        negated: false,
                        norm,
                        ..
                    } = atom
                    {
                        slots.extend(bloom::extract_term_bloom_slots(norm, idx.delimiter));
                    }
                }
                slots.sort_unstable();
                slots.dedup();
                branch_slots.push(slots);
            }
            if let Some((cand_blocks, tot_blks)) = bloom::query_bloom_candidates(
                cache_dir,
                &idx.path,
                idx.file_size,
                idx.mtime_secs,
                &branch_slots,
            ) {
                bloom_used = true;
                total_blocks_all += tot_blks;
                skipped_blocks_all += tot_blks.saturating_sub(cand_blocks.len() as u64);
                pruned_spans = Some(merge_bloom_blocks_to_chunks(
                    &cand_blocks,
                    idx.data_start_offset,
                    idx.file_size,
                ));
            }
        }

        let spans = match pruned_spans {
            Some(s) => s,
            None => {
                let mut v = Vec::new();
                let mut off = idx.data_start_offset;
                while off < idx.file_size {
                    let end = (off + SEARCH_CHUNK_BYTES).min(idx.file_size);
                    v.push((off, end));
                    off = end;
                }
                v
            }
        };
        for &(s, e) in &spans {
            total_bytes_to_scan += e.saturating_sub(s);
        }
        file_chunks.push(spans);
    }

    SEARCH_BYTES_TOTAL.store(total_bytes_to_scan, Ordering::Relaxed);
    {
        let mut live = live_state().lock().unwrap();
        live.bloom_used = bloom_used;
        live.blocks_skipped = skipped_blocks_all;
        live.blocks_total = total_blocks_all;
    }

    // Round-robin interleave chunks across ALL files so every selected file runs simultaneously & fairly
    let max_c = file_chunks.iter().map(|v| v.len()).max().unwrap_or(0);
    let mut interleaved: Vec<(usize, u64, u64)> = Vec::new();
    for c in 0..max_c {
        for (f_idx, fchunks) in file_chunks.iter().enumerate() {
            if c < fchunks.len() {
                interleaved.push((f_idx, fchunks[c].0, fchunks[c].1));
            }
        }
    }

    let global_hits = AtomicUsize::new(0);
    let file_hit_counts: Vec<AtomicUsize> = (0..indexes.len()).map(|_| AtomicUsize::new(0)).collect();
    let bytes_scanned = AtomicU64::new(0);
    let all_hits: Mutex<Vec<BigSearchHit>> = Mutex::new(Vec::with_capacity(effective_limit.min(4096)));

    let soft_cap = if effective_limit == usize::MAX || indexes.len() <= 1 {
        effective_limit
    } else {
        (effective_limit / indexes.len()).max(1).min(effective_limit)
    };

    let deferred: Mutex<Vec<(usize, u64, u64)>> = Mutex::new(Vec::new());
    execute_chunk_list(
        &interleaved,
        &indexes,
        &branches_per_file,
        case_sensitive,
        whole_word,
        effective_limit,
        soft_cap,
        &global_hits,
        &file_hit_counts,
        &bytes_scanned,
        &all_hits,
        Some(&deferred),
    );

    // Round 2: if other files had fewer matches and we still haven't reached effective_limit, scan deferred slices
    let rem_chunks = deferred.into_inner().unwrap();
    if !rem_chunks.is_empty()
        && !CANCEL_SEARCH.load(Ordering::Relaxed)
        && global_hits.load(Ordering::Relaxed) < effective_limit
    {
        execute_chunk_list(
            &rem_chunks,
            &indexes,
            &branches_per_file,
            case_sensitive,
            whole_word,
            effective_limit,
            effective_limit,
            &global_hits,
            &file_hit_counts,
            &bytes_scanned,
            &all_hits,
            None,
        );
    }

    let mut hits = all_hits.into_inner().unwrap();
    hits.sort_by(|a, b| a.file_idx.cmp(&b.file_idx).then(a.byte_offset.cmp(&b.byte_offset)));
    if effective_limit < usize::MAX {
        hits.truncate(effective_limit);
    }

    Ok((hits, bytes_scanned.load(Ordering::Relaxed)))
}

#[cfg(test)]
mod tests {
    use super::*;

    static TEST_SEARCH_MUTEX: Mutex<()> = Mutex::new(());

    #[test]
    fn test_big_csv_open_index_read_and_search() {
        let _guard = TEST_SEARCH_MUTEX.lock().unwrap_or_else(|e| e.into_inner());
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
            &[p_str.clone()],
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

        // Build Block-Bloom accelerator (.dblm) and verify Bloom-accelerated search
        let b_idx = build_sparse_and_bloom(&p_str, &c_str).unwrap();
        assert!(b_idx.has_bloom);
        let (bhits, _) = search_big_files(
            &[p_str.clone()],
            &c_str,
            "افسانه جابریان",
            "",
            false,
            false,
            false,
            50,
        )
        .unwrap();
        assert_eq!(bhits.len(), 1);
        assert_eq!(bhits[0].row_number, 3456);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_multifile_fairness_unlimited_and_bloom_skip() {
        let _guard = TEST_SEARCH_MUTEX.lock().unwrap_or_else(|e| e.into_inner());
        let dir = std::env::temp_dir().join("docsift_bigdata_multi_test");
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();

        let mut paths = Vec::new();
        for f in 0..3 {
            let fp = dir.join(format!("db_{f}.csv"));
            let mut body = String::from("ID,NAME,CITY,PHONE\r\n");
            // Create > 1.2 MB per file (>= 3 Bloom blocks of 512 KB) so Bloom actually skips blocks!
            for r in 0..22000 {
                if r == 15000 + f {
                    body.push_str(&format!("{},نرگس رادمهر,کرمانشاه,0999777{:04}\r\n", r, f));
                } else if r % 10 == 0 {
                    body.push_str(&format!("{},مشترک هدف تست {},تهران,0912000{:04}\r\n", r, r, f));
                } else {
                    body.push_str(&format!("{},کاربر عادی شماره {} با متن اضافه برای حجم,اصفهان,09131112233\r\n", r, r));
                }
            }
            fs::write(&fp, body.as_bytes()).unwrap();
            paths.push(fp.to_string_lossy().into_owned());
        }
        let c_str = dir.to_string_lossy().into_owned();

        // Build Bloom on all 3 files
        for p in &paths {
            let idx = build_sparse_and_bloom(p, &c_str).unwrap();
            assert!(idx.has_bloom);
        }

        // Fair multi-file check: "مشترک هدف" hits 2,200 rows in EVERY file.
        // With max_results = 60 across 3 files, ALL 3 files must be represented!
        let (fair_hits, _) = search_big_files(&paths, &c_str, "مشترک هدف", "", false, false, false, 60).unwrap();
        assert_eq!(fair_hits.len(), 60);
        let c0 = fair_hits.iter().filter(|h| h.file_idx == 0).count();
        let c1 = fair_hits.iter().filter(|h| h.file_idx == 1).count();
        let c2 = fair_hits.iter().filter(|h| h.file_idx == 2).count();
        assert!(c0 > 0 && c1 > 0 && c2 > 0, "expected all 3 files represented: {c0}/{c1}/{c2}");

        // Unlimited check (max_results == 0): must find all 3 unique rows and skip non-matching blocks!
        let (unlim, _) = search_big_files(&paths, &c_str, "رادمهر 0999777", "", false, false, false, 0).unwrap();
        assert_eq!(unlim.len(), 3);
        let snap = poll_big_search(0);
        assert!(snap.bloom_used);
        assert!(snap.blocks_skipped > 0, "skipped={} total={}", snap.blocks_skipped, snap.blocks_total);
        assert_eq!(snap.per_file_hits, vec![1, 1, 1]);

        // Test Rust direct database editing:
        // 1) In-place same-length edit on shard 0 (row 15000: نرگس -> زهرا, identical UTF-8 byte length)
        // 1) In-place same-length edit on shard 0 (row 15000: نرگس -> زهرا, identical UTF-8 byte length)
        let edited_same = vec!["15000".to_string(), "زهرا رادمهر".to_string(), "کرمانشاه".to_string(), "09997770000".to_string()];
        let n_patched = apply_big_edits(&paths[0], &c_str, &[(15000, edited_same)]).unwrap();
        assert_eq!(n_patched, 1);
        let meta_after = open_big_file(&paths[0], &c_str).unwrap();
        assert_eq!(meta_after.total_rows, 22000);
        let rows_after = read_big_rows(&paths[0], 15000, 1).unwrap();
        assert_eq!(rows_after[0].1[1], "زهرا رادمهر");
        assert_eq!(rows_after[0].1[3], "09997770000");

        // 2) Length-changing streaming rewrite on shard 0
        let edited_grow = vec!["15000".to_string(), "سارا محمدی جدید طولانی تر".to_string(), "تهران, مرکز".to_string(), "09121234567".to_string()];
        let n_rewrote = apply_big_edits(&paths[0], &c_str, &[(15000, edited_grow)]).unwrap();
        assert_eq!(n_rewrote, 1);
        let _ = open_big_file(&paths[0], &c_str).unwrap();
        let rows_grown = read_big_rows(&paths[0], 15000, 2).unwrap();
        assert_eq!(rows_grown[0].1[1], "سارا محمدی جدید طولانی تر");
        assert_eq!(rows_grown[0].1[2], "تهران, مرکز");
        assert_eq!(rows_grown[1].0, 15001);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_v080_batch_open_build_all_and_swar_jump() {
        let _guard = TEST_SEARCH_MUTEX.lock().unwrap_or_else(|e| e.into_inner());
        let dir = std::env::temp_dir().join("docsift_v080_batch_test");
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();

        // Test exact SWAR newline counter including consecutive `\n` edge case!
        let nl_sample = b"a\n\nb\n12345678\n\n\nend";
        assert_eq!(count_newlines_swar(nl_sample), 6);
        assert_eq!(find_byte_swar(nl_sample, b'\n'), Some(1));
        assert_eq!(rfind_byte_swar(nl_sample, b'\n'), Some(15));

        let mut paths = Vec::new();
        for f in 0..2 {
            let fp = dir.join(format!("batch_{f}.csv"));
            let mut body = String::from("ID,NAME,PHONE,NOTE\n");
            for r in 0..12000 {
                if r == 5000 + f {
                    body.push_str(&format!("{r},کاوه نادری,091299988{f:02},special_target_{f}\n"));
                } else if r == 7000 && f == 1 {
                    // Arabic Yeh/Kaf variant + Persian digits edge case!
                    body.push_str("7000,علي كريمي,۰۹۱۲۸۸۸۷۷۶۶,persian_digit_edge\n");
                } else {
                    body.push_str(&format!("{r},کاربر عادی {r},09130000000,filler_text_here\n"));
                }
            }
            fs::write(&fp, body.as_bytes()).unwrap();
            paths.push(fp.to_string_lossy().into_owned());
        }
        let c_str = dir.to_string_lossy().into_owned();

        // 1) Parallel batch open BEFORE indexing
        let opened = open_big_files_batch(&paths, &c_str);
        assert_eq!(opened.len(), 2);
        for (_, r) in &opened {
            let idx = r.as_ref().unwrap();
            assert!(!idx.fully_indexed);
        }

        // 2) Cold SWAR Whole-Chunk Jump search (no Bloom yet!) including Persian digits & Yeh/Kaf normalization
        let (cold_persian, _) = search_big_files(&paths, &c_str, "کاوه نادری", "", false, false, false, 100).unwrap();
        assert_eq!(cold_persian.len(), 2);
        let (cold_yeh_kaf_digits, _) = search_big_files(&paths, &c_str, "علی کریمی 09128887766", "", false, false, false, 100).unwrap();
        assert_eq!(cold_yeh_kaf_digits.len(), 1);
        assert_eq!(cold_yeh_kaf_digits[0].file_idx, 1);

        // 3) Parallel build_all_indexes + exact DIDX02 row numbers via zero-IO chunk accumulation
        let built = build_all_indexes(&paths, &c_str, true).unwrap();
        assert_eq!(built.len(), 2);
        assert!(built.iter().all(|i| i.fully_indexed && i.has_bloom && i.total_rows == 12000));

        let (bloom_hits, _) = search_big_files(&paths, &c_str, "کاوه نادری", "", false, false, false, 100).unwrap();
        assert_eq!(bloom_hits.len(), 2);
        assert_eq!(bloom_hits[0].row_number, 5000);
        assert_eq!(bloom_hits[1].row_number, 5001);

        // 4) Reload cached DIDX02 checkpoints cleanly
        let reopened = open_big_files_batch(&paths, &c_str);
        assert!(reopened[0].1.as_ref().unwrap().has_bloom);
        assert_eq!(reopened[0].1.as_ref().unwrap().total_rows, 12000);

        let _ = fs::remove_dir_all(&dir);
    }
}
