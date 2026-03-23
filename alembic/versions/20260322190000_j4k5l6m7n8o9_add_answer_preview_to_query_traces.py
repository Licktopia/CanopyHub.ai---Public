"""add answer_preview column to query_traces

Revision ID: j4k5l6m7n8o9
Revises: i3j4k5l6m7n8
Create Date: 2026-03-22 19:00:00.000000

Adds a nullable TEXT column to store a preview of the LLM answer alongside
the existing query_preview (user question).  Nullable so existing rows are
unaffected — no table rewrite.
"""

from typing import Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "j4k5l6m7n8o9"
down_revision: Union[str, None] = "i3j4k5l6m7n8"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.add_column(
        "query_traces",
        sa.Column("answer_preview", sa.Text, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("query_traces", "answer_preview")
