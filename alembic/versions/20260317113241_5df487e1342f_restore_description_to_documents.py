"""restore_description_to_documents

Restore the description column to the documents table so that auto-generated
summaries are persisted for all documents, including ungrouped ones.

The bundle versioning migration (b2c3d4e5f6a1) moved description from
documents to bundle_documents (per-bundle-membership). That broke summary
generation for ungrouped documents — they have no bundle_documents row so
their summary was never stored.

documents.description is the base auto-generated summary written at ingestion
time. bundle_documents.description (unchanged) remains an optional per-bundle
override set by the user when assigning a document to a bundle.

Revision ID: 5df487e1342f
Revises: b2c3d4e5f6a1
Create Date: 2026-03-17 11:32:41.580167
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '5df487e1342f'
down_revision: Union[str, None] = 'b2c3d4e5f6a1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ADD COLUMN is O(1) in PostgreSQL 11+ for nullable columns with no default.
    op.add_column('documents', sa.Column('description', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('documents', 'description')
