"""initial schema

Revision ID: c4a1b2d3e5f6
Revises:
Create Date: 2026-03-08 00:00:00.000000

Captures the baseline schema that was previously managed by
PGVectorStore._ensure_schema() / shared/db/schema.sql.
All statements use IF NOT EXISTS so this migration is safe to run
against a database that was provisioned before Alembic was introduced.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c4a1b2d3e5f6"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute("""
        CREATE TABLE IF NOT EXISTS bundles (
            bundle_id  TEXT PRIMARY KEY,
            title      TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    op.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            document_id    TEXT    PRIMARY KEY,
            filename       TEXT    NOT NULL,
            document_name  TEXT    NOT NULL,
            document_type  TEXT    NOT NULL,
            page_count     INTEGER NOT NULL DEFAULT 0,
            chunk_count    INTEGER NOT NULL DEFAULT 0,
            abbreviations  JSONB   NOT NULL DEFAULT '{}',
            bundle_id      TEXT    DEFAULT NULL,
            bundle_role    TEXT,
            role           TEXT,
            description    TEXT,
            entity_index   JSONB,
            CONSTRAINT fk_documents_bundle
                FOREIGN KEY (bundle_id) REFERENCES bundles(bundle_id)
        )
    """)

    op.execute("""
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
            bundle_id        TEXT      DEFAULT NULL,
            CONSTRAINT fk_chunks_document
                FOREIGN KEY (document_id) REFERENCES documents(document_id)
                ON DELETE CASCADE
        )
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_chunks_document_id
            ON chunks (document_id)
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_chunks_bundle_id
            ON chunks (bundle_id) WHERE bundle_id IS NOT NULL
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_chunks_embedding
            ON chunks USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 64)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_chunks_embedding")
    op.execute("DROP INDEX IF EXISTS idx_chunks_bundle_id")
    op.execute("DROP INDEX IF EXISTS idx_chunks_document_id")
    op.execute("DROP TABLE IF EXISTS chunks")
    op.execute("DROP TABLE IF EXISTS documents")
    op.execute("DROP TABLE IF EXISTS bundles")
