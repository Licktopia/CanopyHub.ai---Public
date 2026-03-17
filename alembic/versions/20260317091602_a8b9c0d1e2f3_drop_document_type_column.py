"""drop document_type column from documents

Revision ID: a8b9c0d1e2f3
Revises: b2c3d4e5f6a1
Create Date: 2026-03-17 09:16:02

document_type was always 'unknown' — the field was never populated by the
upload UI and unused by any query or ingestion logic. The bundle program
field on bundles already carries the regulatory-program context that
document_type was intended to provide.
"""
from alembic import op

revision = "a8b9c0d1e2f3"
down_revision = "b2c3d4e5f6a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("documents", "document_type")


def downgrade() -> None:
    import sqlalchemy as sa
    op.add_column(
        "documents",
        sa.Column("document_type", sa.Text(), nullable=False, server_default="unknown"),
    )
