"""add feedback table

Revision ID: f1a2b3c4d5e6
Revises: c4a1b2d3e5f6
Create Date: 2026-03-10 00:00:00.000000

Adds the feedback table to store lawyer thumbs-up/down ratings and
flagged answer text selections. Used to drive iterative prompt and
retrieval improvements and to grow the evaluation harness.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, None] = "c4a1b2d3e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS feedback (
            id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            ts             TIMESTAMPTZ NOT NULL DEFAULT now(),
            query          TEXT        NOT NULL,
            response       TEXT        NOT NULL,
            rating         VARCHAR(4)  NOT NULL CHECK (rating IN ('up', 'down')),
            flagged_answer TEXT,
            document_id    TEXT        REFERENCES documents(document_id) ON DELETE SET NULL,
            bundle_id      TEXT        REFERENCES bundles(bundle_id)     ON DELETE SET NULL,
            model          TEXT
        )
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_feedback_ts
            ON feedback (ts DESC)
    """)

    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_feedback_rating
            ON feedback (rating)
    """)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_feedback_rating")
    op.execute("DROP INDEX IF EXISTS idx_feedback_ts")
    op.execute("DROP TABLE IF EXISTS feedback")
