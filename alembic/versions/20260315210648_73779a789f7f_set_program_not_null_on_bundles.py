"""set_program_not_null_on_bundles

After the previous migration backfilled all existing bundles to 'regional_haze',
this migration enforces the NOT NULL constraint so the column can never be NULL
going forward. New bundles always specify a program via the API.

Safe DDL: ALTER COLUMN SET NOT NULL on a column with no NULLs is a fast
constraint-only operation in PostgreSQL (verified constraint, no row rewrite).

Revision ID: 73779a789f7f
Revises: 4b05dc41c979
Create Date: 2026-03-15 21:06:48
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '73779a789f7f'
down_revision: Union[str, None] = '4b05dc41c979'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('bundles', 'program', nullable=False)


def downgrade() -> None:
    op.alter_column('bundles', 'program', nullable=True)
