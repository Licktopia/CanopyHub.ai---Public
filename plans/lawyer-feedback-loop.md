# Plan: Lawyer Feedback Loop

**Branch:** `feat/lawyer-feedback-loop`
**Status:** Implemented (v0.4.0)
**Scope:** Prompt improvement (BLUF) + lightweight feedback UI + PostgreSQL feedback storage. No re-ingestion or model fine-tuning required.

---

## Background

Lawyer feedback: responses are accurate and contain the answer, but for targeted questions the answer is not always surfaced at the beginning. The lawyer has to read through supporting detail to find it.

Two distinct problems:
1. **Surfacing problem** — the answer is buried rather than leading the response.
2. **Feedback gap** — there is no mechanism for the lawyer to signal response quality, which means there is no data to drive iterative improvement.

---

## Goals

1. Fix the surfacing problem immediately via prompt change (BLUF — Bottom Line Up Front: direct answer first, then supporting detail).
2. Add a lightweight feedback UI to the query frontend so the lawyer can rate responses and flag the useful answer.
3. Store feedback in PostgreSQL (persistent in production; survives container restarts and redeployments).
4. Feed high-quality flagged responses into `data/eval/test_cases.yaml` to grow the evaluation harness.

**What this is NOT:**
- This is not Claude model fine-tuning (Claude weights cannot be changed by users).
- Feedback improves prompts, retrieval configuration, and chunking — not model weights.

---

## Signal Semantics

| Signal | Meaning | What it diagnoses |
|--------|---------|-------------------|
| Thumbs up | Answer IS contained in the response | Retrieval + generation worked |
| Thumbs down | Answer is NOT in the response | Retrieval failure or LLM missed the relevant chunks |
| Flag answer (text selection) | Marks WHERE in the response the answer appears | Response structure — answer buried rather than leading (BLUF not holding) |

"Flag answer" only makes sense on a thumbs-up response — the answer was found, but the lawyer had to hunt for it.

---

## Phase 1: Prompt Change (BLUF)

**Effort:** ~30 minutes. Do this first — it may resolve most of the surfacing problem.

### Change

Add a "direct answer first" instruction to `query/prompts/system_prompt.txt`:

> Always open your response with a direct 1–2 sentence answer to the question. Follow with supporting detail, analysis, and citations. Do not bury the answer in the middle of a longer explanation.

### Validation

- Run 5–10 representative lawyer queries manually.
- Confirm the first 1–2 sentences contain a direct answer before elaboration begins.
- If BLUF is consistently present → Phase 1 complete.

---

## Phase 2: Feedback UI

### 2a. Thumbs Up / Thumbs Down

Add thumbs-up / thumbs-down buttons below each query response in the query frontend (`query/frontend/`).

- Visible after a response completes (not during streaming).
- One click — no modal required. Allow toggling (click again to undo).
- Only rendered when `ENABLE_FEEDBACK=true` is exposed to the frontend (see Configuration below).

### 2b. "Flag Answer" Highlight

Allow the lawyer to select text within the response and click "Flag as Answer." This captures the exact passage that answered the question — useful when the answer is present (thumbs up) but buried.

- Implemented via browser `Selection` API.
- A small popover appears when text is selected within the response area: `[ Flag as Answer ]` button.
- Captured text sent with the feedback payload as `flagged_answer`.
- Only rendered when `ENABLE_FEEDBACK=true`.

---

## Phase 3: Feedback API Endpoint

**Owner: query service** (it has the response context; query service is the right owner).

### New endpoint

```
POST /api/feedback
```

**Request body:**
```json
{
  "query": "What is the BART determination for Colstrip?",
  "response": "...(full response text)...",
  "document_id": "uuid or null",
  "bundle_id": "uuid or null",
  "rating": "up | down",
  "flagged_answer": "optional selected text string",
  "model": "claude-sonnet-4-6"
}
```

**Response:** `{ "status": "ok" }`

**Auth:** Require Bearer token (same JWT as other endpoints).

**Behavior when disabled:** If `ENABLE_FEEDBACK=false`, the endpoint returns `404`. The frontend never renders the UI in this case, so this is a belt-and-suspenders guard.

---

## Phase 4: PostgreSQL Storage

### New table: `feedback`

Add via Alembic migration.

```sql
CREATE TABLE feedback (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    query       TEXT NOT NULL,
    response    TEXT NOT NULL,
    rating      VARCHAR(4) NOT NULL CHECK (rating IN ('up', 'down')),
    flagged_answer TEXT,           -- nullable; only present when lawyer highlights text
    document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
    bundle_id   UUID REFERENCES bundles(id) ON DELETE SET NULL,
    model       TEXT               -- which model generated the response
);
```

No JSONL file — PostgreSQL is the single store. Persistent across container restarts and ECS redeployments.

### Querying feedback

```sql
-- All thumbs-down responses (retrieval failures to investigate)
SELECT ts, query, response FROM feedback WHERE rating = 'down' ORDER BY ts DESC;

-- Responses where answer was buried (thumbs-up but flagged)
SELECT ts, query, flagged_answer FROM feedback WHERE rating = 'up' AND flagged_answer IS NOT NULL;
```

---

## Phase 5: Eval Harness Integration

When a response has `rating = 'up'` and a non-null `flagged_answer`:

- A developer reviews the feedback table periodically (raw SQL or a simple script).
- High-quality Q&A pairs are promoted to `data/eval/test_cases.yaml` as ground-truth test cases.
- This grows the evaluation dataset organically from real usage.

This is a manual review step — no automation needed yet.

---

## Configuration

### New env var

```
ENABLE_FEEDBACK=true   # default: false
```

Add to `shared/config.py` as a `bool` field (Pydantic Settings, defaults `False`).

**Frontend:** The query service exposes a `/api/config` endpoint (or similar) that tells the frontend whether feedback is enabled. The frontend renders the thumbs and flag-answer UI only when enabled.

**Alternative:** Pass `VITE_ENABLE_FEEDBACK=true` as a build-time env var to the frontend container. Simpler, but requires a container rebuild to toggle. Prefer runtime config via the API.

---

## File Change Summary

| File | Change |
|------|--------|
| `query/prompts/system_prompt.txt` | Add BLUF instruction |
| `shared/config.py` | Add `ENABLE_FEEDBACK: bool = False` |
| `shared/models/schemas.py` | Add `FeedbackRequest` Pydantic model |
| `alembic/versions/YYYYMMDD_feedback.py` | New migration — `feedback` table |
| `query/api/feedback_api.py` (new) | `POST /api/feedback` route handler |
| `query/main.py` | Register feedback router |
| `query/frontend/src/` | Add thumbs up/down + flag-answer UI; conditional on config |
| `data/eval/test_cases.yaml` | Manually extended from feedback table over time |

---

## Implementation Order

1. [x] Phase 1 — BLUF prompt change (strengthened rule 7 in system_prompt.txt)
2. [x] Phase 4 — Alembic migration for `feedback` table (20260310_f1a2b3c4d5e6)
3. [x] Phase 3 — `POST /api/feedback` endpoint + `GET /api/config` + `ENABLE_FEEDBACK` env var
4. [x] Phase 2a — Thumbs up/down UI (FeedbackBar in MessageBubble)
5. [x] Phase 2b — Flag answer text highlight (Selection API popover)
6. [ ] Phase 5 — Periodic review and promotion to eval test cases (manual, ongoing)
