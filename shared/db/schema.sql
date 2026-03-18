-- =============================================================================
-- PostgreSQL + pgvector schema for the SIP Document Analyzer
-- =============================================================================
-- Run this once against a fresh database (or let PGVectorStore._ensure_schema()
-- run it automatically on first connection — all statements use IF NOT EXISTS).
--
-- Requires the pgvector extension: https://github.com/pgvector/pgvector
-- On RDS: enable via "rds.force_ssl" parameter or CREATE EXTENSION directly.
--
-- Table creation order matters: bundles → documents → chunks (FK dependencies).
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS vector;

-- ── Bundles ───────────────────────────────────────────────────────────────────
-- One row per bundle. Document membership is tracked via bundle_documents
-- (a join table), allowing a document to belong to multiple bundle versions.

CREATE TABLE IF NOT EXISTS bundles (
    bundle_id     TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    created_at    TEXT NOT NULL,  -- ISO-8601 timestamp string
    -- Regulatory program this bundle addresses. Controls per-program domain
    -- vocabulary (glossary, entity taxonomy, agent system prompts) for all
    -- queries and ingestion against this bundle.
    program       TEXT NOT NULL,
    -- Bundle versioning — see plans/bundle-versioning.md for design.
    version       INTEGER NOT NULL DEFAULT 1,
    superseded_at TIMESTAMPTZ DEFAULT NULL,
    superseded_by TEXT        DEFAULT NULL
        REFERENCES bundles(bundle_id) ON DELETE SET NULL
);

-- Partial index for the nightly cleanup job.
CREATE INDEX IF NOT EXISTS idx_bundles_superseded_at
    ON bundles (superseded_at)
    WHERE superseded_at IS NOT NULL;

-- ── Bundle Documents (join table) ─────────────────────────────────────────────
-- Many-to-many: a document can belong to multiple bundles simultaneously.
-- This is what makes partial re-ingestion work: unchanged documents are added
-- to both the old and new bundle version without re-embedding.
-- ON DELETE CASCADE: membership rows are cleaned up when either the bundle
-- or the document is deleted.

CREATE TABLE IF NOT EXISTS bundle_documents (
    bundle_id   TEXT NOT NULL REFERENCES bundles(bundle_id)   ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    bundle_role TEXT,   -- 'master' | 'appendix' | 'supporting'
    role        TEXT,   -- free-text label, e.g. "Appendix A — Emissions Inventory"
    description TEXT,   -- longer description for supporting documents
    PRIMARY KEY (bundle_id, document_id)
);

CREATE INDEX IF NOT EXISTS idx_bundle_documents_document_id
    ON bundle_documents (document_id);

-- ── Documents ─────────────────────────────────────────────────────────────────
-- One row per ingested document. Replaces document_registry.json.
-- Stores document-level metadata for listing and abbreviation lookup without
-- scanning the chunks table.

CREATE TABLE IF NOT EXISTS documents (
    document_id    TEXT    PRIMARY KEY,
    filename       TEXT    NOT NULL,
    document_name  TEXT    NOT NULL,
    page_count     INTEGER NOT NULL DEFAULT 0,
    chunk_count    INTEGER NOT NULL DEFAULT 0,
    -- Abbreviations extracted from front-matter: {"BART": "Best Available Retrofit Technology"}
    abbreviations  JSONB   NOT NULL DEFAULT '{}',
    -- Bundle membership is tracked in bundle_documents (join table).
    -- A document can belong to multiple bundles simultaneously.
    -- Entity index built at ingestion time. Stored here (not in a separate
    -- table) so it can be rebuilt without re-embedding.
    entity_index   JSONB,

    -- ── Ingestion quality signal columns ─────────────────────────────────────
    -- All nullable so existing rows are unaffected; populated during ingestion.
    has_toc                       BOOLEAN, -- fitz.get_toc() was non-empty
    table_count                   INTEGER, -- tables parsed by pdfplumber
    avg_chars_per_chunk           INTEGER, -- mean len(chunk.text); <50 = likely scanned
    section_title_coverage        REAL,    -- fraction of chunks with section_title (0–1)
    vision_chunk_count            INTEGER, -- chunks sent to the vision pipeline
    figure_extraction_error_count INTEGER, -- vision calls that failed after retries
    entity_count                  INTEGER, -- total entity mentions after extraction
    -- Per-signal user dismissals: {"zero_text": {"dismissed": true, "note": "..."}}
    quality_notes                 JSONB NOT NULL DEFAULT '{}',
    -- Structured table of contents extracted at ingestion time.
    -- Each entry: {"level": int, "title": str, "page": int}
    -- NULL = no TOC stored (document ingested before this feature, or TOC
    -- extraction produced no results). Falls back to chunk metadata.
    toc                           JSONB
);

-- ── Chunks ────────────────────────────────────────────────────────────────────
-- One row per chunk. Holds the text, embedding, and all metadata needed to
-- reconstruct a DocumentChunk (for retrieval) or a SourceChunk (for citations).
--
-- Design notes:
--   - embedding is vector(1024) — matches voyage-law-2 output dimensions.
--     HNSW indexes require a fixed dimension; dimensionless vector columns are
--     not supported for HNSW in pgvector on Amazon RDS.
--   - page_numbers INTEGER[] stores PDF page positions (1-indexed).
--   - doc_page_numbers TEXT[] stores printed page numbers as they appear in the
--     document footer (e.g. "1", "B-4"). NULL for unnumbered pages.
--   - page_bboxes JSONB: {"<page_num>": [x0, y0, x1, y1]} for UI highlights.
--   - entity_mentions JSONB: {"facilities": ["AES Hawaii"], ...}
--     NULL = extraction not run; '{}' = ran, found nothing.
-- Bundle-scoped queries resolve document IDs via bundle_documents, then filter
-- chunks by document_id — no bundle_id column needed on chunks.

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id         TEXT      PRIMARY KEY,
    document_id      TEXT      NOT NULL,
    document_name    TEXT      NOT NULL,
    text             TEXT      NOT NULL,
    embedding        vector(1024),
    page_numbers     INTEGER[] NOT NULL DEFAULT '{}',
    doc_page_numbers TEXT[],
    section_title    TEXT,
    chunk_type       TEXT      NOT NULL DEFAULT 'text',
    token_count      INTEGER   NOT NULL DEFAULT 0,
    page_bboxes      JSONB,
    has_figure       BOOLEAN   NOT NULL DEFAULT FALSE,
    figure_caption   TEXT,
    entity_mentions  JSONB,
    -- 'pdf' for PDF documents, 'excel' for spreadsheet sources.
    -- Propagated to SourceChunk so the frontend renders the correct viewer.
    file_format      TEXT      NOT NULL DEFAULT 'pdf',
    -- Full-text search vector. Populated by chunks_fts_trigger on INSERT/UPDATE.
    -- NULL for chunks ingested before the FTS migration; backfill with:
    --   UPDATE chunks SET fts_vector = to_tsvector('english', text) WHERE fts_vector IS NULL;
    fts_vector       tsvector,

    CONSTRAINT fk_chunks_document
        FOREIGN KEY (document_id) REFERENCES documents(document_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chunks_document_id
    ON chunks (document_id);

-- GIN index for full-text search on fts_vector.
CREATE INDEX IF NOT EXISTS idx_chunks_fts
    ON chunks USING GIN (fts_vector);

-- Trigger to keep fts_vector in sync with text on every INSERT or UPDATE.
-- Uses ts_rank_cd (cover-density ranking) which rewards query terms that
-- appear near each other — important for legal phrase matching.
CREATE OR REPLACE FUNCTION chunks_fts_trigger_fn()
RETURNS trigger AS $$
BEGIN
    NEW.fts_vector := to_tsvector('english', coalesce(NEW.text, ''));
    RETURN NEW;
END
$$ LANGUAGE plpgsql;

CREATE TRIGGER chunks_fts_trigger
BEFORE INSERT OR UPDATE OF text
ON chunks
FOR EACH ROW EXECUTE FUNCTION chunks_fts_trigger_fn();

-- HNSW index for approximate nearest-neighbor vector search.
-- HNSW is preferred over IVFFlat for variable-size collections:
--   - Works on empty tables (no training data required)
--   - Better recall at higher query speed for collections under ~10M rows
--   - m=16, ef_construction=64 are conservative defaults; raise for better
--     recall at the cost of more index-build time and memory.
CREATE INDEX IF NOT EXISTS idx_chunks_embedding
    ON chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- ── Accounts ─────────────────────────────────────────────────────────────────
-- One row per organizational unit. For now, auto-provisioning creates one
-- account per user (1:1). Later, users can belong to multiple accounts.

CREATE TABLE IF NOT EXISTS accounts (
    account_id  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    name        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ── Users ────────────────────────────────────────────────────────────────────
-- One row per Cognito identity. cognito_sub is the stable Cognito user ID
-- (never changes even if the user changes email/name/sign-in method).
-- is_document_manager controls access to the ingestion UI.
-- tutorial_completed persists the tutorial state server-side (replaces localStorage).

CREATE TABLE IF NOT EXISTS users (
    user_id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    cognito_sub         TEXT        NOT NULL UNIQUE,
    email               TEXT        NOT NULL,
    username            TEXT,
    is_document_manager BOOLEAN     NOT NULL DEFAULT FALSE,
    tutorial_completed  BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login          TIMESTAMPTZ,
    -- Soft-delete: NULL = active; set to timestamp when user requests deletion.
    -- Auth layer filters out deleted users. Allows data retention policy to
    -- hard-delete after a grace period (e.g. 30 days).
    deleted_at          TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_users_cognito_sub ON users (cognito_sub);
CREATE INDEX IF NOT EXISTS idx_users_email ON users (email);

-- ── Account Users (junction) ─────────────────────────────────────────────────
-- Many-to-many between users and accounts. role controls permissions within
-- each account ('owner', 'member', etc.).

CREATE TABLE IF NOT EXISTS account_users (
    user_id     UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    account_id  UUID NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    role        TEXT NOT NULL DEFAULT 'owner',
    joined_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account_id)
);

CREATE INDEX IF NOT EXISTS idx_account_users_account_id ON account_users (account_id);

-- ── Feedback ──────────────────────────────────────────────────────────────────
-- One row per feedback submission from the query frontend.
-- rating 'up' = answer is in the response; 'down' = answer is not.
-- flagged_answer = exact text selection the lawyer identified as the answer
--   (only present when rating='up' and the answer was buried rather than leading).
-- Rows survive document/bundle deletion (ON DELETE SET NULL) so the feedback
-- history remains useful even after a document is removed.

CREATE TABLE IF NOT EXISTS feedback (
    id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    ts             TIMESTAMPTZ NOT NULL DEFAULT now(),
    query          TEXT        NOT NULL,
    response       TEXT        NOT NULL,
    rating         VARCHAR(4)  NOT NULL CHECK (rating IN ('up', 'down')),
    flagged_answer TEXT,                   -- NULL = not flagged
    document_id    TEXT        REFERENCES documents(document_id) ON DELETE SET NULL,
    bundle_id      TEXT        REFERENCES bundles(bundle_id)     ON DELETE SET NULL,
    model          TEXT,                   -- which model generated the response
    user_id        UUID        REFERENCES users(user_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_ts
    ON feedback (ts DESC);

CREATE INDEX IF NOT EXISTS idx_feedback_rating
    ON feedback (rating);

-- ── Conversations ─────────────────────────────────────────────────────────────
-- One row per conversation thread. Stores metadata, an optional AI-generated
-- summary, and a message count maintained by the application layer.
-- bundle_id is TEXT to match bundles.bundle_id TEXT PRIMARY KEY.
-- SET NULL so the conversation survives bundle deletion.

CREATE TABLE IF NOT EXISTS conversations (
    conversation_id      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id              UUID        NOT NULL
                                     REFERENCES users(user_id)
                                     ON DELETE CASCADE,
    account_id           UUID        NOT NULL
                                     REFERENCES accounts(account_id),
    title                TEXT        NOT NULL,
    bundle_id            TEXT
                         REFERENCES bundles(bundle_id)
                         ON DELETE SET NULL,
    program              TEXT,
    summary              TEXT,
    summary_generated_at TIMESTAMPTZ,
    message_count        INT         NOT NULL DEFAULT 0,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_message_at      TIMESTAMPTZ,
    -- Scope pinning: NULL = bundle-level scope (all docs); non-empty = pinned subset.
    -- One element = single-doc scope; multiple = explicit multi-doc scope.
    -- Populated when the user submits a query with a narrowed document scope so
    -- the conversation can be restored to the same scope on reload.
    document_ids         TEXT[]
);

-- Primary access pattern: list a user's conversations sorted by recency.
CREATE INDEX IF NOT EXISTS idx_conversations_user_id
    ON conversations (user_id, last_message_at DESC);

-- Secondary: account-scoped admin queries.
CREATE INDEX IF NOT EXISTS idx_conversations_account_id
    ON conversations (account_id);

-- ── Conversation Messages ─────────────────────────────────────────────────────
-- One row per completed Q&A turn within a conversation.
-- answer is nullable — NULL while a turn is pending (streaming in progress).
-- sources = cited-only subset; all_sources = full retrieval set across all
--   tool calls (needed to resolve [Excerpt N] badge numbers on reload).
-- UNIQUE (conversation_id, turn_index) prevents duplicate turns on retry.

CREATE TABLE IF NOT EXISTS conversation_messages (
    message_id       UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id  UUID        NOT NULL
                                 REFERENCES conversations(conversation_id)
                                 ON DELETE CASCADE,
    turn_index       INT         NOT NULL,
    query            TEXT        NOT NULL,
    answer           TEXT,
    sources          JSONB,
    all_sources      JSONB,
    tool_steps       JSONB,
    usage            JSONB,
    quality_tier     TEXT,
    model            TEXT,
    is_agent_mode    BOOLEAN     NOT NULL DEFAULT TRUE,
    warning          TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (conversation_id, turn_index)
);

-- Primary access pattern: load all turns for a conversation in order.
CREATE INDEX IF NOT EXISTS idx_conversation_messages_conversation_id
    ON conversation_messages (conversation_id, turn_index);
