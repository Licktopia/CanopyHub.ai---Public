# Plan: Improved Citations

**Branch:** `feat/improved-citations`
**Status:** Planning
**Scope:** Frontend citation display + PDF highlighting improvements. No re-ingestion required for items 1–4.

---

## Background

Lawyer feedback: the tool returns accurate, high-quality answers. The citation experience needs improvement in two areas:

1. The quoted excerpt shown in source cards is too long (full 600-token chunk) — the relevant passage is hard to locate quickly.
2. PDF highlighting has several failure modes that make it unreliable for navigating to the cited passage.

**Reference document used for investigation:** `EPA-R10-OAR-2023-0348-0091_content.pdf`
**Failing citation example:** Source card showing `p. 22–23 · 2. The EPA incorrectly endorses Alaska's decision…`

---

## Issues

### Issue 1 — Inline citation badge shows only the first page of a multi-page chunk

**File:** `query/frontend/src/lib/citationPreprocess.ts:54`

```typescript
// Current — always first page only
const pagePart = source.page_numbers?.length
  ? `p. ${source.page_numbers[0]}`

// Should be
const pagePart = source.page_numbers?.length
  ? `p. ${source.page_numbers[0]}${source.page_numbers.length > 1 ? `–${source.page_numbers[source.page_numbers.length - 1]}` : ''}`
```

Note: `SourceCard.tsx:177` already does this correctly with `source.page_numbers.join('–')`. The inline badge just needs to match.

---

### Issue 2 — Multi-page chunk highlighting stops at the end of the first page

**File:** `query/frontend/src/components/pdf/PdfViewer.tsx:372`

```typescript
// Current — highlighter only applied to the first page
customTextRenderer={pageNum === pageNumber ? textHighlighter : undefined}
```

The `textHighlighter` closure tracks `charsHighlighted` as mutable state across text items within a single render sequence. Once the first page's text items are exhausted, the state carries over — but the closure is never applied to subsequent pages because the condition excludes them.

**Fix:** Apply the highlighter to all pages in `source.page_numbers`, not just `page_numbers[0]`. The context needs to be extended to pass the full `page_numbers` array to the viewer (currently only `pageNumber` — the first page — is passed). The `textHighlighter` closure must also reset `charsHighlighted` to 0 at the start of each new page, and on pages after the first it should begin highlighting from the start of the page text (not search for the passage start again, since that text is on the previous page).

**Context changes needed:**
- `PdfViewerContext.tsx`: add `pageNumbers: number[]` to `ViewerState` and populate from `source.page_numbers`
- `PdfViewer.tsx`: change the `customTextRenderer` condition to `source.page_numbers.includes(pageNum)`; pass page index into the highlighter so it knows whether to search for start or just continue

---

### Issue 3 — Highlight fails on chunks where text starts mid-page (overlap continuation)

**Root cause:** When a chunk starts with overlap text carried over from the previous chunk, the chunk text begins mid-sentence. Page 22 of the reference document opens with `"because they do not account for chemical transformation…"` — a sentence continuation. The highlighter searches for the first 30 chars of chunk text on `page_numbers[0]`. If the chunk text opens with this continuation, the search string should exist on page 22 and match. However, two failure modes can still occur:

1. **Whitespace normalization mismatch.** The chunker normalizes whitespace during ingestion; the PDF text layer delivers raw text with embedded newlines and inconsistent spacing. The `fullText.replace(/\s+/g, ' ')` in `PdfViewerContext` normalizes the search string, but the PDF text items themselves are not normalized before comparison in `textHighlighter`. So a search for `"because they do not"` (normalized) against a PDF text item of `"because"` (a single word) is fine — but if the PDF delivers `"because\nthey"` as one item the comparison may still fail.

2. **Special characters.** Smart quotes (`'` U+2019 vs `'` U+0027), em-dashes, section symbols, or encoding artifacts in either the stored chunk text or the PDF text layer can cause the 30-char prefix to not match even when the text is visually identical.

**Fix:** Normalize both the search string and each PDF text item before comparison:
- Collapse whitespace, replace smart quotes with straight quotes, normalize dashes
- Use a more forgiving match: instead of requiring `fullTextLower.slice(0, 30)` to appear as a contiguous substring, build a sliding window of 5 consecutive words from the chunk start and match against the accumulated PDF text stream

---

### Issue 4 — Chunk excerpt too long (600 tokens); relevant passage hard to locate

**Context:** Chunks are ~600 tokens by design (section-aware, preserves structure). The source card shows the full chunk text, truncated to 280 chars with a "show more" toggle. Even at 280 chars, the lawyer cannot quickly identify the 1–2 sentences that actually answer their question.

**Two options considered:**

#### Option A — Claude emits a focused quote per citation (recommended)
Ask Claude to output a short verbatim quote alongside each `[Excerpt N]` reference. The quote is the 1–3 sentences within the chunk that directly support the cited claim.

**Implementation:**
- Add instruction to `query/prompts/system_prompt.txt`: after each `[Excerpt N]`, Claude also emits `[Quote N: "…verbatim text…"]` on a new line (or inline using a delimiter)
- Parse these tags in `query/query_service.py` alongside the existing `_parse_cited_excerpts()` logic
- Add `quoted_text: str | None` field to `SourceChunk` in `shared/models/schemas.py`
- In `SourceCard.tsx`: display `quoted_text` prominently (highlighted) above the full chunk text, which moves to a "full context" disclosure

**Pros:** No re-ingestion. Quote is grounded in the answer — it's the exact sentence Claude used.
**Cons:** Adds ~30–50 tokens per citation to output; small risk of Claude hallucinating the quote text rather than copying verbatim (mitigated by strong prompt instruction and grounding in retrieved text).

#### Option B — Re-ingest with smaller chunks (~300 tokens)
Reduce `CHUNK_TARGET_TOKENS` in `ingestion/chunker.py` from 600 to ~300 and re-ingest all documents.

**Pros:** Simpler code. Highlights cover a narrower passage automatically.
**Cons:** Requires re-ingesting every document in production. More chunks = more retrieval candidates = potentially noisier results without retuning `n_results`. Not immediately actionable.

**Decision: Option A** unless re-ingestion is planned for another reason.

---

## Implementation Order

| # | Issue | Files | Complexity |
|---|-------|-------|-----------|
| 1 | Inline badge page range | `citationPreprocess.ts` | Trivial (1 line) |
| 2 | Robust highlight text matching | `PdfViewer.tsx` | Small |
| 3 | Multi-page highlight continuation | `PdfViewerContext.tsx`, `PdfViewer.tsx` | Medium |
| 4 | Focused quote per citation | `system_prompt.txt`, `query_service.py`, `schemas.py`, `SourceCard.tsx` | Large |

Start with 1–3 (all frontend, no backend changes), then tackle 4 as a separate sub-task.

---

## Files to Change

### Items 1–3 (highlighting fixes)
- `query/frontend/src/lib/citationPreprocess.ts` — page range in `buildExcerptLink()`
- `query/frontend/src/context/PdfViewerContext.tsx` — add `pageNumbers` to `ViewerState`
- `query/frontend/src/components/pdf/PdfViewer.tsx` — multi-page highlighter, robust matching

### Item 4 (focused quotes)
- `query/prompts/system_prompt.txt` — add `[Quote N: "…"]` instruction
- `query/query_service.py` — parse `[Quote N: "…"]` tags, populate `quoted_text`
- `shared/models/schemas.py` — add `quoted_text: str | None` to `SourceChunk`
- `query/frontend/src/components/sources/SourceCard.tsx` — display `quoted_text`
- `query/frontend/src/types/api.ts` — add `quoted_text` to frontend `SourceChunk` type

---

## Test Cases to Add

- `tests/test_api_endpoints.py` — verify `quoted_text` field present and non-empty when citations are found
- `tests/test_query_service.py` — unit test `_parse_cited_excerpts()` with `[Quote N: "…"]` tags
- Manual: re-run the G.2 query against `EPA-R10-OAR-2023-0348-0091_content.pdf` and verify:
  - Inline badges show `p. 22–23` not `p. 22`
  - Clicking "p. 22–23" highlights text on both page 22 and page 23
  - Source card shows a focused quoted sentence, not the full chunk
