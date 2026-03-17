# Bundle Versioning — QA Test Spec

Live end-to-end test run locally with Docker Compose. Verifies the full versioning
lifecycle: baseline research, v2 creation with partial re-ingest, conversation isolation,
expiry warnings, and cleanup.

---

## Test Documents

You need two PDFs that have clearly distinct content so queries can be targeted at one
document or the other. Good candidates from the existing SIP library:

| Slot | Role | Example |
|------|------|---------|
| **Doc1** | Master (main SIP body) | Arizona RH SIP main document |
| **Doc2** | Appendix (BART analysis) | Appendix B — BART Determination |

Doc2 is the one that will be "re-ingested" in Phase 2. To make the re-ingestion observable,
use a different PDF for the v2 re-ingest of Doc2 — even a slightly revised version or a
different appendix that covers the same facilities. If no revised version is available,
re-ingest the same file; the test still validates the structural behaviour (new document_id,
new chunks, correct bundle membership) even if query answers are identical.

---

## Setup

```bash
# Start all services
docker compose -f docker-compose.yml -f docker-compose.dev.yml up

# Confirm services healthy
curl http://localhost:8000/health
curl http://localhost:8001/health
```

Keep the ingestion UI (http://localhost:5174) and query UI (http://localhost:5173) open
in separate browser tabs throughout.

---

## Phase 1 — Baseline Bundle and Research

### 1.1 Create Bundle v1

In the ingestion UI:
- Create bundle: title = **"[State] Regional Haze SIP"**, program = `regional_haze`
- Ingest **Doc1**, assign as master
- Ingest **Doc2**, assign as appendix with a descriptive role label

Confirm both documents show green quality signals (or note any warnings).

Record:
```
Bundle A id: ___________________
Doc1 id:     ___________________
Doc2 id:     ___________________
```

### 1.2 Run Reference Queries

In the query UI, select Bundle A. Run the following three queries and **record the full
answer text, cited page numbers, and at least one quoted excerpt per query**. These are
your baseline — Phase 4 will verify they are reproduced exactly.

---

**Query 1 — Doc1-only** (pick something clearly in the main SIP body, not the appendix)

> Suggested: "What is the state's overall reasonable progress goal for visibility
> improvement at [Class I area]?"

Record:
```
Q1 answer summary: ___________________
Q1 cited doc:      Doc1 ✓ / Doc2 / Both
Q1 page numbers:   ___________________
Q1 quoted excerpt: ___________________
Conversation 1 id: ___________________
```

---

**Query 2 — Doc2-only** (pick something only in the BART appendix)

> Suggested: "What control technology was selected for [specific facility] under the
> BART determination, and what emission rate was calculated?"

Record:
```
Q2 answer summary: ___________________
Q2 cited doc:      Doc1 / Doc2 ✓ / Both
Q2 page numbers:   ___________________
Q2 quoted excerpt: ___________________
Conversation 2 id: ___________________
```

---

**Query 3 — Cross-document** (pick something that requires both)

> Suggested: "Which facilities in the state were subject to BART, and does the SIP's
> reasonable progress analysis reference those same facilities?"

Record:
```
Q3 answer summary: ___________________
Q3 cited docs:     Doc1 ✓ / Doc2 ✓
Q3 page numbers (Doc1): ___________________
Q3 page numbers (Doc2): ___________________
Conversation 3 id: ___________________
```

---

### 1.3 Add Follow-up Turns

In **Conversation 2** (Doc2-only), add one follow-up question to verify multi-turn
retrieval against the old bundle is preserved later:

> Suggested follow-up: "What was the baseline emission rate used in that determination?"

Record:
```
Follow-up answer summary: ___________________
Follow-up page numbers:   ___________________
```

---

## Phase 2 — Create Bundle v2 with Partial Re-ingest

### 2.1 Create the New Bundle

In the ingestion UI:
- Create bundle: title = **same title as Bundle A**, program = `regional_haze`
  (title must be identical — version is stored in the `version` column, not the name)

Record:
```
Bundle B id: ___________________
```

### 2.2 Assign Doc1 Unchanged

Using the API directly (Doc1 does not need re-ingestion — just add its membership to v2):

```bash
curl -X PUT http://localhost:8001/api/documents/<Doc1-id>/bundle \
  -H "Content-Type: application/json" \
  -d '{"bundle_id": "<Bundle-B-id>", "bundle_role": "master", "role": "Main SIP Document"}'
```

Verify Doc1 now appears in Bundle B in the ingestion UI **and** still appears in Bundle A.
This confirms the many-to-many join table is working — the document has not moved.

```
Doc1 in Bundle A: ✓ / ✗
Doc1 in Bundle B: ✓ / ✗
```

### 2.3 Re-ingest Doc2

In the ingestion UI, upload the v2 PDF for Doc2 into **Bundle B** as an appendix.
This creates a brand new document_id and new chunks.

Record:
```
Doc2-v2 id: ___________________
```

### 2.4 Supersede Bundle A with Bundle B

```bash
curl -X POST http://localhost:8001/api/bundles/<Bundle-A-id>/supersede \
  -H "Content-Type: application/json" \
  -d '{"superseded_by": "<Bundle-B-id>"}'
```

Expected response: Bundle A record with `superseded_at` set and `version = 1`.
Bundle B should now have `version = 2`.

Record:
```
Bundle A superseded_at: ___________________
Bundle B version:       2 ✓ / ___
```

---

## Phase 3 — Bundle UI Verification

### 3.1 Ingestion UI — Active Bundle List

- Reload the bundle list page
- **Bundle B should appear**, title unchanged
- **Bundle A should NOT appear** in the default view (hidden as archived)
- Enable "Show archived" toggle → Bundle A appears with an "Archived" badge and
  `superseded_at` date visible
- Bundle A detail page shows: "Superseded on [date] · Deleted on [date]" banner
- "View current version" link on Bundle A navigates to Bundle B

```
Bundle B visible in active list:       ✓ / ✗
Bundle A hidden by default:            ✓ / ✗
Bundle A visible with archived toggle: ✓ / ✗
Banner on Bundle A:                    ✓ / ✗
"View current version" link works:     ✓ / ✗
```

### 3.2 Query UI — Bundle Picker

- Open "New conversation"
- Open the bundle/scope picker
- **Bundle B should appear** (title unchanged)
- **Bundle A should NOT appear**

```
Bundle B in picker:   ✓ / ✗
Bundle A NOT in picker: ✓ / ✗
```

---

## Phase 4 — Old Conversation Integrity (Bundle A)

Load each of the three conversations saved in Phase 1.

### 4.1 Citation Display

For each conversation, verify the saved answers and citations render correctly:

| Check | Conv 1 | Conv 2 | Conv 3 |
|-------|--------|--------|--------|
| Answer text renders | ✓/✗ | ✓/✗ | ✓/✗ |
| Source panels show | ✓/✗ | ✓/✗ | ✓/✗ |
| Quoted excerpts match baseline | ✓/✗ | ✓/✗ | ✓/✗ |
| Page numbers match baseline | ✓/✗ | ✓/✗ | ✓/✗ |
| PDF navigation opens correct page | ✓/✗ | ✓/✗ | ✓/✗ |

### 4.2 Follow-up Retrieval Against Bundle A

In each conversation, ask a follow-up question that requires retrieving from each document.
These test that Bundle A's `bundle_documents` membership remains intact after Doc1 was
also added to Bundle B.

**Conversation 1 — follow-up targeting Doc1:**
> Ask Q1 again with a small variation: "What year did the state adopt this goal?"

Expected: retrieves from Doc1, same page range as baseline.
```
Retrieved from Doc1:     ✓ / ✗
Page numbers consistent: ✓ / ✗
```

**Conversation 2 — follow-up targeting Doc2 (old version):**
> Ask: "What control options were evaluated before selecting the BART technology?"

Expected: retrieves from the **original Doc2** (old document_id), not Doc2-v2.
Confirm by checking cited document_id in the source panel — it should match the recorded
`Doc2 id` from Phase 1, not `Doc2-v2 id`.

```
Cited document_id = original Doc2 id: ✓ / ✗
```

**Conversation 3 — follow-up requiring both documents:**
> Ask: "Are the facility-level emission limits in the BART appendix consistent with
> the state-wide targets in the main SIP?"

Expected: retrieves from Doc1 AND original Doc2.

```
Retrieved from Doc1:         ✓ / ✗
Retrieved from original Doc2: ✓ / ✗
Retrieved from Doc2-v2:      should be ✗ — ✓ / ✗
```

### 4.3 Multi-turn Follow-up (Conversation 2)

Continue the follow-up chain started in Phase 1.3. Add another question:

> "How does that baseline compare to the post-control projection?"

Expected: coherent multi-turn answer citing original Doc2.

```
Answer coherent:           ✓ / ✗
Still citing original Doc2: ✓ / ✗
```

---

## Phase 5 — New Research on Bundle B (v2)

Start a **new conversation** and select Bundle B.

### 5.1 Run the Same Three Queries

Run Q1, Q2, Q3 from Phase 1.2 verbatim.

**Q1 (Doc1-based):**
Expected: identical answer and page numbers to baseline — Doc1 is unchanged.
```
Answer matches baseline: ✓ / ✗
Page numbers match:      ✓ / ✗
```

**Q2 (Doc2-based):**
Expected: answer comes from Doc2-v2 (new document_id). If the re-ingested PDF was
different, the answer content may differ. If the same PDF was re-ingested, content
should be equivalent but chunk boundaries may differ.
```
Cited document_id = Doc2-v2 id: ✓ / ✗
Answer reasonable:              ✓ / ✗
```

**Q3 (cross-document):**
Expected: Doc1 chunks same as baseline, Doc2 chunks from Doc2-v2.
```
Doc1 citations match baseline: ✓ / ✗
Doc2 cites Doc2-v2:           ✓ / ✗
```

---

## Phase 6 — Expiry Warning

Manually advance Bundle A's `superseded_at` to within the 30-day warning window:

```sql
-- In psql / pgAdmin:
UPDATE bundles
   SET superseded_at = now() - INTERVAL '155 days'
 WHERE bundle_id = '<Bundle-A-id>';
-- With default 180-day retention, this puts expiry 25 days away (within 30-day window).
```

Reload the query UI.

### 6.1 Sidebar Warning

- Navigate to Conversations 1, 2, or 3 in the sidebar
- A yellow clock icon or warning indicator should appear next to each

```
Warning icon visible in sidebar: ✓ / ✗
```

### 6.2 Thread Warning Banner

- Open Conversation 1
- A dismissible warning banner should appear at the top:
  "The documents this research was based on will be removed on [date]..."
- Dismiss the banner; verify it disappears
- Reload the page; verify the banner re-appears (dismissal is not persisted across reload)

```
Warning banner appears:         ✓ / ✗
Banner cites correct expiry date: ✓ / ✗
Banner dismissible:             ✓ / ✗
```

---

## Phase 7 — Cleanup Job

Advance Bundle A past the retention cutoff:

```sql
UPDATE bundles
   SET superseded_at = now() - INTERVAL '185 days'
 WHERE bundle_id = '<Bundle-A-id>';
```

Trigger the cleanup task manually:

```bash
docker compose exec worker \
  uv run celery -A ingestion.celery_app call ingestion.tasks.purge_expired_bundles
```

### 7.1 Bundle Deleted

```bash
curl http://localhost:8001/api/bundles?include_superseded=true
# Bundle A should no longer appear
```

```
Bundle A absent from API response: ✓ / ✗
```

### 7.2 Conversations Survive

```bash
# Conversations 1, 2, 3 should still exist with bundle_id = null
curl http://localhost:8000/api/conversations/<conv-1-id>
```

Check `bundle_id` field is `null` in the response.

```
Conversation 1 bundle_id = null: ✓ / ✗
Conversation 2 bundle_id = null: ✓ / ✗
Conversation 3 bundle_id = null: ✓ / ✗
```

### 7.3 Saved Answers Still Render

Load each of the three conversations in the query UI.

```
Answer text renders:      Conv1 ✓/✗  Conv2 ✓/✗  Conv3 ✓/✗
Source panels show:       Conv1 ✓/✗  Conv2 ✓/✗  Conv3 ✓/✗
Quoted excerpts visible:  Conv1 ✓/✗  Conv2 ✓/✗  Conv3 ✓/✗
```

### 7.4 "Source Documents Removed" Banner

Each conversation should now show a soft info banner:
"Source documents for this research session have been removed. Saved answers and
citations are still available."

```
Info banner visible: Conv1 ✓/✗  Conv2 ✓/✗  Conv3 ✓/✗
```

### 7.5 Follow-up Queries Blocked

Attempt to type a follow-up question in Conversation 1. The query input should be
disabled with a tooltip explaining why:

> "Source documents have been removed. This conversation is read-only."

The submit button and voice input should also be disabled. No API call should fire.

```
Query input disabled:      ✓ / ✗
Tooltip visible on hover:  ✓ / ✗
Submit button disabled:    ✓ / ✗
No API call on attempt:    ✓ / ✗
```

---

## Pass Criteria

The feature passes if all ✓/✗ cells above are ✓ with no exceptions.

Critical failures (block release):
- Any old conversation fails to render saved citations
- Doc1 retrieved from wrong bundle in Phase 4 follow-ups
- Bundle A appears in the query UI bundle picker after superseding
- Cleanup job deletes conversations or their JSONB data

Non-critical (track as issues, do not block):
- Dismiss state not persisted across reload (Phase 6.2)
