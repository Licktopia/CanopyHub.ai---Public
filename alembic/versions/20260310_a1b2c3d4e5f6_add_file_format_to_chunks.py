"""add file_format column to chunks table

Revision ID: a1b2c3d4e5f6
Revises: 133cf6b8d680
Create Date: 2026-03-10

Adds file_format TEXT NOT NULL DEFAULT 'pdf' to chunks.

This is safe DDL — a NOT NULL column with a non-volatile string literal
default in PostgreSQL 11+ is a catalog-only update (no table rewrite,
no row lock). Existing PDF chunks inherit 'pdf' automatically.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, None] = '133cf6b8d680'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'chunks',
        sa.Column('file_format', sa.Text(), nullable=False, server_default='pdf'),
    )


def downgrade() -> None:
    op.drop_column('chunks', 'file_format')
