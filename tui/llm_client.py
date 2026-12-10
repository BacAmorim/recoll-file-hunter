"""Pure-stdlib HTTP client for Ollama and OpenAI-compatible llama-server."""

import json
import re
from typing import Any
import urllib.error
import urllib.request

DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_LLAMA_SERVER_URL = "http://localhost:8080/v1"

RECOLL_ONLY_ENTRY: dict[str, str] = {
    "id": "none",
    "label": "Recoll-only (No LLM)",
    "provider": "none",
    "model": "",
    "base_url": "",
}

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)

def build_query_plan_schema(languages: list[str] | None = None) -> dict[str, Any]:
    """Build the JSON schema for LLM query planning with configured stemming languages."""
    langs = parse_lang_list(languages) or ["english"]
    return {
        "type": "object",
        "properties": {
            "title_hint": {"type": "string"},
            "queries": {
                "type": "array",
                "minItems": 1,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "stemlang": {"type": "string", "enum": [*langs, ""]},
                        "field": {
                            "type": "string",
                            "enum": ["any", "title", "body", "filename"],
                        },
                        "ext": {"type": "array", "items": {"type": "string"}},
                        "weight": {"type": "number"},
                    },
                    "required": ["query", "stemlang", "field"],
                },
            },
        },
        "required": ["queries", "title_hint"],
    }


def build_plan_system_prompt(languages: list[str] | None = None) -> str:
    """Build the system prompt for LLM query planning using configured stemming languages."""
    langs = parse_lang_list(languages) or ["english"]
    primary = langs[0]
    extra = langs[1:]
    lang_map = ", ".join(f"stemlang='{lang}' for {lang}" for lang in langs)
    if extra:
        extra_str = ", ".join(extra)
        extra_rule = (
            f"- Unless told to skip extra-language expansion, include 1 conceptual query "
            f"per extra language ({extra_str}) with its matching stemlang.\n"
        )
    else:
        extra_rule = ""
    return (
        "You translate a user's document search request into 2-4 complementary Recoll queries.\n"
        "Output compact valid JSON ONLY with this exact shape:\n"
        f'{{"title_hint":"...","queries":[{{"query":"...","stemlang":"{primary}","field":"any","weight":1.0}}]}}\n'
        "Rules:\n"
        f"- Include 2-3 primary queries (exact phrase/proximity + synonyms/concepts). Use {lang_map}, and stemlang='' for other languages so unindexed terms match verbatim.\n"
        f"{extra_rule}"
        "- Recoll OR binds tighter than implicit AND: ALWAYS parenthesize (a OR b) when combining terms.\n"
        "- Do NOT put ext:, dir:, author:, or date: inside query text; use optional ext[] only when narrowing or targeting preferred extensions.\n"
        "- Recoll title: metadata is often empty for .lyx and LaTeX .pdf files; put expected document title words in title_hint and use field='any'.\n"
        "- If preferred extensions are specified (or .lyx is mixed with .pdf), include one dedicated query targeting those extensions via ext[]."
    )


_RERANK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ranked": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "idx": {"type": "integer"},
                    "why": {"type": "string"},
                },
                "required": ["idx", "why"],
            },
        }
    },
    "required": ["ranked"],
}

_RERANK_SYSTEM_PROMPT = (
    "You rerank Recoll document candidates by true semantic relevance to the user's request.\n"
    "Output compact valid JSON ONLY with this exact shape:\n"
    '{"ranked":[{"idx":0,"why":"short reason"}]}\n'
    "Rules:\n"
    "- Return up to max_results items in 'ranked', ordered best-first by how well title, path, and snippets match intent.\n"
    "- If preferred file extensions are provided, break ties and close calls in favor of those extensions without dropping clearly stronger matches of other types.\n"
    "- Skip clear false positives.\n"
    "- Keep each 'why' very crisp (<= 12 words)."
)


def parse_lang_list(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Normalize comma/space-separated or list-valued Recoll stemming languages."""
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
        clean = re.sub(r"[^a-z_-]", "", tok.strip().lower())
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def parse_ext_list(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Normalize comma/space-separated or list-valued file extensions."""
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
        clean = re.sub(r"[^a-z0-9_+-]", "", tok.strip().lstrip(".").lower())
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


def format_ext_conflict_warning(
    restrict_exts: list[str], excluded_prefer: list[str]
) -> str:
    """Format a user-facing warning when Prefer extensions are excluded by Restrict."""
    if not excluded_prefer or not restrict_exts:
        return ""
    pref_str = ", ".join(f".{e}" for e in excluded_prefer)
    rest_str = ", ".join(f".{e}" for e in restrict_exts)
    return f"Preferred {pref_str} excluded by Restrict ({rest_str})"


def _http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data is not None else "GET"
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from {url}")
    return parsed


def _probe_ollama(base_url: str, timeout: float) -> list[dict[str, str]]:
    clean = base_url.rstrip("/")
    data = _http_json(f"{clean}/api/tags", timeout=timeout)
    models: list[dict[str, str]] = []
    for item in data.get("models") or []:
        name = (item.get("name") or item.get("model") or "").strip()
        if name:
            models.append(
                {
                    "id": f"ollama:{name}",
                    "label": f"{name} (Ollama)",
                    "provider": "ollama",
                    "model": name,
                    "base_url": clean,
                }
            )
    return models


def _normalize_openai_base(url: str) -> str:
    clean = url.rstrip("/")
    if not clean.endswith("/v1"):
        clean = f"{clean}/v1"
    return clean


def _probe_openai(base_url: str, timeout: float) -> list[dict[str, str]]:
    v1 = _normalize_openai_base(base_url)
    data = _http_json(f"{v1}/models", timeout=timeout)
    models: list[dict[str, str]] = []
    for item in data.get("data") or []:
        mid = (item.get("id") or "").strip()
        if mid:
            models.append(
                {
                    "id": f"openai:{mid}",
                    "label": f"{mid} (llama-server)",
                    "provider": "openai",
                    "model": mid,
                    "base_url": v1,
                }
            )
    return models


def discover_local_models(
    backend_url: str | None = None, timeout: float = 0.8
) -> list[dict[str, str]]:
    """Discover running Ollama and llama-server models plus Recoll-only fallback."""
    discovered: list[dict[str, str]] = []
    if backend_url:
        clean = backend_url.strip().rstrip("/")
        if ":11434" in clean or clean.endswith("/api"):
            base = clean[:-4] if clean.endswith("/api") else clean
            try:
                discovered.extend(_probe_ollama(base, timeout))
            except Exception:
                pass
        else:
            try:
                discovered.extend(_probe_openai(clean, timeout))
            except Exception:
                pass
    else:
        try:
            discovered.extend(_probe_ollama(DEFAULT_OLLAMA_URL, timeout))
        except Exception:
            pass
        try:
            discovered.extend(_probe_openai(DEFAULT_LLAMA_SERVER_URL, timeout))
        except Exception:
            pass

    discovered.append(dict(RECOLL_ONLY_ENTRY))
    return discovered


def build_direct_plan(
    user_query: str,
    ext_filters: list[str] | None = None,
    prefer_exts: list[str] | None = None,
    languages: list[str] | None = None,
    title_hint: str = "",
    top_k: int = 20,
) -> dict[str, Any]:
    """Build a deterministic Recoll batch-search payload without calling an LLM."""
    cleaned_q = (user_query or "").strip()
    langs = parse_lang_list(languages) or ["english"]
    primary_lang = langs[0]
    restrict, eff_prefer, excluded_prefer = resolve_ext_preferences(
        ext_filters, prefer_exts
    )
    active_prefer = (
        [] if (restrict and set(eff_prefer) == set(restrict)) else eff_prefer
    )
    queries: list[dict[str, Any]] = []

    if active_prefer:
        queries.append(
            {
                "query": cleaned_q,
                "ext": active_prefer,
                "weight": 1.15,
                "stemlang": primary_lang,
                "field": "any",
            }
        )
    elif "lyx" in restrict and len(restrict) > 1:
        queries.append(
            {
                "query": cleaned_q,
                "ext": ["lyx"],
                "weight": 1.15,
                "stemlang": primary_lang,
                "field": "any",
            }
        )

    queries.append(
        {
            "query": cleaned_q,
            "weight": 1.0,
            "stemlang": primary_lang,
            "field": "any",
        }
    )

    filters: dict[str, Any] = {}
    if restrict:
        filters["ext"] = restrict

    plan: dict[str, Any] = {
        "title_hint": (title_hint or "").strip(),
        "queries": queries,
        "filters": filters,
        "per_query": 25,
        "top_k": top_k,
        "snippets": 3,
        "ctx_words": 20,
        "collapse_dups": True,
    }
    if active_prefer:
        plan["preferred_ext"] = active_prefer
    conflict_warn = format_ext_conflict_warning(restrict, excluded_prefer)
    if conflict_warn:
        plan["_ext_warning"] = conflict_warn
    return plan


def _strip_json_wrappers(text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", text or "").strip()
    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    if not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return cleaned


def _chat_json(
    model_entry: dict[str, str],
    system_prompt: str,
    user_prompt: str,
    json_schema: dict[str, Any],
    timeout: float = 90.0,
    max_tokens: int = 384,
) -> dict[str, Any]:
    provider = model_entry.get("provider")
    model = model_entry.get("model", "")
    base_url = (model_entry.get("base_url") or "").rstrip("/")

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    if provider == "ollama":
        url = f"{base_url}/api/chat"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": "json",
            "options": {
                "temperature": 0.1,
                "num_ctx": 4096,
                "num_predict": max_tokens,
            },
        }
        try:
            resp = _http_json(url, payload=payload, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 400:
                payload.pop("think", None)
                resp = _http_json(url, payload=payload, timeout=timeout)
            else:
                raise
        content = ((resp.get("message") or {}).get("content")) or ""
    elif provider == "openai":
        url = f"{base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.1,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "response",
                    "strict": True,
                    "schema": json_schema,
                },
            },
        }
        try:
            resp = _http_json(url, payload=payload, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 422):
                payload["response_format"] = {"type": "json_object"}
                resp = _http_json(url, payload=payload, timeout=timeout)
            else:
                raise
        choices = resp.get("choices") or []
        content = (((choices[0] if choices else {}).get("message")) or {}).get("content") or ""
    else:
        raise ValueError(f"Unsupported LLM provider: {provider}")

    parsed = json.loads(_strip_json_wrappers(content))
    if not isinstance(parsed, dict):
        raise ValueError("LLM response did not decode to a JSON object")
    return parsed


def plan_queries(
    user_query: str,
    model_entry: dict[str, str],
    ext_filters: list[str] | None = None,
    prefer_exts: list[str] | None = None,
    languages: list[str] | None = None,
    skip_extra_langs: bool = False,
    en_only: bool = False,
    title_hint_override: str = "",
    top_k: int = 20,
) -> dict[str, Any]:
    """Expand a natural-language query into a Recoll batch-search payload."""
    langs = parse_lang_list(languages) or ["english"]
    primary_lang = langs[0]
    extra_langs = langs[1:]
    skip_extra = bool(skip_extra_langs or en_only)
    allowed_stemlangs = set(langs) | {""}

    restrict, eff_prefer, excluded_prefer = resolve_ext_preferences(
        ext_filters, prefer_exts
    )
    active_prefer = (
        [] if (restrict and set(eff_prefer) == set(restrict)) else eff_prefer
    )
    conflict_warn = format_ext_conflict_warning(restrict, excluded_prefer)

    if not model_entry or model_entry.get("provider") == "none":
        return build_direct_plan(
            user_query,
            ext_filters=restrict,
            prefer_exts=prefer_exts,
            languages=langs,
            title_hint=title_hint_override,
            top_k=top_k,
        )

    if not extra_langs:
        lang_note = (
            f"Configured stemming language: {primary_lang}. "
            f"Keep queries in the user's language (use stemlang='{primary_lang}' for {primary_lang}, or '' for other languages)."
        )
    elif skip_extra:
        lang_note = (
            f"Skip extra-language expansion (do not add translated queries in {', '.join(extra_langs)}; "
            "keep queries in the user's language)."
        )
    else:
        lang_note = (
            f"Multi-language expansion enabled (configured languages: {', '.join(langs)}; "
            f"include 1 conceptual query in {', '.join(extra_langs)} alongside queries in the user's language)."
        )
    if restrict and active_prefer:
        ext_note = (
            f"Restrict strictly to extensions: {restrict}. "
            f"Prefer extensions: {active_prefer} (include a dedicated query targeting them)."
        )
    elif restrict:
        ext_note = f"Restrict strictly to extensions: {restrict}."
    elif active_prefer:
        ext_note = (
            f"No hard extension restriction (search all file types), "
            f"but prefer extensions: {active_prefer} (include a dedicated query targeting them)."
        )
    else:
        ext_note = "No extension restriction."
    hint_note = (
        f"User explicit title hint: {title_hint_override.strip()}."
        if title_hint_override and title_hint_override.strip()
        else ""
    )
    user_prompt = (
        f"User request: {user_query.strip()}\n"
        f"Language preference: {lang_note}\n"
        f"{ext_note} {hint_note}".strip()
    )

    try:
        raw_plan = _chat_json(
            model_entry=model_entry,
            system_prompt=build_plan_system_prompt(langs),
            user_prompt=user_prompt,
            json_schema=build_query_plan_schema(langs),
            max_tokens=320,
        )
        normalized_queries: list[dict[str, Any]] = []
        for item in raw_plan.get("queries") or []:
            if not isinstance(item, dict):
                continue
            q_str = (item.get("query") or "").strip()
            if not q_str:
                continue
            stemlang = (item.get("stemlang") or "").strip().lower()
            if stemlang not in allowed_stemlangs:
                stemlang = ""
            if skip_extra and stemlang in extra_langs:
                continue
            field = (item.get("field") or "any").strip().lower()
            if field not in ("any", "title", "body", "body_only", "filename"):
                field = "any"
            try:
                weight = max(0.2, min(float(item.get("weight", 1.0)), 2.0))
            except (TypeError, ValueError):
                weight = 1.0

            q_obj: dict[str, Any] = {
                "query": q_str,
                "stemlang": stemlang,
                "field": field,
                "weight": weight,
            }
            raw_ext = item.get("ext")
            if isinstance(raw_ext, list):
                q_exts = parse_ext_list(raw_ext)
                if restrict:
                    q_exts = [e for e in q_exts if e in restrict]
                if q_exts:
                    q_obj["ext"] = q_exts
            normalized_queries.append(q_obj)

        if not normalized_queries:
            raise ValueError("LLM returned no usable queries")

        if active_prefer:
            pref_set = set(active_prefer)
            has_pref_q = any(
                q.get("ext") and set(q["ext"]).issubset(pref_set)
                for q in normalized_queries
            )
            if not has_pref_q:
                normalized_queries.insert(
                    0,
                    {
                        "query": normalized_queries[0]["query"],
                        "ext": active_prefer,
                        "stemlang": normalized_queries[0]["stemlang"],
                        "field": "any",
                        "weight": 1.15,
                    },
                )
        elif "lyx" in restrict and len(restrict) > 1 and not any(
            q.get("ext") == ["lyx"] for q in normalized_queries
        ):
            normalized_queries.insert(
                0,
                {
                    "query": normalized_queries[0]["query"],
                    "ext": ["lyx"],
                    "stemlang": normalized_queries[0]["stemlang"],
                    "field": "any",
                    "weight": 1.15,
                },
            )

        effective_hint = (
            title_hint_override.strip()
            if title_hint_override and title_hint_override.strip()
            else (raw_plan.get("title_hint") or "").strip()
        )
        filters: dict[str, Any] = {}
        if restrict:
            filters["ext"] = restrict

        result_plan: dict[str, Any] = {
            "title_hint": effective_hint,
            "queries": normalized_queries[:6],
            "filters": filters,
            "per_query": 25,
            "top_k": top_k,
            "snippets": 3,
            "ctx_words": 20,
            "collapse_dups": True,
        }
        if active_prefer:
            result_plan["preferred_ext"] = active_prefer
        if conflict_warn:
            result_plan["_ext_warning"] = conflict_warn
        return result_plan
    except Exception as exc:
        fallback = build_direct_plan(
            user_query,
            ext_filters=restrict,
            prefer_exts=prefer_exts,
            languages=langs,
            title_hint=title_hint_override,
            top_k=top_k,
        )
        fallback["_llm_warning"] = f"Query planning fallback ({exc})"
        return fallback


def rerank_results(
    user_query: str,
    results: list[dict[str, Any]],
    model_entry: dict[str, str],
    max_results: int = 10,
    prefer_exts: list[str] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Semantically rerank Recoll results and attach 1-sentence explanations."""
    if not results or not model_entry or model_entry.get("provider") == "none":
        return results[:max_results], None

    clean_prefer = parse_ext_list(prefer_exts)
    candidates = results[:12]
    compact: list[dict[str, Any]] = []
    for idx, doc in enumerate(candidates):
        snips = [
            (s.get("text") or "")[:140] for s in (doc.get("snippets") or [])[:1] if s.get("text")
        ]
        compact.append(
            {
                "idx": idx,
                "filename": doc.get("filename") or "",
                "title": doc.get("title") or "",
                "folder": doc.get("folder") or "",
                "mtype": doc.get("mtype") or "",
                "mtime": doc.get("mtime") or "",
                "has_pdf": bool(doc.get("companion_pdf")),
                "snippets": snips,
            }
        )

    prefer_line = (
        f"Preferred file extensions (favor on close calls without hiding much better matches): {clean_prefer}\n"
        if clean_prefer
        else ""
    )
    user_prompt = (
        f"User request: {user_query.strip()}\n"
        f"{prefer_line}"
        f"max_results: {max_results}\n"
        f"Candidates:\n{json.dumps(compact, ensure_ascii=False)}"
    )

    try:
        resp = _chat_json(
            model_entry=model_entry,
            system_prompt=_RERANK_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            json_schema=_RERANK_SCHEMA,
        )
        ranked_items = resp.get("ranked") or []
        if not isinstance(ranked_items, list) or not ranked_items:
            raise ValueError("LLM returned empty ranking")

        reranked: list[dict[str, Any]] = []
        seen_indices: set[int] = set()
        for entry in ranked_items:
            if not isinstance(entry, dict):
                continue
            idx = entry.get("idx")
            if not isinstance(idx, int) or idx < 0 or idx >= len(candidates):
                continue
            if idx in seen_indices:
                continue
            seen_indices.add(idx)
            doc_copy = dict(candidates[idx])
            why = (entry.get("why") or "").strip()
            if why:
                doc_copy["why"] = why
            reranked.append(doc_copy)
            if len(reranked) >= max_results:
                break

        if not reranked:
            raise ValueError("LLM returned no valid candidate indices")
        return reranked, None
    except Exception as exc:
        return results[:max_results], f"Rerank fallback ({exc})"
