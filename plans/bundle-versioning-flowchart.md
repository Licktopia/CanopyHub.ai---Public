# Bundle Versioning — Lifecycle Flowcharts

This document contains visual references for the bundle versioning system.
See [`bundle-versioning.md`](bundle-versioning.md) for the full design specification.

---

## 1. Bundle Lifecycle (State Machine)

```mermaid
stateDiagram-v2
    direction LR

    [*] --> Active : Bundle created\n(version = 1)

    Active --> Active : Documents added\nDocuments re-assigned\nQueries run

    Active --> Superseded : POST /api/bundles/{id}/supersede\nsuperseded_at = now()\nsuperseded_by = new_bundle_id

    Superseded --> Superseded : Old conversations\nstill query correctly\n(read-only research)

    Superseded --> Deleted : Cleanup job runs\n(superseded_at + BUNDLE_RETENTION_DAYS < now())

    Deleted --> [*]
```

**State rules:**
- `Active` — `superseded_at IS NULL`. Appears in the bundle picker for new conversations.
- `Superseded` — `superseded_at IS NOT NULL`. Hidden from the bundle picker. Conversations pinned to it still query correctly.
- `Deleted` — The bundle row is gone. Conversations that referenced it survive with `bundle_id = NULL` (read-only mode; saved citations still render).

---

## 2. Re-ingestion Workflow (Partial or Full)

```mermaid
flowchart TD
    A([Lawyer wants to re-ingest\none or more documents]) --> B{All documents\nchanged?}

    B -- Full re-ingest --> C[Create Bundle v2\nsame title, same program\nversion set server-side]
    B -- Partial re-ingest --> C

    C --> D[For each UNCHANGED document\ncall assign_document_to_bundle\ndoc_id → new bundle_id]
    D --> E[For each CHANGED document\nre-ingest → new doc_id\nassign to new bundle]

    E --> F[POST /api/bundles/{old}/supersede\nbody: superseded_by = new_bundle_id]

    F --> G{Both bundles exist\nin DB?}
    G -- No --> H[400 Bad Request]
    G -- Yes --> I{Old bundle already\nsuperseded?}
    I -- Yes, by same new bundle --> J[200 OK — idempotent]
    I -- Yes, by different bundle --> K[409 Conflict]
    I -- No --> L[SET old.superseded_at = now()\nSET old.superseded_by = new_id\nSET new.version = old.version + 1]

    L --> M([Done — new bundle is Active\nold bundle is Superseded])
```

**Key property:** Unchanged documents are **shared** across both bundles via `bundle_documents` rows — no data is copied or re-embedded. Follow-up queries on old conversations still retrieve correctly from the old bundle's document scope.

---

## 3. What Happens to Conversations

```mermaid
flowchart TD
    Q([User submits first message\nin a new conversation]) --> R[conversation.bundle_id set\nto the active bundle\nnever changes again]

    R --> S{Does the bundle get\nsuperseded later?}

    S -- No --> T([Conversation queries\nnormally forever])

    S -- Yes --> U[Conversation keeps its\noriginal bundle_id pointer\nOld bundle still has its chunks]

    U --> V{Is bundle_expires_at\nwithin WARNING_DAYS?}
    V -- Yes --> W[Warning banner shown:\n'Documents expire on DATE'\nYellow clock icon in sidebar]
    V -- No --> X([Conversation queries\nnormally — user unaware\nuntil warning window])

    W --> Y{Does the cleanup job\ndelete the bundle?}
    Y -- No, not yet --> X
    Y -- Yes --> Z[conversation.bundle_id = NULL\nON DELETE SET NULL]

    Z --> AA[Conversation is READ-ONLY\nQuery input disabled\nSaved answers and citations\nstill render from JSONB snapshots]
```

**Key property:** JSONB citation snapshots (answer text, quoted source text, page numbers) are stored inline in `conversation_messages`. They survive bundle deletion — the lawyer's research record is permanent.

---

## 4. Nightly Cleanup Job

```mermaid
flowchart LR
    A([Celery Beat — 2 AM UTC]) --> B[Query: SELECT bundle_id\nFROM bundles\nWHERE superseded_at < now() - RETENTION_DAYS]

    B --> C{Any expired\nbundles?}
    C -- No --> D([Done])

    C -- Yes --> E[For each expired bundle_id]

    E --> F[Get all member document IDs]

    F --> G{For each document:\nbelong to other\nbundles?}

    G -- Shared with\nanother bundle --> H[Remove only the\nbundle_documents row\nDocument survives]

    G -- Exclusive to\nthis bundle --> I[Delete document\nand all its chunks\nON DELETE CASCADE]

    H --> J
    I --> J[DELETE FROM bundles\nWHERE bundle_id = ?]

    J --> K[conversations.bundle_id\nautomatically → NULL\nON DELETE SET NULL]

    K --> E
```

**Safety guarantee:** A document that is still a member of any active bundle is **never deleted**, even if it was also a member of the expired bundle being cleaned up.

---

## 5. Data Model Overview

```mermaid
erDiagram
    bundles {
        TEXT bundle_id PK
        TEXT title
        TEXT program
        INTEGER version
        TIMESTAMPTZ superseded_at "NULL = active"
        TEXT superseded_by FK "→ bundles.bundle_id"
        TEXT created_at
    }

    bundle_documents {
        TEXT bundle_id PK,FK
        TEXT document_id PK,FK
        TEXT bundle_role "'master' | 'appendix' | 'supporting'"
        TEXT role "free-text label"
        TEXT description
    }

    documents {
        TEXT document_id PK
        TEXT filename
        TEXT document_name
        INTEGER page_count
        INTEGER chunk_count
        JSONB abbreviations
        JSONB entity_index
        JSONB toc
    }

    chunks {
        TEXT chunk_id PK
        TEXT document_id FK
        TEXT text
        vector embedding "vector(1024)"
        INTEGER[] page_numbers
        TEXT[] doc_page_numbers
        tsvector fts_vector
    }

    conversations {
        UUID conversation_id PK
        UUID user_id FK
        TEXT bundle_id FK "SET NULL on delete"
        TEXT[] document_ids "NULL = bundle scope"
        TEXT title
    }

    bundles ||--o{ bundle_documents : "has members"
    documents ||--o{ bundle_documents : "belongs to"
    documents ||--o{ chunks : "has chunks"
    bundles ||--o{ conversations : "referenced by"
    bundles ||--o| bundles : "superseded_by →"
```

---

## 6. Document Scope Resolution (Query Time)

```mermaid
flowchart TD
    A([Incoming query]) --> B{Scope type?}

    B -- document_id=X --> C[Filter chunks WHERE\ndocument_id = X]
    B -- bundle_id=Y --> D[SELECT document_id\nFROM bundle_documents\nWHERE bundle_id = Y\nAND bundles.superseded_at IS NULL]
    B -- document_ids=[X,Y,Z] --> E[Filter chunks WHERE\ndocument_id = ANY]

    D --> E
    C --> F([vector_search + fts_search\nfiltered by document_id list])
    E --> F
```

`chunks` has no `bundle_id` column — bundle-scoped queries always resolve to a list of `document_id`s first, then filter chunks. This is what makes the join table design work without denormalization.
