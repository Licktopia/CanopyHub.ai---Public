"""add citation_metadata column to documents

Revision ID: k5l6m7n8o9p0
Revises: j4k5l6m7n8o9
Create Date: 2026-03-23 12:00:00.000000

Adds a nullable JSONB column for Bluebook legal citation metadata extracted
at ingestion time. Nullable with no default — safe migration per project rules
(no table rewrite, no exclusive lock beyond brief schema change).
"""

from typing import Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "k5l6m7n8o9p0"
down_revision: Union[str, None] = "j4k5l6m7n8o9"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("citation_metadata", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("documents", "citation_metadata")
