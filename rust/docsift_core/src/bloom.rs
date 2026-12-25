use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crate::text::fold_presentation_and_ligature;

pub const BLOOM_BLOCK_BYTES: u64 = 128 * 1024;
pub const BLOOM_BITS: usize = 65_536;
pub const BLOOM_WORDS: usize = BLOOM_BITS / 64; // 1024 u64s = 8 KB per block
pub const BLOOM_SEG_BLOCKS: usize = 8192; // 8192 * 128 KB = 1 GB per segment (max 64 MB RAM)
const BLOOM_MAGIC: &[u8; 4] = b"DBLM";
const BLOOM_VERSION: u32 = 3; // v3: 128 KB blocks + single-probe 5-gram filter (low fill ratio, 99%+ block skip)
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

#[inline(always)]
fn hash_5gram(c0: u32, c1: u32, c2: u32, c3: u32, c4: u32) -> u16 {
    let seed = ((c0 as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15))
        ^ ((c1 as u64).wrapping_mul(0xBF58_476D_1CE4_E5B9))
        ^ ((c2 as u64).wrapping_mul(0x94D0_49BB_1331_11EB))
        ^ ((c3 as u64).wrapping_mul(0xD6E8_FEB8_6659_FD93))
        ^ (c4 as u64);
    (splitmix64(seed) >> 16) as u16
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

const fn build_u06xx_lut() -> [u16; 256] {
    let mut lut = [0u16; 256];
    let mut i = 0u32;
    while i < 256 {
        let cp = 0x0600 + i;
        let mapped = match cp {
            0x064A | 0x0649 | 0x0626 | 0x06D0 | 0x06CE | 0x06CD => 0x06CC, // ی
            0x0643 | 0x06AB | 0x06AA => 0x06A9, // ک
            0x0629 | 0x06C0 | 0x06C1 | 0x06BE | 0x06D5 => 0x0647, // ه
            0x0622 | 0x0623 | 0x0625 | 0x0671 | 0x0672 | 0x0673 => 0x0627, // ا
            0x0624 => 0x0648, // و
            0x0640 | 0x0670 => 0,
            0x064B..=0x065F | 0x0610..=0x061A | 0x06D6..=0x06ED => 0,
            0x06F0..=0x06F9 => ('0' as u32) + (cp - 0x06F0),
            0x0660..=0x0669 => ('0' as u32) + (cp - 0x0660),
            _ => cp,
        };
        lut[i as usize] = mapped as u16;
        i += 1;
    }
    lut
}

static PERSIAN_U06XX_LUT: [u16; 256] = build_u06xx_lut();

/// Zero-allocation hash of one 128 KB block slice directly into caller's `[u64; BLOOM_WORDS]` buffer.
pub fn hash_block_into(data: &[u8], delim: u8, is_win1256: bool, bs: &mut [u64; BLOOM_WORDS]) {
    let mut w0: u32 = 0;
    let mut w1: u32 = 0;
    let mut w2: u32 = 0;
    let mut w3: u32 = 0;
    let mut tlen: u8 = 0;

    #[inline(always)]
    fn push_code(
        code: u32,
        w0: &mut u32,
        w1: &mut u32,
        w2: &mut u32,
        w3: &mut u32,
        tlen: &mut u8,
        bs: &mut [u64; BLOOM_WORDS],
    ) {
        if code == 0 {
            return;
        }
        if code == 0x20 {
            *tlen = 0;
            return;
        }
        match *tlen {
            0 => { *w0 = code; *tlen = 1; }
            1 => { *w1 = code; *tlen = 2; }
            2 => { *w2 = code; *tlen = 3; }
            3 => { *w3 = code; *tlen = 4; }
            _ => {
                let h1 = hash_5gram(*w0, *w1, *w2, *w3, code);
                set_bit(bs, h1);
                *w0 = *w1;
                *w1 = *w2;
                *w2 = *w3;
                *w3 = code;
            }
        }
    }

    if is_win1256 {
        for &b in data {
            let ch = if b < 0x80 {
                b as char
            } else {
                WIN1256_80_FF[(b - 0x80) as usize]
            };
            push_code(canonical_char_code(ch, delim), &mut w0, &mut w1, &mut w2, &mut w3, &mut tlen, bs);
        }
        return;
    }

    let mut i = 0usize;
    let n = data.len();
    while i < n {
        let b0 = data[i];
        if b0 < 0x80 {
            if delim != 0 && (b0 == delim || b0 == b'"') {
                tlen = 0;
            } else if b0 <= b' ' {
                if b0 == b' ' || b0 == b'\t' || b0 == b'\n' || b0 == b'\r' {
                    tlen = 0;
                }
            } else {
                let lc = if b0.is_ascii_uppercase() { b0 + 32 } else { b0 };
                push_code(lc as u32, &mut w0, &mut w1, &mut w2, &mut w3, &mut tlen, bs);
            }
            i += 1;
        } else if (0xD8..=0xDB).contains(&b0) && i + 1 < n && (data[i + 1] & 0xC0) == 0x80 {
            // Single-cycle L1 LUT lookup for all Persian/Arabic U+0600..U+06FF!
            let idx = (((b0 & 0x03) as usize) << 6) | ((data[i + 1] & 0x3F) as usize);
            let mapped = PERSIAN_U06XX_LUT[idx] as u32;
            push_code(mapped, &mut w0, &mut w1, &mut w2, &mut w3, &mut tlen, bs);
            i += 2;
        } else if b0 < 0xE0 && i + 1 < n && (data[i + 1] & 0xC0) == 0x80 {
            let cp = (((b0 & 0x1F) as u32) << 6) | ((data[i + 1] & 0x3F) as u32);
            if let Some(ch) = char::from_u32(cp) {
                push_code(canonical_char_code(ch, delim), &mut w0, &mut w1, &mut w2, &mut w3, &mut tlen, bs);
            }
            i += 2;
        } else if b0 < 0xF0 && i + 2 < n && (data[i + 1] & 0xC0) == 0x80 && (data[i + 2] & 0xC0) == 0x80 {
            let cp = (((b0 & 0x0F) as u32) << 12)
                | (((data[i + 1] & 0x3F) as u32) << 6)
                | ((data[i + 2] & 0x3F) as u32);
            if let Some(ch) = char::from_u32(cp) {
                push_code(canonical_char_code(ch, delim), &mut w0, &mut w1, &mut w2, &mut w3, &mut tlen, bs);
            }
            i += 3;
        } else if i + 3 < n && (data[i + 1] & 0xC0) == 0x80 && (data[i + 2] & 0xC0) == 0x80 && (data[i + 3] & 0xC0) == 0x80 {
            let cp = (((b0 & 0x07) as u32) << 18)
                | (((data[i + 1] & 0x3F) as u32) << 12)
                | (((data[i + 2] & 0x3F) as u32) << 6)
                | ((data[i + 3] & 0x3F) as u32);
            if let Some(ch) = char::from_u32(cp) {
                push_code(canonical_char_code(ch, delim), &mut w0, &mut w1, &mut w2, &mut w3, &mut tlen, bs);
            }
            i += 4;
        } else {
            let ch = WIN1256_80_FF[(b0 - 0x80) as usize];
            push_code(canonical_char_code(ch, delim), &mut w0, &mut w1, &mut w2, &mut w3, &mut tlen, bs);
            i += 1;
        }
    }
}

/// Compute the 65,536-bit 5-gram Bloom filter for one 128 KB block slice.
#[allow(dead_code)]
pub fn hash_block_bytes(data: &[u8], delim: u8, is_win1256: bool) -> BlockBitset {
    let mut bs = empty_bitset();
    hash_block_into(data, delim, is_win1256, &mut bs);
    bs
}

/// Hash already-decoded UTF-8 text into a Block-Bloom bitset (for encoded DBs).
#[inline]
pub fn hash_decoded_str_into(text: &str, delim: u8, bs: &mut [u64; BLOOM_WORDS]) {
    hash_block_into(text.as_bytes(), delim, false, bs);
}

/// Transpose up to `BLOOM_SEG_BLOCKS` flat bitsets (`n_blocks * BLOOM_WORDS` u64s) and write cleanly.
pub fn write_transposed_flat_segment(
    f: &mut File,
    flat_words: &[u64],
    n_blocks: usize,
    seg_buf: &mut Vec<u8>,
) -> Result<(), String> {
    if n_blocks == 0 {
        return Ok(());
    }
    let row_stride = (n_blocks + 7) / 8;
    let needed = BLOOM_BITS * row_stride;
    seg_buf.resize(needed, 0);
    seg_buf[..needed].fill(0);

    for blk_local in 0..n_blocks {
        let base_w = blk_local * BLOOM_WORDS;
        let byte_pos = blk_local >> 3;
        let bit_mask = 1u8 << (blk_local & 7);
        for word_idx in 0..BLOOM_WORDS {
            let mut w = flat_words[base_w + word_idx];
            while w != 0 {
                let tz = w.trailing_zeros() as usize;
                w &= w - 1;
                let slot = (word_idx << 6) | tz;
                seg_buf[slot * row_stride + byte_pos] |= bit_mask;
            }
        }
    }

    f.write_all(&seg_buf[..needed])
        .map_err(|e| format!("bloom segment write failed: {e}"))
}

/// Transpose up to `BLOOM_SEG_BLOCKS` block bitsets into bit-sliced layout and append to file.
pub fn write_transposed_segment(f: &mut File, blocks: &[BlockBitset]) -> Result<(), String> {
    if blocks.is_empty() {
        return Ok(());
    }
    let mut flat = vec![0u64; blocks.len() * BLOOM_WORDS];
    for (i, b) in blocks.iter().enumerate() {
        flat[i * BLOOM_WORDS..(i + 1) * BLOOM_WORDS].copy_from_slice(&b[..]);
    }
    let mut scratch = Vec::new();
    write_transposed_flat_segment(f, &flat, blocks.len(), &mut scratch)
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
                out.push(hash_5gram(win[0], win[1], win[2], win[3], win[4]));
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
