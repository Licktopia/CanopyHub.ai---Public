"""add ingestion quality signal columns to documents

Revision ID: e2f3a4b5c6d7
Revises: d1e2f3a4b5c6
Create Date: 2026-03-10 00:00:00.000000

Adds columns used to surface ingestion quality signals in the UI:

  has_toc                    — PDF has a table of contents / bookmarks
  table_count                — number of tables parsed from the PDF
  avg_chars_per_chunk        — mean character count per chunk; low values
                               suggest a scanned PDF with no text layer
  section_title_coverage     — fraction (0–1) of chunks with a section_title;
                               low values mean the chunker found no structure
  vision_chunk_count         — chunks sent to the vision pipeline
  figure_extraction_error_count — vision calls that failed after retries
  entity_count               — total entity mentions stored after extraction;
                               zero in a SIP/Final Rule is a red flag
  quality_notes              — JSONB dict of per-signal user dismissals:
                               {"zero_text": {"dismissed": true, "note": "..."}}

All new columns are nullable so existing documents are unaffected and no
backfill is required.  Signals are computed at ingestion time and stored here;
quality_notes is written only when the user dismisses a warning in the UI.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2f3a4b5c6d7"
down_revision: Union[str, None] = "d1e2f3a4b5c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE documents
            ADD COLUMN IF NOT EXISTS has_toc                     BOOLEAN,
            ADD COLUMN IF NOT EXISTS table_count                 INTEGER,
            ADD COLUMN IF NOT EXISTS avg_chars_per_chunk         INTEGER,
            ADD COLUMN IF NOT EXISTS section_title_coverage      REAL,
            ADD COLUMN IF NOT EXISTS vision_chunk_count          INTEGER,
            ADD COLUMN IF NOT EXISTS figure_extraction_error_count INTEGER,
            ADD COLUMN IF NOT EXISTS entity_count                INTEGER,
            ADD COLUMN IF NOT EXISTS quality_notes               JSONB
                                                                 NOT NULL
                                                                 DEFAULT '{}'
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE documents
            DROP COLUMN IF EXISTS has_toc,
            DROP COLUMN IF EXISTS table_count,
            DROP COLUMN IF EXISTS avg_chars_per_chunk,
            DROP COLUMN IF EXISTS section_title_coverage,
            DROP COLUMN IF EXISTS vision_chunk_count,
            DROP COLUMN IF EXISTS figure_extraction_error_count,
            DROP COLUMN IF EXISTS entity_count,
            DROP COLUMN IF EXISTS quality_notes
    """)
