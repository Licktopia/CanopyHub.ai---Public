"""add full-text search tsvector column to chunks

Revision ID: d1e2f3a4b5c6
Revises: c4a1b2d3e5f6
Create Date: 2026-03-10 00:00:00.000000

Replaces the in-memory BM25 pickle index with a PostgreSQL-native full-text
search column. This eliminates the pickle race condition, removes the stale
index problem (newly ingested docs are immediately queryable), and scales
with PostgreSQL instead of living in process memory.

Why tsvector GENERATED ALWAYS AS STORED?
  - PostgreSQL auto-populates the column for every existing row when the
    column is added (no backfill script needed).
  - Auto-updates whenever `text` changes — always in sync.
  - GIN index makes search O(log N) even for large corpora.

Why ts_rank_cd over ts_rank?
  - Cover density rewards query terms that appear near each other, which
    matters for legal phrase matching ("BART determination" vs scattered
    occurrences of each word).
  - ts_rank is purely frequency-based; ts_rank_cd is closer to how lawyers
    actually assess relevance of a passage.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "d1e2f3a4b5c6"
down_revision: Union[str, None] = "c4a1b2d3e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Add the generated tsvector column.
    # GENERATED ALWAYS AS ... STORED means PostgreSQL computes and stores the
    # value at write time — the GIN index operates on a real stored column,
    # not a computed expression, so index lookups are fast.
    # This statement also backfills all existing rows automatically.
    op.execute("""
        ALTER TABLE chunks
        ADD COLUMN IF NOT EXISTS fts_vector tsvector
        GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
    """)

    # GIN index for efficient full-text search.
    # Not using CREATE INDEX CONCURRENTLY here because Alembic runs inside a
    # transaction and CONCURRENTLY is not allowed in transactions. At our corpus
    # size the lock window is negligible (< 1s for thousands of chunks).
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_chunks_fts
        ON chunks USING GIN (fts_vector)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_chunks_fts")
    op.execute("ALTER TABLE chunks DROP COLUMN IF EXISTS fts_vector")
