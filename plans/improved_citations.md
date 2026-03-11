# Plan: Improved Citations

**Branch:** `feat/improved-citations`
**Status:** In Progress
**Scope:** Frontend citation display, PDF highlighting, and focused verbatim quotes from Claude. No re-ingestion required.

---

## Background

Lawyer feedback: the tool returns accurate, high-quality answers. The citation experience needs improvement in three areas:

1. The inline citation badge shows only the first page of a multi-page chunk.
2. PDF text highlighting has failure modes (whitespace/encoding mismatches, multi-page chunks).
3. The quoted excerpt shown in source cards is the full ~600-token chunk — the relevant passage is hard to locate quickly, and clicking "View" highlights the entire chunk in the PDF rather than the specific sentences that answer the question.

**Reference document used for investigation:** `EPA-R10-OAR-2023-0348-0091_content.pdf`

---

## Implementation Order

Issues are reordered from the original plan. Focused quotes (Issue 4) now comes before multi-page highlighting (Issue 2) because a short quote is much easier to highlight across pages than a 600-token chunk.

| # | Issue | Files | Complexity |
|---|-------|-------|-----------|
| 1 | Inline badge page range | `citationPreprocess.ts` | Trivial |
| 3 | Robust highlight text matching | `PdfViewer.tsx` | Small |
| 4 | Focused quotes from Claude | Prompts, services, schema, frontend | Medium-large |
| 2 | Multi-page highlight (using short quote) | `PdfViewerContext.tsx`, `PdfViewer.tsx` | Small |

---

## Issue 1 — Inline citation badge shows only the first page of a multi-page chunk

**File:** `query/frontend/src/lib/citationPreprocess.ts:56`

The `buildExcerptLink()` function builds the badge label using only `page_numbers[0]`. `SourceCard.tsx:200` already shows the full range with `page_numbers.join('–')`. The inline badge should match.

```typescript
// Current (line 56)
: (source.page_numbers?.length ? `p. ${source.page_numbers[0]}` : '')

// Fixed
: (source.page_numbers?.length
  ? `p. ${source.page_numbers[0]}${source.page_numbers.length > 1 ? `–${source.page_numbers[source.page_numbers.length - 1]}` : ''}`
  : '')
```

---

## Issue 3 — Highlight fails on whitespace/encoding mismatches

**File:** `query/frontend/src/components/pdf/PdfViewer.tsx` (lines 178–228)

**Root cause:** The chunker normalizes whitespace during ingestion, but the PDF text layer delivers raw text with embedded newlines, smart quotes (`'` vs `'`), em-dashes, and inconsistent spacing. The highlighter's 30-char prefix search fails when these don't match.

**Fix:**

1. Add a `normalizeForMatch(str)` utility that:
   - Collapses whitespace (`\s+` → single space)
   - Replaces smart quotes with straight quotes (`\u2018\u2019` → `'`, `\u201c\u201d` → `"`)
   - Normalizes dashes (`\u2013\u2014` → `-`)
   - Lowercases

2. In the `textHighlighter` closure, normalize both the search string and each PDF text item before comparison.

3. Replace the rigid 30-char prefix match with a sliding window of ~5 consecutive words from the highlight text start. Match against the accumulated (normalized) PDF text stream.

**Tests to add:** Unit tests for `normalizeForMatch()` with edge cases — `\n` mid-word, smart quotes, em-dashes, section symbols.

---

## Issue 4 — Focused verbatim quotes from Claude

**Context:** Chunks are ~600 tokens. The source card shows the full chunk text, truncated to 280 chars. Even truncated, the lawyer can't quickly find the 1–3 sentences that actually answer the question. Clicking "View" highlights the entire chunk in the PDF — which can span a full page of irrelevant text.

### Approach: Citation block at end of response

Claude's analysis stays clean — no inline quotes cluttering the answer. At the end of the response, Claude emits a structured `<citations>` block with the verbatim quote for each cited excerpt:

```
[Analysis text with [Excerpt 1] and [Excerpt 3] citations as usual...]

<citations>
[Excerpt 1]: "The annualized cost of SCR for Units 1 and 2 was estimated at $45.2 per ton of NOx removed"
[Excerpt 3]: "EPA concluded that Alaska's four-factor analysis did not adequately consider the remaining useful life"
</citations>
```

The `<citations>` block is parsed and stripped before the answer reaches the frontend. Each quote is attached to the corresponding `SourceChunk` as `quoted_text`.

### Both query paths

This must be implemented in **both** the standard query path and the agent path.

| Aspect | Standard query | Agent query |
|--------|---------------|-------------|
| **Prompt file** | `query/prompts/system_prompt.txt` | `query/prompts/agent_system_prompt.txt` |
| **Answer generation** | Single LLM call in `query_service.py` | `finish_research` → final synthesis in `agent_service.py` |
| **Excerpt numbering** | Sequential from single retrieval | Globally continuous across `query_documents` calls |
| **Parsing location** | `query_service.py:_parse_cited_excerpts()` | `agent_service.py` (calls same function) |
| **Streaming** | SSE via `queries_api.py` | SSE via `agent_api.py` |

### Implementation details

#### A. Prompt changes

Add to both `system_prompt.txt` and `agent_system_prompt.txt`:

```
After your answer, emit a <citations> block listing the exact verbatim quote from each
cited excerpt. Each line must be: [Excerpt N]: "exact verbatim text from the excerpt"

The quote must be copied character-for-character from the excerpt — do not paraphrase,
reorder, or edit the text. Select only the 1–3 sentences that directly support your
cited claim. If you cited the same excerpt for multiple claims, include the most
representative quote.

<citations>
[Excerpt 1]: "verbatim quote here"
[Excerpt 3]: "verbatim quote here"
</citations>
```

For agent mode, this instruction should be part of the `finish_research` context so it applies to the final synthesis, not to intermediate tool calls.

#### B. Parsing: `_parse_cited_excerpts()` in `query/query_service.py`

Extend the existing function (or add a companion `_parse_citation_quotes()`) to:

1. Extract the `<citations>...</citations>` block from the answer text
2. Parse each `[Excerpt N]: "..."` line into a mapping of excerpt number → quoted text
3. Strip the `<citations>` block from the answer text (so it's never shown to the user)
4. Attach `quoted_text` to each `SourceChunk` in the returned sources list

**Validation step:** Verify that `quoted_text` is a substring of the chunk's `text` (after whitespace normalization). If not, discard the quote — this catches hallucinated quotes. Fall back to showing the truncated chunk as today.

Both `query_service.py` and `agent_service.py` call `_parse_cited_excerpts()`, so the parsing logic is shared.

#### C. Streaming consideration

In streaming mode, the `<citations>` block arrives at the end of the token stream. Two options:

1. **Buffer the last ~500 chars** and check for `<citations>` before emitting the final tokens. Strip it before the last SSE token event. This prevents the raw `<citations>` block from flashing in the UI.
2. **Emit all tokens, then send a `citations` SSE event** with the parsed quotes. The frontend strips the `<citations>` text from the displayed answer when it receives this event.

Option 2 is simpler and keeps the streaming path clean. The brief flash of `<citations>` text can be avoided by having the frontend hide any text after `<citations>` as it streams in (a simple regex check during rendering).

#### D. Schema changes

**Backend** — `shared/models/schemas.py` (line ~295):
```python
class SourceChunk(BaseModel):
    # ... existing fields ...
    quoted_text: str | None = None  # Verbatim quote from the answer
```

**Frontend** — `query/frontend/src/types/api.ts` (line ~112):
```typescript
export interface SourceChunk {
  // ... existing fields ...
  quoted_text?: string | null
}
```

#### E. Source card changes — `query/frontend/src/components/sources/SourceCard.tsx`

When `quoted_text` is present:
- Display the quote prominently (styled as a highlighted blockquote)
- Move the full chunk text behind a "Show full context" disclosure
- The "View" button opens the PDF and highlights `quoted_text` (not the full chunk)

```
┌─────────────────────────────────────────────────────┐
│ #3  Regional Haze SIP   p. 22–23  § Four-Factor     │
│                                                      │
│ "The annualized cost of SCR for Units 1 and 2 was   │
│  estimated at $45.2 per ton of NOx removed"          │
│                                                      │
│ ▸ Show full context                                  │
│                                          [View]      │
└─────────────────────────────────────────────────────┘
```

#### F. PDF highlight changes — `PdfViewerContext.tsx`

`openViewer()` currently sets `highlightText = source.text` (the full chunk). Change to:

```typescript
const highlightText = source.chunk_type === 'text'
  ? (source.quoted_text ?? source.text).trim().replace(/\s+/g, ' ') || null
  : null
```

This makes the PDF highlighter search for the short quote instead of the full chunk — much more reliable and visually precise.

---

## Issue 2 — Multi-page highlighting (simplified by focused quotes)

**Files:** `PdfViewerContext.tsx`, `PdfViewer.tsx`

With focused quotes (Issue 4), the highlight text is typically 1–3 sentences — almost always on a single page. The multi-page problem becomes rare. But for the cases where a quote does span a page break:

### Changes

**`PdfViewerContext.tsx`:** Add `pageNumbers: number[]` to `ViewerState`, populated from `source.page_numbers` in `openViewer()`.

**`PdfViewer.tsx` (line 372):** Change the `customTextRenderer` condition:

```typescript
// Current — first page only
customTextRenderer={pageNum === pageNumber ? textHighlighter : undefined}

// Fixed — all pages in the citation
customTextRenderer={pageNumbers.includes(pageNum) ? textHighlighter : undefined}
```

**Highlighter behavior:** Because the quote is short (1–3 sentences), the existing highlighter logic works across pages without cross-page state tracking. The highlighter searches for the quote's first ~30 chars (or 5-word sliding window from Issue 3) on each page independently. On whichever page the quote starts, it finds the match and highlights forward. If the quote does span two pages, the portion on page 2 will be found by the same search since the quote's start might be on page 1 — but in practice, a 1–3 sentence quote rarely spans pages.

For the rare case where a quote genuinely spans a page boundary, the highlighter will highlight the portion it finds on each page. This is acceptable — the lawyer sees the highlighted start on page 1 and can read into page 2.

---

## Files to Change (complete list)

### Issue 1
- `query/frontend/src/lib/citationPreprocess.ts` — page range in `buildExcerptLink()`

### Issue 3
- `query/frontend/src/components/pdf/PdfViewer.tsx` — `normalizeForMatch()`, sliding-window matching in `textHighlighter`

### Issue 4
- `query/prompts/system_prompt.txt` — add `<citations>` block instruction
- `query/prompts/agent_system_prompt.txt` — add `<citations>` block instruction (in `finish_research` context)
- `query/query_service.py` — parse `<citations>` block, strip from answer, attach `quoted_text` to sources
- `query/agent_service.py` — same parsing (likely calls shared function from `query_service.py`)
- `shared/models/schemas.py` — add `quoted_text: str | None` to `SourceChunk`
- `query/frontend/src/types/api.ts` — add `quoted_text` to frontend `SourceChunk` type
- `query/frontend/src/components/sources/SourceCard.tsx` — display `quoted_text`, disclosure for full context
- `query/frontend/src/context/PdfViewerContext.tsx` — prefer `quoted_text` for highlight text

### Issue 2
- `query/frontend/src/context/PdfViewerContext.tsx` — add `pageNumbers: number[]` to `ViewerState`
- `query/frontend/src/components/pdf/PdfViewer.tsx` — apply highlighter to all pages in `pageNumbers`

---

## Test Cases

### Unit tests
- `tests/test_query_service.py` — `_parse_citation_quotes()`:
  - Parses well-formed `<citations>` block with multiple excerpts
  - Strips `<citations>` block from answer text
  - Validates quoted text is substring of chunk text (after normalization)
  - Discards hallucinated quotes that don't match chunk text
  - Handles missing `<citations>` block gracefully (no quotes, no crash)
  - Handles partial/malformed block
- `tests/test_query_service.py` — streaming: `<citations>` block stripped before reaching frontend
- Frontend unit tests for `normalizeForMatch()` — smart quotes, `\n` mid-word, em-dashes, section symbols

### Manual tests
- Re-run a complex query against `EPA-R10-OAR-2023-0348-0091_content.pdf` and verify:
  - Inline badges show `p. 22–23` not `p. 22`
  - Source cards show a focused quoted sentence above "Show full context"
  - Clicking "View" highlights only the quoted sentence in the PDF, not the full chunk
  - Clicking a badge for a multi-page chunk highlights the quote on the correct page
- Run same query via agent mode and standard mode — both produce `quoted_text` in source cards
