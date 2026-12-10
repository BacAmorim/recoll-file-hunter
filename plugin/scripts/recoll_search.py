#!/usr/bin/python3
"""Zero-dependency CLI wrapper around python3-recoll for Antigravity semantic search."""

import argparse
from datetime import datetime, timezone
import difflib
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any
import unicodedata
from urllib.parse import unquote, urlsplit

from recoll import rclextract, recoll


MAX_EXCERPT_CHARS_CAP = 8000
MIN_EXCERPT_CHARS_CAP = 200
DEFAULT_EXCERPT_CHARS = 3500
DEFAULT_RRF_K = 60
TITLE_MATCH_THRESHOLD = 0.65
DEFAULT_PREFERRED_EXT_BOOST = 1.35

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_QUERY_TOKEN_RE = re.compile(
    r'\s+|(\(|\)|-?"[^"]*"(?:p\d+)?|[^\s()]+)'
)
_FIELD_PREFIX_RE = re.compile(r"^-?[a-zA-Z_][a-zA-Z0-9_]*:")
_DATE_RE = re.compile(r"^\d{4}(?:-\d{2}(?:-\d{2})?)?$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def resolve_confdir(confdir: str | None) -> str:
    """Resolve the effective Recoll configuration directory."""
    if confdir:
        return os.path.expanduser(confdir)
    env_dir = os.environ.get("RECOLL_CONFDIR")
    if env_dir:
        return os.path.expanduser(env_dir)
    return os.path.expanduser("~/.recoll")


def parse_recoll_conf(confdir: str) -> dict[str, Any]:
    """Parse topdirs and indexstemminglanguages from <confdir>/recoll.conf."""
    conf_path = os.path.join(confdir, "recoll.conf")
    result: dict[str, Any] = {
        "topdirs": [],
        "stemming_languages": ["english"],
    }
    if not os.path.isfile(conf_path):
        return result

    logical_lines: list[str] = []
    buffer = ""
    with open(conf_path, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.rstrip("\r\n")
            stripped = line.strip()
            if not buffer and (not stripped or stripped.startswith("#")):
                continue
            if line.endswith("\\"):
                buffer += line[:-1] + " "
            else:
                buffer += line
                logical_lines.append(buffer)
                buffer = ""
    if buffer:
        logical_lines.append(buffer)

    for line in logical_lines:
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().lower()
        value = value.strip()
        if key == "topdirs":
            try:
                result["topdirs"] = shlex.split(value)
            except ValueError:
                result["topdirs"] = value.split()
        elif key == "indexstemminglanguages":
            langs = [tok.strip().lower() for tok in value.split() if tok.strip()]
            if langs:
                result["stemming_languages"] = langs

    return result


def clean_snippet_html(raw: str | None) -> str:
    """Strip Recoll highlight HTML tags, unescape entities, and normalize spaces."""
    if not raw:
        return ""
    no_tags = _HTML_TAG_RE.sub("", raw)
    unescaped = html.unescape(no_tags)
    return _WHITESPACE_RE.sub(" ", unescaped).strip()


def format_mtime(raw_mtime: Any) -> str | None:
    """Convert Recoll's zero-padded UNIX timestamp string to YYYY-MM-DD (UTC)."""
    if raw_mtime is None or raw_mtime == "":
        return None
    try:
        ts = int(str(raw_mtime).strip())
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _parse_mtime_ts(raw_mtime: Any) -> int:
    if raw_mtime is None or raw_mtime == "":
        return 0
    try:
        return max(0, int(str(raw_mtime).strip()))
    except (TypeError, ValueError):
        return 0


def _mtime_sort_val(doc: dict[str, Any]) -> int:
    ts = doc.get("_mtime_ts")
    if isinstance(ts, int) and ts > 0:
        return ts
    mtime_str = doc.get("mtime") or ""
    if isinstance(mtime_str, str) and mtime_str:
        try:
            dt = datetime.strptime(mtime_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            pass
    return 0


def url_to_path(url: str | None) -> str | None:
    """Convert a file:// URL into an unquoted local filesystem path."""
    if not url or not url.startswith("file://"):
        return None
    parsed = urlsplit(url)
    return unquote(parsed.path)


def extract_lyx_title(path: str | None, max_bytes: int = 16384) -> str:
    """Extract the document title from a .lyx file's \\begin_layout Title block."""
    if not path or not path.lower().endswith(".lyx") or not os.path.isfile(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(max_bytes)
    except OSError:
        return ""

    lines = head.splitlines()
    in_title = False
    inset_depth = 0
    parts: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not in_title:
            if stripped == "\\begin_layout Title":
                in_title = True
            continue

        if stripped.startswith("\\begin_inset"):
            inset_depth += 1
            continue
        if stripped == "\\end_inset":
            inset_depth = max(0, inset_depth - 1)
            continue
        if inset_depth > 0:
            continue
        if stripped == "\\end_layout":
            break
        if stripped.startswith("\\"):
            if stripped == "\\newline":
                parts.append(" ")
            continue
        if stripped:
            parts.append(stripped)

    return _WHITESPACE_RE.sub(" ", " ".join(parts)).strip()


def find_companion_pdf(path: str | None) -> str | None:
    """Return sibling .pdf path if a .lyx file has an exported PDF next to it."""
    if not path or not path.lower().endswith(".lyx"):
        return None
    candidate = os.path.splitext(path)[0] + ".pdf"
    return candidate if os.path.isfile(candidate) else None


def _normalize_for_match(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM_RE.sub(" ", ascii_only.lower()).strip()


def _tokenize_for_match(text: str) -> list[str]:
    norm = _normalize_for_match(text)
    if not norm:
        return []
    tokens = norm.split()
    filtered = [t for t in tokens if len(t) > 1]
    return filtered if filtered else tokens


def score_title_match(title_text: str, title_hint: str) -> float:
    """Score fuzzy overlap between an extracted document title and a user title hint."""
    title_tokens = _tokenize_for_match(title_text)
    hint_tokens = _tokenize_for_match(title_hint)
    if not title_tokens or not hint_tokens:
        return 0.0

    best_scores: list[float] = []
    for ht in hint_tokens:
        best = 0.0
        for tt in title_tokens:
            if ht == tt or (len(ht) >= 3 and ht in tt):
                best = 1.0
                break
            ratio = difflib.SequenceMatcher(None, ht, tt).ratio()
            if ratio > best:
                best = ratio
        best_scores.append(best)

    avg = sum(best_scores) / len(best_scores)
    return avg if avg >= TITLE_MATCH_THRESHOLD else 0.0


def _sanitize_ext(ext: str) -> str:
    cleaned = ext.strip().lstrip(".").lower()
    return re.sub(r"[^a-z0-9_+-]", "", cleaned)


def parse_ext_list(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Parse comma/space/semicolon-separated or list-valued extensions into unique clean names."""
    if raw is None:
        return []
    tokens: list[str] = []
    if isinstance(raw, str):
        tokens = re.split(r"[\s,;]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, str):
                tokens.extend(re.split(r"[\s,;]+", item))
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        clean = _sanitize_ext(tok)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def resolve_ext_preferences(
    restrict_exts: str | list[str] | tuple[str, ...] | None,
    prefer_exts: str | list[str] | tuple[str, ...] | None,
) -> tuple[list[str], list[str], list[str]]:
    """Apply Strict Restrict semantics: return (restrict, effective_prefer, excluded_prefer)."""
    restrict = parse_ext_list(restrict_exts)
    prefer = parse_ext_list(prefer_exts)
    if not restrict:
        return [], prefer, []
    restrict_set = set(restrict)
    effective_prefer = [e for e in prefer if e in restrict_set]
    excluded_prefer = [e for e in prefer if e not in restrict_set]
    return restrict, effective_prefer, excluded_prefer


def _extract_doc_ext(doc: dict[str, Any]) -> str:
    raw = doc.get("path") or doc.get("filename") or ""
    ext = os.path.splitext(raw)[1]
    return _sanitize_ext(ext) if ext else ""


def _escape_quotes(text: str) -> str:
    return text.replace('"', '\\"').strip()


def merge_filters(
    base_filters: dict[str, Any] | None, query_item: dict[str, Any] | None
) -> dict[str, Any]:
    """Merge per-query ext/filters overrides onto top-level batch filters."""
    merged: dict[str, Any] = dict(base_filters or {})
    if not isinstance(query_item, dict):
        return merged
    item_filters = query_item.get("filters")
    if isinstance(item_filters, dict):
        merged.update(item_filters)
    if "ext" in query_item and query_item["ext"]:
        merged["ext"] = query_item["ext"]
    return merged


def build_filter_clause(filters: dict[str, Any] | None) -> str:
    """Build a Recoll query filter suffix from structured filter parameters."""
    if not filters:
        return ""
    clauses: list[str] = []

    exts_raw = filters.get("ext")
    if isinstance(exts_raw, str):
        exts_raw = [exts_raw]
    if exts_raw:
        exts = [_sanitize_ext(e) for e in exts_raw if _sanitize_ext(e)]
        if len(exts) == 1:
            clauses.append(f"ext:{exts[0]}")
        elif len(exts) > 1:
            clauses.append("(" + " OR ".join(f"ext:{e}" for e in exts) + ")")

    mime_raw = filters.get("mime")
    if isinstance(mime_raw, str):
        mime_raw = [mime_raw]
    if mime_raw:
        mimes = [re.sub(r"\s+", "", m.strip()) for m in mime_raw if m and m.strip()]
        if len(mimes) == 1:
            clauses.append(f"mime:{mimes[0]}")
        elif len(mimes) > 1:
            clauses.append("(" + " OR ".join(f"mime:{m}" for m in mimes) + ")")

    dir_val = (filters.get("dir") or "").strip()
    if dir_val:
        clauses.append(f'dir:"{_escape_quotes(os.path.expanduser(dir_val))}"')

    author_val = (filters.get("author") or "").strip()
    if author_val:
        clauses.append(f'author:"{_escape_quotes(author_val)}"')

    date_from = (filters.get("date_from") or "").strip()
    date_to = (filters.get("date_to") or "").strip()
    if date_from and not _DATE_RE.match(date_from):
        raise ValueError(f"Invalid date_from format '{date_from}'; expected YYYY or YYYY-MM-DD")
    if date_to and not _DATE_RE.match(date_to):
        raise ValueError(f"Invalid date_to format '{date_to}'; expected YYYY or YYYY-MM-DD")
    if date_from or date_to:
        clauses.append(f"date:{date_from}/{date_to}")

    return " ".join(clauses)


def apply_field_scope(query: str, field: str | None) -> str:
    """Scope positive terms/phrases in a Recoll query to title, filename, or body."""
    q = (query or "").strip()
    scope = (field or "any").strip().lower()
    if not q or scope in ("any", "body"):
        return q

    if scope not in ("title", "filename", "body_only"):
        raise ValueError(f"Unsupported field scope: {field}")

    tokens = [m.group(1) for m in _QUERY_TOKEN_RE.finditer(q) if m.group(1)]
    out: list[str] = []
    extra_exclusions: list[str] = []

    for tok in tokens:
        if tok in ("(", ")", "OR", "AND"):
            out.append(tok)
            continue
        if tok.startswith("-") or _FIELD_PREFIX_RE.match(tok):
            out.append(tok)
            continue
        if scope in ("title", "filename"):
            out.append(f"{scope}:{tok}")
        elif scope == "body_only":
            out.append(tok)
            extra_exclusions.append(f"-title:{tok}")

    if extra_exclusions:
        return " ".join(out + extra_exclusions)
    return " ".join(out)


def extract_doc_metadata(doc: Any) -> dict[str, Any]:
    """Extract normalized document metadata from a Recoll Doc object."""
    url = getattr(doc, "url", "") or ""
    path = url_to_path(url)
    raw_size = getattr(doc, "fbytes", None)
    size: int | None = None
    if raw_size not in (None, ""):
        try:
            size = int(raw_size)
        except (TypeError, ValueError):
            size = None

    raw_mtime = getattr(doc, "mtime", None)
    return {
        "udi": getattr(doc, "rcludi", "") or "",
        "url": url,
        "path": path,
        "folder": os.path.dirname(path) if path else None,
        "ipath": getattr(doc, "ipath", "") or "",
        "title": (getattr(doc, "title", "") or "").strip(),
        "author": (getattr(doc, "author", "") or "").strip(),
        "mtype": getattr(doc, "mtype", "") or "",
        "mtime": format_mtime(raw_mtime),
        "_mtime_ts": _parse_mtime_ts(raw_mtime),
        "size": size,
        "filename": getattr(doc, "filename", "") or "",
        "relevancyrating": getattr(doc, "relevancyrating", "") or "",
        "sig": getattr(doc, "sig", "") or "",
    }


def collect_snippets(
    query_obj: Any, doc: Any, max_snippets: int = 3, ctx_words: int = 20
) -> list[dict[str, Any]]:
    """Collect cleaned, deduplicated snippets (with abstract fallback) from Recoll."""
    if max_snippets <= 0:
        return []

    snippets: list[dict[str, Any]] = []
    seen_texts: set[str] = set()

    try:
        raw_snips = query_obj.getsnippets(
            doc, maxoccs=max_snippets, ctxwords=ctx_words, sortbypage=True
        )
    except Exception:
        raw_snips = []

    for item in raw_snips or []:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        page, term, raw_html = item[0], item[1], item[2]
        text = clean_snippet_html(raw_html)
        if not text:
            continue
        norm = text.lower()
        if norm in seen_texts:
            continue
        seen_texts.add(norm)
        snippets.append(
            {
                "page": page if isinstance(page, int) and page > 0 else None,
                "term": term or "",
                "text": text,
            }
        )
        if len(snippets) >= max_snippets:
            break

    if not snippets:
        try:
            abstract_raw = query_obj.makedocabstract(doc)
        except Exception:
            abstract_raw = ""
        abstract_clean = clean_snippet_html(abstract_raw)
        if abstract_clean:
            if len(abstract_clean) > 320:
                abstract_clean = abstract_clean[:317].rstrip() + "..."
            snippets.append({"page": None, "term": "", "text": abstract_clean})

    return snippets


def _canonical_sort_key(doc: dict[str, Any]) -> tuple[int, int, int, str]:
    path = doc.get("path") or doc.get("url") or ""
    is_backup = 1 if "backup" in path.lower() else 0
    return (is_backup, -_mtime_sort_val(doc), len(path), path)


def _dup_group_key(doc: dict[str, Any]) -> tuple[str, int] | None:
    filename = doc.get("filename") or ""
    size = doc.get("size")
    ipath = doc.get("ipath") or ""
    if filename and size is not None and not ipath:
        return (filename, size)
    return None


def _enrich_doc_title_and_companion(
    doc_out: dict[str, Any], enrich_titles: bool = True
) -> None:
    title = (doc_out.get("title") or "").strip()
    path = doc_out.get("path")
    if title:
        doc_out.setdefault("title_source", "recoll_meta")
    elif enrich_titles and path and path.lower().endswith(".lyx"):
        extracted = extract_lyx_title(path)
        if extracted:
            doc_out["title"] = extracted
            doc_out["title_source"] = "lyx_header"
        else:
            doc_out["title_source"] = ""
    else:
        doc_out["title_source"] = ""

    companion = find_companion_pdf(path)
    if companion:
        doc_out["companion_pdf"] = companion


def _strip_internal_fields(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def fuse_rrf(
    per_query_hits: list[dict[str, Any]],
    k: int = DEFAULT_RRF_K,
    collapse_dups: bool = True,
    top_k: int = 25,
    max_snippets: int = 3,
    title_hint: str = "",
    enrich_titles: bool = True,
    preferred_ext: list[str] | None = None,
    preferred_ext_boost: float = DEFAULT_PREFERRED_EXT_BOOST,
) -> list[dict[str, Any]]:
    """Deduplicate by UDI (and optionally file copies) and merge via weighted RRF."""
    by_udi: dict[str, dict[str, Any]] = {}

    for qbatch in per_query_hits:
        q_idx = qbatch["query_index"]
        weight = float(qbatch.get("weight", 1.0))
        for rank, doc in qbatch.get("hits", []):
            udi = doc.get("udi") or doc.get("url")
            if not udi:
                continue
            entry = by_udi.get(udi)
            if entry is None:
                entry = {
                    "doc": dict(doc),
                    "best_rank_by_q": {},
                    "weights_by_q": {},
                    "snippets": [],
                    "seen_snips": set(),
                    "dup_paths": list(doc.get("duplicate_paths") or []),
                }
                by_udi[udi] = entry
            else:
                for dp in doc.get("duplicate_paths") or []:
                    if dp not in entry["dup_paths"]:
                        entry["dup_paths"].append(dp)

            prev_rank = entry["best_rank_by_q"].get(q_idx)
            if prev_rank is None or rank < prev_rank:
                entry["best_rank_by_q"][q_idx] = rank
                entry["weights_by_q"][q_idx] = weight

            for snip in doc.get("snippets", []):
                norm = snip["text"].lower()
                if norm not in entry["seen_snips"] and len(entry["snippets"]) < max_snippets:
                    entry["seen_snips"].add(norm)
                    entry["snippets"].append(snip)

    if collapse_dups:
        grouped: dict[Any, list[dict[str, Any]]] = {}
        for udi, entry in by_udi.items():
            gkey = _dup_group_key(entry["doc"])
            key = ("dup", gkey) if gkey is not None else ("udi", udi)
            grouped.setdefault(key, []).append(entry)

        merged_entries: list[dict[str, Any]] = []
        for entries in grouped.values():
            entries.sort(key=lambda e: _canonical_sort_key(e["doc"]))
            primary = entries[0]
            dup_paths: list[str] = list(primary["dup_paths"])
            primary_path = primary["doc"].get("path") or primary["doc"].get("url")
            for other in entries[1:]:
                p = other["doc"].get("path") or other["doc"].get("url")
                if p and p != primary_path and p not in dup_paths:
                    dup_paths.append(p)
                for dp in other["dup_paths"]:
                    if dp != primary_path and dp not in dup_paths:
                        dup_paths.append(dp)
                for q_idx, rank in other["best_rank_by_q"].items():
                    prev = primary["best_rank_by_q"].get(q_idx)
                    if prev is None or rank < prev:
                        primary["best_rank_by_q"][q_idx] = rank
                        primary["weights_by_q"][q_idx] = other["weights_by_q"][q_idx]
                for snip in other["snippets"]:
                    norm = snip["text"].lower()
                    if (
                        norm not in primary["seen_snips"]
                        and len(primary["snippets"]) < max_snippets
                    ):
                        primary["seen_snips"].add(norm)
                        primary["snippets"].append(snip)

            if dup_paths:
                primary["doc"]["duplicate_count"] = len(dup_paths)
                primary["doc"]["duplicate_paths"] = dup_paths[:3]
            merged_entries.append(primary)
    else:
        merged_entries = list(by_udi.values())

    ranked: list[dict[str, Any]] = []
    hint_clean = (title_hint or "").strip()
    pref_set = set(parse_ext_list(preferred_ext))
    try:
        ext_boost = max(1.0, min(float(preferred_ext_boost), 3.0))
    except (TypeError, ValueError):
        ext_boost = DEFAULT_PREFERRED_EXT_BOOST
    for entry in merged_entries:
        score = 0.0
        matched_queries: list[dict[str, Any]] = []
        for q_idx in sorted(entry["best_rank_by_q"]):
            rank = entry["best_rank_by_q"][q_idx]
            weight = entry["weights_by_q"][q_idx]
            score += weight / (k + rank)
            matched_queries.append({"query_index": q_idx, "rank": rank})

        doc_out = _strip_internal_fields(entry["doc"])
        doc_out.pop("snippets", None)
        _enrich_doc_title_and_companion(doc_out, enrich_titles=enrich_titles)

        if hint_clean and doc_out.get("title"):
            t_score = score_title_match(doc_out["title"], hint_clean)
            if t_score > 0.0:
                doc_out["title_match_score"] = round(t_score, 3)
                score *= 1.0 + 2.0 * t_score

        if pref_set and _extract_doc_ext(doc_out) in pref_set:
            doc_out["preferred_ext_match"] = True
            score *= ext_boost

        doc_out["rrf_score"] = round(score, 6)
        doc_out["matched_queries"] = matched_queries
        doc_out["snippets"] = entry["snippets"]
        ranked.append(doc_out)

    ranked.sort(
        key=lambda d: (-d["rrf_score"], -len(d["matched_queries"]), d.get("path") or "")
    )
    return ranked[:top_k]


def slice_excerpt_windows(
    text: str,
    terms: list[str] | None = None,
    offset: int = 0,
    max_chars: int = DEFAULT_EXCERPT_CHARS,
) -> dict[str, Any]:
    """Slice either term-centered windows or an offset span up to max_chars."""
    capped = min(max(int(max_chars), MIN_EXCERPT_CHARS_CAP), MAX_EXCERPT_CHARS_CAP)
    total_chars = len(text)
    clean_terms = [t.strip() for t in (terms or []) if t and t.strip()]

    if clean_terms and total_chars > 0:
        matches_by_term: list[list[tuple[int, int, str]]] = []
        lower_text = text.lower()
        for term in clean_terms:
            t_low = term.lower()
            positions: list[tuple[int, int, str]] = []
            start = 0
            while len(positions) < 20:
                idx = lower_text.find(t_low, start)
                if idx == -1:
                    break
                positions.append((idx, idx + len(term), term))
                start = idx + max(len(term), 1)
            if positions:
                matches_by_term.append(positions)

        if matches_by_term:
            selected_positions: list[tuple[int, int, str]] = []
            max_depth = max(len(lst) for lst in matches_by_term)
            for depth in range(max_depth):
                for lst in matches_by_term:
                    if depth < len(lst):
                        selected_positions.append(lst[depth])

            target_windows = min(max(len(matches_by_term) * 2, 3), 6)
            half_win = max(120, (capped // target_windows) // 2)

            raw_spans: list[tuple[int, int, str]] = []
            for m_start, m_end, term in selected_positions:
                w_start = max(0, m_start - half_win)
                w_end = min(total_chars, m_end + half_win)
                if any(not (w_end <= s or w_start >= e) for s, e, _ in raw_spans):
                    continue
                raw_spans.append((w_start, w_end, term))
                if len(raw_spans) >= target_windows:
                    break

            raw_spans.sort(key=lambda x: x[0])
            windows: list[dict[str, Any]] = []
            used_chars = 0
            for w_start, w_end, term in raw_spans:
                remaining = capped - used_chars
                if remaining <= 40:
                    break
                span_text = text[w_start:w_end]
                if len(span_text) > remaining:
                    span_text = span_text[:remaining]
                    w_end = w_start + len(span_text)
                used_chars += len(span_text)
                windows.append(
                    {
                        "start_char": w_start,
                        "end_char": w_end,
                        "matched_term": term,
                        "text": _WHITESPACE_RE.sub(" ", span_text).strip(),
                    }
                )

            return {
                "mode": "term_windows",
                "total_chars": total_chars,
                "returned_chars": sum(len(w["text"]) for w in windows),
                "windows": windows,
            }

    safe_offset = max(0, min(int(offset), total_chars))
    chunk = text[safe_offset : safe_offset + capped]
    cleaned_chunk = _WHITESPACE_RE.sub(" ", chunk).strip()
    return {
        "mode": "offset_slice",
        "offset": safe_offset,
        "total_chars": total_chars,
        "returned_chars": len(cleaned_chunk),
        "truncated": (safe_offset + capped) < total_chars,
        "windows": [
            {
                "start_char": safe_offset,
                "end_char": safe_offset + len(chunk),
                "matched_term": None,
                "text": cleaned_chunk,
            }
        ],
    }


def _connect_db(confdir: str, extra_dbs: list[str] | None = None) -> Any:
    kwargs: dict[str, Any] = {"confdir": confdir}
    if extra_dbs:
        kwargs["extra_dbs"] = [os.path.expanduser(d) for d in extra_dbs]
    return recoll.connect(**kwargs)


def _get_date_span(confdir: str) -> dict[str, Any]:
    cmd = ["recollq", "-c", confdir, "-P"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        raw = (proc.stdout or "").strip()
    except Exception as exc:
        return {"raw": "", "min_year": None, "max_year": None, "error": str(exc)}

    m = re.search(r"Min year\s+(\d{4})\s+Max year\s+(\d{4})", raw)
    if m:
        return {"raw": raw, "min_year": int(m.group(1)), "max_year": int(m.group(2))}
    return {"raw": raw, "min_year": None, "max_year": None}


def run_info(
    confdir: str | None = None, extra_dbs: list[str] | None = None
) -> dict[str, Any]:
    """Return Recoll index metadata, date span, topdirs, and stemming languages."""
    resolved = resolve_confdir(confdir)
    conf = parse_recoll_conf(resolved)
    db = _connect_db(resolved, extra_dbs)
    try:
        q = db.query()
        doc_count = q.execute("mime:*")
    finally:
        db.close()

    recoll_version = ""
    try:
        proc = subprocess.run(
            ["recollq", "-v"], capture_output=True, text=True, timeout=5, check=False
        )
        recoll_version = (proc.stdout or proc.stderr or "").strip()
    except Exception:
        pass

    return {
        "confdir": resolved,
        "recoll_version": recoll_version,
        "doc_count": doc_count,
        "date_span": _get_date_span(resolved),
        "topdirs": conf["topdirs"],
        "stemming_languages": conf["stemming_languages"],
    }


def cmd_info(args: argparse.Namespace) -> dict[str, Any]:
    return run_info(confdir=args.confdir, extra_dbs=args.extra_db)


def _normalize_batch_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.stdin_json:
        raw = sys.stdin.read()
        if not raw.strip():
            raise ValueError("Expected JSON payload on stdin, got empty input")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("Stdin JSON payload must be an object")
        return payload

    if not args.query:
        raise ValueError("Provide either --stdin-json or at least one -q/--query")

    filters: dict[str, Any] = {}
    if args.ext:
        filters["ext"] = args.ext
    if args.mime:
        filters["mime"] = args.mime
    if args.dir:
        filters["dir"] = args.dir
    if args.author:
        filters["author"] = args.author
    if args.date_from:
        filters["date_from"] = args.date_from
    if args.date_to:
        filters["date_to"] = args.date_to

    queries = [
        {
            "query": q,
            "weight": 1.0,
            "stemlang": args.stemlang,
            "field": args.field,
        }
        for q in args.query
    ]
    payload: dict[str, Any] = {
        "queries": queries,
        "filters": filters,
        "title_hint": args.title_hint or "",
        "per_query": args.per_query,
        "top_k": args.top_k,
        "snippets": args.snippets,
        "ctx_words": args.ctx_words,
        "collapse_dups": not args.no_collapse_dups,
    }
    if getattr(args, "prefer_ext", None):
        payload["preferred_ext"] = parse_ext_list(args.prefer_ext)
    return payload


def _execute_single_query(
    db: Any,
    query_str: str,
    stemlang: str | None,
    limit: int,
    max_snippets: int,
    ctx_words: int,
    sort_by: str | None = None,
    sort_desc: bool = True,
    collect_snips: bool = True,
    collapse_dups: bool = False,
) -> tuple[int, Any, list[tuple[int, dict[str, Any], Any]]]:
    q = db.query()
    if sort_by and sort_by != "relevancyrating":
        q.sortby(sort_by, ascending=not sort_desc)

    if stemlang is None or stemlang == "":
        est_hits = q.execute(query_str, stemming=0)
    else:
        est_hits = q.execute(query_str, stemming=1, stemlang=stemlang)

    max_scan = (
        min(est_hits, max(limit * 4, 80), 200)
        if collapse_dups
        else min(est_hits, limit)
    )

    hits: list[tuple[int, dict[str, Any], Any]] = []
    seen_groups: dict[tuple[str, int], int] = {}

    for idx in range(max_scan):
        doc = q.fetchone()
        if doc is None:
            break
        meta = extract_doc_metadata(doc)
        rank = idx + 1

        if collapse_dups:
            gkey = _dup_group_key(meta)
            if gkey is not None and gkey in seen_groups:
                existing_idx = seen_groups[gkey]
                existing_rank, existing_meta, existing_doc = hits[existing_idx]
                existing_path = existing_meta.get("path") or existing_meta.get("url")
                new_path = meta.get("path") or meta.get("url")
                dup_list = list(existing_meta.get("duplicate_paths") or [])

                if _canonical_sort_key(meta) < _canonical_sort_key(existing_meta):
                    if existing_path and existing_path != new_path and existing_path not in dup_list:
                        dup_list.append(existing_path)
                    meta["duplicate_paths"] = dup_list
                    meta["duplicate_count"] = len(dup_list)
                    if collect_snips:
                        meta["snippets"] = collect_snippets(
                            q, doc, max_snippets=max_snippets, ctx_words=ctx_words
                        )
                    hits[existing_idx] = (existing_rank, meta, doc)
                else:
                    if new_path and new_path != existing_path and new_path not in dup_list:
                        dup_list.append(new_path)
                    existing_meta["duplicate_paths"] = dup_list
                    existing_meta["duplicate_count"] = len(dup_list)
                continue

            if gkey is not None:
                seen_groups[gkey] = len(hits)

        if collect_snips:
            meta["snippets"] = collect_snippets(
                q, doc, max_snippets=max_snippets, ctx_words=ctx_words
            )
        hits.append((rank, meta, doc))
        if len(hits) >= limit:
            break

    return est_hits, q, hits


def _populate_deferred_snippets(
    fused: list[dict[str, Any]],
    query_objs_by_idx: dict[int, Any],
    raw_docs_by_key: dict[tuple[int, str], Any],
    max_snippets: int,
    ctx_words: int,
) -> None:
    if max_snippets <= 0:
        return
    for doc_out in fused:
        udi = doc_out.get("udi") or doc_out.get("url") or ""
        snips: list[dict[str, Any]] = []
        seen: set[str] = set()
        for mq in doc_out.get("matched_queries", []):
            q_idx = mq["query_index"]
            q_obj = query_objs_by_idx.get(q_idx)
            raw_doc = raw_docs_by_key.get((q_idx, udi))
            if q_obj is None or raw_doc is None:
                continue
            for s in collect_snippets(
                q_obj, raw_doc, max_snippets=max_snippets, ctx_words=ctx_words
            ):
                norm = s["text"].lower()
                if norm not in seen:
                    seen.add(norm)
                    snips.append(s)
                    if len(snips) >= max_snippets:
                        break
            if len(snips) >= max_snippets:
                break
        doc_out["snippets"] = snips


def run_batch_search(
    payload: dict[str, Any],
    confdir: str | None = None,
    extra_dbs: list[str] | None = None,
) -> dict[str, Any]:
    """Run one or more Recoll queries, optionally sorting single queries or fusing via RRF."""
    resolved = resolve_confdir(confdir)

    raw_queries = payload.get("queries") or []
    if not isinstance(raw_queries, list) or not raw_queries:
        raise ValueError("'queries' must be a non-empty list")

    base_filters = dict(payload.get("filters") or {})
    restrict_exts, eff_prefer, excluded_prefer = resolve_ext_preferences(
        base_filters.get("ext"), payload.get("preferred_ext")
    )
    if restrict_exts:
        base_filters["ext"] = restrict_exts
    active_prefer = (
        []
        if (restrict_exts and set(eff_prefer) == set(restrict_exts))
        else eff_prefer
    )
    preferred_ext_boost = payload.get("preferred_ext_boost", DEFAULT_PREFERRED_EXT_BOOST)
    title_hint = (payload.get("title_hint") or "").strip()
    per_query = max(1, min(int(payload.get("per_query", 25)), 100))
    top_k = max(1, min(int(payload.get("top_k", 25)), 100))
    snippets = max(0, min(int(payload.get("snippets", 3)), 8))
    ctx_words = max(5, min(int(payload.get("ctx_words", 20)), 50))
    collapse_dups = bool(payload.get("collapse_dups", True))
    sort_by = (payload.get("sort_by") or "relevancyrating").strip()
    if sort_by not in ("relevancyrating", "mtime", "title", "fbytes"):
        raise ValueError(f"Unsupported sort_by value: {sort_by}")
    sort_desc = bool(payload.get("sort_desc", True))

    conf = parse_recoll_conf(resolved)
    available_langs = set(conf["stemming_languages"])

    per_query_stats: list[dict[str, Any]] = []
    per_query_hits: list[dict[str, Any]] = []
    query_objs_by_idx: dict[int, Any] = {}
    raw_docs_by_key: dict[tuple[int, str], Any] = {}

    db = _connect_db(resolved, extra_dbs)
    try:
        if len(raw_queries) == 1 and sort_by != "relevancyrating":
            item = raw_queries[0]
            if isinstance(item, str):
                raw_q = item.strip()
                stemlang: str | None = "english"
                field = "any"
                eff_filters = dict(base_filters)
            elif isinstance(item, dict):
                raw_q = (item.get("query") or "").strip()
                stemlang = item.get("stemlang", "english")
                field = item.get("field", "any")
                eff_filters = merge_filters(base_filters, item)
            else:
                raise ValueError("Query entry at index 0 must be a string or object")
            if not raw_q:
                raise ValueError("Empty query")
            effective_stemlang = (
                stemlang.lower()
                if stemlang and stemlang.lower() in available_langs
                else ""
            )
            filter_clause = build_filter_clause(eff_filters)
            scoped_q = apply_field_scope(raw_q, field)
            full_q = f"{scoped_q} {filter_clause}".strip() if filter_clause else scoped_q
            est_hits, _, hits = _execute_single_query(
                db=db,
                query_str=full_q,
                stemlang=effective_stemlang,
                limit=top_k,
                max_snippets=snippets,
                ctx_words=ctx_words,
                sort_by=sort_by,
                sort_desc=sort_desc,
                collect_snips=True,
                collapse_dups=collapse_dups,
            )
            sorted_results: list[dict[str, Any]] = []
            for _, meta, _ in hits:
                doc_out = _strip_internal_fields(meta)
                if "duplicate_paths" in doc_out:
                    doc_out["duplicate_paths"] = doc_out["duplicate_paths"][:3]
                _enrich_doc_title_and_companion(doc_out, enrich_titles=True)
                if title_hint and doc_out.get("title"):
                    t_score = score_title_match(doc_out["title"], title_hint)
                    if t_score > 0.0:
                        doc_out["title_match_score"] = round(t_score, 3)
                sorted_results.append(doc_out)
            per_query_stats.append(
                {
                    "query_index": 0,
                    "query": full_q,
                    "field": field,
                    "stemlang": effective_stemlang,
                    "sort_by": sort_by,
                    "sort_desc": sort_desc,
                    "estimated_hits": est_hits,
                    "returned": len(sorted_results),
                }
            )
            return {
                "confdir": resolved,
                "filters": base_filters,
                "title_hint": title_hint,
                "sort_by": sort_by,
                "per_query_stats": per_query_stats,
                "total_returned": len(sorted_results),
                "results": sorted_results,
            }

        for idx, item in enumerate(raw_queries):
            if isinstance(item, str):
                raw_q = item
                weight = 1.0
                stemlang = "english"
                field = "any"
                eff_filters = dict(base_filters)
            elif isinstance(item, dict):
                raw_q = (item.get("query") or "").strip()
                weight = float(item.get("weight", 1.0))
                stemlang = item.get("stemlang", "english")
                field = item.get("field", "any")
                eff_filters = merge_filters(base_filters, item)
            else:
                raise ValueError(f"Query entry at index {idx} must be a string or object")

            if not raw_q:
                per_query_stats.append(
                    {"query_index": idx, "query": raw_q, "error": "Empty query"}
                )
                continue

            if stemlang and stemlang.lower() not in available_langs:
                effective_stemlang = ""
            else:
                effective_stemlang = stemlang.lower() if stemlang else ""

            filter_clause = build_filter_clause(eff_filters)
            scoped_q = apply_field_scope(raw_q, field)
            full_q = f"{scoped_q} {filter_clause}".strip() if filter_clause else scoped_q

            try:
                est_hits, q_obj, hits = _execute_single_query(
                    db=db,
                    query_str=full_q,
                    stemlang=effective_stemlang,
                    limit=per_query,
                    max_snippets=snippets,
                    ctx_words=ctx_words,
                    collect_snips=False,
                    collapse_dups=collapse_dups,
                )
                query_objs_by_idx[idx] = q_obj
                hit_pairs: list[tuple[int, dict[str, Any]]] = []
                for rank, meta, raw_doc in hits:
                    key_udi = meta.get("udi") or meta.get("url") or ""
                    if key_udi:
                        raw_docs_by_key[(idx, key_udi)] = raw_doc
                    hit_pairs.append((rank, meta))

                per_query_stats.append(
                    {
                        "query_index": idx,
                        "query": full_q,
                        "field": field,
                        "stemlang": effective_stemlang,
                        "weight": weight,
                        "estimated_hits": est_hits,
                        "returned": len(hit_pairs),
                    }
                )
                per_query_hits.append(
                    {"query_index": idx, "query": full_q, "weight": weight, "hits": hit_pairs}
                )
            except Exception as exc:
                per_query_stats.append(
                    {
                        "query_index": idx,
                        "query": full_q,
                        "field": field,
                        "stemlang": effective_stemlang,
                        "error": str(exc),
                    }
                )

        if not per_query_hits and any("error" in s for s in per_query_stats):
            raise RuntimeError(
                "All queries failed: "
                + "; ".join(s.get("error", "") for s in per_query_stats if "error" in s)
            )

        fused = fuse_rrf(
            per_query_hits=per_query_hits,
            k=DEFAULT_RRF_K,
            collapse_dups=collapse_dups,
            top_k=top_k,
            max_snippets=snippets,
            title_hint=title_hint,
            enrich_titles=True,
            preferred_ext=active_prefer,
            preferred_ext_boost=preferred_ext_boost,
        )
        _populate_deferred_snippets(
            fused=fused,
            query_objs_by_idx=query_objs_by_idx,
            raw_docs_by_key=raw_docs_by_key,
            max_snippets=snippets,
            ctx_words=ctx_words,
        )
    finally:
        db.close()

    res_out: dict[str, Any] = {
        "confdir": resolved,
        "filters": base_filters,
        "title_hint": title_hint,
        "per_query_stats": per_query_stats,
        "total_returned": len(fused),
        "results": fused,
    }
    if active_prefer:
        res_out["preferred_ext"] = active_prefer
    if excluded_prefer:
        res_out["excluded_preferred_ext"] = excluded_prefer
    return res_out


def cmd_batch_search(args: argparse.Namespace) -> dict[str, Any]:
    payload = _normalize_batch_payload(args)
    return run_batch_search(payload, confdir=args.confdir, extra_dbs=args.extra_db)


def cmd_search(args: argparse.Namespace) -> dict[str, Any]:
    confdir = resolve_confdir(args.confdir)
    filters: dict[str, Any] = {}
    if args.ext:
        filters["ext"] = args.ext
    if args.mime:
        filters["mime"] = args.mime
    if args.dir:
        filters["dir"] = args.dir
    if args.author:
        filters["author"] = args.author
    if args.date_from:
        filters["date_from"] = args.date_from
    if args.date_to:
        filters["date_to"] = args.date_to

    filter_clause = build_filter_clause(filters)
    scoped_q = apply_field_scope(args.query, args.field)
    full_q = f"{scoped_q} {filter_clause}".strip() if filter_clause else scoped_q

    conf = parse_recoll_conf(confdir)
    available_langs = set(conf["stemming_languages"])
    stemlang = args.stemlang.lower() if args.stemlang else ""
    if stemlang and stemlang not in available_langs:
        stemlang = ""

    collapse_dups = not args.no_collapse_dups
    title_hint = (args.title_hint or "").strip()
    limit = max(1, min(args.limit, 100))

    db = _connect_db(confdir, args.extra_db)
    try:
        est_hits, _, hits = _execute_single_query(
            db=db,
            query_str=full_q,
            stemlang=stemlang,
            limit=limit,
            max_snippets=max(0, min(args.snippets, 8)),
            ctx_words=max(5, min(args.ctx_words, 50)),
            sort_by=args.sort_by,
            sort_desc=args.desc,
            collect_snips=True,
            collapse_dups=collapse_dups,
        )
    finally:
        db.close()

    results: list[dict[str, Any]] = []
    for _, meta, _ in hits:
        doc_out = _strip_internal_fields(meta)
        if "duplicate_paths" in doc_out:
            doc_out["duplicate_paths"] = doc_out["duplicate_paths"][:3]
        _enrich_doc_title_and_companion(doc_out, enrich_titles=True)
        if title_hint and doc_out.get("title"):
            t_score = score_title_match(doc_out["title"], title_hint)
            if t_score > 0.0:
                doc_out["title_match_score"] = round(t_score, 3)
        results.append(doc_out)

    return {
        "confdir": confdir,
        "query": full_q,
        "stemlang": stemlang,
        "sort_by": args.sort_by,
        "estimated_hits": est_hits,
        "total_returned": len(results),
        "results": results,
    }


def extract_excerpt(
    db: Any,
    udi: str,
    terms: list[str] | None = None,
    offset: int = 0,
    max_chars: int = DEFAULT_EXCERPT_CHARS,
) -> dict[str, Any]:
    """Extract bounded plain text from a Recoll document identified by UDI."""
    if not udi:
        raise ValueError("Missing required --udi")

    doc = db.getDoc(udi)
    if not doc or not (getattr(doc, "url", "") or ""):
        raise LookupError(f"Document not found for UDI: {udi}")

    extractor = rclextract.Extractor(doc)
    edoc = extractor.textextract(getattr(doc, "ipath", "") or "")
    text = getattr(edoc, "text", "") or ""

    sliced = slice_excerpt_windows(
        text=text, terms=terms, offset=offset, max_chars=max_chars
    )
    doc_meta = _strip_internal_fields(extract_doc_metadata(doc))
    _enrich_doc_title_and_companion(doc_meta, enrich_titles=True)
    return {
        "document": doc_meta,
        **sliced,
    }


def run_excerpt(
    udis: list[str],
    terms: list[str] | str | None = None,
    offset: int = 0,
    max_chars: int = DEFAULT_EXCERPT_CHARS,
    confdir: str | None = None,
    extra_dbs: list[str] | None = None,
) -> dict[str, Any]:
    """Extract bounded plain text from one or more document UDIs."""
    clean_udis = [u for u in (udis or []) if u]
    if not clean_udis:
        raise ValueError("Provide at least one UDI")

    if isinstance(terms, str):
        term_list = [t.strip() for t in terms.split(",") if t.strip()]
    else:
        term_list = [t.strip() for t in (terms or []) if t and t.strip()]

    resolved = resolve_confdir(confdir)
    db = _connect_db(resolved, extra_dbs)
    try:
        if len(clean_udis) == 1:
            return extract_excerpt(
                db=db,
                udi=clean_udis[0],
                terms=term_list,
                offset=offset,
                max_chars=max_chars,
            )

        excerpts: list[dict[str, Any]] = []
        for udi in clean_udis:
            try:
                excerpts.append(
                    extract_excerpt(
                        db=db,
                        udi=udi,
                        terms=term_list,
                        offset=offset,
                        max_chars=max_chars,
                    )
                )
            except Exception as exc:
                excerpts.append({"udi": udi, "error": str(exc)})
        return {"count": len(excerpts), "excerpts": excerpts}
    finally:
        db.close()


def cmd_excerpt(args: argparse.Namespace) -> dict[str, Any]:
    return run_excerpt(
        udis=args.udi,
        terms=args.terms,
        offset=args.offset,
        max_chars=args.max_chars,
        confdir=args.confdir,
        extra_dbs=args.extra_db,
    )


def resolve_open_command(target_path: str, reveal_folder: bool = False) -> list[str]:
    """Resolve the desktop command to open a file natively or reveal it in the file explorer."""
    if reveal_folder:
        if os.path.isdir(target_path):
            return ["xdg-open", target_path]
        if shutil.which("dolphin"):
            return ["dolphin", "--select", target_path]
        if shutil.which("nautilus"):
            return ["nautilus", "--select", target_path]
        return ["xdg-open", os.path.dirname(target_path) or "."]
    return ["xdg-open", target_path]


def launch_detached(cmd: list[str]) -> None:
    """Launch a desktop GUI command detached so it never blocks the CLI."""
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def run_open(
    paths: list[str] | None = None,
    udis: list[str] | None = None,
    folder: bool = False,
    pdf: bool = False,
    dry_run: bool = False,
    confdir: str | None = None,
    extra_dbs: list[str] | None = None,
) -> dict[str, Any]:
    """Open file(s) in native application or reveal parent folder in file explorer."""
    raw_paths = [p for p in (paths or []) if p]
    raw_udis = [u for u in (udis or []) if u]
    if not raw_paths and not raw_udis:
        raise ValueError("Provide at least one path or UDI to open")

    resolved_targets: list[str] = [
        os.path.abspath(os.path.expanduser(p)) for p in raw_paths
    ]

    if raw_udis:
        resolved = resolve_confdir(confdir)
        db = _connect_db(resolved, extra_dbs)
        try:
            for udi in raw_udis:
                doc = db.getDoc(udi)
                if not doc or not (getattr(doc, "url", "") or ""):
                    raise LookupError(f"Document not found for UDI: {udi}")
                local_path = url_to_path(getattr(doc, "url", ""))
                if not local_path:
                    raise ValueError(f"Document is not a local file:// path: {udi}")
                resolved_targets.append(os.path.abspath(local_path))
        finally:
            db.close()

    opened: list[dict[str, Any]] = []
    for target in resolved_targets:
        if pdf:
            if target.lower().endswith(".lyx"):
                companion = find_companion_pdf(target)
                if not companion:
                    raise FileNotFoundError(
                        f"No companion .pdf found next to .lyx file: {target}"
                    )
                target = os.path.abspath(companion)
            elif not target.lower().endswith(".pdf"):
                raise ValueError(f"--pdf requires a .lyx or .pdf target, got: {target}")

        if not os.path.exists(target):
            raise FileNotFoundError(f"Target path does not exist: {target}")

        cmd = resolve_open_command(target, reveal_folder=folder)
        if not dry_run:
            launch_detached(cmd)

        parent_folder = (
            target if os.path.isdir(target) else (os.path.dirname(target) or ".")
        )
        opened.append(
            {
                "target": target,
                "folder": parent_folder,
                "mode": "folder" if folder else "file",
                "command": cmd,
                "dry_run": bool(dry_run),
            }
        )

    return {"count": len(opened), "opened": opened}


def cmd_open(args: argparse.Namespace) -> dict[str, Any]:
    return run_open(
        paths=args.path,
        udis=args.udi,
        folder=args.folder,
        pdf=args.pdf,
        dry_run=args.dry_run,
        confdir=args.confdir,
        extra_dbs=args.extra_db,
    )


def _add_common_db_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--confdir", help="Recoll config directory (default: ~/.recoll)")
    parser.add_argument(
        "--extra-db",
        action="append",
        default=[],
        help="Additional Xapian db directory (repeatable)",
    )


def _add_filter_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--ext", action="append", help="Filter by extension (repeatable)")
    parser.add_argument("--mime", action="append", help="Filter by MIME type (repeatable)")
    parser.add_argument("--dir", help="Filter by directory path prefix")
    parser.add_argument("--author", help="Filter by author")
    parser.add_argument("--date-from", help="Start date (YYYY or YYYY-MM-DD)")
    parser.add_argument("--date-to", help="End date (YYYY or YYYY-MM-DD)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only JSON CLI over Recoll for LLM semantic retrieval."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("info", help="Show Recoll index metadata and stemming languages")
    _add_common_db_args(p_info)

    p_batch = sub.add_parser(
        "batch-search", help="Run multiple Recoll queries and merge via RRF"
    )
    _add_common_db_args(p_batch)
    p_batch.add_argument(
        "--stdin-json", action="store_true", help="Read query payload JSON from stdin"
    )
    p_batch.add_argument("-q", "--query", action="append", help="Recoll query (repeatable)")
    _add_filter_args(p_batch)
    p_batch.add_argument(
        "--prefer-ext",
        action="append",
        help="Softly boost matching file extension(s) (repeatable)",
    )
    p_batch.add_argument("--title-hint", help="Fuzzy boost matching document titles")
    p_batch.add_argument("--stemlang", default="english", help="Stemming language or ''")
    p_batch.add_argument(
        "--field",
        default="any",
        choices=["any", "title", "body", "body_only", "filename"],
        help="Target field scope",
    )
    p_batch.add_argument("--per-query", type=int, default=25)
    p_batch.add_argument("--top-k", type=int, default=25)
    p_batch.add_argument("--snippets", type=int, default=3)
    p_batch.add_argument("--ctx-words", type=int, default=20)
    p_batch.add_argument("--no-collapse-dups", action="store_true")

    p_search = sub.add_parser("search", help="Run a single Recoll query")
    _add_common_db_args(p_search)
    p_search.add_argument("query", help="Recoll query string")
    _add_filter_args(p_search)
    p_search.add_argument("--title-hint", help="Score matching document titles")
    p_search.add_argument("--stemlang", default="english", help="Stemming language or ''")
    p_search.add_argument(
        "--field",
        default="any",
        choices=["any", "title", "body", "body_only", "filename"],
        help="Target field scope",
    )
    p_search.add_argument(
        "--sort-by",
        default="relevancyrating",
        choices=["relevancyrating", "mtime", "title", "fbytes"],
    )
    p_search.add_argument("--desc", action=argparse.BooleanOptionalAction, default=True)
    p_search.add_argument("--limit", type=int, default=20)
    p_search.add_argument("--snippets", type=int, default=3)
    p_search.add_argument("--ctx-words", type=int, default=20)
    p_search.add_argument("--no-collapse-dups", action="store_true")

    p_excerpt = sub.add_parser(
        "excerpt", help="Extract bounded plain text from one or more document UDIs"
    )
    _add_common_db_args(p_excerpt)
    p_excerpt.add_argument(
        "--udi", action="append", required=True, help="Recoll document UDI (repeatable)"
    )
    p_excerpt.add_argument("--terms", help="Comma-separated terms to center windows around")
    p_excerpt.add_argument("--offset", type=int, default=0, help="Character offset fallback")
    p_excerpt.add_argument(
        "--max-chars", type=int, default=DEFAULT_EXCERPT_CHARS, help="Max chars (<= 8000)"
    )

    p_open = sub.add_parser(
        "open", help="Open file(s) in native app or reveal parent folder in file explorer"
    )
    _add_common_db_args(p_open)
    p_open.add_argument("--path", action="append", help="Local file or folder path (repeatable)")
    p_open.add_argument("--udi", action="append", help="Recoll document UDI (repeatable)")
    p_open.add_argument(
        "--folder",
        action="store_true",
        help="Reveal in native file explorer (Dolphin/Nautilus --select) instead of opening file",
    )
    p_open.add_argument(
        "--pdf",
        action="store_true",
        help="For .lyx targets, resolve and open/reveal the sibling .pdf instead",
    )
    p_open.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve target and desktop command without launching GUI process",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "info":
            out = cmd_info(args)
        elif args.command == "batch-search":
            out = cmd_batch_search(args)
        elif args.command == "search":
            out = cmd_search(args)
        elif args.command == "excerpt":
            out = cmd_excerpt(args)
        elif args.command == "open":
            out = cmd_open(args)
        else:
            raise ValueError(f"Unknown command: {args.command}")
        print(json.dumps(out, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
