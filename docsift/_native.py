"""Python ctypes bindings to the compiled Rust `docsift_core` shared library."""
from __future__ import annotations

import ctypes
import logging
import struct
import sys
from pathlib import Path

log = logging.getLogger(__name__)


class _RustBuf(ctypes.Structure):
    _fields_ = [
        ("ptr", ctypes.POINTER(ctypes.c_uint8)),
        ("len", ctypes.c_size_t),
        ("cap", ctypes.c_size_t),
    ]


def _find_library() -> Path | None:
    if sys.platform == "win32":
        names = ("docsift_core.dll",)
    elif sys.platform == "darwin":
        names = ("libdocsift_core.dylib", "docsift_core.dylib")
    else:
        names = ("libdocsift_core.so", "docsift_core.so")

    candidates: list[Path] = []
    pkg_dir = Path(__file__).resolve().parent
    for name in names:
        candidates.append(pkg_dir / name)
        candidates.append(pkg_dir.parent / "rust" / "docsift_core" / "target" / "release" / name)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        for name in names:
            candidates.append(Path(meipass) / "docsift" / name)
            candidates.append(Path(meipass) / name)

    for cand in candidates:
        if cand.is_file():
            return cand
    return None


class _NativeCore:
    def __init__(self, lib_path: Path) -> None:
        self._lib = ctypes.CDLL(str(lib_path))
        self.lib_path = lib_path

        self._lib.docsift_free_buf.argtypes = [ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t, ctypes.c_size_t]
        self._lib.docsift_free_buf.restype = None

        self._lib.docsift_version.argtypes = []
        self._lib.docsift_version.restype = _RustBuf

        for fn in (
            self._lib.docsift_normalize_text, self._lib.docsift_clean_text,
            self._lib.docsift_content_hash, self._lib.docsift_parse_query,
            self._lib.docsift_build_match, self._lib.docsift_expand_persian,
            self._lib.docsift_extract_key_terms, self._lib.docsift_diff_signatures,
        ):
            fn.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
            fn.restype = _RustBuf

        self._lib.docsift_to_flexible_regex.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.c_uint8,
        ]
        self._lib.docsift_to_flexible_regex.restype = _RustBuf

        self._lib.docsift_word_count.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self._lib.docsift_word_count.restype = ctypes.c_size_t

        self._lib.docsift_scan_roots.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint64]
        self._lib.docsift_scan_roots.restype = _RustBuf

        for fn in (self._lib.docsift_parse_text_file, self._lib.docsift_parse_text_batch):
            fn.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t]
            fn.restype = _RustBuf

        self._lib.docsift_extract_markup.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.c_size_t,
        ]
        self._lib.docsift_extract_markup.restype = _RustBuf

        self._lib.docsift_set_vocab.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self._lib.docsift_set_vocab.restype = ctypes.c_size_t

        self._lib.docsift_fuzzy_match.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t,
        ]
        self._lib.docsift_fuzzy_match.restype = _RustBuf

        self._lib.docsift_find_spans.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_size_t, ctypes.c_uint8,
        ]
        self._lib.docsift_find_spans.restype = _RustBuf

        self._lib.docsift_count_and_snippet.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_uint8, ctypes.c_size_t,
        ]
        self._lib.docsift_count_and_snippet.restype = _RustBuf

        self._lib.docsift_term_freq.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t,
        ]
        self._lib.docsift_term_freq.restype = _RustBuf

        self._lib.docsift_big_cancel_search.argtypes = []
        self._lib.docsift_big_cancel_search.restype = None

        self._lib.docsift_big_cancel_index.argtypes = []
        self._lib.docsift_big_cancel_index.restype = None

        self._lib.docsift_big_index_progress.argtypes = []
        self._lib.docsift_big_index_progress.restype = _RustBuf

        for fn in (
            self._lib.docsift_big_open,
            self._lib.docsift_big_open_batch,
            self._lib.docsift_big_build_all,
            self._lib.docsift_big_search,
            self._lib.docsift_big_save_edits,
            self._lib.docsift_big_export_decoded,
            self._lib.docsift_mdf_list_tables,
            self._lib.docsift_batch_regex_search,
            self._lib.docsift_batch_count_and_snippet,
        ):
            fn.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
            fn.restype = _RustBuf

        self._lib.docsift_big_read_rows.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint64, ctypes.c_size_t,
        ]
        self._lib.docsift_big_read_rows.restype = _RustBuf

        self._lib.docsift_big_search_poll.argtypes = [ctypes.c_uint32]
        self._lib.docsift_big_search_poll.restype = _RustBuf

    def _take_bytes(self, rbuf: _RustBuf) -> bytes:
        try:
            if not rbuf.ptr or rbuf.len == 0:
                return b""
            return ctypes.string_at(rbuf.ptr, rbuf.len)
        finally:
            self._lib.docsift_free_buf(rbuf.ptr, rbuf.len, rbuf.cap)

    def _take_str(self, rbuf: _RustBuf) -> str:
        return self._take_bytes(rbuf).decode("utf-8", errors="replace")

    @staticmethod
    def _pack_str(buf: bytearray, s: str) -> None:
        b = s.encode("utf-8", errors="replace")
        buf.extend(struct.pack("<I", len(b)))
        buf.extend(b)

    @classmethod
    def _pack_strs(cls, items) -> bytearray:
        buf = bytearray(struct.pack("<I", len(items)))
        for s in items:
            cls._pack_str(buf, s)
        return buf

    @staticmethod
    def _unpack_str(mv: memoryview, off: int) -> tuple[str, int]:
        (n,) = struct.unpack_from("<I", mv, off)
        off += 4
        s = bytes(mv[off:off + n]).decode("utf-8", errors="replace")
        return s, off + n

    def version(self) -> str:
        return self._take_str(self._lib.docsift_version())

    def normalize_text(self, text: str) -> str:
        if not text:
            return ""
        raw = text.encode("utf-8", errors="surrogatepass")
        return self._take_str(self._lib.docsift_normalize_text(raw, len(raw)))

    def clean_text(self, text: str) -> str:
        if not text:
            return ""
        raw = text.encode("utf-8", errors="surrogatepass")
        return self._take_str(self._lib.docsift_clean_text(raw, len(raw)))

    def word_count(self, text: str) -> int:
        if not text:
            return 0
        raw = text.encode("utf-8", errors="surrogatepass")
        return int(self._lib.docsift_word_count(raw, len(raw)))

    def content_hash(self, data: bytes) -> str:
        return self._take_str(self._lib.docsift_content_hash(data, len(data)))

    def expand_persian(self, word: str) -> list[str]:
        if not word:
            return []
        raw = word.encode("utf-8", errors="replace")
        out = self._take_bytes(self._lib.docsift_expand_persian(raw, len(raw)))
        mv = memoryview(out)
        (n,) = struct.unpack_from("<I", mv, 0)
        off = 4
        res = []
        for _ in range(n):
            s, off = self._unpack_str(mv, off)
            res.append(s)
        return res

    def to_flexible_regex(self, term: str, is_phrase: bool = False, whole_word: bool = False) -> str:
        if not term:
            return ""
        raw = term.encode("utf-8", errors="replace")
        return self._take_str(
            self._lib.docsift_to_flexible_regex(raw, len(raw), 1 if is_phrase else 0, 1 if whole_word else 0)
        )

    def parse_query(self, raw_query: str) -> list[tuple[str, str, bool, bool, bool, str, int]]:
        raw = raw_query.encode("utf-8", errors="replace")
        out = self._take_bytes(self._lib.docsift_parse_query(raw, len(raw)))
        mv = memoryview(out)
        (n,) = struct.unpack_from("<I", mv, 0)
        off = 4
        items = []
        for _ in range(n):
            text, off = self._unpack_str(mv, off)
            raw_text, off = self._unpack_str(mv, off)
            phrase = mv[off] != 0
            negated = mv[off + 1] != 0
            is_or = mv[off + 2] != 0
            off += 3
            column, off = self._unpack_str(mv, off)
            (near_dist,) = struct.unpack_from("<i", mv, off)
            off += 4
            items.append((text, raw_text, phrase, negated, is_or, column, near_dist))
        return items

    def build_match(
        self,
        terms,
        expansions: dict[str, list[str]] | None = None,
        whole_word: bool = False,
        persian_expand: bool = False,
    ) -> str:
        buf = bytearray(struct.pack("<I", len(terms)))
        for t in terms:
            self._pack_str(buf, t.text)
            self._pack_str(buf, getattr(t, "raw_text", ""))
            buf.append(1 if t.phrase else 0)
            buf.append(1 if t.negated else 0)
            buf.append(1 if t.is_or else 0)
            self._pack_str(buf, t.column or "")
            nd = t.near_dist if t.near_dist is not None else -1
            buf.extend(struct.pack("<i", nd))

        exp_items = list((expansions or {}).items())
        buf.extend(struct.pack("<I", len(exp_items)))
        for k, alts in exp_items:
            self._pack_str(buf, k)
            buf.extend(struct.pack("<I", len(alts)))
            for a in alts:
                self._pack_str(buf, a)
        buf.append(1 if whole_word else 0)
        buf.append(1 if persian_expand else 0)

        raw = bytes(buf)
        return self._take_str(self._lib.docsift_build_match(raw, len(raw)))

    def scan_roots(
        self,
        roots: list[str],
        extensions: list[str] | frozenset[str],
        excluded_dirs: list[str] | set[str],
        max_bytes: int,
    ) -> list[tuple[str, str, int, float]]:
        payload = bytearray()
        payload.extend(self._pack_strs(list(roots)))
        payload.extend(self._pack_strs(list(extensions)))
        payload.extend(self._pack_strs(list(excluded_dirs)))
        raw = bytes(payload)
        out = self._take_bytes(self._lib.docsift_scan_roots(raw, len(raw), max_bytes))
        mv = memoryview(out)
        (count,) = struct.unpack_from("<I", mv, 0)
        off = 4
        items: list[tuple[str, str, int, float]] = []
        for _ in range(count):
            path, off = self._unpack_str(mv, off)
            root, off = self._unpack_str(mv, off)
            size, mtime = struct.unpack_from("<Qd", mv, off)
            off += 16
            items.append((path, root, size, mtime))
        return items

    def diff_signatures(
        self,
        found: list,
        known: dict,
    ) -> tuple[list[int], list[int]]:
        buf = bytearray(struct.pack("<I", len(found)))
        for e in found:
            self._pack_str(buf, str(e.path))
            buf.extend(struct.pack("<Qd", e.size, e.mtime))
        buf.extend(struct.pack("<I", len(known)))
        for path, sig in known.items():
            self._pack_str(buf, path)
            buf.extend(struct.pack("<qdQ", sig.id, sig.mtime, sig.size))
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_diff_signatures(raw, len(raw)))
        mv = memoryview(out)
        (n_pend,) = struct.unpack_from("<I", mv, 0)
        off = 4
        pending = list(struct.unpack_from(f"<{n_pend}I", mv, off)) if n_pend else []
        off += 4 * n_pend
        (n_stale,) = struct.unpack_from("<I", mv, off)
        off += 4
        stale = list(struct.unpack_from(f"<{n_stale}q", mv, off)) if n_stale else []
        return pending, stale

    def parse_text_file(self, path: str, max_chars: int) -> tuple[bool, str, str, str, int]:
        raw = path.encode("utf-8")
        out = self._take_bytes(self._lib.docsift_parse_text_file(raw, len(raw), max_chars))
        mv = memoryview(out)
        ok = mv[0] == 1
        off = 1
        if ok:
            title, off = self._unpack_str(mv, off)
            text, off = self._unpack_str(mv, off)
            chash, off = self._unpack_str(mv, off)
            (wc,) = struct.unpack_from("<Q", mv, off)
            return True, title, text, chash, wc
        err, _ = self._unpack_str(mv, off)
        return False, "", err, "", 0

    def parse_text_batch(
        self, paths: list[str], max_chars: int
    ) -> list[tuple[bool, str, str, str, int]]:
        raw = bytes(self._pack_strs(paths))
        out = self._take_bytes(self._lib.docsift_parse_text_batch(raw, len(raw), max_chars))
        mv = memoryview(out)
        (count,) = struct.unpack_from("<I", mv, 0)
        off = 4
        res: list[tuple[bool, str, str, str, int]] = []
        for _ in range(count):
            ok = mv[off] == 1
            off += 1
            if ok:
                title, off = self._unpack_str(mv, off)
                text, off = self._unpack_str(mv, off)
                chash, off = self._unpack_str(mv, off)
                (wc,) = struct.unpack_from("<Q", mv, off)
                off += 8
                res.append((True, title, text, chash, wc))
            else:
                err, off = self._unpack_str(mv, off)
                res.append((False, "", err, "", 0))
        return res

    def extract_markup(self, xml_or_html: str | bytes, kind: int, max_chars: int) -> tuple[str, str]:
        raw = xml_or_html.encode("utf-8", errors="replace") if isinstance(xml_or_html, str) else xml_or_html
        out = self._take_bytes(self._lib.docsift_extract_markup(raw, len(raw), kind, max_chars))
        mv = memoryview(out)
        title, off = self._unpack_str(mv, 0)
        text, _ = self._unpack_str(mv, off)
        return title, text

    def set_vocab(self, vocab: list[tuple[str, int]]) -> int:
        buf = bytearray(struct.pack("<I", len(vocab)))
        for term, dc in vocab:
            self._pack_str(buf, term)
            buf.extend(struct.pack("<q", dc))
        raw = bytes(buf)
        return int(self._lib.docsift_set_vocab(raw, len(raw)))

    def fuzzy_match(
        self, word: str, vocab: list[tuple[str, int]] | None = None, limit: int = 3
    ) -> list[str]:
        wb = word.encode("utf-8")
        if vocab is None:
            out = self._take_bytes(self._lib.docsift_fuzzy_match(wb, len(wb), None, 0, limit))
        else:
            buf = bytearray(struct.pack("<I", len(vocab)))
            for term, dc in vocab:
                self._pack_str(buf, term)
                buf.extend(struct.pack("<q", dc))
            vraw = bytes(buf)
            out = self._take_bytes(self._lib.docsift_fuzzy_match(wb, len(wb), vraw, len(vraw), limit))
        mv = memoryview(out)
        (count,) = struct.unpack_from("<I", mv, 0)
        off = 4
        matches: list[str] = []
        for _ in range(count):
            t, off = self._unpack_str(mv, off)
            matches.append(t)
        return matches

    @classmethod
    def _pack_terms(cls, terms: list[tuple[str, bool, bool]]) -> bytes:
        buf = bytearray(struct.pack("<I", len(terms)))
        for text, is_phrase, whole_word in terms:
            cls._pack_str(buf, text)
            buf.append(1 if is_phrase else 0)
            buf.append(1 if whole_word else 0)
        return bytes(buf)

    def find_spans(
        self,
        text: str,
        terms: list[tuple[str, bool, bool]],
        max_spans: int = 800,
        case_sensitive: bool = False,
    ) -> list[tuple[int, int]]:
        if not text or not terms:
            return []
        raw = text.encode("utf-8", errors="replace")
        traw = self._pack_terms(terms)
        out = self._take_bytes(
            self._lib.docsift_find_spans(raw, len(raw), traw, len(traw), max_spans, 1 if case_sensitive else 0)
        )
        mv = memoryview(out)
        (count,) = struct.unpack_from("<I", mv, 0)
        spans: list[tuple[int, int]] = []
        off = 4
        for _ in range(count):
            s, e = struct.unpack_from("<II", mv, off)
            off += 8
            spans.append((s, e))
        return spans

    def count_and_snippet(
        self,
        text: str,
        terms: list[tuple[str, bool, bool]],
        case_sensitive: bool = False,
        radius: int = 70,
    ) -> tuple[int, str]:
        if not text:
            return 0, ""
        raw = text.encode("utf-8", errors="replace")
        traw = self._pack_terms(terms)
        out = self._take_bytes(
            self._lib.docsift_count_and_snippet(raw, len(raw), traw, len(traw), 1 if case_sensitive else 0, radius)
        )
        mv = memoryview(out)
        (hits,) = struct.unpack_from("<I", mv, 0)
        snip, _ = self._unpack_str(mv, 4)
        return hits, snip

    def term_freq(self, text: str, stopwords: frozenset[str], top_n: int = 80) -> list[tuple[str, int]]:
        if not text:
            return []
        raw = text.encode("utf-8", errors="replace")
        sw_raw = bytes(self._pack_strs(stopwords))
        out = self._take_bytes(self._lib.docsift_term_freq(raw, len(raw), sw_raw, len(sw_raw), top_n))
        mv = memoryview(out)
        (count,) = struct.unpack_from("<I", mv, 0)
        off = 4
        pairs: list[tuple[str, int]] = []
        for _ in range(count):
            w, off = self._unpack_str(mv, off)
            (freq,) = struct.unpack_from("<I", mv, off)
            off += 4
            pairs.append((w, freq))
        return pairs

    def extract_key_terms(
        self,
        text: str,
        stopwords: frozenset[str],
        doc_counts: dict[str, int],
        total_docs: int,
        count: int = 12,
    ) -> list[str]:
        buf = bytearray()
        self._pack_str(buf, text)
        buf.extend(self._pack_strs(stopwords))
        buf.extend(struct.pack("<I", len(doc_counts)))
        for k, v in doc_counts.items():
            self._pack_str(buf, k)
            buf.extend(struct.pack("<q", v))
        buf.extend(struct.pack("<qI", total_docs, count))
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_extract_key_terms(raw, len(raw)))
        mv = memoryview(out)
        (n,) = struct.unpack_from("<I", mv, 0)
        off = 4
        terms = []
        for _ in range(n):
            w, off = self._unpack_str(mv, off)
            terms.append(w)
        return terms

    # -- Big Data / Multi-GB DB methods -------------------------------------

    def big_cancel_search(self) -> None:
        self._lib.docsift_big_cancel_search()

    def big_cancel_index(self) -> None:
        self._lib.docsift_big_cancel_index()

    def big_index_progress(self) -> tuple[int, int, int]:
        out = self._take_bytes(self._lib.docsift_big_index_progress())
        if len(out) < 24:
            return 0, 0, 0
        return struct.unpack_from("<QQQ", out, 0)

    def big_open(
        self,
        path: str,
        cache_dir: str,
        build_full: bool = False,
        build_bloom: bool = False,
    ) -> dict:
        buf = bytearray()
        self._pack_str(buf, path)
        self._pack_str(buf, cache_dir)
        mode = 2 if build_bloom else (1 if build_full else 0)
        buf.append(mode)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_big_open(raw, len(raw)))
        mv = memoryview(out)
        ok = mv[0] == 1
        if not ok:
            err, _ = self._unpack_str(mv, 1)
            raise RuntimeError(err)
        meta, _ = self._unpack_big_meta(path, mv, 1)
        return meta

    def _unpack_big_meta(self, path: str, mv: memoryview, off: int) -> tuple[dict, int]:
        file_size, total_rows, delim, is_jsonl, fully_indexed, has_bloom, encoding_code, n_headers = (
            struct.unpack_from("<QQBBBBBI", mv, off)
        )
        off += 25
        headers = []
        for _ in range(n_headers):
            h, off = self._unpack_str(mv, off)
            headers.append(h)
        return {
            "path": path,
            "file_size": file_size,
            "total_rows": total_rows,
            "delimiter": chr(delim) if delim else "",
            "is_jsonl": bool(is_jsonl),
            "fully_indexed": bool(fully_indexed),
            "has_bloom": bool(has_bloom),
            "encoding_code": int(encoding_code),
            "headers": headers,
        }, off

    def big_export_decoded(self, path: str, cache_dir: str, out_path: str) -> int:
        buf = bytearray()
        self._pack_str(buf, path)
        self._pack_str(buf, cache_dir)
        self._pack_str(buf, out_path)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_big_export_decoded(raw, len(raw)))
        mv = memoryview(out)
        if mv[0] != 1:
            err, _ = self._unpack_str(mv, 1)
            raise RuntimeError(err)
        (rows,) = struct.unpack_from("<Q", mv, 1)
        return rows

    def mdf_list_tables(self, mdf_path: str, cache_dir: str) -> list[dict]:
        buf = bytearray()
        self._pack_str(buf, mdf_path)
        self._pack_str(buf, cache_dir)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_mdf_list_tables(raw, len(raw)))
        mv = memoryview(out)
        if mv[0] != 1:
            err, _ = self._unpack_str(mv, 1)
            raise RuntimeError(err)
        (n_tbls,) = struct.unpack_from("<I", mv, 1)
        off = 5
        tables: list[dict] = []
        for _ in range(n_tbls):
            vpath, off = self._unpack_str(mv, off)
            tname, off = self._unpack_str(mv, off)
            meta, off = self._unpack_big_meta(vpath, mv, off)
            meta["table_name"] = tname
            tables.append(meta)
        return tables

    def big_open_batch(
        self, paths: list[str], cache_dir: str
    ) -> list[tuple[str, dict | None, str | None]]:
        buf = self._pack_strs(paths)
        self._pack_str(buf, cache_dir)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_big_open_batch(raw, len(raw)))
        mv = memoryview(out)
        (n_res,) = struct.unpack_from("<I", mv, 0)
        off = 4
        res: list[tuple[str, dict | None, str | None]] = []
        for idx in range(n_res):
            p = paths[idx] if idx < len(paths) else ""
            ok = mv[off] == 1
            off += 1
            if ok:
                meta, off = self._unpack_big_meta(p, mv, off)
                res.append((p, meta, None))
            else:
                err, off = self._unpack_str(mv, off)
                res.append((p, None, err))
        return res

    def big_build_all(
        self, paths: list[str], cache_dir: str, build_bloom: bool = True
    ) -> list[dict]:
        buf = self._pack_strs(paths)
        self._pack_str(buf, cache_dir)
        buf.append(1 if build_bloom else 0)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_big_build_all(raw, len(raw)))
        mv = memoryview(out)
        if mv[0] != 1:
            err, _ = self._unpack_str(mv, 1)
            raise RuntimeError(err)
        (n_res,) = struct.unpack_from("<I", mv, 1)
        off = 5
        metas: list[dict] = []
        for idx in range(n_res):
            p = paths[idx] if idx < len(paths) else ""
            meta, off = self._unpack_big_meta(p, mv, off)
            metas.append(meta)
        return metas

    def big_search_poll(self, since_idx: int = 0) -> dict:
        out = self._take_bytes(self._lib.docsift_big_search_poll(max(0, int(since_idx))))
        mv = memoryview(out)
        gen_id, active, bloom_used, bytes_done, bytes_total, blocks_skipped, blocks_total, n_files = struct.unpack_from(
            "<QBBQQQQI", mv, 0
        )
        off = 46
        per_file_hits = list(struct.unpack_from(f"<{n_files}Q", mv, off)) if n_files else []
        off += 8 * n_files
        total_hits, n_new = struct.unpack_from("<II", mv, off)
        off += 8
        new_hits: list[tuple[int, int, int, list[str]]] = []
        for _ in range(n_new):
            f_idx, rnum, boff, n_cells = struct.unpack_from("<IQQI", mv, off)
            off += 24
            cells = []
            for _ in range(n_cells):
                c, off = self._unpack_str(mv, off)
                cells.append(c)
            new_hits.append((f_idx, rnum, boff, cells))
        return {
            "gen_id": gen_id,
            "active": bool(active),
            "bloom_used": bool(bloom_used),
            "bytes_done": bytes_done,
            "bytes_total": bytes_total,
            "blocks_skipped": blocks_skipped,
            "blocks_total": blocks_total,
            "per_file_hits": per_file_hits,
            "total_hits": total_hits,
            "new_hits": new_hits,
        }

    def big_read_rows(self, path: str, start_row: int, count: int) -> list[tuple[int, list[str]]]:
        raw = path.encode("utf-8")
        out = self._take_bytes(self._lib.docsift_big_read_rows(raw, len(raw), start_row, count))
        mv = memoryview(out)
        ok = mv[0] == 1
        if not ok:
            err, _ = self._unpack_str(mv, 1)
            raise RuntimeError(err)
        (n_rows,) = struct.unpack_from("<I", mv, 1)
        off = 5
        rows: list[tuple[int, list[str]]] = []
        for _ in range(n_rows):
            rnum, n_cells = struct.unpack_from("<QI", mv, off)
            off += 12
            cells = []
            for _ in range(n_cells):
                c, off = self._unpack_str(mv, off)
                cells.append(c)
            rows.append((rnum, cells))
        return rows

    def big_search(
        self,
        paths: list[str],
        cache_dir: str,
        query: str,
        col_filter: str = "",
        case_sensitive: bool = False,
        whole_word: bool = False,
        regex_mode: bool = False,
        max_results: int = 500,
    ) -> tuple[int, list[tuple[int, int, int, list[str]]]]:
        buf = self._pack_strs(paths)
        self._pack_str(buf, cache_dir)
        self._pack_str(buf, query)
        self._pack_str(buf, col_filter)
        buf.append(1 if case_sensitive else 0)
        buf.append(1 if whole_word else 0)
        buf.append(1 if regex_mode else 0)
        buf.extend(struct.pack("<I", max_results))
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_big_search(raw, len(raw)))
        mv = memoryview(out)
        ok = mv[0] == 1
        if not ok:
            err, _ = self._unpack_str(mv, 1)
            raise RuntimeError(err)
        bytes_scanned, n_hits = struct.unpack_from("<QI", mv, 1)
        off = 13
        hits: list[tuple[int, int, int, list[str]]] = []
        for _ in range(n_hits):
            f_idx, rnum, boff, n_cells = struct.unpack_from("<IQQI", mv, off)
            off += 24
            cells = []
            for _ in range(n_cells):
                c, off = self._unpack_str(mv, off)
                cells.append(c)
            hits.append((f_idx, rnum, boff, cells))
        return bytes_scanned, hits

    def big_save_edits(
        self,
        path: str,
        cache_dir: str,
        edits: list[tuple[int, list[str]]],
    ) -> int:
        buf = bytearray()
        self._pack_str(buf, path)
        self._pack_str(buf, cache_dir)
        buf.extend(struct.pack("<I", len(edits)))
        for row_num, cells in edits:
            buf.extend(struct.pack("<QI", int(row_num), len(cells)))
            for c in cells:
                self._pack_str(buf, c)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_big_save_edits(raw, len(raw)))
        mv = memoryview(out)
        if mv[0] != 1:
            err, _ = self._unpack_str(mv, 1)
            raise RuntimeError(err)
        (cnt,) = struct.unpack_from("<Q", mv, 1)
        return cnt

    def batch_regex_search(
        self,
        pattern: str,
        case_sensitive: bool,
        whole_word: bool,
        limit: int,
        docs: list[tuple[int, str, str]],
    ) -> tuple[bool, list[tuple[int, int, str]]]:
        buf = bytearray()
        self._pack_str(buf, pattern)
        buf.append(1 if case_sensitive else 0)
        buf.append(1 if whole_word else 0)
        buf.extend(struct.pack("<II", max(0, int(limit)), len(docs)))
        for did, name, body in docs:
            buf.extend(struct.pack("<q", int(did)))
            self._pack_str(buf, name)
            self._pack_str(buf, body)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_batch_regex_search(raw, len(raw)))
        mv = memoryview(out)
        supported = mv[0] == 1
        (n_hits,) = struct.unpack_from("<I", mv, 1)
        off = 5
        hits: list[tuple[int, int, str]] = []
        for _ in range(n_hits):
            did, cnt = struct.unpack_from("<qI", mv, off)
            off += 12
            snip, off = self._unpack_str(mv, off)
            hits.append((did, cnt, snip))
        return supported, hits

    def batch_count_and_snippet(
        self,
        specs: list[tuple[str, bool, bool]],
        case_sensitive: bool,
        max_words: int,
        docs: list[tuple[int, str]],
    ) -> list[tuple[int, int, str]]:
        buf = bytearray()
        buf.append(1 if case_sensitive else 0)
        buf.extend(struct.pack("<II", max_words, len(specs)))
        for text, phrase, whole in specs:
            self._pack_str(buf, text)
            buf.append(1 if phrase else 0)
            buf.append(1 if whole else 0)
        buf.extend(struct.pack("<I", len(docs)))
        for did, text in docs:
            buf.extend(struct.pack("<q", int(did)))
            self._pack_str(buf, text)
        raw = bytes(buf)
        out = self._take_bytes(self._lib.docsift_batch_count_and_snippet(raw, len(raw)))
        mv = memoryview(out)
        (n_hits,) = struct.unpack_from("<I", mv, 0)
        off = 4
        res: list[tuple[int, int, str]] = []
        for _ in range(n_hits):
            did, cnt = struct.unpack_from("<qI", mv, off)
            off += 12
            snip, off = self._unpack_str(mv, off)
            res.append((did, cnt, snip))
        return res


def _load_core() -> _NativeCore | None:
    path = _find_library()
    if path is None:
        return None
    try:
        core = _NativeCore(path)
        log.info("Loaded Rust docsift_core v%s from %s", core.version(), path.name)
        return core
    except Exception as exc:
        log.warning("Could not load Rust core (%s); falling back to Python", exc)
        return None


CORE: _NativeCore | None = _load_core()


def has_rust_core() -> bool:
    return CORE is not None
