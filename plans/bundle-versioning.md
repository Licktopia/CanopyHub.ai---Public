# Bundle Versioning & Document Aging

## Problem

When the ingestion pipeline improves and documents are re-ingested, existing conversations
that reference the old chunks break in two ways:
1. Follow-up queries retrieve from stale or deleted chunks.
2. The `conversation.document_ids` UUIDs point to the old document, which may no longer exist.

Conversation JSONB snapshots (answer text, quoted citations, page numbers) are always safe —
they are point-in-time copies stored inline. The risk is entirely in *live retrieval* against
stale documents.

## Solution

**Bundles are immutable once research begins.** Re-ingestion creates a new bundle at the
next version number. The title stays identical — version is internal metadata, not a display
label. The old bundle is marked superseded and retained for a configurable retention period,
then deleted. Conversations keep their `bundle_id` pointer intact throughout — they simply
become read-only research archives once their bundle is deleted.

---

## Behavioral Guarantees

Two properties are fundamental to this design and must be preserved throughout
implementation:

**1. New conversations always get the latest bundle.**
The bundle picker in the query frontend (and any API consumer) only shows active bundles
(`superseded_at IS NULL`). Users are naturally routed to the newest version when starting
fresh research — they never have to think about which version to pick.

**2. A conversation's bundle is locked in on the first message.**
`conversations.bundle_id` is written once at conversation creation time (when the user
sends their first message) and is never updated. If the bundle is later superseded, the
conversation keeps its original pointer. The old bundle's chunks remain intact for the
conversation's lifetime, so follow-up queries continue to retrieve correctly against the
same data the lawyer originally researched. This is silent and correct — the conversation
"just works" against the bundle that was current when the research session began.

These two properties together mean there is no migration or backfill work for existing
conversations when a new bundle version is created. Each conversation is already a
self-contained research record pinned to the right snapshot.

---

## Data Model Changes

### `bundles` table — three new columns

```sql
ALTER TABLE bundles
    ADD COLUMN version        INTEGER     NOT NULL DEFAULT 1,
    ADD COLUMN superseded_at  TIMESTAMPTZ DEFAULT NULL,
    ADD COLUMN superseded_by  TEXT        DEFAULT NULL
        REFERENCES bundles(bundle_id) ON DELETE SET NULL;
```

- `version` — monotonically increasing integer within a logical filing (1, 2, 3 …).
  Set explicitly when creating a replacement bundle: `new.version = old.version + 1`.
  Existing bundles get `DEFAULT 1`. The title never encodes the version — it stays identical
  across versions. The version number is surfaced in the ingestion UI's archived view but
  is otherwise invisible to lawyers doing research.
- `superseded_at` — timestamp when this bundle was marked as superseded. `NULL` = active.
  The aging clock starts here, not at `created_at`.
- `superseded_by` — FK to the newer bundle that replaced this one. `NULL` = has not been
  superseded, or the successor was itself deleted. Allows the ingestion UI to display the
  full version chain and navigate forward from an old bundle.

All three columns are safe DDL: `ADD COLUMN` with a literal non-volatile default (`DEFAULT 1`)
is O(1) in PostgreSQL 11+ (catalog update only). Nullable columns are also O(1).

Index for the cleanup job:
```sql
CREATE INDEX idx_bundles_superseded_at
    ON bundles (superseded_at)
    WHERE superseded_at IS NOT NULL;
```

### `bundle_documents` join table — new

Replace the `documents.bundle_id` FK column with a proper many-to-many join table:

```sql
CREATE TABLE bundle_documents (
    bundle_id   TEXT NOT NULL REFERENCES bundles(bundle_id)   ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    bundle_role TEXT,   -- 'master' | 'appendix' | 'supporting'
    role        TEXT,   -- free-text label, e.g. "Appendix A — Emissions Inventory"
    description TEXT,
    PRIMARY KEY (bundle_id, document_id)
);

CREATE INDEX idx_bundle_documents_document_id
    ON bundle_documents (document_id);
```

A document can now belong to multiple bundles simultaneously. This is what makes partial
re-ingestion work: unchanged documents are added as members of both the old and new bundle
without moving or duplicating any data.

### `documents` table — drop `bundle_id`, `bundle_role`, `role`, `description`

These four columns move into `bundle_documents`. A standalone document (no bundle) simply
has no rows in `bundle_documents`.

```sql
ALTER TABLE documents
    DROP COLUMN bundle_id,
    DROP COLUMN bundle_role,
    DROP COLUMN role,
    DROP COLUMN description;
```

### `chunks` table — drop `bundle_id`

`chunks.bundle_id` was never used in any search query — both `vector_search` and
`fts_search` already filter by `document_id = ANY(doc_ids)`, where `doc_ids` comes from
resolving the bundle through the documents table. The column was maintained but never read.
Dropping it removes dead weight and the index that maintained it.

```sql
ALTER TABLE chunks DROP COLUMN bundle_id;
DROP INDEX idx_chunks_bundle_id;
```

### `conversations` table — no changes needed

`conversations.bundle_id` already uses `ON DELETE SET NULL` — when a superseded bundle is
eventually deleted, existing conversations survive as display-only records. No new columns
required.

---

## Configuration

Add to `shared/config.py`:

```python
bundle_retention_days: int = Field(default=180, description=(
    "Days to retain a superseded bundle before deletion. Default: 6 months."
))
bundle_warning_days: int = Field(default=30, description=(
    "Days before bundle deletion to show a warning on referencing conversations."
))
```

Env vars: `BUNDLE_RETENTION_DAYS`, `BUNDLE_WARNING_DAYS`.

---

## Migration

**File:** `alembic/versions/YYYYMMDDHHMMSS_<rev>_add_bundle_versioning.py`

This migration does more than the versioning columns — it also fixes the bad design of
storing `bundle_id` on both `documents` and `chunks`. Order matters.

```python
def upgrade() -> None:
    # ── 1. Add versioning columns to bundles (O(1) DDL) ───────────────────────
    op.add_column('bundles', sa.Column('version', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('bundles', sa.Column('superseded_at', sa.TIMESTAMPTZ(), nullable=True))
    op.add_column('bundles', sa.Column('superseded_by', sa.Text(), nullable=True))
    op.create_foreign_key(
        'fk_bundles_superseded_by', 'bundles',
        'bundles', ['superseded_by'], ['bundle_id'],
        ondelete='SET NULL',
    )
    op.create_index(
        'idx_bundles_superseded_at', 'bundles',
        ['superseded_at'],
        postgresql_where=sa.text('superseded_at IS NOT NULL'),
    )

    # ── 2. Create bundle_documents join table ──────────────────────────────────
    op.create_table(
        'bundle_documents',
        sa.Column('bundle_id',   sa.Text(), sa.ForeignKey('bundles(bundle_id)',   ondelete='CASCADE'), nullable=False),
        sa.Column('document_id', sa.Text(), sa.ForeignKey('documents(document_id)', ondelete='CASCADE'), nullable=False),
        sa.Column('bundle_role', sa.Text(), nullable=True),
        sa.Column('role',        sa.Text(), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('bundle_id', 'document_id'),
    )
    op.create_index('idx_bundle_documents_document_id', 'bundle_documents', ['document_id'])

    # ── 3. Migrate existing bundle membership from documents → bundle_documents ─
    # Safe: reads from documents, inserts into the new table, no locks on chunks.
    op.execute("""
        INSERT INTO bundle_documents (bundle_id, document_id, bundle_role, role, description)
        SELECT bundle_id, document_id, bundle_role, role, description
        FROM documents
        WHERE bundle_id IS NOT NULL
    """)

    # ── 4. Drop the now-redundant columns from documents and chunks ────────────
    op.drop_column('documents', 'bundle_id')
    op.drop_column('documents', 'bundle_role')
    op.drop_column('documents', 'role')
    op.drop_column('documents', 'description')

    op.drop_index('idx_chunks_bundle_id', table_name='chunks')
    op.drop_column('chunks', 'bundle_id')
```

**Deployment note:** Step 4 drops columns from `documents` and `chunks`. Both are large
tables. `DROP COLUMN` in PostgreSQL is O(1) (marks the column invisible in the catalog; no
rewrite). However this migration still requires `ACCESS EXCLUSIVE` on both tables — follow
the pre-deploy migration pattern: run `alembic upgrade head` as a CI pre-deploy step before
updating ECS services.

---

## Shared Models (`shared/models/schemas.py`)

### `BundleRecord`

Add three fields:
```python
version: int = 1
"""Monotonically increasing version number within this logical filing. Starts at 1."""
superseded_at: str | None = None
"""ISO 8601 UTC. Set when this bundle has been replaced by a newer version."""
superseded_by: str | None = None
"""bundle_id of the successor bundle. None if not yet superseded or successor deleted."""
```

### `ConversationSummary` and `ConversationDetail`

Add fields used by the query frontend to drive the expiry warning banner:
```python
bundle_superseded_at: str | None = None
"""ISO 8601 UTC. None if the referenced bundle is still active."""
bundle_expires_at: str | None = None
"""ISO 8601 UTC. Computed as superseded_at + BUNDLE_RETENTION_DAYS. None if active."""
```

### New request schema

```python
class SupersedeBundleRequest(BaseModel):
    """Payload for POST /api/bundles/{bundle_id}/supersede."""
    superseded_by: str
    """bundle_id of the new bundle that replaces this one."""
```

---

## Ingestion Service (`ingestion/ingestion_service.py`)

### New method: `supersede_bundle`

```python
def supersede_bundle(self, old_bundle_id: str, new_bundle_id: str) -> BundleRecord:
    """
    Mark old_bundle_id as superseded by new_bundle_id, and stamp the new bundle
    with version = old.version + 1.

    Sets superseded_at = now() and superseded_by = new_bundle_id on the old bundle.
    Sets version = old.version + 1 on the new bundle.
    Both bundles must exist. Raises ValueError if old_bundle_id is already superseded
    or if new_bundle_id == old_bundle_id.

    Returns the updated old BundleRecord.
    """
```

### Updated `list_bundles`

Accept an optional `include_superseded: bool = False` parameter. When False (default),
filters out bundles where `superseded_at IS NOT NULL`. The ingestion UI passes
`include_superseded=True` when the user toggles "Show archived".

### `delete_bundle` — no changes needed

The existing `delete_bundle` is called by the cleanup job when retention expires. The
`bundle_documents` join table has `ON DELETE CASCADE` from `bundles`, so membership rows
are cleaned up automatically. Documents themselves are not deleted unless
`delete_documents=True` is passed.

### New workflow: partial re-ingest

Because a document can now belong to multiple bundles, creating a new bundle version that
only re-ingests a subset of documents is straightforward:

1. Create new bundle v2 (same title, `version = old.version + 1` set by `supersede_bundle`)
2. For each **unchanged** document: `assign_document_to_bundle(doc_id, new_bundle_id)` —
   inserts a row in `bundle_documents`. No data copied, no re-embedding. The document's
   chunks are found by both bundles via their respective `bundle_documents` rows.
3. Re-ingest only the changed document(s) → new `document_id`, assigned to new bundle.
4. Call `supersede_bundle(old_bundle_id, new_bundle_id)`.

Old bundle v1 retains all its original `bundle_documents` rows — unchanged documents are
still members of v1, so follow-up queries on old conversations retrieve correctly.

---

## Ingestion API (`ingestion/api/bundles_api.py`)

### New endpoint: `POST /api/bundles/{bundle_id}/supersede`

```
POST /api/bundles/{old_bundle_id}/supersede
Body: { "superseded_by": "<new_bundle_id>" }
```

Called by the ingestion UI after the user creates a v2 bundle and has finished assigning
documents to it. Marks the old bundle as superseded.

Response: the updated `BundleRecord` for the old bundle.

Validation:
- Both `old_bundle_id` and `superseded_by` bundle_id must exist.
- `old_bundle_id` must not already be superseded (idempotency: return 200 if already superseded
  by the same bundle_id, error if superseded by a different one).
- `old_bundle_id != superseded_by`.

### Updated `GET /api/bundles`

Add query parameter `include_superseded: bool = False`.

---

## Ingestion Vector Store (`shared/db/vector_store.py`)

### `assign_document_to_bundle` — rewrite

Currently writes `bundle_id` to both `documents` and `chunks`. After the migration:
- Insert a row into `bundle_documents`
- No write to `documents` or `chunks` — those columns are gone

### `remove_document_from_bundle` — rewrite

Currently nulls `bundle_id` on `documents` and `chunks`. After the migration:
- Delete the row from `bundle_documents`
- No write to `documents` or `chunks`

### `get_bundle_document_ids` — update query

```sql
-- Before (documents.bundle_id):
SELECT document_id FROM documents WHERE bundle_id = %s

-- After (join table):
SELECT document_id FROM bundle_documents WHERE bundle_id = %s
```

All callers (`vector_search`, `fts_search`, `list_entities`) already receive a
`list[str]` of document IDs — no changes needed in those methods.

### `get_bundle_master_document_id` — update query

```sql
SELECT document_id FROM bundle_documents
WHERE bundle_id = %s AND bundle_role = 'master'
```

### `_build_bundle_record` — update join

```sql
SELECT bd.document_id, d.filename, bd.bundle_role, bd.role, bd.description
FROM bundle_documents bd
JOIN documents d ON d.document_id = bd.document_id
WHERE bd.bundle_id = %s
```

### `supersede_bundle(old_bundle_id, new_bundle_id)` — new method

Two statements in a single transaction:

```sql
-- 1. Mark the old bundle as superseded.
UPDATE bundles
   SET superseded_at = now(),
       superseded_by = %s
 WHERE bundle_id = %s;

-- 2. Stamp the new bundle with the incremented version.
UPDATE bundles
   SET version = (SELECT version FROM bundles WHERE bundle_id = %s) + 1
 WHERE bundle_id = %s;
```

### `list_bundles` — add filter

```sql
-- When include_superseded=False (default):
WHERE superseded_at IS NULL
```

### `get_bundle(bundle_id)` — already exists

Used for validation in the supersede endpoint.

---

## Query / Conversation Service (`query/conversation_service.py`)

### `list_conversations` — extend JOIN

```sql
SELECT
    c.*,
    b.title          AS bundle_title,
    b.superseded_at  AS bundle_superseded_at
FROM conversations c
LEFT JOIN bundles b ON b.bundle_id = c.bundle_id
WHERE c.user_id = %s
ORDER BY c.last_message_at DESC NULLS LAST, c.created_at DESC
```

Compute `bundle_expires_at` in Python:
```python
if row["bundle_superseded_at"]:
    expires_at = row["bundle_superseded_at"] + timedelta(days=settings.bundle_retention_days)
    summary.bundle_expires_at = expires_at.isoformat()
```

### `get_conversation` — same join

The full conversation detail (loaded when switching to a conversation) should also include
`bundle_superseded_at` / `bundle_expires_at` so the warning banner can appear immediately
on load, not just in the sidebar.

---

## Ingestion Frontend

### Bundle list (`ingestion/frontend`)

**Active bundles (default view):**
- Shows only bundles where `superseded_at` is null.
- "Show archived" toggle at the top of the bundle list reveals superseded bundles with a
  muted "Archived" badge and the date they were superseded.

**"Create new version" action on a bundle:**
1. User clicks "Create new version" on an active bundle.
2. UI opens the new-bundle dialog pre-filled with the **same title** and the same `program`.
   The version field is not shown — it will be set automatically to `old.version + 1`
   server-side when the supersede call is made.
3. After creating the new bundle and assigning/ingesting documents, a confirmation step
   appears: "Mark original bundle as superseded?" with a "Confirm" button.
4. On confirm: `POST /api/bundles/{old_id}/supersede` with `{ "superseded_by": "<new_id>" }`.
5. Old bundle moves to the archived section. A small version badge (e.g., "v1") appears
   next to the title in the archived list; the new bundle shows "v2".

**Superseded bundle detail view:**
- Shows a banner: "This bundle was superseded on [date] and will be deleted on [expiry date]."
- A "View current version" link navigates to the successor bundle.

---

## Query Frontend

### Conversation sidebar (`ConversationList.tsx`)

Conversations referencing a soon-to-expire bundle get a warning indicator:
- Show a yellow clock icon next to the conversation title if
  `bundle_expires_at` is within `BUNDLE_WARNING_DAYS` of today.
- Tooltip: "Source documents expire [date]".

### Conversation thread (`ConversationThread.tsx`)

When `bundle_expires_at` is within `BUNDLE_WARNING_DAYS`:
- Show a dismissible warning banner at the top of the thread:
  > "The documents this research was based on will be removed on **[date]**. Your saved
  > answers and citations will remain accessible, but follow-up questions will no longer
  > retrieve new content."

After the bundle is deleted (`bundle_id` is null on the conversation):
- Show a persistent info banner:
  > "Source documents for this research session have been removed. Saved answers and
  > citations are still available."
- **Disable the query input, submit button, and voice input.** The conversation is
  read-only. Show a tooltip on the disabled input:
  > "Source documents have been removed. This conversation is read-only."
- The `bundle_id === null` check (already available on `ConversationDetail`) is the
  signal — no new field needed.

---

## Cleanup Job

A **Celery Beat** scheduled task in the worker container — the cron equivalent in this stack.
Runs nightly. No external scheduler needed.

```python
# ingestion/tasks.py
@celery_app.task
def purge_expired_bundles() -> None:
    """
    Delete superseded bundles whose retention period has elapsed.

    Runs nightly via Celery Beat. Safe: bundle deletion cascades to documents
    and chunks. Conversations have ON DELETE SET NULL on bundle_id — they
    survive as read-only records with their JSONB citation snapshots intact.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.bundle_retention_days)
    expired = vector_store.list_expired_bundles(cutoff)
    for bundle_id in expired:
        logger.info("Purging expired bundle %s (superseded >%d days ago)", bundle_id, settings.bundle_retention_days)
        ingestion_service.delete_bundle(bundle_id, delete_documents=True)
```

Register in `ingestion/celery_app.py`:
```python
app.conf.beat_schedule = {
    "purge-expired-bundles": {
        "task": "ingestion.tasks.purge_expired_bundles",
        "schedule": crontab(hour=2, minute=0),  # 2 AM UTC nightly
    },
}
```

New `list_expired_bundles(cutoff: datetime) -> list[str]` on `PGVectorStore`:
```sql
SELECT bundle_id FROM bundles
WHERE superseded_at IS NOT NULL
  AND superseded_at < %(cutoff)s
```

---

## Testing

### Unit / integration tests

**`tests/ingestion/test_ingestion_service.py`:**
- `test_supersede_bundle_marks_superseded_at` — verify timestamp is set, `superseded_by` FK correct.
- `test_supersede_bundle_already_superseded_same_target` — idempotent, returns 200.
- `test_supersede_bundle_already_superseded_different_target` — raises 409.
- `test_list_bundles_excludes_superseded_by_default`
- `test_list_bundles_includes_superseded_when_flag_set`

**`tests/shared/test_vector_store.py`:**
- `test_document_can_belong_to_multiple_bundles` — assign same document to two bundles; verify both resolve it via `get_bundle_document_ids`.
- `test_bundle_search_uses_document_id_list` — verify vector/FTS search finds chunks for a document that belongs to two bundles when queried from either bundle.
- `test_list_expired_bundles_returns_past_cutoff_only`
- `test_bundle_deletion_sets_conversations_bundle_id_null` — confirms CASCADE / SET NULL.
- `test_chunks_have_no_bundle_id_column` — sanity check that the dropped column is gone.

**`tests/query/test_conversation_service.py`:**
- `test_list_conversations_includes_bundle_expires_at_when_superseded`
- `test_list_conversations_no_expiry_when_bundle_active`
- `test_get_conversation_includes_expiry_fields`

### Manual verification

**Full re-ingest (all documents):**
1. Create bundle A → ingest documents → run a query → save conversation.
2. Create bundle B → ingest same documents with improved pipeline → supersede A with B.
3. Verify A appears in "archived" in ingestion UI.
4. Verify conversation referencing A still loads with correct citations.
5. Verify follow-up question in that conversation still retrieves (from A's chunks).
6. Verify new conversation picks up bundle B (A not shown in bundle picker).

**Partial re-ingest (subset of documents):**
1. Create bundle A with docs X, Y, Z → run research → save conversations.
2. Create bundle B (same title) → assign X and Y unchanged → re-ingest Z → supersede A with B.
3. Verify bundle B has docs X, Y (shared), Z (new) in ingestion UI.
4. Verify bundle A still has docs X, Y, Z in its membership (unchanged docs still members of A).
5. Verify follow-up question in A-conversation retrieves from X, Y, and old Z correctly.
6. Verify new conversation on B retrieves from X, Y, and new Z.

**Expiry and cleanup:**
7. Advance `superseded_at` by DB edit to trigger expiry warning; verify banner appears in query UI.
8. Run cleanup job → verify bundle A deleted, conversation's `bundle_id` is now NULL, saved answers still render.

---

## Implementation Order

1. **Migration** — `bundle_documents` join table + migrate existing data + drop `documents.bundle_id` / `documents.bundle_role` / `documents.role` / `documents.description` / `chunks.bundle_id` + versioning columns on `bundles`.
2. **`PGVectorStore`** — rewrite `assign_document_to_bundle`, `remove_document_from_bundle`, `get_bundle_document_ids`, `get_bundle_master_document_id`, `_build_bundle_record`; add `supersede_bundle`, `list_expired_bundles`; update `list_bundles` filter.
3. **Shared models** — `BundleRecord` (add `version`, `superseded_at`, `superseded_by`); `DocumentRecord` (drop `bundle_id`, `bundle_role`, `role`, `description` — these are now bundle-context fields returned via `BundleDocumentEntry`); `ConversationSummary` + `ConversationDetail` (add `bundle_superseded_at`, `bundle_expires_at`); add `SupersedeBundleRequest`.
4. **Config** — `BUNDLE_RETENTION_DAYS`, `BUNDLE_WARNING_DAYS`.
5. **`IngestionService`** — rewrite bundle assignment methods to match new store API; add `supersede_bundle`; update `list_bundles`.
6. **Ingestion API** — `POST /api/bundles/{id}/supersede`, updated `GET /api/bundles`.
7. **`ConversationService`** — extend `list_conversations` + `get_conversation` JOINs.
8. **Ingestion frontend** — "Create new version" flow, archived toggle, superseded bundle banners.
9. **Query frontend** — sidebar warning indicators, thread warning banners.
10. **Cleanup job** — Celery Beat task.
11. **Tests**.
12. **Version bump** + PR.

---

## Open Questions

- Should there be a hard limit on how many versions of a bundle can be active simultaneously
  (e.g., only the latest version is non-superseded)? Currently: no constraint — multiple
  un-superseded bundles for the same logical filing are allowed. The `version` column is a
  display aid, not an enforcement mechanism.
- Should the query frontend surface the version chain? (e.g., a note on old conversations:
  "Based on Arizona Regional Haze SIP v1 — a newer version is available.") Deferred — this
  requires the query service to resolve `superseded_by` from the conversation's `bundle_id`.
  Low priority: the lawyer doesn't need to know which pipeline version produced their
  research unless they're explicitly comparing results.

## Notes

- [x] Make sure that the nightly cleanup job doesn't delete documents that reference a current bundle — `delete_bundle(delete_documents=True)` only deletes documents whose sole bundle membership is the expired one; shared docs have their membership row removed instead.
- [x] Update the schema.sql to keep up to date — added `document_ids TEXT[]` to `conversations`; `bundle_documents`, versioning columns on `bundles`, and dropped columns from `documents`/`chunks` were already present.
- [x] Create a flowchart with documentation — see `plans/bundle-versioning-flowchart.md` (6 diagrams: state machine, re-ingestion workflow, conversation lifecycle, cleanup job, ER diagram, scope resolution).