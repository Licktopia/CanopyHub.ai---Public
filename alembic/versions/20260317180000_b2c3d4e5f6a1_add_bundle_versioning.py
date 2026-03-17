"""add bundle versioning

Revision ID: b2c3d4e5f6a1
Revises: f7a8b9c0d1e2
Create Date: 2026-03-17 18:00:00.000000

Implements bundle versioning: bundles are immutable once research begins.
Re-ingestion creates a new bundle at the next version number; the old bundle
is marked superseded and retained for a configurable period before deletion.

This migration also fixes the bundle membership model: documents.bundle_id
(a scalar FK) is replaced by a bundle_documents join table, allowing a document
to belong to multiple bundle versions simultaneously. This is what makes
partial re-ingestion work — unchanged documents can be added to a new bundle
without re-embedding.

─────────────────────────────────────────────────────────────────────────────
⚠  PRODUCTION DEPLOYMENT — THIS MIGRATION MUST BE RUN MANUALLY ⚠
─────────────────────────────────────────────────────────────────────────────

This migration CANNOT be run automatically during a rolling ECS deployment
because it:
  • Drops columns from documents and chunks (ACCESS EXCLUSIVE on large tables)
  • Contains a data-migration INSERT that must complete before the drops

Do NOT add this to the ECS startup pre-deploy job. Instead:

  1. Put the service into maintenance mode (scale ECS services to 0, or
     take the load balancer out of rotation).
  2. Run from the bastion / ECS Exec session:
         uv run alembic upgrade b2c3d4e5f6a1
  3. Verify: psql and confirm bundle_documents exists and has rows.
  4. Redeploy the new code (which expects the new schema).
  5. Restore traffic.

Order matters within upgrade():
  Step 1  — safe DDL on bundles table (O(1), no row rewrite)
  Step 2  — create new bundle_documents join table
  Step 3  — migrate existing bundle membership (INSERT from documents)
  Step 4  — drop the now-redundant columns from documents and chunks
            (DROP COLUMN is O(1) in PostgreSQL — catalog update only, no
            rewrite — but still requires ACCESS EXCLUSIVE on those tables)

downgrade() reverses all four steps in reverse order.
─────────────────────────────────────────────────────────────────────────────
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b2c3d4e5f6a1'
down_revision = 'f7a8b9c0d1e2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── Step 1: Add versioning columns to bundles (O(1) DDL) ──────────────────
    # ADD COLUMN with a literal non-volatile default is O(1) in PostgreSQL 11+
    # (catalog update only, no row rewrite).
    op.add_column(
        'bundles',
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
    )
    op.add_column(
        'bundles',
        sa.Column('superseded_at', sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.add_column(
        'bundles',
        sa.Column('superseded_by', sa.Text(), nullable=True),
    )
    op.create_foreign_key(
        'fk_bundles_superseded_by',
        'bundles', 'bundles',
        ['superseded_by'], ['bundle_id'],
        ondelete='SET NULL',
    )
    # Partial index for the cleanup job — only indexes rows with a non-null
    # superseded_at, keeping the index tiny.
    op.create_index(
        'idx_bundles_superseded_at',
        'bundles',
        ['superseded_at'],
        postgresql_where=sa.text('superseded_at IS NOT NULL'),
    )

    # ── Step 2: Create bundle_documents join table ────────────────────────────
    # A document can now belong to multiple bundles simultaneously.
    # ON DELETE CASCADE ensures membership rows are cleaned up when either
    # the bundle or the document is deleted.
    op.create_table(
        'bundle_documents',
        sa.Column(
            'bundle_id', sa.Text(),
            sa.ForeignKey('bundles.bundle_id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column(
            'document_id', sa.Text(),
            sa.ForeignKey('documents.document_id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('bundle_role', sa.Text(), nullable=True),
        sa.Column('role', sa.Text(), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('bundle_id', 'document_id'),
    )
    op.create_index(
        'idx_bundle_documents_document_id',
        'bundle_documents',
        ['document_id'],
    )

    # ── Step 3: Migrate existing bundle membership ────────────────────────────
    # Copy every document that currently belongs to a bundle into the new
    # join table. This is the critical ORDER step — it must complete before
    # we drop the source columns in step 4.
    op.execute("""
        INSERT INTO bundle_documents (bundle_id, document_id, bundle_role, role, description)
        SELECT bundle_id, document_id, bundle_role, role, description
        FROM documents
        WHERE bundle_id IS NOT NULL
    """)

    # ── Step 4: Drop now-redundant columns ───────────────────────────────────
    # DROP COLUMN is O(1) in PostgreSQL (marks the column invisible in the
    # catalog; no table rewrite). Still requires ACCESS EXCLUSIVE — see the
    # deployment note above.
    op.drop_column('documents', 'bundle_id')
    op.drop_column('documents', 'bundle_role')
    op.drop_column('documents', 'role')
    op.drop_column('documents', 'description')

    op.drop_index('idx_chunks_bundle_id', table_name='chunks')
    op.drop_column('chunks', 'bundle_id')


def downgrade() -> None:
    # Reverse order: restore columns first, then populate them, then drop the
    # join table, then remove the versioning columns.

    # Restore chunks.bundle_id
    op.add_column('chunks', sa.Column('bundle_id', sa.Text(), nullable=True))
    op.create_index(
        'idx_chunks_bundle_id',
        'chunks',
        ['bundle_id'],
        postgresql_where=sa.text('bundle_id IS NOT NULL'),
    )

    # Restore documents columns
    op.add_column('documents', sa.Column('description', sa.Text(), nullable=True))
    op.add_column('documents', sa.Column('role', sa.Text(), nullable=True))
    op.add_column('documents', sa.Column('bundle_role', sa.Text(), nullable=True))
    op.add_column('documents', sa.Column('bundle_id', sa.Text(), nullable=True))
    op.create_foreign_key(
        'fk_documents_bundle',
        'documents', 'bundles',
        ['bundle_id'], ['bundle_id'],
    )

    # Re-populate documents columns from bundle_documents (take first membership
    # per document if there are multiple — downgrade is best-effort).
    op.execute("""
        UPDATE documents d
        SET bundle_id   = bd.bundle_id,
            bundle_role = bd.bundle_role,
            role        = bd.role,
            description = bd.description
        FROM (
            SELECT DISTINCT ON (document_id) *
            FROM bundle_documents
            ORDER BY document_id, bundle_id
        ) bd
        WHERE d.document_id = bd.document_id
    """)

    # Re-populate chunks.bundle_id from documents
    op.execute("""
        UPDATE chunks c
        SET bundle_id = d.bundle_id
        FROM documents d
        WHERE c.document_id = d.document_id
          AND d.bundle_id IS NOT NULL
    """)

    # Drop join table
    op.drop_index('idx_bundle_documents_document_id', table_name='bundle_documents')
    op.drop_table('bundle_documents')

    # Remove versioning columns from bundles
    op.drop_index('idx_bundles_superseded_at', table_name='bundles')
    op.drop_constraint('fk_bundles_superseded_by', 'bundles', type_='foreignkey')
    op.drop_column('bundles', 'superseded_by')
    op.drop_column('bundles', 'superseded_at')
    op.drop_column('bundles', 'version')
