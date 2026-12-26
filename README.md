# Docsift

Fast, modern, offline full-text document search powered by a **native Rust acceleration core** (`docsift_core`), **SQLite FTS5**, and **Qt (PySide6)**, with first-class multilingual support (English, Persian, Arabic).

Point it at your folders and search in milliseconds. Docsift indexes `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.odt`, `.epub`, `.md`, `.txt`, code files (`.py`, `.js`, `.ts`, `.html`, `.css`, `.sql`, etc.), and structured data (`.json`, `.yaml`, `.toml`, `.csv`, `.tsv`). Nothing leaves your machine — 100% offline, zero cloud, zero telemetry.

## What's New in v0.8.2 — Native Rust SQL Server `.mdf` Database Engine

- **Zero-Dependency Native Rust Microsoft SQL Server (`.mdf`) Engine (`mdf.rs`)**:
  - Open **10+ GB SQL Server `.mdf` files** (tested directly on 7.08 GB & 10.07 GB `.mdf` DBs = **475 tables opened in 31.0 ms**, cached `.mdfcat` reopen in **10.92 ms**) without needing SQL Server installed and with zero extra GB copied to disk
  - Parses Boot page, `sysallocunits`, `sysrowsets`, `sysschobjs`, `syscolpars`, `sysrscols`, IAM extent bitmaps, and FixedVar data pages natively: decoding `nvarchar` UTF-16LE, `varchar` Windows-1256/UTF-8, `int`/`bigint`/`decimal`/`money`/`bit`/`date`/`datetime`/`uniqueidentifier`, and parallel 8 KB page-level SWAR search (**475 tables searched simultaneously in 16.5 ms**)
  - Added a live **Filter tables / files…** box above the database list and `.mdf` support inside `Choose Files` & recursive folder import (skipping `.ldf` transaction logs cleanly)

## What's New in v0.8.1 — Auto-Decoding Engine & Recursive Subfolder Databases

- **Automatic Decoding of Encoded / Obfuscated Databases (`bigdata.rs` + `bigdata.py`)**:
  - **Mojibake Auto-Repair**: Fixes double-encoded UTF-8 (`ØªÙ‡Ø±Ø§Ù†` Latin1/Win-1252 and Iranian Win-1256 `طھظ‡ط±ط§ظ†`) transparently during browse, Bloom indexing, search, and export
  - **UTF-16LE / UTF-16BE Streaming Transcoder**: Auto-detects BOM & null-byte stride and decodes Excel/SQL Server UTF-16 files to searchable UTF-8 mirrors
  - **Escaped & Binary-to-Text Cells**: Zero-false-positive auto-decoding for `\uXXXX` / surrogate pairs / `\xXX`, UTF-8 `%D8%...` URL encoding, HTML entities (`&#1578;`, `&zwnj;`), Hex (`0xD8...`), and Base64 (`2KrZh9ix2KfZhg==`) + whole-file single-blob encoded DBs, with Bloom indexing & search on decoded Persian/English text and right-click **Save Decoded UTF-8 Copy…**
  - Fixed trailing incomplete UTF-8 byte boundary splits in `detect_format` so large UTF-8 CSVs are never misclassified as Windows-1256
- **Recursive Subfolder Discovery + Native Excel/SQLite/GZip Support**:
  - Opening any parent folder now walks **all nested subdirectories** recursively (`collect_bigdata_files`) off the UI thread, preserving subfolder hierarchy labels (`Banks/DB1.csv`, `ENamad/Enamad Leads.xlsx`)
  - Built-in zero-dependency extractors for **`.xlsx`**, **`.db` / `.sqlite` / `.sqlite3`**, and **`.gz`** compressed DBs alongside CSV/TSV/JSONL/Log/SQL

## What's New in v0.8.0 — Lock-Free Multi-Core Indexer, SWAR Whole-Chunk Jump & Zero-IO Search Engine

- **3x Faster Lock-Free Parallel Indexing (`bloom.rs` + `bigdata.rs`)**:
  - Added **compile-time Persian UTF-8 LUT** (`PERSIAN_U06XX_LUT`) and **multi-core lock-free parallel segment hashing** (`build_all_indexes` + `build_index_parallel_fast`) with zero-allocation `hash_block_into`
  - **2.05 GiB CSV (10.36M rows)** Bloom + Sparse build accelerated from **7.66s (287 MB/s)** to **2.54s (824 MB/s)** — **3.0x faster**!
- **Instant Parallel Loading & Zero-Freeze UI (`docsift_big_open_batch` / `docsift_big_build_all`)**:
  - Opening an entire folder of massive databases runs in parallel natively inside Rust (**1.59 ms** across **9 CSVs totaling 15.62 GiB / 168.3M rows**) on background Qt worker threads, with automatic single-batch Rust Bloom indexing (`docsift_big_build_all`)
- **Zero-IO Row Resolution, Persistent Handles & Whole-Chunk SWAR Jump-to-Match**:
  - Worker threads keep persistent `File` handles across chunks, accumulate exact row numbers directly via 32-byte Mycroft SWAR `\n` counting + `DIDX02` checkpoints (zero extra disk reads per hit!), and jump across 8 MB chunks directly to candidate matches via SWAR anchors (`find_subslice_icase_pos`, `find_subslice_exact_pos`, `find_2byte_exact_pos`, SWAR `has_persian_or_arabic_digits`)
  - Across **15.62 GiB (168,296,557 rows)** simultaneously: exact phone searches finish in **50.7 ms** (99.77% blocks skipped), national IDs in **767 ms**, common Persian city queries (5,000 rows) in **1.19s**, plus bumped SQLite FTS5 `cache_size` (128 MB) and `mmap_size` (512 MB)

## What's New in v0.7.5 — 128 KB Block-Bloom v3, Direct DB Editor, Unified UI & Curated Fonts

- **Much Faster Multi-GB Rust Search (`bloom.rs` v3 + SWAR + `docsearch.rs`)**:
  - Switched Block-Bloom accelerator (`.dblm` v3) to **128 KB single-probe 5-gram blocks** (93%–99.95% block skip rate: searches a 2.20 GB / 10.36M row CSV in **1.5 ms – 48.6 ms**!), auto-queued in background upon opening DBs
  - Added **8-byte `u64` SWAR** vectorized scanning on UTF-8 & ASCII prefilters (`bigdata.rs`) and moved multi-threaded document regex search + snippet scoring natively into Rust (`docsearch.rs`)
- **Direct Interactive Database Editor + Undo / Redo**:
  - Toggle **Edit DB**, edit cells directly in the table or Record Inspector with full **Undo (`Ctrl+Z`) / Redo (`Ctrl+Y`)**, and commit with **✓ Save** via Rust `apply_big_edits` (in-place `<1 ms` patch or 8 MB atomic streaming rewrite) or discard with **✕**
- **Cleaner Unified UI, Improved Contrast & Curated Bilingual Fonts**:
  - Unified edge-to-edge top toolbar, high-contrast color palettes, Light/Dark-only quick toggle on main screen (full 8 themes + accent picker in Settings), and curated bilingual fonts (**Vazirmatn** default, **Sahel**, **Shabnam**)

## What's New in v0.7.0 — Block-Bloom Millisecond Big Data Search, 8 Themes & Bundled Fonts

- **Block-Bloom Accelerator Index (`.dblm`) & Zero-Alloc Rust Search**:
  - Single-pass parallel `.didx` + bit-sliced `.dblm` trigram Bloom indexing in `rust/docsift_core/src/bloom.rs` skips 99%+ of non-matching 512 KB blocks across 15+ GB databases for **millisecond searches**
  - **Concurrent Fair Multi-File Search + Live Streaming**: Round-robin chunk scheduling across all selected files guarantees every database is represented fairly, streaming rows live while scanning with per-file hit counts
  - **Unlimited Size & Results**: Removed 50 GB/file-size limits (`max_file_size_mb: 0 = Unlimited`, `bigdata_max_results: 0 = Unlimited`)
- **UI/UX Overhaul, 8 Themes & Custom Fonts**:
  - **Vazirmatn** bundled as default UI font alongside **Sahel**, **Inter**, and **JetBrains Mono** (selectable in Settings + any system font), adjustable font size (`8–18 pt`), and table density (`Compact` / `Comfortable` / `Spacious`)
  - **8 Curated Color Themes + Custom Accent Color Picker**: Obsidian Dark, Clean Light, Midnight Nord, Warm Paper, Emerald Forest, Royal Violet, Crimson Slate, Amber Espresso
  - Crisp cell match highlighting in Big Data grids, cleaner segmented header switcher, and elevated card styling

## What's New in v0.6.0 — Big Data / Multi-GB Database Explorer

- **Massive Database & Big-File Mode (`Big Data / DB`, `Ctrl+2`) powered by Rust (`bigdata.rs`)**:
  - **Open 2 GB – 50+ GB files in milliseconds** (`~0.7 ms` quick open; `107 ms` for 9 files / 15.6 GB) with constant RAM via a sliding-window virtual `QTableView`
  - **Persistent Sparse Line-Offset Index (`.didx`)**: Jump directly to row #10,000,000+ in `< 1 ms`
  - **Multi-Core Parallel Search across Single or Multiple Multi-GB Databases**: Supports global search, column scoping (`FULL_NAME:افسانه`), exclusions (`-draft`), `OR`, numeric/date comparisons (`AGE>30`), regex mode, Persian/Arabic unification, and legacy Windows-1256 encoding
  - **Record Inspector Drawer**: Inspect wide 15–50+ column rows vertically with one-click Copy Value / Copy JSON and export filtered hits to CSV or JSON

## What's New in v0.5.0

- **Native Rust Core (`rust/docsift_core`)**:
  - Multi-threaded parallel folder scanner and batch text/code/Markdown/HTML parser
  - Streaming XML extraction for `.docx` (including headers, footers & footnotes), `.pptx` (including speaker notes), `.xlsx` (all sheets + inline strings), `.odt`, and `.epub`
  - Single-pass Unicode presentation-form & PDF ligature folding (`ﬁ` → `fi`, `ﺳﻼﻡ` → `سلام`), Persian/Arabic unification, ZWNJ handling, and content hashing
  - Sub-millisecond Damerau-Levenshtein + Jaro-Winkler fuzzy matching over the full vocabulary
  - Fast Rust highlight span matching for instant document previews
- **Modern, High-Speed UI**:
  - Collapsible sidebar with Library views (All, Pinned, Modified Today, Duplicates, Unreadable), Folders, File Type facets, and Saved Searches (`Ctrl+B`)
  - 4 polished themes: Obsidian Dark, Clean Light, Midnight Nord, Warm Paper (`Ctrl+Shift+T`)
  - Crisp SVG vector icons, zero-HTML `QTextLayout` result cards, and `QPlainTextEdit` + lazy `QSyntaxHighlighter` preview pane
  - Rendered Markdown & CSV table preview toggle (`Text` / `Rendered`), in-preview quick find, reading-time pill, and document pinning
- **Higher Search Accuracy & Power Features**:
  - Search mode toggles: Case Sensitive (`Aa`), Whole Word (`\b`), Regular Expressions (`.*` or `/pattern/`), Fuzzy (`≈`)
  - Persian compound/affix variant matching (`کتابها` matches `کتاب‌ها`)
  - Proximity search (`NEAR(word1 word2, 5)`), size filters (`size:>1mb`, `size:<500kb`), and date filters (`modified:today`, `after:2026-01-01`, `before:2026-12-31`)
  - Background auto-watch sync for modified folders
  - Duplicate file detector & Index Health / Unreadable files inspector
  - Export results to CSV, JSON, or Markdown (`Ctrl+E`)
- **90%+ Smaller Packaging**: Lean PyInstaller spec (stripped WebEngine/QML/3D/MKL bloat) + Rust core (~365 KB).

## Setup & Development

Requires Python 3.11+ (and optionally Rust/Cargo to rebuild `docsift_core`):

```bash
git clone https://github.com/AmirWise/Docsift.git
cd Docsift
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m docsift
```

To rebuild the native Rust core:

```bash
cd rust/docsift_core
cargo test
cargo build --release
# Windows: copy target\release\docsift_core.dll ..\..\docsift\docsift_core.dll
# Linux:   cp target/release/libdocsift_core.so ../../docsift/libdocsift_core.so
# macOS:   cp target/release/libdocsift_core.dylib ../../docsift/libdocsift_core.dylib
```

## Search Syntax & Examples

| Query | What it finds |
|---|---|
| `quarterly revenue` | Documents containing both words |
| `"exit code"` | Exact phrase |
| `finance -draft` | Documents with finance, excluding draft |
| `cats OR dogs` | Documents with either word |
| `NEAR(budget 2026, 5)` | Words within 5 tokens of each other |
| `/error\s+\d{3}/` | Regular expression search |
| `budget ext:pdf,docx` | Search for budget only in PDF and Word docs |
| `report folder:finance` | Scope search to finance folder |
| `size:>1mb modified:week` | Files larger than 1 MB modified in the past week |
| `name:invoice` / `title:annual` | Match filename or document title |
| `کتابها` / `حساب های بانکی` | Matches Persian/Arabic variants and half-space forms |

## Testing

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT License. See `LICENSE`.
