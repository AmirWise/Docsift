# Docsift

Fast, modern, offline full-text document search on your own disk with multilingual support (English, Persian, Arabic).

Point it at your folders, let it index, and search at the speed of thought. Docsift searches `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.odt`, `.epub`, `.md`, `.txt`, code files (`.py`, `.js`, `.ts`, `.html`, `.css`, `.sql`, etc.), and structured data (`.json`, `.yaml`, `.toml`, `.csv`, `.tsv`). Nothing leaves your machine — 100% offline, zero cloud, zero telemetry.

## Features

- **Blazing Fast & Incremental**: SQLite FTS5 with BM25 ranking (prioritizing title and filename hits over body). Only changed/new files are re-indexed.
- **Multilingual & Persian/Arabic Normalization**: Full letter unification (ی/ي/ك/ک/ة/ه/آ/ا), tatweel stripping, Persian/Arabic digit normalization, and zero-width non-joiner (ZWNJ / نیم‌فاصله) matching.
- **Rich Document Formats**:
  - Documents: `.pdf`, `.docx`, `.odt`, `.epub`
  - Presentations & Spreadsheets: `.pptx`, `.xlsx`, `.csv`, `.tsv`
  - Notes & Markup: `.md`, `.txt`, `.rtf`, `.log`
  - Code & Config: `.py`, `.js`, `.jsx`, `.ts`, `.tsx`, `.html`, `.css`, `.sql`, `.sh`, `.bat`, `.ps1`, `.json`, `.yaml`, `.yml`, `.toml`, `.xml`, `.ini`, `.cfg`, `.env`, `.tex`
- **Advanced Query Directives**:
  - `ext:pdf,docx` or `folder:work` to instantly scope searches
  - `name:budget` to match filenames directly
  - `title:report` to match document titles
  - Prefix matching (`financ` finds `financial`, `finance`)
  - Exact phrases (`"quarterly report"`)
  - Exclusions (`-draft`) and alternatives (`revenue OR profit`)
- **Smart Typo Tolerance (Fuzzy)**: Automatically suggests and includes close matches when words are misspelled.
- **Modern UI & UX**:
  - Obsidian Dark and Clean Light themes with file-type color badges
  - Real-time preview with hit counter, hit highlighting, and match navigation (`F3` / `Shift+F3`)
  - Drag & drop folders into the window to index immediately
  - Right-click context menu (Open, Reveal, Copy Path, Copy Name, Copy Snippet, Find Similar)
  - Export search results to CSV (Excel-ready with UTF-8 BOM) or JSON (`Ctrl+E`)
  - Keyboard shortcuts dialog (`F1` / `Ctrl+?`)
  - Full RTL layout for Persian / Arabic

## Installation & Setup

Requires Python 3.11+.

```bash
git clone https://github.com/AmirWise/docsift.git
cd docsift
python -m venv .venv
# Windows: .venv\Scriptsctivate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m docsift
```

Or install in editable development mode:

```bash
pip install -e .
docsift
```

## Search Syntax & Examples

| Query | What it finds |
|---|---|
| `quarterly revenue` | Documents containing both words |
| `"exit code"` | Exact phrase |
| `finance -draft` | Documents with finance, excluding draft |
| `cats OR dogs` | Documents with either word |
| `budget ext:pdf,docx` | Search for budget only in PDF and Word docs |
| `report folder:finance` | Scope search to finance folder |
| `name:invoice` | Match files with invoice in the filename |
| `title:annual` | Match files with annual in the title |
| `بانکی` / `حساب های بانکی` | Matches Persian/Arabic documents with exact normalization and half-space tolerance |

## Keyboard Shortcuts

- `Ctrl+K` / `Ctrl+F` / `Ctrl+L` — Focus search field
- `↓` (Down Arrow) — Move focus from search into results list
- `Enter` / `Ctrl+O` — Open selected document with default system app
- `Shift+Enter` / `Ctrl+Shift+O` — Reveal file in File Explorer / Finder
- `Ctrl+C` — Copy full path of selected document to clipboard
- `F3` / `Shift+F3` — Next / previous match in preview pane
- `Ctrl++` / `Ctrl+-` — Zoom in / out text in preview pane
- `Ctrl+E` — Export current search results to CSV or JSON
- `F5` — Update index (scan for changed files)
- `Ctrl+Shift+T` — Toggle light / dark theme
- `Ctrl+,` — Open settings and folders dialog
- `F1` — Open keyboard shortcuts cheat sheet
- `Esc` — Clear search bar

## Testing

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT License. See `LICENSE`.
