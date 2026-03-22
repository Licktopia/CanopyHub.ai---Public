"""add ingestion_traces table

Revision ID: i3j4k5l6m7n8
Revises: h2i3j4k5l6m7
Create Date: 2026-03-22 18:00:00.000000

Stores one summary row per document ingestion job with per-stage cost,
token, and duration breakdowns.  Dashboard queries this table for
aggregate ingestion analytics without hitting Langfuse.
"""

from typing import Union

from alembic import op
import sqlalchemy as sa

revision: str = "i3j4k5l6m7n8"
down_revision: Union[str, None] = "h2i3j4k5l6m7"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ingestion_traces (
            id              BIGSERIAL PRIMARY KEY,
            trace_id        TEXT NOT NULL UNIQUE,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

            -- Document metadata
            document_id     TEXT NOT NULL,
            filename        TEXT NOT NULL,
            file_type       TEXT NOT NULL,
            page_count      INTEGER,
            chunk_count     INTEGER,

            -- Pipeline metadata
            program         TEXT,
            bundle_id       TEXT,
            environment     TEXT NOT NULL,
            entity_extraction_enabled BOOLEAN NOT NULL DEFAULT false,

            -- Aggregate cost and tokens
            total_cost_usd          NUMERIC(10, 6) NOT NULL DEFAULT 0,
            total_prompt_tokens     INTEGER NOT NULL DEFAULT 0,
            total_completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_cache_read_tokens INTEGER NOT NULL DEFAULT 0,
            total_cache_write_tokens INTEGER NOT NULL DEFAULT 0,

            -- Per-stage LLM call counts
            toc_extraction_calls          INTEGER NOT NULL DEFAULT 0,
            abbreviation_extraction_calls INTEGER NOT NULL DEFAULT 0,
            figure_extraction_calls       INTEGER NOT NULL DEFAULT 0,
            table_extraction_calls        INTEGER NOT NULL DEFAULT 0,
            entity_extraction_calls       INTEGER NOT NULL DEFAULT 0,
            summary_generation_calls      INTEGER NOT NULL DEFAULT 0,
            excel_layout_calls            INTEGER NOT NULL DEFAULT 0,

            -- Per-stage cost (USD)
            toc_extraction_cost          NUMERIC(10, 6) NOT NULL DEFAULT 0,
            abbreviation_extraction_cost NUMERIC(10, 6) NOT NULL DEFAULT 0,
            figure_extraction_cost       NUMERIC(10, 6) NOT NULL DEFAULT 0,
            table_extraction_cost        NUMERIC(10, 6) NOT NULL DEFAULT 0,
            entity_extraction_cost       NUMERIC(10, 6) NOT NULL DEFAULT 0,
            summary_generation_cost      NUMERIC(10, 6) NOT NULL DEFAULT 0,
            excel_layout_cost            NUMERIC(10, 6) NOT NULL DEFAULT 0,

            -- Pipeline results
            figure_chunk_count  INTEGER NOT NULL DEFAULT 0,
            table_chunk_count   INTEGER NOT NULL DEFAULT 0,
            entity_count        INTEGER,

            -- Timing (milliseconds)
            total_duration_ms   INTEGER,
            parse_duration_ms   INTEGER,
            chunk_duration_ms   INTEGER,
            figure_duration_ms  INTEGER,
            table_duration_ms   INTEGER,
            entity_duration_ms  INTEGER,
            embed_duration_ms   INTEGER,
            store_duration_ms   INTEGER,

            -- Status
            status TEXT NOT NULL DEFAULT 'completed'
        )
    """)
    op.execute("CREATE INDEX idx_ingestion_traces_created ON ingestion_traces (created_at)")
    op.execute("CREATE INDEX idx_ingestion_traces_env ON ingestion_traces (environment, created_at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS ingestion_traces")
