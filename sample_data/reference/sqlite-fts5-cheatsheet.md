# SQLite FTS5 cheatsheet

Things I keep forgetting.

## Creating a table

```sql
CREATE VIRTUAL TABLE notes USING fts5(title, body, tokenize='unicode61 remove_diacritics 2');
```

`unicode61` splits on anything that isn't a letter or digit. Add `porter` in front
for English stemming (`indexing` -> `index`) but be aware it also stems your query.

## Query syntax

| Expression          | Meaning                              |
|---------------------|--------------------------------------|
| `apple`             | token match                          |
| `"apple pie"`       | phrase                               |
| `app*`              | prefix                               |
| `apple NOT pie`     | exclusion (NOT is binary!)           |
| `apple OR pear`     | either                               |
| `title:apple`       | restrict to a column                 |
| `NEAR(apple pie, 5)`| within 5 tokens                      |

Precedence: NOT > AND > OR. Implicit AND between terms. Quote anything that
could be mistaken for syntax.

## Ranking

```sql
SELECT rowid, rank FROM notes WHERE notes MATCH ? ORDER BY rank;
```

`rank` is BM25 by default (lower is better — it's negative). Column weights:

```sql
INSERT INTO notes(notes, rank) VALUES('rank', 'bm25(10.0, 1.0)');
```

## Snippets and highlights

```sql
SELECT snippet(notes, -1, '<b>', '</b>', '…', 20) FROM notes WHERE notes MATCH ?;
```

Column `-1` picks the best column automatically. Last argument is the maximum
number of tokens in the snippet.

## Vocabulary

```sql
CREATE VIRTUAL TABLE notes_vocab USING fts5vocab('notes', 'row');
SELECT term, doc, cnt FROM notes_vocab WHERE term >= 'sql' AND term < 'sqm';
```

Handy for typo suggestions and for tf-idf without scanning documents.

## Maintenance

```sql
INSERT INTO notes(notes) VALUES('optimize');   -- merge b-tree segments
INSERT INTO notes(notes) VALUES('rebuild');    -- from an external content table
```

Deleting from a regular (non-contentless) FTS5 table is just `DELETE FROM notes WHERE rowid = ?`.
