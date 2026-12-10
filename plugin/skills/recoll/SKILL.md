---
name: recoll
description: >-
  Semantic document retrieval over the user's local Recoll archive (~/.recoll)
  of PDFs, LyX/LaTeX documents, books, papers, notes, and emails across the
  user's configured Recoll stemming languages. Use when the user invokes
  /recoll, mentions Recoll, or asks to find, search, or locate local documents,
  books, papers, or notes by topic, concept, title, or content.
---

# Recoll Semantic Document Search

Perform conceptual, multi-language document retrieval over the user's local
Recoll index and return a **semantically reranked list of matching files** with
full copyable paths and clear explanations of *why* each document matches.

**Always use this plugin's MCP tools** (`recoll_batch_search`, `recoll_excerpt`,
`recoll_open`, `recoll_info`) rather than running shell commands via
`run_command` — MCP calls avoid terminal permission prompts and run in-process.

---

## Speed & Turn Budget

Keep searches fast (typically **1 tool call total**):

- **Aim for 1 `recoll_batch_search` call total.** Put all complementary query
  angles, per-query `"ext"` splits, and `"title_hint"` into that single call.
- **Check `recoll_info` once if languages are unknown:** On the first search in
  a conversation (or when using a custom `confdir`), call `recoll_info` to read
  the user's configured `stemming_languages` from `~/.recoll/recoll.conf`. Reuse
  that list for subsequent searches in the same conversation instead of calling
  `recoll_info` repeatedly.
- **Skip `recoll_excerpt` when hits are already clear:** Do **NOT** call
  `recoll_excerpt` if the `filename`, `folder`, `title`, and `recoll_batch_search`
  snippets already confirm the match. Only call `recoll_excerpt` (once, passing
  `udis: [...]`) when 1–3 promising candidates are genuinely ambiguous.

---

## Step 1: Parse Intent & Constraints

From the user's request, identify:

- **Core conceptual intent:** What topic, book, mechanism, or question are they
  looking for?
- **File extensions:** e.g. `ext: ["pdf"]`, `["lyx"]`, or `["pdf", "lyx"]`.
  - **When `.lyx` and `.pdf` are both requested:** PDFs usually far outnumber
    `.lyx` notes and can crowd them out of a shared `per_query` slice. Include at
    least one dedicated query object with `"ext": ["lyx"]` inside `queries`.
- **Field scope & LyX/LaTeX Document-Title Rule:**
  - `any` (default): matches title, body, and metadata.
  - **Document titles in `.lyx` / LaTeX `.pdf` files:** Recoll's `title:`
    metadata field is usually empty (`""`) for `.lyx` files and `pdflatex` PDFs.
    When the user asks for words in the **document title**, **do not waste
    Round 1 on `field: "title"` alone**. Instead, pass `"title_hint": "<expected
    title words>"` at the top level of `recoll_batch_search` alongside body
    queries (`"field": "any"`). The server automatically extracts
    `\begin_layout Title` from `.lyx` files (catching small typos via fuzzy
    matching), boosts `title_hint` matches, and attaches `companion_pdf` when a
    sibling `<stem>.pdf` exists in the same folder.
  - Use `"field": "title"` (optionally paired with `"field": "filename"`) only
    as a supplementary sub-query when searching metadata-rich papers or books.
  - `body` / `body_only`: user asked for terms in the body text (`body_only`
    excludes title matches).
  - `filename`: user asked for words in the file name.
- **Metadata filters:** `dir`, `author`, `date_from`, `date_to` (`YYYY` or `YYYY-MM-DD`).
- **Sorting:** For single-query date/size/title lookups, pass `sort_by`
  (`"mtime"`, `"title"`, `"fbytes"`) and `sort_desc` directly to `recoll_batch_search`.
- **Language scope:** Use the `stemming_languages` configured in the user's
  Recoll index (e.g. `["english"]`, `["english", "portuguese"]`,
  `["english", "french"]`). Expand into extra configured languages unless the
  user asks for a single language. For terms in unindexed languages, pass
  `stemlang: ""` so Recoll matches verbatim.

---

## Step 2: Expand Into 3–6 Complementary Recoll Queries

Translate the intent into diverse conceptual angles so documents using different
terminology still surface:

1. **Exact / proximity primary-language query** (`weight: 1.2`,
   `stemlang: "<primary_lang>"`): core phrase or proximity match
   (`"term1 term2"p5`).
2. **Dedicated `.lyx` query** (when `.lyx` is relevant, `ext: ["lyx"]`,
   `weight: 1.1`, `stemlang: "<primary_lang>"`): ensures `.lyx` notes aren't
   drowned out by PDFs.
3. **Synonym / domain-jargon queries** (1–2 queries, `weight: 1.0`,
   `stemlang: "<primary_lang>"`): alternative technical terms or neighboring
   concepts.
4. **Additional configured-language queries** (when `recoll_info` reports
   multiple `stemming_languages`, 1 query per extra language, `weight: 1.0`,
   `stemlang: "<extra_lang>"`): equivalent conceptual terminology (unless the
   user requested a single language).

### Recoll Query Syntax Rules

- **`OR` binds tighter than implicit `AND`!**
  `a OR b c OR d` means `(a OR b) AND (c OR d)`. Always parenthesize `(a OR b)`
  when combining with other terms.
- **Phrases & proximity:** `"exact phrase"`, `"term1 term2"p5` (within 5 words).
- **Exclusions:** `-unwanted` or `-"unwanted phrase"`.
- **Do not duplicate `ext:`, `dir:`, `author:`, or `date:` inside query strings**
  when passing them in `"filters"` or per-query `"ext"`.

---

## Step 3: Call `recoll_batch_search`

Call `recoll_batch_search` once with all expanded queries, optional `"title_hint"`,
and `"filters"`:

```json
{
  "title_hint": "Peierls substitution",
  "queries": [
    {"query": "\"peierls substitution\"", "ext": ["lyx"], "weight": 1.2, "stemlang": "english", "field": "any"},
    {"query": "\"peierls substitution\" derivation", "weight": 1.1, "stemlang": "english", "field": "any"},
    {"query": "peierls (gauge OR magnetic OR tight-binding)", "weight": 0.9, "stemlang": "english", "field": "any"},
    {"query": "\"substituição de peierls\"", "weight": 1.0, "stemlang": "portuguese", "field": "any"}
  ],
  "filters": {"ext": ["lyx", "pdf"]},
  "per_query": 25,
  "top_k": 20,
  "snippets": 3,
  "ctx_words": 20,
  "collapse_dups": true
}
```

---

## Step 4: Bounded Refinement & Excerpt Verification *(Only When Needed)*

1. **Refinement:** Only run a second `recoll_batch_search` if `total_returned < 3`
   or the returned candidates miss the user's constraints.
2. **Batched excerpt verification:** Only if snippets/titles/paths leave
   relevance genuinely unclear for 1–3 promising candidates, call `recoll_excerpt`
   **once** with `udis: ["<udi1>", "<udi2>"]`, `terms: ["term1", "term2"]`, and
   `max_chars: 2500`.

---

## Step 5: Semantic Reranking & Output Format

1. **Filter & rerank by true semantic relevance:**
   - Discard false positives (passing mentions, bibliography citations,
     unrelated homonyms, boilerplate).
   - Rank surviving files strictly by how well their title and content answer the
     user's conceptual intent — **not** by raw `rrf_score`.
2. **Present the ranked document list** (default top 5–10 matches, or the count
   the user asked for) using this **REQUIRED** Markdown template verbatim for
   every result. **NEVER omit the `File:` / `Folder:` lines or abbreviate paths
   with `...`** — always copy the exact full `path`, `companion_pdf` (if
   present), and `folder` strings from JSON into inline code backticks so the
   user can copy them directly:

   ```markdown
   1. [Title or Filename](file:///full/abs/path/to/file.ext) ([PDF](file:///full/abs/path/to/file.pdf) · [Folder](file:///full/abs/parent/dir))
      - **File:** `/full/abs/path/to/file.ext`
      - **PDF:** `/full/abs/path/to/file.pdf` *(include only when `companion_pdf` is present)*
      - **Folder:** `/full/abs/parent/dir`
      - **Metadata:** `mtype` · `mtime` · matched page(s) *(+duplicate count/note if > 0)*
      - **Why it matches:** 1–2 concise sentences explaining the conceptual connection (and title match if applicable).
      - **Relevant excerpt:** short grounded snippet from the document.
   ```

   *(If `ipath` is non-empty, note the internal path in Metadata; omit the
   `[PDF](...)` link and `PDF:` line when `companion_pdf` is absent.)*

3. **Search Coverage Footer:**
   - End with 1–2 lines summarizing the query angles/filters used, plus quick
     suggestions to narrow or broaden if needed.
   - Include a 1-line tip: *"Say `open #1`, `open #1 pdf`, or `open #1 folder` to open in your native app or file manager."*

---

## Opening Files or Folders Natively

Antigravity opens clicked `file://` links inside its own sidebar. Whenever the
user asks to open a search result in its **native application** or **native file
manager** (e.g. *"open #1"*, *"open #1 pdf"*, *"open #1 folder"*, *"show #2 in
folder"*), call `recoll_open` directly in 1 call without re-running Recoll
search:

- Native app: `recoll_open(path="/abs/path/to/file.lyx")`
- Companion PDF: `recoll_open(path="/abs/path/to/file.lyx", pdf=true)`
- Parent folder (file selected in file manager): `recoll_open(path="/abs/path/to/file.lyx", folder=true)`
