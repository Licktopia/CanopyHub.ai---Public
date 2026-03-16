"""add_program_to_bundles

Adds a 'program' column to the bundles table to identify which regulatory
program each bundle addresses (e.g. regional_haze, naaqs). Controls which
domain vocabulary (glossary, keyterms, entity taxonomy) is used for queries
and ingestion on that bundle.

Migration is safe per project rules:
  - ADD COLUMN with no default is O(1) (catalog update only)
  - Backfill UPDATE is a single pass on a small table (law firm has < 100 bundles)

Revision ID: 4b05dc41c979
Revises: c3d4e5f6a7b8
Create Date: 2026-03-15 20:04:47.274191
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '4b05dc41c979'
down_revision: Union[str, None] = 'c3d4e5f6a7b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Step 1: Add nullable column — O(1) catalog update, no row rewrite.
    op.add_column('bundles', sa.Column('program', sa.String(50), nullable=True))

    # Step 2: Backfill all existing bundles as regional_haze.
    # This is a single-pass UPDATE on a small table. Existing bundles were all
    # created in the context of Regional Haze SIP work.
    op.execute("UPDATE bundles SET program = 'regional_haze' WHERE program IS NULL")


def downgrade() -> None:
    op.drop_column('bundles', 'program')
