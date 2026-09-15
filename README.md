# Docsift

Fast, offline full-text search for the documents on your own disk.

Point it at a few folders, let it index, then type. It searches `.txt`, `.md`,
`.pdf` and `.docx` files, ranks results, shows highlighted snippets and a
preview, and opens the file in whatever app you normally use. Nothing leaves
your machine — there's no account, no cloud, no telemetry.

Built for people who keep a lot of notes, papers, specs and exports lying
around and are tired of `grep -r` not understanding PDFs.

## Features

- Index one or more folders; subfolders included, junk dirs (`.git`, `node_modules`, ...) skipped
- Incremental updates: only new/changed files are re-read, deleted files are dropped
- Search-as-you-type with prefix matching, exact phrases, `-exclusions` and `OR`
- Typo tolerance when a search comes up empty (`recieve` → `receive`)
- Filters for file type, folder, modified date and size; sort by relevance, date, name or size
- Preview pane with hits highlighted and scrolled into view
- "Find similar" — related documents based on shared vocabulary
- Open the file or reveal it in Explorer / Finder / your file manager
- Recent searches, one click away
- Dark and light themes, custom fonts by dropping files into `fonts/`
- Everything runs in the background; the window never freezes while indexing

## Setup

You need Python 3.11 or newer. The bundled SQLite must have FTS5, which is true
for the python.org installers, Homebrew, Debian/Ubuntu and Windows Store builds.

```bash
git clone https://github.com/yourname/docsift.git
cd docsift
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m docsift
```

Or install it as a package and get a `docsift` command:

```bash
pip install -e .
docsift
```

To try it out without pointing it at your own files, add the `sample_data`
folder from this repo in **Folders…** and hit *Save and update index*.

## Using it

**Search syntax**

| You type            | It finds                                        |
|---------------------|-------------------------------------------------|
| `sourdough`         | documents containing sourdough, sourdoughs, ... |
| `"exit code"`       | that exact phrase                               |
| `sqlite -python`    | sqlite, but not if the file mentions python     |
| `invoice OR receipt`| either word                                     |

Words match as prefixes, so `index` also matches `indexing`. If nothing
matches, Docsift looks for words in the index that are one or two edits away
and tries again; the result header tells you when that happened.

**Keyboard**

- `Ctrl+L` / `Ctrl+K` — focus the search box
- `↓` from the search box — move into the results
- `Enter` on a result / `Ctrl+O` — open the file
- `Ctrl+Shift+O` — reveal in file manager
- `Ctrl+Enter` — open the first result
- `F5` — update the index
- `Ctrl+Shift+T` — toggle the theme
- `Esc` — clear the search

**Where things are stored**

| OS      | Location                                   |
|---------|--------------------------------------------|
| Linux   | `~/.local/share/docsift/`                  |
| macOS   | `~/Library/Application Support/Docsift/`   |
| Windows | `%LOCALAPPDATA%\Docsift\`                  |

That folder contains `index.sqlite3` (the index, including extracted text) and
`settings.json`. Delete it to start over. Set `DOCSIFT_HOME` to move it.

## Fonts

Drop any `.ttf` or `.otf` into the `fonts/` folder and restart. The first font
found is used for the whole UI. If you put several in there, set
`"font_family": "Inter"` (or whatever the family is called) in `settings.json`.
`font_size` lives there too. No code changes needed; see `fonts/README.md`.

## How it works

```
docsift/
├── app.py            QApplication bootstrap, fonts, theme
├── settings.py       settings.json <-> dataclass
├── models.py         Document, SearchResult, filters, progress types
├── paths.py          data dir / fonts dir resolution
├── shell.py          open file, reveal in file manager
├── parsers/          one module per format -> plain text + title
├── indexing/         scanner (os.scandir walk) and the incremental indexer
├── search/           query parsing, FTS5 matching, fuzzy fallback, similarity
├── storage/          SQLite schema and all SQL
└── ui/               PySide6 widgets, theme (QSS), background workers
```

**Storage.** One SQLite file. A `documents` table holds metadata
(path, size, mtime, title, word count, parse error if any) and an FTS5 table
holds title + body, keyed by the same rowid. FTS5 was chosen over Whoosh or a
hand-rolled inverted index because it's already in the standard library,
handles ranking (BM25), snippets and prefix queries natively, and stays fast
well past 100k documents. The database runs in WAL mode so searching keeps
working while an index update is writing.

**Indexing.** The scanner walks folders with `os.scandir` and collects
`(path, size, mtime)`. That's compared against what's already in the database;
only new or changed files get parsed, in a small thread pool (PDF parsing is
the slow part). Writes happen in batches inside transactions. Files that
couldn't be parsed are still recorded so they aren't retried on every run.
Text is capped per document (2 MB by default) to keep the index size sane.

**Search.** User input is parsed into terms and turned into an FTS5 `MATCH`
expression where every token is quoted (so punctuation can't break the query)
and bare words get a `*` prefix. Ranking is BM25 with a 4x weight on the title
column. Snippets and highlighting come straight from FTS5. If a query returns
nothing, each word is compared against the FTS vocabulary table
(`fts5vocab`) using a bounded edit distance and the close matches are OR'd in.
There's no separate fuzzy index to maintain.

**Related files.** Pick the document's most distinctive words with tf-idf
against the same vocabulary table and run them as an OR query, excluding the
document itself. Cheap, and works surprisingly well for notes and papers.

**Threads.** Indexing runs in a `QThread`. Searches go to a second thread that
owns its own database connection; each request carries an id so stale results
from earlier keystrokes are discarded. The GUI thread only touches the database
for stats and search history.

## Tests

```bash
pip install -e ".[dev]"
pytest
```

The tests cover the query builder, the parsers, and an end-to-end index →
search → update → delete round trip against `sample_data`.

## Ideas for later

- OCR fallback for scanned PDFs (tesseract is a heavy dependency, so it'd be optional)
- More formats: `.rtf`, `.odt`, `.epub`, `.html`, source code
- Watch folders for changes instead of updating on demand
- Saved searches / pinned filters
- Per-folder include and exclude globs
- Export results as CSV or a Markdown list
- Command-line mode: `docsift "some query"` for scripting

## License

MIT. See `LICENSE`.
