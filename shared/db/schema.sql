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
-- One row per bundle. Replaces bundle_registry.json.
-- Document membership is tracked via documents.bundle_id (not a join table)
-- so bundle-scoped queries can filter in a single pass.

CREATE TABLE IF NOT EXISTS bundles (
    bundle_id  TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    created_at TEXT NOT NULL  -- ISO-8601 timestamp string
);

-- ── Documents ─────────────────────────────────────────────────────────────────
-- One row per ingested document. Replaces document_registry.json.
-- Stores document-level metadata for listing and abbreviation lookup without
-- scanning the chunks table.

CREATE TABLE IF NOT EXISTS documents (
    document_id    TEXT    PRIMARY KEY,
    filename       TEXT    NOT NULL,
    document_name  TEXT    NOT NULL,
    document_type  TEXT    NOT NULL,
    page_count     INTEGER NOT NULL DEFAULT 0,
    chunk_count    INTEGER NOT NULL DEFAULT 0,
    -- Abbreviations extracted from front-matter: {"BART": "Best Available Retrofit Technology"}
    abbreviations  JSONB   NOT NULL DEFAULT '{}',
    -- NULL means standalone (no bundle); non-null must reference a bundles row.
    bundle_id      TEXT    DEFAULT NULL,
    bundle_role    TEXT,   -- 'master' | 'appendix' | 'supporting'
    role           TEXT,   -- free-text label, e.g. "Appendix A — Emissions Inventory"
    description    TEXT,   -- longer description for supporting documents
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

    CONSTRAINT fk_documents_bundle
        FOREIGN KEY (bundle_id) REFERENCES bundles(bundle_id)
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
--   - bundle_id: NULL when the document is not in a bundle. Stored here
--     (denormalized from documents.bundle_id) so bundle-scoped vector queries
--     can filter at the DB level without a join.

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
    -- NULL means not in a bundle; non-null mirrors documents.bundle_id.
    bundle_id        TEXT      DEFAULT NULL,

    CONSTRAINT fk_chunks_document
        FOREIGN KEY (document_id) REFERENCES documents(document_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_chunks_document_id
    ON chunks (document_id);

CREATE INDEX IF NOT EXISTS idx_chunks_bundle_id
    ON chunks (bundle_id) WHERE bundle_id IS NOT NULL;

-- HNSW index for approximate nearest-neighbor vector search.
-- HNSW is preferred over IVFFlat for variable-size collections:
--   - Works on empty tables (no training data required)
--   - Better recall at higher query speed for collections under ~10M rows
--   - m=16, ef_construction=64 are conservative defaults; raise for better
--     recall at the cost of more index-build time and memory.
CREATE INDEX IF NOT EXISTS idx_chunks_embedding
    ON chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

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
    model          TEXT                    -- which model generated the response
);

CREATE INDEX IF NOT EXISTS idx_feedback_ts
    ON feedback (ts DESC);

CREATE INDEX IF NOT EXISTS idx_feedback_rating
    ON feedback (rating);
