//! Zero-dependency native Rust Microsoft SQL Server (`.mdf`) 8 KB Page & FixedVar Record Engine.
//! Decodes Boot page (9), Allocation Units, Rowsets, Sysschobjs, Syscolpars, Sysrscols,
//! IAM extent bitmaps, and Data Pages directly without SQL Server installed.

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::UNIX_EPOCH;

use crate::bigdata::{
    decode_bytes_smart_pub, decode_encoded_text_smart, parse_big_query_pub,
    publish_live_search_chunk, BigFileIndex, BigSearchHit, SearchAtom, CANCEL_INDEX,
    CANCEL_SEARCH, IDX_BYTES_DONE, IDX_BYTES_TOTAL, IDX_ROWS_DONE, SEARCH_BYTES_DONE,
    SEARCH_BYTES_TOTAL,
};
use crate::text::normalize_text;

const PAGE_SIZE: usize = 8192;
const PAGE_HDR_SIZE: usize = 96;
const IAM_BITMAP_OFF: usize = 194;
const IAM_BITMAP_LEN: usize = 7988;

#[derive(Debug, Clone)]
pub struct MdfColumn {
    pub name: String,
    pub xtype: u8,
    pub fixed_offset: i32,
    pub var_idx: i32,
    pub nullbit: u16,
    pub bitpos: u8,
    pub prec: u8,
    pub scale: u8,
}

#[derive(Debug, Clone)]
pub struct MdfTable {
    pub virtual_path: String,
    pub mdf_path: String,
    pub table_name: String,
    pub obj_id: i32,
    pub columns: Vec<MdfColumn>,
    pub headers: Vec<String>,
    pub data_pages: Vec<u32>,
    pub page_row_prefix: Vec<u64>,
    pub total_rows: u64,
    pub exact_rows_counted: bool,
    pub has_varchar_or_text: bool,
    pub has_nvarchar: bool,
    pub mdf_size: u64,
    pub mdf_mtime: u64,
}

static MDF_TABLES: OnceLock<Mutex<HashMap<String, Arc<MdfTable>>>> = OnceLock::new();

fn mdf_store() -> &'static Mutex<HashMap<String, Arc<MdfTable>>> {
    MDF_TABLES.get_or_init(|| Mutex::new(HashMap::new()))
}

#[inline]
pub fn split_mdf_virtual(path_str: &str) -> Option<(&str, &str)> {
    let pos = path_str.rfind("::")?;
    let mdf_part = &path_str[..pos];
    let tbl_part = &path_str[pos + 2..];
    if mdf_part.to_ascii_lowercase().ends_with(".mdf") && !tbl_part.is_empty() {
        Some((mdf_part, tbl_part))
    } else {
        None
    }
}

#[inline]
pub fn is_mdf_virtual(path_str: &str) -> bool {
    split_mdf_virtual(path_str).is_some()
}

#[inline]
fn rd_u16(b: &[u8], off: usize) -> u16 {
    if off + 2 > b.len() {
        return 0;
    }
    u16::from_le_bytes([b[off], b[off + 1]])
}

#[inline]
fn rd_i16(b: &[u8], off: usize) -> i16 {
    if off + 2 > b.len() {
        return 0;
    }
    i16::from_le_bytes([b[off], b[off + 1]])
}

#[inline]
fn rd_i32(b: &[u8], off: usize) -> i32 {
    if off + 4 > b.len() {
        return 0;
    }
    i32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

#[inline]
fn rd_u32(b: &[u8], off: usize) -> u32 {
    if off + 4 > b.len() {
        return 0;
    }
    u32::from_le_bytes([b[off], b[off + 1], b[off + 2], b[off + 3]])
}

#[inline]
fn rd_u64(b: &[u8], off: usize) -> u64 {
    if off + 8 > b.len() {
        return 0;
    }
    u64::from_le_bytes(b[off..off + 8].try_into().unwrap())
}

#[inline]
fn decode_utf16_le(raw: &[u8]) -> String {
    let pairs = raw.len() / 2;
    let mut s = String::with_capacity(pairs);
    let iter = raw[..pairs * 2]
        .chunks_exact(2)
        .map(|c| u16::from_le_bytes([c[0], c[1]]));
    for ch_res in std::char::decode_utf16(iter) {
        s.push(ch_res.unwrap_or('\u{FFFD}'));
    }
    decode_encoded_text_smart(&s).into_owned()
}

struct ParsedRecord<'a> {
    fixed: &'a [u8],
    null_bm: &'a [u8],
    vars: Vec<(&'a [u8], bool)>, // (slice, is_complex)
}

fn parse_fixedvar_record<'a>(page: &'a [u8], off: usize) -> Option<ParsedRecord<'a>> {
    if off < PAGE_HDR_SIZE || off + 4 > PAGE_SIZE {
        return None;
    }
    let sa = page[off];
    let rtype = (sa >> 1) & 0x07;
    // Only live Primary (0) and Forwarded (1) records
    if rtype != 0 && rtype != 1 {
        return None;
    }
    let fixed_end = rd_u16(page, off + 2) as usize;
    if fixed_end < 4 || off + fixed_end > PAGE_SIZE {
        return None;
    }
    let fixed = &page[off + 4..off + fixed_end];
    let mut pos = off + fixed_end;
    let mut null_bm: &[u8] = &[];
    let mut vars: Vec<(&'a [u8], bool)> = Vec::new();

    if (sa & 0x10) != 0 && pos + 2 <= PAGE_SIZE {
        let ncols = rd_u16(page, pos) as usize;
        pos += 2;
        let nb_len = (ncols + 7) / 8;
        if pos + nb_len > PAGE_SIZE {
            return None;
        }
        null_bm = &page[pos..pos + nb_len];
        pos += nb_len;

        if (sa & 0x20) != 0 && pos + 2 <= PAGE_SIZE {
            let nvar = rd_u16(page, pos) as usize;
            pos += 2;
            if nvar <= 2048 && pos + 2 * nvar <= PAGE_SIZE {
                let mut prev = (pos + 2 * nvar) - off;
                vars.reserve(nvar);
                for k in 0..nvar {
                    let raw_end = rd_u16(page, pos + 2 * k);
                    let is_complex = (raw_end & 0x8000) != 0;
                    let end_clean = (raw_end & 0x7FFF) as usize;
                    if end_clean >= prev && off + end_clean <= PAGE_SIZE {
                        vars.push((&page[off + prev..off + end_clean], is_complex));
                        prev = end_clean;
                    } else {
                        vars.push((&[], is_complex));
                    }
                }
            }
        }
    }
    Some(ParsedRecord { fixed, null_bm, vars })
}

#[inline]
fn read_page(f: &mut File, pno: u32, buf: &mut [u8; PAGE_SIZE]) -> bool {
    let off = (pno as u64) * (PAGE_SIZE as u64);
    f.seek(SeekFrom::Start(off)).is_ok() && f.read_exact(buf).is_ok()
}

fn read_iam_pages(f: &mut File, iam_pno: u32, max_pages: u32) -> Vec<u32> {
    let mut pages = Vec::new();
    let mut seen = Vec::new();
    let mut pno = iam_pno;
    let mut buf = [0u8; PAGE_SIZE];

    while pno > 0 && pno < max_pages && !seen.contains(&pno) {
        seen.push(pno);
        if !read_page(f, pno, &mut buf) || buf[1] != 10 {
            break;
        }
        let nxt = rd_u32(&buf, 16);
        let nxt_f = rd_u16(&buf, 20);
        let start_pg = rd_u32(&buf, 136);

        // 8 single-page slots for mixed extents
        for k in 0..8 {
            let sp = rd_u32(&buf, 142 + k * 6);
            let sf = rd_u16(&buf, 146 + k * 6);
            if sp > 0 && sp < max_pages && sf == 1 {
                pages.push(sp);
            }
        }

        // Extent bitmap (1 bit = 8 consecutive pages)
        let bm_end = (IAM_BITMAP_OFF + IAM_BITMAP_LEN).min(PAGE_SIZE - 2);
        for (bi, &byte) in buf[IAM_BITMAP_OFF..bm_end].iter().enumerate() {
            if byte == 0 {
                continue;
            }
            for bit in 0..8u32 {
                if (byte & (1 << bit)) != 0 {
                    let base_pg = start_pg.saturating_add((bi as u32 * 8 + bit) * 8);
                    if base_pg < max_pages {
                        for off in 0..8u32 {
                            let p = base_pg + off;
                            if p > 0 && p < max_pages {
                                pages.push(p);
                            }
                        }
                    }
                }
            }
        }
        pno = if nxt_f == 1 { nxt } else { 0 };
    }
    pages
}

fn catalog_cache_path(cache_dir: &str, mdf_path: &str, size: u64, mtime: u64) -> PathBuf {
    let key = crate::text::content_hash_hex(format!("{mdf_path}|{size}|{mtime}|mdfcat_v1").as_bytes());
    Path::new(cache_dir).join(format!("{key}.mdfcat"))
}

fn load_mdf_catalog_cache(
    cache_path: &Path,
    mdf_path: &str,
    size: u64,
    mtime: u64,
) -> Option<Vec<Arc<MdfTable>>> {
    let raw = fs::read(cache_path).ok()?;
    if raw.len() < 28 || &raw[..6] != b"MDFC01" {
        return None;
    }
    let mut off = 6usize;
    let rd8 = |b: &[u8], o: &mut usize| -> Option<u64> {
        if *o + 8 > b.len() { return None; }
        let v = u64::from_le_bytes(b[*o..*o + 8].try_into().ok()?);
        *o += 8;
        Some(v)
    };
    let rd4 = |b: &[u8], o: &mut usize| -> Option<u32> {
        if *o + 4 > b.len() { return None; }
        let v = u32::from_le_bytes(b[*o..*o + 4].try_into().ok()?);
        *o += 4;
        Some(v)
    };
    let rd2 = |b: &[u8], o: &mut usize| -> Option<u16> {
        if *o + 2 > b.len() { return None; }
        let v = u16::from_le_bytes(b[*o..*o + 2].try_into().ok()?);
        *o += 2;
        Some(v)
    };
    let rd_str = |b: &[u8], o: &mut usize| -> Option<String> {
        let l = rd2(b, o)? as usize;
        if *o + l > b.len() { return None; }
        let s = String::from_utf8_lossy(&b[*o..*o + l]).into_owned();
        *o += l;
        Some(s)
    };

    if rd8(&raw, &mut off)? != size || rd8(&raw, &mut off)? != mtime {
        return None;
    }
    let n_tbls = rd4(&raw, &mut off)? as usize;
    let mut out = Vec::with_capacity(n_tbls);
    for _ in 0..n_tbls {
        let table_name = rd_str(&raw, &mut off)?;
        let obj_id = rd4(&raw, &mut off)? as i32;
        let total_rows = rd8(&raw, &mut off)?;
        let exact = raw.get(off).copied()? != 0;
        off += 1;
        let n_cols = rd2(&raw, &mut off)? as usize;
        let mut columns = Vec::with_capacity(n_cols);
        let mut headers = Vec::with_capacity(n_cols);
        let mut has_var = false;
        let mut has_nvar = false;
        for _ in 0..n_cols {
            let name = rd_str(&raw, &mut off)?;
            let xtype = raw.get(off).copied()?;
            let bitpos = raw.get(off + 1).copied()?;
            let prec = raw.get(off + 2).copied()?;
            let scale = raw.get(off + 3).copied()?;
            off += 4;
            let fixed_offset = rd4(&raw, &mut off)? as i32;
            let var_idx = rd4(&raw, &mut off)? as i32;
            let nullbit = rd2(&raw, &mut off)?;
            if matches!(xtype, 167 | 175 | 35) {
                has_var = true;
            } else if matches!(xtype, 231 | 239 | 99 | 241) {
                has_nvar = true;
            }
            headers.push(name.clone());
            columns.push(MdfColumn {
                name,
                xtype,
                fixed_offset,
                var_idx,
                nullbit,
                bitpos,
                prec,
                scale,
            });
        }
        let n_pgs = rd4(&raw, &mut off)? as usize;
        let mut data_pages = Vec::with_capacity(n_pgs);
        for _ in 0..n_pgs {
            data_pages.push(rd4(&raw, &mut off)?);
        }
        let n_pref = rd4(&raw, &mut off)? as usize;
        let mut page_row_prefix = Vec::with_capacity(n_pref);
        for _ in 0..n_pref {
            page_row_prefix.push(rd8(&raw, &mut off)?);
        }
        let vpath = format!("{mdf_path}::{table_name}");
        out.push(Arc::new(MdfTable {
            virtual_path: vpath,
            mdf_path: mdf_path.to_string(),
            table_name,
            obj_id,
            columns,
            headers,
            data_pages,
            page_row_prefix,
            total_rows,
            exact_rows_counted: exact,
            has_varchar_or_text: has_var,
            has_nvarchar: has_nvar,
            mdf_size: size,
            mdf_mtime: mtime,
        }));
    }
    Some(out)
}

fn save_mdf_catalog_cache(cache_path: &Path, tables: &[Arc<MdfTable>], size: u64, mtime: u64) {
    if let Some(parent) = cache_path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let mut out = Vec::with_capacity(65536);
    out.extend_from_slice(b"MDFC01");
    out.extend_from_slice(&size.to_le_bytes());
    out.extend_from_slice(&mtime.to_le_bytes());
    out.extend_from_slice(&(tables.len() as u32).to_le_bytes());
    let wr_str = |buf: &mut Vec<u8>, s: &str| {
        let b = s.as_bytes();
        let l = b.len().min(u16::MAX as usize);
        buf.extend_from_slice(&(l as u16).to_le_bytes());
        buf.extend_from_slice(&b[..l]);
    };
    for t in tables {
        wr_str(&mut out, &t.table_name);
        out.extend_from_slice(&(t.obj_id as u32).to_le_bytes());
        out.extend_from_slice(&t.total_rows.to_le_bytes());
        out.push(u8::from(t.exact_rows_counted));
        out.extend_from_slice(&(t.columns.len() as u16).to_le_bytes());
        for c in &t.columns {
            wr_str(&mut out, &c.name);
            out.push(c.xtype);
            out.push(c.bitpos);
            out.push(c.prec);
            out.push(c.scale);
            out.extend_from_slice(&(c.fixed_offset as u32).to_le_bytes());
            out.extend_from_slice(&(c.var_idx as u32).to_le_bytes());
            out.extend_from_slice(&c.nullbit.to_le_bytes());
        }
        out.extend_from_slice(&(t.data_pages.len() as u32).to_le_bytes());
        for &p in &t.data_pages {
            out.extend_from_slice(&p.to_le_bytes());
        }
        out.extend_from_slice(&(t.page_row_prefix.len() as u32).to_le_bytes());
        for &pr in &t.page_row_prefix {
            out.extend_from_slice(&pr.to_le_bytes());
        }
    }
    let _ = fs::write(cache_path, out);
}

pub fn open_mdf_catalog(mdf_path: &str, cache_dir: &str) -> Result<Vec<Arc<MdfTable>>, String> {
    let meta = fs::metadata(mdf_path).map_err(|e| format!("mdf open failed: {e}"))?;
    let size = meta.len();
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_secs())
        .unwrap_or(0);
    if size < (16 * PAGE_SIZE) as u64 {
        return Err("invalid or too small .mdf file".to_string());
    }

    if !cache_dir.is_empty() {
        let cp = catalog_cache_path(cache_dir, mdf_path, size, mtime);
        if let Some(cached) = load_mdf_catalog_cache(&cp, mdf_path, size, mtime) {
            let mut g = mdf_store().lock().unwrap();
            for t in &cached {
                g.insert(t.virtual_path.clone(), Arc::clone(t));
            }
            return Ok(cached);
        }
    }

    let max_pages = (size / PAGE_SIZE as u64) as u32;
    let mut f = File::open(mdf_path).map_err(|e| format!("mdf open failed: {e}"))?;
    let mut page = [0u8; PAGE_SIZE];

    // Verify File Header (Page 0) & read Boot Page (Page 9)
    if !read_page(&mut f, 0, &mut page) || page[1] != 15 {
        return Err("not a valid Microsoft SQL Server .mdf file".to_string());
    }
    let mut alloc_pno = 0u32;
    if read_page(&mut f, 9, &mut page) && page[1] == 13 {
        let s0 = rd_u16(&page, PAGE_SIZE - 2) as usize;
        if s0 + 522 <= PAGE_SIZE {
            let cand_p = rd_u32(&page, s0 + 516);
            let cand_f = rd_u16(&page, s0 + 520);
            if cand_f == 1 && cand_p > 0 && cand_p < max_pages {
                alloc_pno = cand_p;
            }
        }
    }
    if alloc_pno == 0 {
        for p in 1..max_pages.min(128) {
            if read_page(&mut f, p, &mut page) && page[1] == 1 && rd_i32(&page, 24) == 7 {
                alloc_pno = p;
                break;
            }
        }
    }
    if alloc_pno == 0 {
        return Err("could not locate sysallocunits in .mdf".to_string());
    }

    // 1. Read sys.sysallocunits chain
    let mut allocs: HashMap<u64, Vec<(u8, u32)>> = HashMap::new();
    let mut seen_au = Vec::new();
    let mut pno = alloc_pno;
    while pno > 0 && pno < max_pages && !seen_au.contains(&pno) {
        seen_au.push(pno);
        if !read_page(&mut f, pno, &mut page) {
            break;
        }
        let nxt = rd_u32(&page, 16);
        let nf = rd_u16(&page, 20);
        let sc = rd_u16(&page, 22) as usize;
        for s in 0..sc {
            let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
            if let Some(rec) = parse_fixedvar_record(&page, so) {
                if rec.fixed.len() >= 41 {
                    let atype = rec.fixed[8];
                    let ownerid = rd_u64(rec.fixed, 9);
                    let pg_iam = rd_u32(rec.fixed, 35);
                    let f_iam = rd_u16(rec.fixed, 39);
                    if f_iam == 1 && pg_iam > 0 && pg_iam < max_pages {
                        allocs.entry(ownerid).or_default().push((atype, pg_iam));
                    }
                }
            }
        }
        pno = if nf == 1 { nxt } else { 0 };
    }

    // Helper: read IAM pages for first IN_ROW_DATA (atype==1) of a given ownerid
    let iam_for_owner = |f: &mut File, ownerid: u64| -> Vec<u32> {
        let Some(list) = allocs.get(&ownerid) else {
            return Vec::new();
        };
        let mut out = Vec::new();
        for &(at, pi) in list {
            if at == 1 {
                out.extend(read_iam_pages(f, pi, max_pages));
            }
        }
        out
    };

    // 2. Read sys.sysrowsets (owner = 5 << 16)
    let mut obj_rowsets: HashMap<i32, Vec<(u64, i32)>> = HashMap::new();
    for rp in iam_for_owner(&mut f, 5u64 << 16) {
        if !read_page(&mut f, rp, &mut page) || page[1] != 1 || rd_i32(&page, 24) != 5 {
            continue;
        }
        let sc = rd_u16(&page, 22) as usize;
        for s in 0..sc {
            let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
            if let Some(rec) = parse_fixedvar_record(&page, so) {
                if rec.fixed.len() >= 17 {
                    let rsid = rd_u64(rec.fixed, 0);
                    let imaj = rd_i32(rec.fixed, 9);
                    let imin = rd_i32(rec.fixed, 13);
                    obj_rowsets.entry(imaj).or_default().push((rsid, imin));
                }
            }
        }
    }

    // 3. Read sys.sysschobjs (obj = 34) -> user tables ('U')
    let mut user_tables: Vec<(i32, String)> = Vec::new();
    if let Some(rs_list) = obj_rowsets.get(&34) {
        for &(rsid, imin) in rs_list {
            if imin > 1 {
                continue;
            }
            for sp in iam_for_owner(&mut f, rsid) {
                if !read_page(&mut f, sp, &mut page) || page[1] != 1 || rd_i32(&page, 24) != 34 {
                    continue;
                }
                let sc = rd_u16(&page, 22) as usize;
                for s in 0..sc {
                    let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
                    if let Some(rec) = parse_fixedvar_record(&page, so) {
                        if rec.fixed.len() >= 15 && !rec.vars.is_empty() {
                            let tc = &rec.fixed[13..15];
                            if tc == b"U " || tc == b"U\0" {
                                let oid = rd_i32(rec.fixed, 0);
                                let name = decode_utf16_le(rec.vars[0].0);
                                if !name.is_empty() {
                                    user_tables.push((oid, name));
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // 4. Read sys.syscolpars (obj = 41) -> logical columns per table
    #[derive(Clone)]
    struct ColPar {
        colid: i32,
        name: String,
        xtype: u8,
        prec: u8,
        scale: u8,
    }
    let mut colpars: HashMap<i32, Vec<ColPar>> = HashMap::new();
    if let Some(rs_list) = obj_rowsets.get(&41) {
        for &(rsid, imin) in rs_list {
            if imin > 1 {
                continue;
            }
            for cp_pg in iam_for_owner(&mut f, rsid) {
                if !read_page(&mut f, cp_pg, &mut page) || page[1] != 1 || rd_i32(&page, 24) != 41 {
                    continue;
                }
                let sc = rd_u16(&page, 22) as usize;
                for s in 0..sc {
                    let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
                    if let Some(rec) = parse_fixedvar_record(&page, so) {
                        if rec.fixed.len() >= 19 && !rec.vars.is_empty() {
                            let oid = rd_i32(rec.fixed, 0);
                            let number = rd_i16(rec.fixed, 4);
                            if number != 0 {
                                continue;
                            }
                            let colid = rd_i32(rec.fixed, 6);
                            let xtype = rec.fixed[10];
                            let prec = rec.fixed[17];
                            let scale = rec.fixed[18];
                            let name = decode_utf16_le(rec.vars[0].0);
                            colpars.entry(oid).or_default().push(ColPar {
                                colid,
                                name,
                                xtype,
                                prec,
                                scale,
                            });
                        }
                    }
                }
            }
        }
    }

    // 5. Read sys.sysrscols (obj = 3) -> exact physical record offsets per rowsetid
    #[derive(Clone)]
    struct RsCol {
        rscolid: i32,
        hbcolid: i32,
        xtype: u8,
        offset: i16,
        nullbit: u16,
        bitpos: u8,
    }
    let mut rscols_map: HashMap<u64, Vec<RsCol>> = HashMap::new();
    if let Some(rs_list) = obj_rowsets.get(&3) {
        for &(rsid, imin) in rs_list {
            if imin > 1 {
                continue;
            }
            for rp in iam_for_owner(&mut f, rsid) {
                if !read_page(&mut f, rp, &mut page) || page[1] != 1 || rd_i32(&page, 24) != 3 {
                    continue;
                }
                let sc = rd_u16(&page, 22) as usize;
                for s in 0..sc {
                    let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
                    if let Some(rec) = parse_fixedvar_record(&page, so) {
                        if rec.fixed.len() >= 48 {
                            let target_rsid = rd_u64(rec.fixed, 0);
                            let rscolid = rd_i32(rec.fixed, 8);
                            let hbcolid = rd_i32(rec.fixed, 12);
                            let xtype = rec.fixed[24];
                            let offset = rd_i16(rec.fixed, 40);
                            let nullbit = rd_u16(rec.fixed, 44);
                            let bitpos = rec.fixed[46];
                            rscols_map.entry(target_rsid).or_default().push(RsCol {
                                rscolid,
                                hbcolid,
                                xtype,
                                offset,
                                nullbit,
                                bitpos,
                            });
                        }
                    }
                }
            }
        }
    }

    // 6. Assemble non-empty user tables ordered by data size descending
    let mut tables: Vec<Arc<MdfTable>> = Vec::new();
    let mut seen_names: HashMap<String, usize> = HashMap::new();

    for (oid, raw_tname) in user_tables {
        let Some(rs_list) = obj_rowsets.get(&oid) else {
            continue;
        };
        let mut base_rowsets: Vec<(u64, i32)> = rs_list
            .iter()
            .copied()
            .filter(|&(_, im)| im == 0 || im == 1)
            .collect();
        if base_rowsets.is_empty() {
            continue;
        }
        base_rowsets.sort_by_key(|x| x.1);

        let mut data_pages: Vec<u32> = Vec::new();
        let mut primary_rsid = 0u64;
        for (rsid, _) in &base_rowsets {
            let pgs = iam_for_owner(&mut f, *rsid);
            if !pgs.is_empty() {
                if primary_rsid == 0 {
                    primary_rsid = *rsid;
                }
                data_pages.extend(pgs);
            }
        }
        if data_pages.is_empty() {
            continue;
        }

        // Verify first page actually contains >=1 data page / slots if only 1-2 pages
        if data_pages.len() <= 2 {
            let mut has_any_row = false;
            for &dp in &data_pages {
                if read_page(&mut f, dp, &mut page) && page[1] == 1 && rd_u16(&page, 22) > 0 {
                    has_any_row = true;
                    break;
                }
            }
            if !has_any_row {
                continue;
            }
        }

        let mut c_pars = colpars.remove(&oid).unwrap_or_default();
        c_pars.sort_by_key(|c| c.colid);
        let rs_cols = rscols_map.get(&primary_rsid);

        let mut columns: Vec<MdfColumn> = Vec::with_capacity(c_pars.len());
        let mut has_var = false;
        let mut has_nvar = false;

        for (idx_c, cp) in c_pars.iter().enumerate() {
            let rsc = rs_cols.and_then(|v| v.iter().find(|r| r.rscolid == cp.colid));
            let (fixed_offset, var_idx, nullbit, bitpos) = if let Some(r) = rsc {
                let nb = if r.nullbit > 0 { r.nullbit } else { (idx_c + 1) as u16 };
                if r.offset >= 4 {
                    ((r.offset - 4) as i32, -1, nb, r.bitpos)
                } else if r.offset < 0 {
                    (-1, (-r.offset - 1) as i32, nb, 0)
                } else {
                    (-1, -1, nb, 0)
                }
            } else {
                (-1, -1, (idx_c + 1) as u16, 0)
            };
            let xt = rsc.map(|r| r.xtype).filter(|&x| x != 0).unwrap_or(cp.xtype);
            if matches!(xt, 167 | 175 | 35) {
                has_var = true;
            } else if matches!(xt, 231 | 239 | 99 | 241) {
                has_nvar = true;
            }
            columns.push(MdfColumn {
                name: cp.name.clone(),
                xtype: xt,
                fixed_offset,
                var_idx,
                nullbit,
                bitpos,
                prec: cp.prec,
                scale: cp.scale,
            });
        }
        // Append any hidden/dropped physical columns if c_pars lacked them cleanly? No, user only wants named schema columns!
        let _ = rs_cols.map(|v| v.iter().map(|r| r.hbcolid).max());

        let cnt_dup = seen_names.entry(raw_tname.clone()).or_insert(0);
        *cnt_dup += 1;
        let table_name = if *cnt_dup == 1 {
            raw_tname
        } else {
            format!("{raw_tname}_{oid}")
        };
        if columns.is_empty() {
            continue;
        }
        let headers: Vec<String> = columns.iter().map(|c| c.name.clone()).collect();
        let est_rows = (data_pages.len() as u64) * 40;
        let vpath = format!("{mdf_path}::{table_name}");

        tables.push(Arc::new(MdfTable {
            virtual_path: vpath,
            mdf_path: mdf_path.to_string(),
            table_name,
            obj_id: oid,
            columns,
            headers,
            data_pages,
            page_row_prefix: Vec::new(),
            total_rows: est_rows.max(1),
            exact_rows_counted: false,
            has_varchar_or_text: has_var,
            has_nvarchar: has_nvar,
            mdf_size: size,
            mdf_mtime: mtime,
        }));
    }

    tables.sort_by(|a, b| b.data_pages.len().cmp(&a.data_pages.len()).then(a.table_name.cmp(&b.table_name)));

    if !cache_dir.is_empty() {
        let cp = catalog_cache_path(cache_dir, mdf_path, size, mtime);
        save_mdf_catalog_cache(&cp, &tables, size, mtime);
    }

    let mut g = mdf_store().lock().unwrap();
    for t in &tables {
        g.insert(t.virtual_path.clone(), Arc::clone(t));
    }
    Ok(tables)
}

pub fn mdf_table_to_big_index(t: &MdfTable) -> BigFileIndex {
    BigFileIndex {
        path: t.virtual_path.clone(),
        source_path: t.virtual_path.clone(),
        file_size: (t.data_pages.len() as u64) * (PAGE_SIZE as u64),
        mtime_secs: t.mdf_mtime,
        source_size: t.mdf_size,
        source_mtime: t.mdf_mtime,
        delimiter: b',',
        is_jsonl: false,
        is_win1256: false,
        is_encoded_text: true,
        encoding_code: 6,
        headers: t.headers.clone(),
        data_start_offset: 0,
        stride: 1024,
        checkpoints: Vec::new(),
        total_rows: t.total_rows,
        fully_indexed: t.exact_rows_counted,
        has_bloom: true,
    }
}

pub fn open_mdf_virtual(vpath: &str, cache_dir: &str) -> Result<Arc<BigFileIndex>, String> {
    if let Some(t) = mdf_store().lock().unwrap().get(vpath).cloned() {
        return Ok(Arc::new(mdf_table_to_big_index(&t)));
    }
    let (mdf_path, tbl_name) = split_mdf_virtual(vpath)
        .ok_or_else(|| "invalid MDF virtual path".to_string())?;
    let tables = open_mdf_catalog(mdf_path, cache_dir)?;
    for t in tables {
        if t.table_name == tbl_name {
            return Ok(Arc::new(mdf_table_to_big_index(&t)));
        }
    }
    Err(format!("table `{tbl_name}` not found in {mdf_path}"))
}

fn ensure_table_row_index(t: &Arc<MdfTable>, cache_dir: &str) -> Result<Arc<MdfTable>, String> {
    if t.exact_rows_counted && !t.page_row_prefix.is_empty() {
        return Ok(Arc::clone(t));
    }
    let mut f = File::open(&t.mdf_path).map_err(|e| format!("mdf open failed: {e}"))?;
    let mut hdr = [0u8; PAGE_HDR_SIZE];
    let mut prefix = Vec::with_capacity(t.data_pages.len() + 1);
    let mut total = 0u64;
    prefix.push(0);

    for (idx_p, &pno) in t.data_pages.iter().enumerate() {
        if CANCEL_INDEX.load(Ordering::Relaxed) {
            return Err("cancelled".to_string());
        }
        let off = (pno as u64) * (PAGE_SIZE as u64);
        let mut sc = 0u64;
        if f.seek(SeekFrom::Start(off)).is_ok() && f.read_exact(&mut hdr).is_ok() && hdr[1] == 1 {
            sc = rd_u16(&hdr, 22) as u64;
        }
        total += sc;
        prefix.push(total);
        if (idx_p & 63) == 63 {
            IDX_BYTES_DONE.store(((idx_p + 1) as u64) * PAGE_SIZE as u64, Ordering::Relaxed);
            IDX_ROWS_DONE.store(total, Ordering::Relaxed);
        }
    }

    let mut updated = (**t).clone();
    updated.page_row_prefix = prefix;
    updated.total_rows = total;
    updated.exact_rows_counted = true;
    let arc = Arc::new(updated);
    mdf_store().lock().unwrap().insert(arc.virtual_path.clone(), Arc::clone(&arc));

    // Update catalog cache on disk if present
    if !cache_dir.is_empty() {
        let all_for_mdf: Vec<Arc<MdfTable>> = {
            let g = mdf_store().lock().unwrap();
            g.values()
                .filter(|x| x.mdf_path == arc.mdf_path)
                .cloned()
                .collect()
        };
        if !all_for_mdf.is_empty() {
            let cp = catalog_cache_path(cache_dir, &arc.mdf_path, arc.mdf_size, arc.mdf_mtime);
            save_mdf_catalog_cache(&cp, &all_for_mdf, arc.mdf_size, arc.mdf_mtime);
        }
    }
    Ok(arc)
}

pub fn index_mdf_virtual(vpath: &str, cache_dir: &str) -> Result<Arc<BigFileIndex>, String> {
    let _ = open_mdf_virtual(vpath, cache_dir)?;
    let t = mdf_store()
        .lock()
        .unwrap()
        .get(vpath)
        .cloned()
        .ok_or_else(|| "mdf table not found".to_string())?;
    IDX_BYTES_TOTAL.store((t.data_pages.len() as u64) * PAGE_SIZE as u64, Ordering::Relaxed);
    let indexed = ensure_table_row_index(&t, cache_dir)?;
    Ok(Arc::new(mdf_table_to_big_index(&indexed)))
}

#[inline]
fn civil_from_days(z_in: i64) -> (i32, u32, u32) {
    // Converts days since 0001-01-01 -> (year, month, day) via Unix epoch shift
    // 1970-01-01 is day 719162 from 0001-01-01
    let z = z_in - 719162 + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = (z - era * 146097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = (if mp < 10 { mp + 3 } else { mp - 9 }) as u32;
    let year = (y + if m <= 2 { 1 } else { 0 }) as i32;
    (year, m, d)
}

fn format_decimal_le(raw: &[u8], scale: u8) -> String {
    if raw.len() < 2 {
        return String::new();
    }
    let neg = raw[0] == 0;
    let mut mag: u128 = 0;
    for (i, &b) in raw[1..].iter().enumerate().take(16) {
        mag |= (b as u128) << (i * 8);
    }
    let mut s = mag.to_string();
    let sc = scale as usize;
    if sc > 0 {
        if s.len() <= sc {
            let zeros = "0".repeat(sc - s.len() + 1);
            s = format!("{zeros}{s}");
        }
        let split = s.len() - sc;
        s.insert(split, '.');
        // Trim trailing zeros after decimal point cleanly
        while s.ends_with('0') {
            s.pop();
        }
        if s.ends_with('.') {
            s.pop();
        }
    }
    if neg && mag != 0 {
        format!("-{s}")
    } else {
        s
    }
}

fn format_money_i64(v: i64) -> String {
    let neg = v < 0;
    let abs_v = v.unsigned_abs();
    let whole = abs_v / 10000;
    let frac = abs_v % 10000;
    let sign = if neg { "-" } else { "" };
    if frac == 0 {
        format!("{sign}{whole}")
    } else {
        let mut fs = format!("{frac:04}");
        while fs.ends_with('0') {
            fs.pop();
        }
        format!("{sign}{whole}.{fs}")
    }
}

fn format_datetime_8(raw: &[u8]) -> String {
    if raw.len() < 8 {
        return String::new();
    }
    let ticks = rd_i32(raw, 0);
    let days_1900 = rd_i32(raw, 4) as i64;
    // 1900-01-01 is day 693595 from 0001-01-01
    let (y, m, d) = civil_from_days(693595 + days_1900);
    let secs = (ticks.max(0) as u64) / 300;
    let h = secs / 3600;
    let min = (secs % 3600) / 60;
    let s = secs % 60;
    if h == 0 && min == 0 && s == 0 {
        format!("{y:04}-{m:02}-{d:02}")
    } else {
        format!("{y:04}-{m:02}-{d:02} {h:02}:{min:02}:{s:02}")
    }
}

fn format_date_3(raw: &[u8]) -> String {
    if raw.len() < 3 {
        return String::new();
    }
    let days = (raw[0] as u32) | ((raw[1] as u32) << 8) | ((raw[2] as u32) << 16);
    let (y, m, d) = civil_from_days(days as i64);
    format!("{y:04}-{m:02}-{d:02}")
}

fn format_guid(raw: &[u8]) -> String {
    if raw.len() < 16 {
        return String::new();
    }
    format!(
        "{:02x}{:02x}{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        raw[3], raw[2], raw[1], raw[0],
        raw[5], raw[4],
        raw[7], raw[6],
        raw[8], raw[9],
        raw[10], raw[11], raw[12], raw[13], raw[14], raw[15]
    )
}

fn format_hex_bytes(raw: &[u8]) -> String {
    let mut s = String::with_capacity(2 + raw.len() * 2);
    s.push_str("0x");
    for &b in raw.iter().take(64) {
        use std::fmt::Write;
        let _ = write!(&mut s, "{b:02X}");
    }
    if raw.len() > 64 {
        s.push('…');
    }
    s
}

fn decode_col_value(col: &MdfColumn, raw: &[u8], is_complex: bool) -> String {
    if is_complex {
        return "[LOB]".to_string();
    }
    if col.xtype == 104 {
        return if raw.first().is_some_and(|&b| ((b >> (col.bitpos & 7)) & 1) != 0) {
            "1".to_string()
        } else {
            "0".to_string()
        };
    }
    match col.xtype {
        56 => rd_i32(raw, 0).to_string(),
        127 => {
            if raw.len() >= 8 {
                i64::from_le_bytes(raw[..8].try_into().unwrap()).to_string()
            } else {
                String::new()
            }
        }
        52 => rd_i16(raw, 0).to_string(),
        48 => raw.first().map(|v| v.to_string()).unwrap_or_default(),
        62 => {
            if raw.len() >= 8 {
                let v = f64::from_le_bytes(raw[..8].try_into().unwrap());
                if v.fract() == 0.0 && v.abs() < 1e15 {
                    format!("{v:.0}")
                } else {
                    v.to_string()
                }
            } else {
                String::new()
            }
        }
        59 => {
            if raw.len() >= 4 {
                f32::from_le_bytes(raw[..4].try_into().unwrap()).to_string()
            } else {
                String::new()
            }
        }
        60 => {
            if raw.len() >= 8 {
                format_money_i64(i64::from_le_bytes(raw[..8].try_into().unwrap()))
            } else {
                String::new()
            }
        }
        122 => format_money_i64(rd_i32(raw, 0) as i64 * 1), // smallmoney is 4 bytes / 10000
        106 | 108 => format_decimal_le(raw, col.scale),
        40 => format_date_3(raw),
        61 => format_datetime_8(raw),
        58 => {
            if raw.len() >= 4 {
                let mins = rd_u16(raw, 0);
                let days = rd_u16(raw, 2) as i64;
                let (y, m, d) = civil_from_days(693595 + days);
                format!("{y:04}-{m:02}-{d:02} {:02}:{:02}", mins / 60, mins % 60)
            } else {
                String::new()
            }
        }
        42 | 43 => {
            if raw.len() >= 8 {
                format_date_3(&raw[raw.len().saturating_sub(if col.xtype == 43 { 5 } else { 3 })..])
            } else {
                format_hex_bytes(raw)
            }
        }
        36 => format_guid(raw),
        231 | 239 | 99 | 241 => decode_utf16_le(raw),
        167 | 175 | 35 => decode_bytes_smart_pub(raw, true),
        165 | 173 | 189 | 34 => format_hex_bytes(raw),
        _ => {
            if raw.len() >= 2 && (raw.len() & 1) == 0 && raw[1] == 0 {
                decode_utf16_le(raw)
            } else if !raw.is_empty() {
                format_hex_bytes(raw)
            } else {
                String::new()
            }
        }
    }
}

fn fixed_col_byte_len(xtype: u8, prec: u8) -> usize {
    match xtype {
        48 | 104 => 1,
        52 => 2,
        40 => 3,
        56 | 58 | 59 | 122 => 4,
        60 | 61 | 62 | 127 | 189 => 8,
        36 => 16,
        106 | 108 => match prec {
            1..=9 => 5,
            10..=19 => 9,
            20..=28 => 13,
            _ => 17,
        },
        41..=43 => 8,
        _ => 0,
    }
}

fn decode_mdf_row(table: &MdfTable, rec: &ParsedRecord<'_>) -> Vec<String> {
    let mut cells = Vec::with_capacity(table.columns.len());
    for col in &table.columns {
        if col.nullbit > 0 && !rec.null_bm.is_empty() {
            let bit_idx = (col.nullbit - 1) as usize;
            let byte_idx = bit_idx >> 3;
            if byte_idx < rec.null_bm.len() && (rec.null_bm[byte_idx] & (1 << (bit_idx & 7))) != 0 {
                cells.push(String::new());
                continue;
            }
        }
        if col.var_idx >= 0 {
            let vi = col.var_idx as usize;
            if let Some(&(slice, is_complex)) = rec.vars.get(vi) {
                cells.push(decode_col_value(col, slice, is_complex));
            } else {
                cells.push(String::new());
            }
        } else if col.fixed_offset >= 0 {
            let fo = col.fixed_offset as usize;
            if fo < rec.fixed.len() {
                let flen = fixed_col_byte_len(col.xtype, col.prec);
                let end = if flen > 0 { (fo + flen).min(rec.fixed.len()) } else { rec.fixed.len() };
                cells.push(decode_col_value(col, &rec.fixed[fo..end], false));
            } else {
                cells.push(String::new());
            }
        } else {
            cells.push(String::new());
        }
    }
    cells
}

pub fn read_mdf_rows(
    vpath: &str,
    start_row: u64,
    count: usize,
) -> Result<Vec<(u64, Vec<String>)>, String> {
    let t = {
        let g = mdf_store().lock().unwrap();
        g.get(vpath).cloned()
    }
    .ok_or_else(|| "mdf table not opened".to_string())?;

    if count == 0 || t.data_pages.is_empty() {
        return Ok(Vec::new());
    }

    // Build exact row prefix quickly if not already counted
    let t = ensure_table_row_index(&t, "")?;
    if start_row >= t.total_rows {
        return Ok(Vec::new());
    }

    // Binary search starting page via page_row_prefix
    let pos = t.page_row_prefix.partition_point(|&cum| cum <= start_row);
    let mut pg_idx = pos.saturating_sub(1);
    let mut cur_row = t.page_row_prefix.get(pg_idx).copied().unwrap_or(0);

    let mut f = File::open(&t.mdf_path).map_err(|e| format!("mdf open failed: {e}"))?;
    let mut page = [0u8; PAGE_SIZE];
    let mut out = Vec::with_capacity(count);

    while pg_idx < t.data_pages.len() && out.len() < count {
        let pno = t.data_pages[pg_idx];
        if read_page(&mut f, pno, &mut page) && page[1] == 1 {
            let sc = rd_u16(&page, 22) as usize;
            for s in 0..sc {
                if cur_row >= start_row {
                    let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
                    if let Some(rec) = parse_fixedvar_record(&page, so) {
                        out.push((cur_row, decode_mdf_row(&t, &rec)));
                    } else {
                        out.push((cur_row, vec![String::new(); t.columns.len()]));
                    }
                    if out.len() >= count {
                        break;
                    }
                }
                cur_row += 1;
            }
        }
        pg_idx += 1;
    }
    Ok(out)
}

pub fn export_mdf_decoded_utf8(vpath: &str, cache_dir: &str, out_path: &str) -> Result<u64, String> {
    let _ = open_mdf_virtual(vpath, cache_dir)?;
    let t = mdf_store()
        .lock()
        .unwrap()
        .get(vpath)
        .cloned()
        .ok_or_else(|| "mdf table not found".to_string())?;
    let mut f = File::open(&t.mdf_path).map_err(|e| format!("mdf open failed: {e}"))?;
    let mut dst = File::create(out_path).map_err(|e| format!("create output failed: {e}"))?;
    dst.write_all(&[0xEF, 0xBB, 0xBF]).map_err(|e| format!("write failed: {e}"))?;

    let write_csv_row = |cells: &[String], buf: &mut String| {
        for (i, c) in cells.iter().enumerate() {
            if i > 0 {
                buf.push(',');
            }
            if c.contains(',') || c.contains('"') || c.contains('\n') || c.contains('\r') {
                buf.push('"');
                buf.push_str(&c.replace('"', "\"\""));
                buf.push('"');
            } else {
                buf.push_str(c);
            }
        }
        buf.push_str("\r\n");
    };

    let mut out_buf = String::with_capacity(2 * 1024 * 1024);
    write_csv_row(&t.headers, &mut out_buf);
    let mut page = [0u8; PAGE_SIZE];
    let mut rows = 0u64;

    for &pno in &t.data_pages {
        if !read_page(&mut f, pno, &mut page) || page[1] != 1 {
            continue;
        }
        let sc = rd_u16(&page, 22) as usize;
        for s in 0..sc {
            let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
            if let Some(rec) = parse_fixedvar_record(&page, so) {
                let cells = decode_mdf_row(&t, &rec);
                write_csv_row(&cells, &mut out_buf);
                rows += 1;
            }
        }
        if out_buf.len() >= 1024 * 1024 {
            dst.write_all(out_buf.as_bytes()).map_err(|e| format!("write failed: {e}"))?;
            out_buf.clear();
        }
    }
    if !out_buf.is_empty() {
        dst.write_all(out_buf.as_bytes()).map_err(|e| format!("write failed: {e}"))?;
    }
    dst.flush().map_err(|e| format!("flush failed: {e}"))?;
    Ok(rows)
}

#[inline]
fn matches_mdf_cells(
    cells: &[String],
    branches: &[Vec<SearchAtom>],
    case_sensitive: bool,
    whole_word: bool,
) -> bool {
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
                    let Some(c_str) = cells_norm.get(*col_idx) else {
                        branch_ok = false;
                        break;
                    };
                    let c_trim = c_str.trim();
                    let ok = if let (Some(vn), Ok(cn)) = (val_num, c_trim.replace(',', "").parse::<f64>()) {
                        if *op == b'>' { cn > *vn } else { cn < *vn }
                    } else if *op == b'>' {
                        c_trim > val_str.as_str()
                    } else {
                        c_trim < val_str.as_str()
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
                        Some(ci) => cells
                            .get(*ci)
                            .is_some_and(|c| crate::bigdata::regex_matches_text_pub(pattern, c, case_sensitive)),
                        None => cells
                            .iter()
                            .any(|c| crate::bigdata::regex_matches_text_pub(pattern, c, case_sensitive)),
                    };
                    if (*negated && matched) || (!*negated && !matched) {
                        branch_ok = false;
                        break;
                    }
                }
            }
        }
        if branch_ok {
            return true;
        }
    }
    false
}

/// Search across one or many `.mdf` virtual table paths concurrently with 8 KB page-level UTF-16LE prefilter!
pub fn search_mdf_tables(
    mdf_items: &[(usize, String)], // (original_file_idx_in_paths, virtual_path)
    cache_dir: &str,
    query: &str,
    col_filter: &str,
    case_sensitive: bool,
    whole_word: bool,
    regex_mode: bool,
    effective_limit: usize,
    total_bytes_base: u64,
    global_hits: &AtomicUsize,
) -> Result<(Vec<BigSearchHit>, u64), String> {
    if mdf_items.is_empty() {
        return Ok((Vec::new(), 0));
    }
    let mut tables: Vec<(usize, Arc<MdfTable>, Vec<Vec<SearchAtom>>, Option<Vec<Vec<u8>>>)> =
        Vec::with_capacity(mdf_items.len());
    let mut total_mdf_bytes = total_bytes_base;

    for &(orig_f_idx, ref vp) in mdf_items {
        let _ = open_mdf_virtual(vp, cache_dir)?;
        let t = mdf_store()
            .lock()
            .unwrap()
            .get(vp)
            .cloned()
            .ok_or_else(|| "mdf table not found".to_string())?;
        let branches = parse_big_query_pub(query, &t.headers, col_filter, regex_mode);
        if branches.is_empty() {
            continue;
        }

        // Fast 8 KB page UTF-16LE invariant byte anchor when table has no `varchar`/`text` Win-1256 uncertainty
        let page_anchors: Option<Vec<Vec<u8>>> = if !regex_mode && !t.has_varchar_or_text && t.has_nvarchar {
            let mut br_u16: Option<Vec<Vec<u8>>> = Some(Vec::with_capacity(branches.len()));
            for br in &branches {
                let mut best: Option<Vec<u8>> = None;
                for atom in br {
                    if let SearchAtom::Term {
                        negated: false,
                        ascii_needle,
                        ascii_has_digits,
                        utf8_anchor,
                        ..
                    } = atom
                    {
                        if let Some(asc) = ascii_needle {
                            if !*ascii_has_digits && asc.iter().all(|b| b.to_ascii_lowercase() == b.to_ascii_uppercase()) {
                                let mut u16b = Vec::with_capacity(asc.len() * 2);
                                for &b in asc {
                                    u16b.push(b);
                                    u16b.push(0);
                                }
                                if best.as_ref().is_none_or(|cur| u16b.len() > cur.len()) {
                                    best = Some(u16b);
                                }
                            }
                        } else if let Some(utf8) = utf8_anchor {
                            if let Ok(s) = std::str::from_utf8(utf8) {
                                let mut u16b = Vec::with_capacity(s.len() * 2);
                                for u in s.encode_utf16() {
                                    u16b.extend_from_slice(&u.to_le_bytes());
                                }
                                if best.as_ref().is_none_or(|cur| u16b.len() > cur.len()) {
                                    best = Some(u16b);
                                }
                            }
                        }
                    }
                }
                if let Some(b) = best {
                    br_u16.as_mut().unwrap().push(b);
                } else {
                    br_u16 = None;
                    break;
                }
            }
            br_u16
        } else {
            None
        };

        total_mdf_bytes += (t.data_pages.len() as u64) * (PAGE_SIZE as u64);
        tables.push((orig_f_idx, t, branches, page_anchors));
    }

    if tables.is_empty() {
        return Ok((Vec::new(), 0));
    }

    SEARCH_BYTES_TOTAL.store(total_mdf_bytes, Ordering::Relaxed);

    // Work units: batches of 64 pages per table, interleaved across tables for fairness!
    let batches_per_t: Vec<Vec<(usize, usize)>> = tables
        .iter()
        .map(|(_, t, _, _)| {
            let n = t.data_pages.len();
            (0..n).step_by(64).map(|s| (s, (s + 64).min(n))).collect()
        })
        .collect();
    let max_b = batches_per_t.iter().map(|v| v.len()).max().unwrap_or(0);
    let mut work_items: Vec<(usize, usize, usize)> = Vec::new();
    for bi in 0..max_b {
        for (ti, tb) in batches_per_t.iter().enumerate() {
            if bi < tb.len() {
                work_items.push((ti, tb[bi].0, tb[bi].1));
            }
        }
    }

    let next_w = AtomicUsize::new(0);
    let bytes_done = AtomicU64::new(0);
    let all_hits: Mutex<Vec<BigSearchHit>> = Mutex::new(Vec::new());
    let workers = thread::available_parallelism()
        .map(|n| n.get().clamp(2, 10))
        .unwrap_or(4)
        .min(work_items.len().max(1));

    thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| {
                let mut page = [0u8; PAGE_SIZE];
                let mut open_handles: Vec<Option<File>> = (0..tables.len()).map(|_| None).collect();

                loop {
                    if CANCEL_SEARCH.load(Ordering::Relaxed)
                        || global_hits.load(Ordering::Relaxed) >= effective_limit
                    {
                        break;
                    }
                    let wi = next_w.fetch_add(1, Ordering::Relaxed);
                    if wi >= work_items.len() {
                        break;
                    }
                    let (ti, p_start, p_end) = work_items[wi];
                    let (orig_f_idx, ref t, ref branches, ref page_anchors_opt) = tables[ti];

                    if open_handles[ti].is_none() {
                        match File::open(&t.mdf_path) {
                            Ok(fh) => open_handles[ti] = Some(fh),
                            Err(_) => continue,
                        }
                    }
                    let f = open_handles[ti].as_mut().unwrap();
                    let mut batch_hits: Vec<BigSearchHit> = Vec::new();

                    for p_idx in p_start..p_end {
                        if CANCEL_SEARCH.load(Ordering::Relaxed)
                            || global_hits.load(Ordering::Relaxed) >= effective_limit
                        {
                            break;
                        }
                        let pno = t.data_pages[p_idx];
                        if !read_page(f, pno, &mut page) || page[1] != 1 {
                            continue;
                        }
                        if let Some(ref anchors) = page_anchors_opt {
                            let hit_any = anchors
                                .iter()
                                .any(|a| crate::bigdata::find_subslice_exact_pub(&page, a));
                            if !hit_any {
                                continue;
                            }
                        }

                        let sc = rd_u16(&page, 22) as usize;
                        let base_row = if t.exact_rows_counted {
                            t.page_row_prefix.get(p_idx).copied().unwrap_or((p_idx as u64) * 40)
                        } else {
                            (p_idx as u64) * 40
                        };

                        for s in 0..sc {
                            let so = rd_u16(&page, PAGE_SIZE - 2 * (s + 1)) as usize;
                            let Some(rec) = parse_fixedvar_record(&page, so) else {
                                continue;
                            };
                            let cells = decode_mdf_row(t, &rec);
                            if matches_mdf_cells(&cells, branches, case_sensitive, whole_word) {
                                let prev = global_hits.fetch_add(1, Ordering::Relaxed);
                                if prev < effective_limit {
                                    batch_hits.push(BigSearchHit {
                                        file_idx: orig_f_idx,
                                        row_number: base_row + s as u64,
                                        byte_offset: (pno as u64) * (PAGE_SIZE as u64) + so as u64,
                                        cells,
                                    });
                                } else {
                                    global_hits.fetch_sub(1, Ordering::Relaxed);
                                    break;
                                }
                            }
                        }
                    }

                    let done_b = ((p_end - p_start) as u64) * (PAGE_SIZE as u64);
                    bytes_done.fetch_add(done_b, Ordering::Relaxed);
                    SEARCH_BYTES_DONE.fetch_add(done_b, Ordering::Relaxed);

                    if !batch_hits.is_empty() {
                        publish_live_search_chunk(orig_f_idx, &batch_hits);
                        all_hits.lock().unwrap().append(&mut batch_hits);
                    }
                }
            });
        }
    });

    Ok((all_hits.into_inner().unwrap(), bytes_done.load(Ordering::Relaxed)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_fv_rec(fixed_payload: &[u8], ncols: u16, vars: &[&[u8]]) -> Vec<u8> {
        let mut r = Vec::new();
        let has_var = !vars.is_empty();
        r.push(0x10 | if has_var { 0x20 } else { 0x00 });
        r.push(0x00);
        let fe = (4 + fixed_payload.len()) as u16;
        r.extend_from_slice(&fe.to_le_bytes());
        r.extend_from_slice(fixed_payload);
        r.extend_from_slice(&ncols.to_le_bytes());
        let nb = ((ncols as usize) + 7) / 8;
        r.resize(r.len() + nb, 0);
        if has_var {
            r.extend_from_slice(&(vars.len() as u16).to_le_bytes());
            let mut end_off = r.len() + vars.len() * 2;
            for v in vars {
                end_off += v.len();
                r.extend_from_slice(&(end_off as u16).to_le_bytes());
            }
            for v in vars {
                r.extend_from_slice(v);
            }
        }
        r
    }

    fn write_data_page(buf: &mut [u8], pno: u32, obj_id: i32, ptype: u8, next_pg: u32, recs: &[Vec<u8>]) {
        let base = (pno as usize) * PAGE_SIZE;
        let p = &mut buf[base..base + PAGE_SIZE];
        p[0] = 1;
        p[1] = ptype;
        p[16..20].copy_from_slice(&next_pg.to_le_bytes());
        p[20..22].copy_from_slice(&1u16.to_le_bytes());
        p[22..24].copy_from_slice(&(recs.len() as u16).to_le_bytes());
        p[24..28].copy_from_slice(&obj_id.to_le_bytes());
        p[32..36].copy_from_slice(&pno.to_le_bytes());
        p[36..38].copy_from_slice(&1u16.to_le_bytes());
        let mut cursor = PAGE_HDR_SIZE;
        for (idx, rec) in recs.iter().enumerate() {
            p[cursor..cursor + rec.len()].copy_from_slice(rec);
            let slot_pos = PAGE_SIZE - 2 * (idx + 1);
            p[slot_pos..slot_pos + 2].copy_from_slice(&(cursor as u16).to_le_bytes());
            cursor += rec.len();
        }
    }

    fn write_iam_page(buf: &mut [u8], iam_pno: u32, single_pages: &[u32]) {
        let base = (iam_pno as usize) * PAGE_SIZE;
        let p = &mut buf[base..base + PAGE_SIZE];
        p[0] = 1;
        p[1] = 10;
        p[32..36].copy_from_slice(&iam_pno.to_le_bytes());
        p[36..38].copy_from_slice(&1u16.to_le_bytes());
        // start_pg = (0, 1) at 136
        p[140..142].copy_from_slice(&1u16.to_le_bytes());
        for (k, &sp) in single_pages.iter().take(8).enumerate() {
            p[142 + k * 6..146 + k * 6].copy_from_slice(&sp.to_le_bytes());
            p[146 + k * 6..148 + k * 6].copy_from_slice(&1u16.to_le_bytes());
        }
    }

    fn u16_bytes(s: &str) -> Vec<u8> {
        s.encode_utf16().flat_map(|u| u.to_le_bytes()).collect()
    }

    #[test]
    fn test_mdf_types_and_catalog_end_to_end() {
        // Test decimal, money, date, datetime, guid
        assert_eq!(format_decimal_le(&[1, 0x39, 0x30], 2), "123.45");
        assert_eq!(format_decimal_le(&[0, 0x39, 0x30], 2), "-123.45");
        assert_eq!(format_money_i64(1_250_000), "125");
        assert_eq!(format_money_i64(-125_500), "-12.55");
        assert_eq!(format_date_3(&[0, 0, 0]), "0001-01-01");

        // Build minimal valid 30-page SQL Server MDF fixture in temp dir
        let dir = std::env::temp_dir().join("docsift_mdf_unit_test");
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let mdf_path = dir.join("synthetic.mdf");

        let mut img = vec![0u8; 32 * PAGE_SIZE];
        // Page 0 header (File Header ptype=15)
        img[0] = 1;
        img[1] = 15;
        // Page 9 Boot page (ptype=13) pointing to sysallocunits at page 16
        let mut boot_rec = vec![0u8; 524];
        boot_rec[516..520].copy_from_slice(&16u32.to_le_bytes());
        boot_rec[520..522].copy_from_slice(&1u16.to_le_bytes());
        let p9 = &mut img[9 * PAGE_SIZE..10 * PAGE_SIZE];
        p9[0] = 1;
        p9[1] = 13;
        p9[22..24].copy_from_slice(&1u16.to_le_bytes());
        p9[PAGE_HDR_SIZE..PAGE_HDR_SIZE + boot_rec.len()].copy_from_slice(&boot_rec);
        p9[PAGE_SIZE - 2..PAGE_SIZE].copy_from_slice(&(PAGE_HDR_SIZE as u16).to_le_bytes());

        let make_au = |ownerid: u64, pg_iam: u32| -> Vec<u8> {
            let mut fx = vec![0u8; 41];
            fx[0..8].copy_from_slice(&ownerid.to_le_bytes());
            fx[8] = 1;
            fx[9..17].copy_from_slice(&ownerid.to_le_bytes());
            fx[35..39].copy_from_slice(&pg_iam.to_le_bytes());
            fx[39..41].copy_from_slice(&1u16.to_le_bytes());
            make_fv_rec(&fx, 8, &[])
        };
        let make_rs = |rsid: u64, oid: i32, imin: i32| -> Vec<u8> {
            let mut fx = vec![0u8; 17];
            fx[0..8].copy_from_slice(&rsid.to_le_bytes());
            fx[8] = 1;
            fx[9..13].copy_from_slice(&oid.to_le_bytes());
            fx[13..17].copy_from_slice(&imin.to_le_bytes());
            make_fv_rec(&fx, 4, &[])
        };

        let tbl_oid: i32 = 1001;
        let tbl_rsid: u64 = 500001;
        let rs34 = 34u64 << 16;
        let rs41 = 41u64 << 16;
        let rs3 = 3u64 << 16;

        // Page 16: sysallocunits
        write_data_page(&mut img, 16, 7, 1, 0, &[
            make_au(5u64 << 16, 17),
            make_au(rs34, 19),
            make_au(rs41, 21),
            make_au(rs3, 23),
            make_au(tbl_rsid, 25),
        ]);
        // Page 17/18: sysrowsets
        write_iam_page(&mut img, 17, &[18]);
        write_data_page(&mut img, 18, 5, 1, 0, &[
            make_rs(rs34, 34, 1),
            make_rs(rs41, 41, 1),
            make_rs(rs3, 3, 1),
            make_rs(tbl_rsid, tbl_oid, 1),
        ]);
        // Page 19/20: sysschobjs
        write_iam_page(&mut img, 19, &[20]);
        let mut fx_obj = vec![0u8; 15];
        fx_obj[0..4].copy_from_slice(&tbl_oid.to_le_bytes());
        fx_obj[13..15].copy_from_slice(b"U ");
        write_data_page(&mut img, 20, 34, 1, 0, &[make_fv_rec(&fx_obj, 4, &[&u16_bytes("tblPeople")])]);

        // Page 21/22: syscolpars
        write_iam_page(&mut img, 21, &[22]);
        let make_colpar = |colid: i32, xtype: u8, name: &str| -> Vec<u8> {
            let mut fx = vec![0u8; 19];
            fx[0..4].copy_from_slice(&tbl_oid.to_le_bytes());
            fx[6..10].copy_from_slice(&colid.to_le_bytes());
            fx[10] = xtype;
            make_fv_rec(&fx, 4, &[&u16_bytes(name)])
        };
        write_data_page(&mut img, 22, 41, 1, 0, &[
            make_colpar(1, 56, "ID"),
            make_colpar(2, 231, "Name"),
        ]);

        // Page 23/24: sysrscols
        write_iam_page(&mut img, 23, &[24]);
        let make_rscol = |colid: i32, xt: u8, offset: i16, nb: u16| -> Vec<u8> {
            let mut fx = vec![0u8; 48];
            fx[0..8].copy_from_slice(&tbl_rsid.to_le_bytes());
            fx[8..12].copy_from_slice(&colid.to_le_bytes());
            fx[12..16].copy_from_slice(&colid.to_le_bytes());
            fx[24] = xt;
            fx[40..42].copy_from_slice(&offset.to_le_bytes());
            fx[44..46].copy_from_slice(&nb.to_le_bytes());
            make_fv_rec(&fx, 8, &[])
        };
        write_data_page(&mut img, 24, 3, 1, 0, &[
            make_rscol(1, 56, 4, 1),
            make_rscol(2, 231, -1, 2),
        ]);

        // Page 25/26: User table data pages
        write_iam_page(&mut img, 25, &[26]);
        write_data_page(&mut img, 26, tbl_oid, 1, 0, &[
            make_fv_rec(&10i32.to_le_bytes(), 2, &[&u16_bytes("آرش فرهادی")]),
            make_fv_rec(&20i32.to_le_bytes(), 2, &[&u16_bytes("شیراز")]),
        ]);

        fs::write(&mdf_path, &img).unwrap();
        let mdf_str = mdf_path.to_string_lossy().into_owned();
        let c_str = dir.to_string_lossy().into_owned();

        let tbls = open_mdf_catalog(&mdf_str, &c_str).unwrap();
        assert_eq!(tbls.len(), 1);
        assert_eq!(tbls[0].table_name, "tblPeople");
        assert_eq!(tbls[0].headers, vec!["ID", "Name"]);

        let rows = read_mdf_rows(&tbls[0].virtual_path, 0, 10).unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0].1, vec!["10", "آرش فرهادی"]);
        assert_eq!(rows[1].1, vec!["20", "شیراز"]);

        let (hits, _) = crate::bigdata::search_big_files(
            &[tbls[0].virtual_path.clone()],
            &c_str,
            "فرهادی",
            "",
            false,
            false,
            false,
            50,
        )
        .unwrap();
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].cells[0], "10");

        let exp = dir.join("out.csv");
        let n_exp = export_mdf_decoded_utf8(&tbls[0].virtual_path, &c_str, &exp.to_string_lossy()).unwrap();
        assert_eq!(n_exp, 2);
        assert!(fs::read_to_string(&exp).unwrap().contains("آرش فرهادی"));

        let _ = fs::remove_dir_all(&dir);
    }
}
