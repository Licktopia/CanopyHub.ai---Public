"""add_bundle_draft_state

Adds is_draft and predecessor_bundle_id to bundles so a new version can be
prepared in the ingestion app before it goes live in the query app.

- is_draft = true: bundle is visible in ingestion only; query app hides it.
- predecessor_bundle_id: the bundle this draft will supersede when promoted.
  On promotion, superseded_at/superseded_by are set on the predecessor and
  is_draft is cleared on the new bundle in one transaction.

Revision ID: 71a62d827abf
Revises: 93f1ba7d2c9f
Create Date: 2026-03-17 13:25:16.827831
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '71a62d827abf'
down_revision: Union[str, None] = '93f1ba7d2c9f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Both are O(1) nullable/server-default ADD COLUMNs — no row rewrites.
    op.add_column('bundles', sa.Column('is_draft', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('bundles', sa.Column('predecessor_bundle_id', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('bundles', 'predecessor_bundle_id')
    op.drop_column('bundles', 'is_draft')
