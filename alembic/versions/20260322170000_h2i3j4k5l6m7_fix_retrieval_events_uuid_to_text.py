"""fix retrieval_events uuid columns to text

Revision ID: h2i3j4k5l6m7
Revises: g1h2i3j4k5l6
Create Date: 2026-03-22 17:00:00.000000

chunk_id values are not UUIDs — they have suffixes like "uuid_0177".
bundle_id and document_id are UUIDs but storing as TEXT avoids cast issues.
The table is empty in prod so ALTER TYPE is safe (no row rewrites).
"""

from typing import Union

from alembic import op
import sqlalchemy as sa


revision: str = 'h2i3j4k5l6m7'
down_revision: Union[str, None] = 'g1h2i3j4k5l6'
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.alter_column('retrieval_events', 'chunk_id', type_=sa.Text)
    op.alter_column('retrieval_events', 'bundle_id', type_=sa.Text)
    op.alter_column('retrieval_events', 'document_id', type_=sa.Text)


def downgrade() -> None:
    op.alter_column('retrieval_events', 'chunk_id', type_=sa.dialects.postgresql.UUID)
    op.alter_column('retrieval_events', 'bundle_id', type_=sa.dialects.postgresql.UUID)
    op.alter_column('retrieval_events', 'document_id', type_=sa.dialects.postgresql.UUID)
