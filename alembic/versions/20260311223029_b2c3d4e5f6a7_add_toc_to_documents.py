"""add toc column to documents table

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-03-11

Adds a nullable JSONB column `toc` to the documents table to store the
structured table of contents extracted at ingestion time (or backfilled
via ingestion/scripts/extract_toc.py).

Each entry in the JSON array is:
    {"level": int, "title": str, "page": int}

where `level` is 1 for top-level sections, 2 for subsections, etc.,
`title` is the section heading, and `page` is the 1-based PDF page number
where the section starts.

NULL means no TOC was stored (document ingested before this feature, or
TOC extraction produced no results). The /documents/{id}/sections endpoint
falls back to reconstructing sections from chunk metadata in that case.

This is safe DDL — ADD COLUMN with no default on a nullable column is a
catalog-only update (no row rewrite, no table lock).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS toc JSONB")


def downgrade() -> None:
    op.execute("ALTER TABLE documents DROP COLUMN IF EXISTS toc")
