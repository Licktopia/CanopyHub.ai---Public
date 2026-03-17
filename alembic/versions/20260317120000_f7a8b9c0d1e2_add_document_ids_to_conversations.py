"""add document_ids to conversations

Revision ID: f7a8b9c0d1e2
Revises: e5f6a7b8c9d0
Create Date: 2026-03-17 12:00:00.000000

Adds a nullable TEXT[] column to conversations so the exact document scope
(single doc or subset) can be restored when the user returns to a conversation.

NULL means bundle-level scope (all documents in the bundle).
A non-empty array means a specific subset: one element = single-doc scope,
multiple elements = multi-doc scope.

Safe DDL: ADD COLUMN with no default on a nullable column is O(1) in PostgreSQL
(catalog update only, no row rewrite).
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f7a8b9c0d1e2'
down_revision = 'e5f6a7b8c9d0'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'conversations',
        sa.Column('document_ids', sa.ARRAY(sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('conversations', 'document_ids')
