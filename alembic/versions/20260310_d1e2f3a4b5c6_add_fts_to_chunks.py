"""add full-text search tsvector column to chunks

Revision ID: d1e2f3a4b5c6
Revises: c4a1b2d3e5f6
Create Date: 2026-03-10 00:00:00.000000

Replaces the in-memory BM25 pickle index with a PostgreSQL-native full-text
search column. This eliminates the pickle race condition, removes the stale
index problem (newly ingested docs are immediately queryable), and scales
with PostgreSQL instead of living in process memory.

Why a trigger instead of GENERATED ALWAYS AS STORED?
  The GENERATED approach auto-populates all existing rows in a single
  ALTER TABLE statement, which rewrites the entire table. On a large corpus
  this can take 10+ minutes, which exceeds AWS SSM session timeouts and
  blocks the table for the duration.

  A trigger achieves the same ongoing-maintenance goal with zero table
  lock time at migration time:
    - New and updated chunks get fts_vector populated automatically.
    - Existing chunks keep fts_vector = NULL until they are re-ingested
      or until the backfill script is run (see below).
    - The GIN index is created on the (initially null) column instantly.

Backfill for existing chunks (run after migration, outside a transaction):
  UPDATE chunks SET fts_vector = to_tsvector('english', text)
  WHERE fts_vector IS NULL;

  Or in batches for large tables:
  UPDATE chunks SET fts_vector = to_tsvector('english', text)
  WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE fts_vector IS NULL LIMIT 500);

  Repeat until 0 rows updated. Existing chunks are still returned by
  vector similarity search during the backfill window.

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
    # Add as a plain nullable column — O(1), no table rewrite, no lock.
    op.execute("""
        ALTER TABLE chunks
        ADD COLUMN IF NOT EXISTS fts_vector tsvector
    """)

    # Trigger function: populate fts_vector on every INSERT or UPDATE of text.
    # This keeps fts_vector in sync for all future writes with no application
    # changes needed — the DB handles it automatically.
    op.execute("""
        CREATE OR REPLACE FUNCTION chunks_fts_trigger_fn()
        RETURNS trigger AS $$
        BEGIN
            NEW.fts_vector := to_tsvector('english', coalesce(NEW.text, ''));
            RETURN NEW;
        END
        $$ LANGUAGE plpgsql
    """)

    op.execute("""
        DROP TRIGGER IF EXISTS chunks_fts_trigger ON chunks
    """)

    op.execute("""
        CREATE TRIGGER chunks_fts_trigger
        BEFORE INSERT OR UPDATE OF text
        ON chunks
        FOR EACH ROW EXECUTE FUNCTION chunks_fts_trigger_fn()
    """)

    # GIN index for efficient full-text search.
    # Creating on the (initially null) column is nearly instantaneous.
    # The index auto-updates as rows are populated by the trigger.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_chunks_fts
        ON chunks USING GIN (fts_vector)
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS chunks_fts_trigger ON chunks")
    op.execute("DROP FUNCTION IF EXISTS chunks_fts_trigger_fn()")
    op.execute("DROP INDEX IF EXISTS idx_chunks_fts")
    op.execute("ALTER TABLE chunks DROP COLUMN IF EXISTS fts_vector")
