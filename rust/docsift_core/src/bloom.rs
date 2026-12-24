use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crate::text::fold_presentation_and_ligature;

pub const BLOOM_BLOCK_BYTES: u64 = 512 * 1024;
pub const BLOOM_BITS: usize = 65_536;
pub const BLOOM_WORDS: usize = BLOOM_BITS / 64; // 1024 u64s = 8 KB per block
pub const BLOOM_SEG_BLOCKS: usize = 4096; // 4096 * 512 KB = 2 GB per segment
const BLOOM_MAGIC: &[u8; 4] = b"DBLM";
const BLOOM_VERSION: u32 = 2; // v2: 5-gram token filter (eliminates 3-digit/syllable saturation on massive DBs)
const BLOOM_HEADER_LEN: u64 = 40;

pub type BlockBitset = Box<[u64; BLOOM_WORDS]>;

#[inline]
pub fn empty_bitset() -> BlockBitset {
    vec![0u64; BLOOM_WORDS].into_boxed_slice().try_into().unwrap()
}

pub fn bloom_file_path(cache_dir: &str, path: &str, size: u64, mtime: u64) -> PathBuf {
    let key = crate::text::content_hash_hex(format!("{path}|{size}|{mtime}").as_bytes());
    Path::new(cache_dir).join(format!("{key}.dblm"))
}

pub fn has_valid_bloom(cache_dir: &str, path: &str, size: u64, mtime: u64) -> bool {
    if cache_dir.is_empty() {
        return false;
    }
    let bp = bloom_file_path(cache_dir, path, size, mtime);
    let Ok(mut f) = File::open(&bp) else {
        return false;
    };
    read_bloom_header(&mut f, size, mtime).is_some()
}

#[derive(Debug, Clone, Copy)]
#[allow(dead_code)]
pub struct BloomHeader {
    pub file_size: u64,
    pub mtime_secs: u64,
    pub block_bytes: u64,
    pub num_blocks: u64,
    pub seg_blocks: u32,
}

pub fn read_bloom_header(f: &mut File, expected_size: u64, expected_mtime: u64) -> Option<BloomHeader> {
    let mut hdr = [0u8; 40];
    if f.read_exact(&mut hdr).is_err() {
        return None;
    }
    if &hdr[0..4] != BLOOM_MAGIC {
        return None;
    }
    let ver = u32::from_le_bytes(hdr[4..8].try_into().ok()?);
    if ver != BLOOM_VERSION {
        return None;
    }
    let file_size = u64::from_le_bytes(hdr[8..16].try_into().ok()?);
    let mtime_secs = u64::from_le_bytes(hdr[16..24].try_into().ok()?);
    if file_size != expected_size || mtime_secs != expected_mtime {
        return None;
    }
    let block_bytes = u64::from_le_bytes(hdr[24..32].try_into().ok()?);
    let num_blocks = u64::from_le_bytes(hdr[32..40].try_into().ok()?);
    // Keep 40-byte header with BLOOM_SEG_BLOCKS constant
    if block_bytes != BLOOM_BLOCK_BYTES || num_blocks == 0 {
        return None;
    }
    Some(BloomHeader {
        file_size,
        mtime_secs,
        block_bytes,
        num_blocks,
        seg_blocks: BLOOM_SEG_BLOCKS as u32,
    })
}

pub fn write_bloom_header(f: &mut File, file_size: u64, mtime_secs: u64, num_blocks: u64) -> Result<(), String> {
    let mut hdr = [0u8; 40];
    hdr[0..4].copy_from_slice(BLOOM_MAGIC);
    hdr[4..8].copy_from_slice(&BLOOM_VERSION.to_le_bytes());
    hdr[8..16].copy_from_slice(&file_size.to_le_bytes());
    hdr[16..24].copy_from_slice(&mtime_secs.to_le_bytes());
    hdr[24..32].copy_from_slice(&BLOOM_BLOCK_BYTES.to_le_bytes());
    hdr[32..40].copy_from_slice(&num_blocks.to_le_bytes());
    f.write_all(&hdr).map_err(|e| format!("bloom header write failed: {e}"))
}

#[inline]
fn splitmix64(mut x: u64) -> u64 {
    x = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    x ^ (x >> 31)
}

#[inline]
fn hash_5gram(c0: u32, c1: u32, c2: u32, c3: u32, c4: u32) -> (u16, u16) {
    let seed = ((c0 as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15))
        ^ ((c1 as u64).wrapping_mul(0xBF58_476D_1CE4_E5B9))
        ^ ((c2 as u64).wrapping_mul(0x94D0_49BB_1331_11EB))
        ^ ((c3 as u64).wrapping_mul(0xD6E8_FEB8_6659_FD93))
        ^ (c4 as u64);
    let h1 = splitmix64(seed);
    let h2 = splitmix64(h1 ^ 0x517C_C1B7_2722_0A95);
    ((h1 as u16), (h2 as u16))
}

#[inline]
fn set_bit(bs: &mut [u64; BLOOM_WORDS], bit: u16) {
    let idx = (bit as usize) >> 6;
    let off = (bit as usize) & 63;
    bs[idx] |= 1u64 << off;
}

/// Map a character into its canonical Bloom token character, or:
/// - `0`: strip completely (diacritic / tatweel / BOM)
/// - `0x20`: token break (whitespace / CSV delimiter / quote)
#[inline]
fn canonical_char_code(ch: char, delim: u8) -> u32 {
    if ch.is_ascii() {
        let b = ch as u8;
        if b == 0 || b == b'\r' || b == b'\n' {
            return 0x20;
        }
        if delim != 0 && (b == delim || b == b'"') {
            return 0x20;
        }
        if b == b' ' || b == b'\t' || b == 0x0B || b == 0x0C {
            return 0x20;
        }
        return (b.to_ascii_lowercase()) as u32;
    }

    match ch {
        // Common Persian/Arabic unification (ultra-fast branchless table match)
        '\u{064A}' | '\u{0649}' | '\u{0626}' | '\u{06D0}' | '\u{06CE}' | '\u{06CD}' => 'ی' as u32,
        '\u{0643}' | '\u{06AB}' | '\u{06AA}' => 'ک' as u32,
        '\u{0629}' | '\u{06C0}' | '\u{06C1}' | '\u{06BE}' | '\u{06D5}' => 'ه' as u32,
        '\u{0622}' | '\u{0623}' | '\u{0625}' | '\u{0671}' | '\u{0672}' | '\u{0673}' => 'ا' as u32,
        '\u{0624}' => 'و' as u32,
        // Strip diacritics / tatweel / directional marks
        '\u{0640}' | '\u{200D}' | '\u{200E}' | '\u{200F}' | '\u{FEFF}' | '\u{00AD}' => 0,
        '\u{064B}'..='\u{065F}' | '\u{0670}' | '\u{0610}'..='\u{061A}' | '\u{06D6}'..='\u{06ED}' => 0,
        // ZWNJ and Unicode whitespace act as token breaks
        '\u{200C}' | '\u{00A0}' | '\u{2000}'..='\u{200B}' | '\u{202F}' | '\u{205F}' | '\u{3000}' => 0x20,
        // Digits
        '\u{06F0}'..='\u{06F9}' => ('0' as u32) + (ch as u32 - 0x06F0),
        '\u{0660}'..='\u{0669}' => ('0' as u32) + (ch as u32 - 0x0660),
        // Standard lowercase Persian/Arabic consonants unchanged
        '\u{0621}'..='\u{06CC}' => ch as u32,
        _ => {
            if (ch as u32) >= 0xFB00 {
                let mut tmp = String::with_capacity(4);
                fold_presentation_and_ligature(ch, &mut tmp);
                // If it expanded (rare ligatures), pick first or treat lowercase ASCII
                tmp.chars().next().map(|c| {
                    if c == ' ' { 0x20 } else { c.to_ascii_lowercase() as u32 }
                }).unwrap_or(0)
            } else {
                let lc = ch.to_lowercase().next().unwrap_or(ch);
                lc as u32
            }
        }
    }
}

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

/// Compute the 65,536-bit 5-gram Bloom filter for one 512 KB block slice in a single fast pass.
pub fn hash_block_bytes(data: &[u8], delim: u8, is_win1256: bool) -> BlockBitset {
    let mut bs = empty_bitset();
    let mut w0: u32 = 0;
    let mut w1: u32 = 0;
    let mut w2: u32 = 0;
    let mut w3: u32 = 0;
    let mut tlen: u8 = 0;

    let mut feed_code = |code: u32| {
        if code == 0 {
            return;
        }
        if code == 0x20 {
            tlen = 0;
            return;
        }
        match tlen {
            0 => { w0 = code; tlen = 1; }
            1 => { w1 = code; tlen = 2; }
            2 => { w2 = code; tlen = 3; }
            3 => { w3 = code; tlen = 4; }
            _ => {
                let (h1, h2) = hash_5gram(w0, w1, w2, w3, code);
                set_bit(&mut bs, h1);
                set_bit(&mut bs, h2);
                w0 = w1;
                w1 = w2;
                w2 = w3;
                w3 = code;
            }
        }
    };

    if is_win1256 {
        for &b in data {
            let ch = if b < 0x80 {
                b as char
            } else {
                WIN1256_80_FF[(b - 0x80) as usize]
            };
            feed_code(canonical_char_code(ch, delim));
        }
        return bs;
    }

    // Fast UTF-8 byte loop avoiding allocations
    let mut i = 0usize;
    let n = data.len();
    while i < n {
        let b0 = data[i];
        if b0 < 0x80 {
            if delim != 0 && (b0 == delim || b0 == b'"') {
                feed_code(0x20);
            } else if b0 <= b' ' {
                if b0 == b' ' || b0 == b'\t' || b0 == b'\n' || b0 == b'\r' {
                    feed_code(0x20);
                }
            } else {
                let lc = if b0.is_ascii_uppercase() { b0 + 32 } else { b0 };
                feed_code(lc as u32);
            }
            i += 1;
        } else if b0 < 0xE0 && i + 1 < n && (data[i + 1] & 0xC0) == 0x80 {
            let cp = (((b0 & 0x1F) as u32) << 6) | ((data[i + 1] & 0x3F) as u32);
            if let Some(ch) = char::from_u32(cp) {
                feed_code(canonical_char_code(ch, delim));
            }
            i += 2;
        } else if b0 < 0xF0 && i + 2 < n && (data[i + 1] & 0xC0) == 0x80 && (data[i + 2] & 0xC0) == 0x80 {
            let cp = (((b0 & 0x0F) as u32) << 12)
                | (((data[i + 1] & 0x3F) as u32) << 6)
                | ((data[i + 2] & 0x3F) as u32);
            if let Some(ch) = char::from_u32(cp) {
                feed_code(canonical_char_code(ch, delim));
            }
            i += 3;
        } else if i + 3 < n && (data[i + 1] & 0xC0) == 0x80 && (data[i + 2] & 0xC0) == 0x80 && (data[i + 3] & 0xC0) == 0x80 {
            let cp = (((b0 & 0x07) as u32) << 18)
                | (((data[i + 1] & 0x3F) as u32) << 12)
                | (((data[i + 2] & 0x3F) as u32) << 6)
                | ((data[i + 3] & 0x3F) as u32);
            if let Some(ch) = char::from_u32(cp) {
                feed_code(canonical_char_code(ch, delim));
            }
            i += 4;
        } else {
            // Invalid UTF-8 byte -> fallback win1256 char
            let ch = WIN1256_80_FF[(b0 - 0x80) as usize];
            feed_code(canonical_char_code(ch, delim));
            i += 1;
        }
    }

    bs
}

/// Transpose up to `BLOOM_SEG_BLOCKS` block bitsets into bit-sliced layout and append to file.
pub fn write_transposed_segment(f: &mut File, blocks: &[BlockBitset]) -> Result<(), String> {
    if blocks.is_empty() {
        return Ok(());
    }
    let n_b = blocks.len();
    let row_stride = (n_b + 7) / 8;
    let mut seg_buf = vec![0u8; BLOOM_BITS * row_stride];

    for (blk_local, bs) in blocks.iter().enumerate() {
        let byte_pos = blk_local >> 3;
        let bit_mask = 1u8 << (blk_local & 7);
        for (word_idx, &word) in bs.iter().enumerate() {
            let mut w = word;
            while w != 0 {
                let tz = w.trailing_zeros() as usize;
                w &= w - 1;
                let slot = (word_idx << 6) | tz;
                seg_buf[slot * row_stride + byte_pos] |= bit_mask;
            }
        }
    }

    f.write_all(&seg_buf)
        .map_err(|e| format!("bloom segment write failed: {e}"))
}

/// Extract sorted, deduped Bloom bit-slot probes from a normalized query term string.
/// Returns empty vec if term has no >= 3 char token segment (meaning Bloom cannot safely prune it alone).
pub fn extract_term_bloom_slots(norm_term: &str, delim: u8) -> Vec<u16> {
    if delim != 0 && norm_term.as_bytes().contains(&delim) {
        // Contains literal delimiter: token splits might cross delim
        return Vec::new();
    }
    let mut slots = Vec::new();
    let mut token_codes: Vec<u32> = Vec::with_capacity(32);

    let flush_token = |codes: &mut Vec<u32>, out: &mut Vec<u16>| {
        if codes.len() >= 5 {
            for win in codes.windows(5) {
                let (h1, h2) = hash_5gram(win[0], win[1], win[2], win[3], win[4]);
                out.push(h1);
                out.push(h2);
            }
        }
        codes.clear();
    };

    for ch in norm_term.chars() {
        let code = canonical_char_code(ch, delim);
        if code == 0 {
            continue;
        }
        if code == 0x20 {
            flush_token(&mut token_codes, &mut slots);
        } else {
            token_codes.push(code);
        }
    }
    flush_token(&mut token_codes, &mut slots);

    slots.sort_unstable();
    slots.dedup();
    slots
}

/// Query a `.dblm` file for candidate block IDs given per-OR-branch probe slot lists.
/// Returns `Some((candidate_blocks, total_blocks))` when Bloom pruning can run safely,
/// or `None` if `.dblm` is absent/stale or any OR-branch lacks trigram constraints.
pub fn query_bloom_candidates(
    cache_dir: &str,
    path: &str,
    file_size: u64,
    mtime_secs: u64,
    branch_slots: &[Vec<u16>],
) -> Option<(Vec<u64>, u64)> {
    if cache_dir.is_empty() || branch_slots.is_empty() {
        return None;
    }
    // Every OR branch must have at least 2 slot probes; otherwise that branch matches any block
    if branch_slots.iter().any(|s| s.is_empty()) {
        return None;
    }

    let bp = bloom_file_path(cache_dir, path, file_size, mtime_secs);
    let mut f = File::open(&bp).ok()?;
    let hdr = read_bloom_header(&mut f, file_size, mtime_secs)?;
    let num_blocks = hdr.num_blocks;
    let seg_blocks = hdr.seg_blocks as u64;

    let mut candidates = Vec::new();
    let mut seg_base = BLOOM_HEADER_LEN;
    let mut blk_offset = 0u64;
    let mut tmp = Vec::with_capacity((seg_blocks as usize + 7) / 8);

    while blk_offset < num_blocks {
        let cnt = (num_blocks - blk_offset).min(seg_blocks) as usize;
        let row_stride = (cnt + 7) / 8;
        tmp.resize(row_stride, 0);

        let mut seg_union = vec![0u8; row_stride];
        let mut br_mask = vec![0u8; row_stride];

        for slots in branch_slots {
            br_mask.fill(0xFF);
            // Mask off unused tail bits in last byte
            let rem = cnt & 7;
            if rem != 0 {
                br_mask[row_stride - 1] = (1u8 << rem) - 1;
            }
            for &slot in slots {
                let off = seg_base + (slot as u64) * (row_stride as u64);
                if f.seek(SeekFrom::Start(off)).is_err() || f.read_exact(&mut tmp).is_err() {
                    return None;
                }
                let mut any = false;
                for i in 0..row_stride {
                    br_mask[i] &= tmp[i];
                    if br_mask[i] != 0 {
                        any = true;
                    }
                }
                if !any {
                    break;
                }
            }
            for i in 0..row_stride {
                seg_union[i] |= br_mask[i];
            }
        }

        for (byte_idx, &byte_val) in seg_union.iter().enumerate() {
            let mut b = byte_val;
            while b != 0 {
                let tz = b.trailing_zeros() as usize;
                b &= b - 1;
                let local_blk = (byte_idx << 3) | tz;
                if local_blk < cnt {
                    candidates.push(blk_offset + local_blk as u64);
                }
            }
        }

        seg_base += (BLOOM_BITS as u64) * (row_stride as u64);
        blk_offset += cnt as u64;
    }

    Some((candidates, num_blocks))
}

pub fn bloom_atomic_save_temp_path(cache_dir: &str, path: &str, size: u64, mtime: u64) -> (PathBuf, PathBuf) {
    let final_p = bloom_file_path(cache_dir, path, size, mtime);
    let tmp_p = final_p.with_extension("dblm.tmp");
    if let Some(parent) = final_p.parent() {
        let _ = fs::create_dir_all(parent);
    }
    (tmp_p, final_p)
}
