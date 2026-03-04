# Ingestion Monitoring and Improvements

## Overview

Ingestion correctness is critical — documents must be fully and accurately processed so no vital information is silently skipped. This plan covers four related problems: monitoring ingestion quality, avoiding costly full re-ingestion when the pipeline changes, enabling targeted partial re-ingestion by step, and retrying failed entity extraction without re-ingesting the whole document.

---

## 1. Ingestion Step Monitoring

**Problem:** Ingestion steps can partially fail (e.g. 2 of 16 figures fail to extract) with no structured record of what failed, making it impossible to know whether a document was fully ingested or to target only the failed parts for re-processing.

**Goal:** Every ingestion step produces a structured result stored in the document registry. The UI surfaces partial failures so the user knows a document may be missing content.

**Design:**

Each document's registry entry gains a `steps` record written at the end of each pipeline stage:

```json
{
  "document_id": "abc123",
  "ingestion_status": "partial",
  "steps": {
    "pdf_parsing":        { "status": "ok",      "pages": 312 },
    "chunking":           { "status": "ok",      "chunks": 847 },
    "figure_extraction":  { "status": "partial", "extracted": 14, "failed": 2, "failed_pages": [88, 143] },
    "entity_extraction":  { "status": "partial", "chunks_processed": 845, "failed": 2 }
  }
}
```

**Top-level `ingestion_status` values:** `ok`, `partial`, `failed`

**Required changes:**
- `IngestionService` — each step returns a structured result object instead of just raising on failure
- `document_registry.json` — schema extended with `ingestion_status` and `steps`
- API — expose step results so the frontend can show warnings for partial ingestion
- Configurable failure threshold — abort early and mark document `failed` if a critical step fails beyond a threshold, to avoid incurring further cost on a bad ingestion

---

## 2. Pipeline Updates Without Full Re-ingestion

**Problem:** When the ingestion pipeline is improved (e.g. better figure extraction, new chunk types, updated prompts), every existing document requires a costly full re-ingestion to pick up the change.

**Goal:** Be able to re-run only the changed step against already-stored documents without re-uploading or re-processing the entire pipeline.

**Dependencies:** Requires items 3 (partial re-ingestion) and PDF storage (see below).

---

## 3. Partial Re-ingestion by Pipeline Step

**Problem:** Steps that produce ChromaDB-stored chunks (figure extraction, table extraction, chunking) currently require full re-ingestion because there is no way to delete and replace only the affected chunk types. Steps that update only the document registry (e.g. entity extraction backfill) are already cheap to re-run via migration scripts — this issue is specific to ChromaDB-stored chunks.

**Required changes:**

**(a) Store original PDFs server-side**
- PDFs must be retained after ingestion so re-extraction steps can run without user re-upload
- Storage location: `data/documents/{document_id}/original.pdf` (local), S3/GCS (cloud)

**(b) `delete_chunks_by_type()` on `ChromaVectorStore`**
```python
def delete_chunks_by_type(self, document_id: str, chunk_type: str) -> int:
    """Delete all chunks of a given type for a document. Returns count deleted."""
```
- Operates on the `chunk_type` metadata field already stored on every chunk
- Chunk types: `text`, `table`, `figure`, `entity` (verify against current metadata schema)

**(c) Targeted re-run path in `IngestionService`**
```python
async def reingest_step(
    self,
    document_id: str,
    step: Literal["figures", "tables", "chunking", "entities"]
) -> StepResult:
    """Re-run a single pipeline step. Deletes existing chunks of that type,
    re-extracts from the stored PDF, re-embeds, and re-stores."""
```
- Skips PDF parsing and full chunking when not needed
- Updates the step result in the document registry on completion

---

## 4. Entity Extraction Retry Logic

**Problem:** Individual chunk LLM calls that fail during entity extraction are currently logged and skipped, silently producing an incomplete entity index. There is no way to re-run extraction on just the failed chunks without full re-ingestion.

**Required changes:**

- **Exponential backoff** on transient LLM failures (rate limits, timeouts) during extraction
- **Per-chunk error tracking** in the entity index — each chunk records whether extraction succeeded, failed transiently, or failed permanently
- **Targeted re-extraction path** — a method (and migration script) to re-run entity extraction only on chunks marked as failed, without touching any other pipeline step
- **Registry integration** — entity extraction failures surfaced in the `steps.entity_extraction` status record (item 1)

---


## 5. Anthropic Message Batches API for ingestion LLM calls (BATCH_API_OPTIMIZATION) — ingestion LLM calls (entity extraction, figure extraction, table extraction via Haiku) currently use synchronous litellm.completion() per chunk. The Message Batches API offers a 50% token discount for non-time-sensitive batch workloads. Since ingestion already runs inside Celery tasks (fire-and-forget, not latency-sensitive), these calls are ideal candidates. Implementation: replace per-chunk completion() calls in services/ingestion/entity_extractor.py and services/ingestion/figure_extractor.py with Anthropic Batches API submission; Celery task polls for batch completion before storing results. Estimated savings: ~50% on all ingestion LLM costs.

---

## 6. BM25 Staleness in the Query Service

**Problem:** The query service's in-memory BM25 index is a point-in-time snapshot built from ChromaDB at startup. Documents ingested, re-ingested, or deleted while the service is running are invisible to BM25 keyword search until the next restart. Vector search (ChromaDB) reflects changes immediately because the Celery ingestion worker writes directly to the shared ChromaDB instance.

**Current behavior:**
- New document ingested → vector search finds it; BM25 misses it
- Document re-ingested → vector search sees new chunks; BM25 may return stale chunks
- Document deleted → vector search stops returning it; BM25 still returns it

**Acceptable trade-off for now:** Ingestion is infrequent and the service restarts regularly (docker compose deployments). BM25 staleness is a degraded result, not a correctness failure — the answer will still be grounded in real retrieved text.

**Future fix options:**
- After each ingestion job completes, send a lightweight signal (Redis pub/sub or a POST to an internal endpoint) that triggers `rebuild_from_vector_store()` in the query service
- Background refresh task that rebuilds BM25 on a schedule (e.g. every 5 minutes)
- Move BM25 into a shared store (e.g. Redis with a BM25S sparse index) so both services read from the same state

---

## Implementation Order

These items have dependencies:

```
1 (step monitoring) ← foundation for all others
3a (PDF storage)    ← required by 3b, 3c, and 2
3b (delete_chunks_by_type) ← required by 3c and 2
3c (reingest_step)  ← required by 2
4 (entity retry)    ← can be done independently after 1
```

Suggested order: **1 → 3a → 3b → 3c → 4 → 2**
