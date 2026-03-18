# Bundle Versioning — QA Test Spec

Live end-to-end test run locally with Docker Compose. Verifies the full versioning
lifecycle: baseline research, v2 creation as a draft, carry-over documents, promotion
to live, conversation isolation, expiry warnings, and cleanup.

---

## Current State

The Hawaii Regional Haze SIP bundle already exists with several documents ingested.

```
Bundle A id: c1105578-fb72-4114-89f0-d39fa5f4bb3c
```

Keep the ingestion UI (http://localhost:5174) and query UI (http://localhost:5173) open
in separate browser tabs throughout.

---

## Phase 1 — Baseline Research on Bundle A

### 1.1 Confirm Bundle A State

In the ingestion UI:
- Hawaii bundle is visible in the active bundle list (no DRAFT badge)
- Documents appear with correct roles and quality signals

### 1.2 Run Reference Queries

In the query UI, select Bundle A (Hawaii Regional Haze SIP). Run the following three
queries and **record the full answer text, cited page numbers, and at least one quoted
excerpt per query**. These are your baseline — Phase 5 will verify they are reproduced
exactly.

---

**Query 1 — Main SIP body**

> "What is Hawaii's reasonable progress goal for visibility improvement at Hawaii
> Volcanoes National Park?"

Record:
```
Q1 answer summary: ___________________
Q1 cited doc:      ___________________
Q1 page numbers:   ___________________
Q1 quoted excerpt: ___________________
Conversation 1 id: ___________________
```

---

**Query 2 — Source-specific** (a question clearly answered in one document)

> "What emission reduction measures did the state analyze for the Puna Power Plant
> in the Four-Factor Analysis?"

Record:
```
Q2 answer summary: ___________________
Q2 cited doc:      ___________________
Q2 page numbers:   ___________________
Q2 quoted excerpt: ___________________
Conversation 2 id: ___________________
```

---

**Query 3 — Cross-document**

> "Which facilities in Hawaii were subject to BART, and does the SIP's reasonable
> progress analysis reference those same facilities?"

Record:
```
Q3 answer summary:      ___________________
Q3 cited docs:          ___________________
Q3 page numbers:        ___________________
Conversation 3 id:      ___________________
```

---

### 1.3 Add Follow-up Turns

In **Conversation 2**, add one follow-up question so multi-turn history is preserved
for Phase 5:

> "What was the cost-effectiveness calculation for the selected measure?"

Record:
```
Follow-up answer summary: ___________________
Follow-up page numbers:   ___________________
```

---

## Phase 2 — Create Draft Bundle v2

### 2.1 Open the "New version" Modal

In the ingestion UI, find Bundle A. Click **"New version"**.

The modal should:
- Pre-fill the title (same as Bundle A)
- Show program selector (pre-set to `regional_haze`)
- Show a **carry-over documents checklist** with all current bundle documents
  pre-checked and All / None toggle buttons

```
Modal opens:                     ✓ / ✗
Title pre-filled:                ✓ / ✗
Carry-over checklist visible:    ✓ / ✗
All documents pre-checked:       ✓ / ✗
All / None toggles work:         ✓ / ✗
```

### 2.2 Create the Draft

Leave all documents checked and click **Create**.

Expected behaviour:
- A new bundle appears in the ingestion UI with a blue **DRAFT** badge
- Bundle A is **still visible and active** (not yet superseded)
- The query UI **does not show** the new draft bundle in the scope picker

```
Draft bundle visible in ingestion UI with DRAFT badge: ✓ / ✗
Bundle A still visible and active:                     ✓ / ✗
```

Record:
```
Bundle B id: 77e9263a-d147-46cf-b3eb-66fc6f9ef4b8   (copy from ingestion UI or API)
```

Verify in the query UI:
- Open scope picker → Bundle A appears, Bundle B does NOT appear

```
Bundle A in query picker:      ✓ / ✗
Bundle B NOT in query picker:  ✓ / ✗
```

### 2.3 Inspect Carry-over Documents

In the ingestion UI, expand Bundle B.

- Carried-over documents should be listed with the same roles they had in Bundle A
- Document IDs should be the **same** as in Bundle A (no re-ingestion — just membership)

```
Carried-over docs listed:              ✓ / ✗
Roles match Bundle A:                  ✓ / ✗
Document IDs same as Bundle A docs:    ✓ / ✗
```

### 2.4 Upload a New Document to Bundle B (Optional)

If you have a new or revised PDF, upload it directly to Bundle B as an appendix.
This simulates adding new material to the updated bundle before going live.

If skipping, note here: ___________________

Record (if applicable):
```
New doc id: 752c22ed-c4a7-49a7-8ec6-9f35c1aa3572
```

---

## Phase 3 — Promote Bundle B to Live

### 3.1 Click "Go live"

In the ingestion UI, find Bundle B (the DRAFT). Click **"Go live"**.

Expected:
- DRAFT badge disappears from Bundle B
- Bundle B version increments to **2** (Bundle A was version 1)
- Bundle A is now **archived** (superseded) — `superseded_at` is set
- "New version" button disappears from Bundle B (cannot version a draft — now it's live)

```
DRAFT badge gone from Bundle B:      ✓ / ✗
Bundle B version = 2:                ✓ / ✗
Bundle A superseded_at set:          ✓ / ✗
```

### 3.2 Ingestion UI — Active Bundle List

- Reload the bundle list
- **Bundle B should appear** with the same title as Bundle A, version badge shows "v2"
- **Bundle A should NOT appear** in the default view (hidden as archived)

```
Bundle B visible in active list:  ✓ / ✗
Bundle A hidden by default:       ✓ / ✗
```

### 3.3 Query UI — Bundle Picker

- Open "New conversation" → scope picker
- **Bundle B should appear** (same title as Bundle A)
- **Bundle A should NOT appear**

```
Bundle B in query picker:      ✓ / ✗
Bundle A NOT in query picker:  ✓ / ✗
```

---

## Phase 4 — Bundle A Cannot Be Re-versioned

In the ingestion UI, check Bundle A (archived):
- The **"New version" button should not be visible** on Bundle A
- The **"Go live" button should not be visible** (Bundle A is not a draft)

```
No "New version" button on archived Bundle A: ✓ / ✗
No "Go live" button on archived Bundle A:     ✓ / ✗
```

---

## Phase 5 — Old Conversation Integrity (Bundle A)

Load each of the three conversations saved in Phase 1.

### 5.1 Citation Display

For each conversation, verify the saved answers and citations render correctly:

| Check | Conv 1 | Conv 2 | Conv 3 |
|-------|--------|--------|--------|
| Answer text renders | ✓/✗ | ✓/✗ | ✓/✗ |
| Source panels show | ✓/✗ | ✓/✗ | ✓/✗ |
| Quoted excerpts match baseline | ✓/✗ | ✓/✗ | ✓/✗ |
| Page numbers match baseline | ✓/✗ | ✓/✗ | ✓/✗ |
| PDF navigation opens correct page | ✓/✗ | ✓/✗ | ✓/✗ |

### 5.2 Follow-up Retrieval Against Bundle A

In Conversation 2, ask a follow-up:

> "How does that cost-effectiveness figure compare to the EPA threshold for BART?"

Expected: coherent multi-turn answer still citing Bundle A documents.

```
Answer coherent:                   ✓
Citations from Bundle A documents: ✓
```

Also verified: scope restoration works for all three conversation types —
full-bundle, single-document, and multi-document scopes all restore
correctly in the Documents tab when switching conversations.

---

## Phase 6 — New Research on Bundle B (v2)

Start a **new conversation** and select Bundle B.

### 6.1 Run the Same Three Queries

Run Q1, Q2, Q3 from Phase 1.2 verbatim.

**Q1:**
Expected: identical answer and page numbers (same documents carried over).
```
Answer matches baseline: ✓
Page numbers match:      ✓
```

**Q2:**
Expected: answer still comes from the same document (carried over, not re-ingested).
If a new document was added in Phase 2.4, check whether the new doc contributes.
```
Answer reasonable:       ✓
```

**Q3:**
```
Cross-document answer reasonable: ✓
```

---

## Phase 7 — Expiry Warning

Manually advance Bundle A's `superseded_at` to within the 30-day warning window:

```sql
-- In psql / pgAdmin:
UPDATE bundles
   SET superseded_at = now() - INTERVAL '155 days'
 WHERE bundle_id = 'c1105578-fb72-4114-89f0-d39fa5f4bb3c';
-- With default 180-day retention, this puts expiry 25 days away (within 30-day window).
```

Reload the query UI.

### 7.1 Sidebar Warning

- Navigate to Conversations 1, 2, or 3 in the sidebar
- A warning indicator should appear next to each

```
Warning icon visible in sidebar: ✓
```

### 7.2 Thread Warning Banner

- Open Conversation 1
- A warning banner should appear:
  "The documents this research was based on will be removed on [date]..."

```
Warning banner appears:           ✓
Banner cites correct expiry date: ✓
Banner dismissible:               N/A — intentionally non-dismissable (user preference)
```

---

## Phase 8 — Cleanup Job

Advance Bundle A past the retention cutoff:

```sql
UPDATE bundles
   SET superseded_at = now() - INTERVAL '185 days'
 WHERE bundle_id = 'c1105578-fb72-4114-89f0-d39fa5f4bb3c';
```

Trigger the cleanup task manually:

```bash
docker compose exec worker \
  uv run celery -A ingestion.celery_app call ingestion.tasks.purge_expired_bundles
```

### 8.1 Bundle Deleted

```bash
curl http://localhost:8001/api/bundles?include_superseded=true
# Bundle A should no longer appear
```

```
Bundle A absent from API response: ✓
```

### 8.2 Conversations Survive

```bash
curl http://localhost:8000/api/conversations/<conv-1-id>
# bundle_id field should be null
```

```
Conversation 1 bundle_id = null: ✓
Conversation 2 bundle_id = null: ✓
Conversation 3 bundle_id = null: ✓
```

### 8.3 Saved Answers Still Render

Load each conversation in the query UI.

```
Answer text renders:      Conv1 ✓  Conv2 ✓  Conv3 ✓
Source panels show:       Conv1 ✓  Conv2 ✓  Conv3 ✓
Quoted excerpts visible:  Conv1 ✓  Conv2 ✓  Conv3 ✓
```

Note: PDF citation highlighting works after purge — quoted_text is saved in the JSONB
snapshot at send time; PDF.js searches for it in the file on disk. Chunks are only
needed for retrieval (new queries), not for rendering saved citations.

### 8.4 "Source Documents Removed" Banner

Each conversation should show a soft info banner:
"Source documents for this research session have been removed. Saved answers and
citations are still available."

```
Info banner visible: Conv1 ✓  Conv2 ✓  Conv3 ✓
```

### 8.5 Follow-up Queries Blocked

Attempt to type a follow-up in Conversation 1. The query input should be disabled.

```
Query input disabled:      ✓
Submit button disabled:    ✓
No API call on attempt:    ✓
```

---

## Pass Criteria

The feature passes if all ✓/✗ cells above are ✓ with no exceptions.

Critical failures (block release):
- Draft bundle visible in query UI before promotion
- Bundle A visible in query UI after promotion
- Any old conversation fails to render saved citations
- Carry-over documents have wrong roles in Bundle B
- Cleanup job deletes conversations or their JSONB data

Non-critical (track as issues, do not block):
- Dismiss state not persisted across reload (Phase 7.2)
