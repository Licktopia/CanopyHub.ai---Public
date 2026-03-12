# Plan: TOC Viewer

## Overview

Surface the per-document section outline in both the ingestion UI and the query UI.
A "TOC" button on each document card fetches the section list and displays it —
useful for verifying parsing quality in the ingestion app, and for orienting the
lawyer before querying in the query app.

## Background: how section data is generated

TOC data is **not stored as a separate table**. It is reconstructed on-demand from
chunk metadata by `PGVectorStore.get_document_sections()`:

1. Fetch all chunks for the document
2. Group by `section_title` — each unique title becomes one section entry
3. Compute the PDF page range spanned by all chunks under that title (`start_page` / `end_page`)
4. Track the printed page numbers too (`start_doc_page` / `end_doc_page`)
5. Return sorted by `start_page`

`section_title` values on chunks come from two sources:
- **With a TOC** (`has_toc=true`): the embedded PDF TOC (or LLM extraction from TOC
  pages) assigns section titles page-by-page as the parser walks the document
- **Without a TOC** (`has_toc=false`): font-based header detection — text that is
  ≥15% larger than body text and bold is treated as a header and becomes the
  `current_section` for subsequent blocks

This means **all documents produce section data**, including those with `has_toc=false`.
Quality depends on how consistently the document uses distinct typography for headers.

## Decisions

| Decision | Choice |
|----------|--------|
| Button label | "TOC" + list icon |
| Which documents show the button | All documents |
| Empty state | "No sections detected" message |
| Columns displayed | Section title + doc page range + PDF page range |
| Ingestion UI interaction | Inline expand panel (consistent with quality signals pattern) |
| Query UI interaction | Modal overlay |

## Files to Change

| File | Change |
|------|--------|
| `ingestion/ingestion_service.py` | Add `get_document_sections()` wrapper method |
| `ingestion/api/documents_api.py` | Add `GET /documents/{id}/sections` endpoint |
| `ingestion/frontend/src/types/api.ts` | Add `DocumentSection` interface |
| `query/frontend/src/types/api.ts` | Add `DocumentSection` interface |
| `ingestion/frontend/src/api/documents.ts` | Add `getDocumentSections()` API function |
| `query/frontend/src/api/documents.ts` | Add `getDocumentSections()` API function |
| `ingestion/frontend/src/components/DocumentList.tsx` | Add TOC button + inline expand panel to `DocumentRow` |
| `query/frontend/src/components/documents/DocumentItem.tsx` | Add hover TOC icon button |
| `query/frontend/src/components/documents/TocModal.tsx` | New modal component (TOC display) |

## Detailed Steps

### Step 1 — Backend: add service method

In `ingestion/ingestion_service.py`, add alongside `list_documents()`:

```python
def get_document_sections(self, document_id: str) -> list[dict]:
    """Return the section outline reconstructed from chunk section_title metadata."""
    return self._vector_store.get_document_sections(document_id)
```

### Step 2 — Backend: add API endpoint

In `ingestion/api/documents_api.py`, add after the existing `GET /{document_id}/file` route:

```
GET /api/documents/{document_id}/sections
```

- Calls `service.get_document_sections(document_id)`
- Returns a list of section dicts
- 404 if document not found
- No auth requirement beyond the existing middleware (consistent with other document endpoints)
- ALB routing: `/api/documents*` already routes to the ingestion service, so both
  frontends reach this endpoint without any routing changes

### Step 3 — Shared types

Add to both `ingestion/frontend/src/types/api.ts` and `query/frontend/src/types/api.ts`:

```typescript
export interface DocumentSection {
  section_title: string
  start_page: number
  end_page: number
  start_doc_page: string | null
  end_doc_page: string | null
}
```

### Step 4 — Shared API function

Add to both `ingestion/frontend/src/api/documents.ts` and `query/frontend/src/api/documents.ts`:

```typescript
export async function getDocumentSections(documentId: string): Promise<DocumentSection[]> {
  const res = await client.get<DocumentSection[]>(`/documents/${documentId}/sections`)
  return res.data
}
```

### Step 5 — Ingestion UI: TOC button + inline panel

In `DocumentRow` (`ingestion/frontend/src/components/DocumentList.tsx`):

- Add `showToc` and `tocSections` state, plus a `tocLoading` flag
- Add a small "TOC" button (with list icon) in the action area alongside the ⚠ quality
  signals button and the delete button
- On first click: fetch sections, cache result in state, toggle panel open
- On subsequent clicks: toggle open/closed (no re-fetch)
- Render an inline expand panel below the row, same visual style as the quality signals
  panel (border-t, subtle background, small text)
- Panel content: a compact table — Section | Doc Pages | PDF Pages
- Empty state: "No sections detected" in muted text

### Step 6 — Query UI: TOC button in DocumentItem

In `query/frontend/src/components/documents/DocumentItem.tsx`:

- Add an optional `onShowToc?: () => void` prop
- Render a small list icon button on the right, visible on row hover
- Calls `onShowToc()` when clicked; stops event propagation so it doesn't trigger scope selection

### Step 7 — Query UI: TocModal component

New file `query/frontend/src/components/documents/TocModal.tsx`:

- Props: `documentName: string`, `sections: DocumentSection[]`, `loading: boolean`, `onClose: () => void`
- Modal overlay (fixed, backdrop blur or dim)
- Header: document name + "Table of Contents"
- Body: table — Section | Doc Pages | PDF Pages
- Empty state: "No sections detected"
- Loading state: spinner
- Dismiss: Escape key or click outside or ✕ button

### Step 8 — Query UI: wire up in DocumentLibrary

In `DocumentLibrary.tsx` (`BundleSection`), where `DocumentItem` is rendered:

- Add `tocDocumentId` state (which doc's TOC modal is open, or null)
- Add `tocSections` state and `tocLoading` flag
- Pass `onShowToc` to `DocumentItem` that sets `tocDocumentId`, fetches sections, opens modal
- Render `TocModal` when `tocDocumentId` is set

## Display Format

Columns shown in the TOC panel/modal:

| Section | Doc Pages | PDF Pages |
|---------|-----------|-----------|
| Executive Summary | 1–3 | 4–6 |
| 1. Visibility Analysis | 4–22 | 7–25 |
| 2. BART Determination | 23–67 | 26–70 |

- **Doc Pages**: printed page numbers from the document footer (`start_doc_page`–`end_doc_page`).
  Falls back to "—" if null.
- **PDF Pages**: PDF page numbers (`start_page`–`end_page`). Always available.
- If `start_page === end_page`, show a single number rather than a range.

## Notes

- No new Alembic migration needed — section data is derived from existing chunk rows
- No new Pydantic schema needed in `shared/models/schemas.py` — endpoint returns plain
  `list[dict]`; both frontends type it locally via `DocumentSection`
- The `get_document_sections()` call fetches all chunks for the document, which may be
  slow for very large documents (1000+ chunks). If this becomes a performance concern,
  a dedicated SQL query grouping by `section_title` would be more efficient — but defer
  until there is evidence of a problem.
