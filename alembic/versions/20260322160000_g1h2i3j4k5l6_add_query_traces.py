"""add query_traces summary table for analytics dashboard

Revision ID: g1h2i3j4k5l6
Revises: f9e8d7c6b5a4
Create Date: 2026-03-22 16:00:00.000000

Adds the query_traces table — a lightweight summary of each agent query for
fast dashboard aggregation. One row per query, populated at the end of each
agent run. Avoids hitting the Langfuse API for aggregate dashboard views.

Safe DDL: CREATE TABLE is a metadata-only operation.
"""

from typing import Union

from alembic import op
import sqlalchemy as sa


revision: str = 'g1h2i3j4k5l6'
down_revision: Union[str, None] = 'f9e8d7c6b5a4'
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.create_table(
        'query_traces',
        sa.Column('id', sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column('trace_id', sa.Text, nullable=False, unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),

        # Context
        sa.Column('quality_tier', sa.Text, nullable=False),
        sa.Column('program', sa.Text, nullable=True),
        sa.Column('environment', sa.Text, nullable=False),
        sa.Column('user_id', sa.Text, nullable=True),
        sa.Column('account_id', sa.Text, nullable=True),
        sa.Column('bundle_id', sa.dialects.postgresql.UUID, nullable=True),
        sa.Column('document_id', sa.dialects.postgresql.UUID, nullable=True),
        sa.Column('query_preview', sa.Text, nullable=False),

        # Execution metrics
        sa.Column('turns_used', sa.SmallInteger, nullable=False),
        sa.Column('max_turns', sa.SmallInteger, nullable=False),
        sa.Column('forced_synthesis', sa.Boolean, nullable=False, server_default=sa.text('false')),
        sa.Column('nudge_injected', sa.Boolean, nullable=False, server_default=sa.text('false')),

        # Cost
        sa.Column('total_cost_usd', sa.Float, nullable=False),
        sa.Column('prompt_tokens', sa.Integer, nullable=False),
        sa.Column('completion_tokens', sa.Integer, nullable=False),
        sa.Column('cache_read_tokens', sa.Integer, nullable=False, server_default=sa.text('0')),
        sa.Column('cache_write_tokens', sa.Integer, nullable=False, server_default=sa.text('0')),

        # Citation metrics
        sa.Column('chunks_retrieved', sa.SmallInteger, nullable=False),
        sa.Column('chunks_cited', sa.SmallInteger, nullable=False),
        sa.Column('citation_rate', sa.Float, nullable=False),

        # Synthesis
        sa.Column('synthesis_model', sa.Text, nullable=True),
        sa.Column('synthesis_condensed', sa.Boolean, nullable=False, server_default=sa.text('false')),
        sa.Column('answer_length', sa.Integer, nullable=False),
    )

    # Indexes for dashboard queries
    op.create_index('idx_query_traces_created', 'query_traces', ['created_at'])
    op.create_index('idx_query_traces_tier', 'query_traces', ['quality_tier', 'created_at'])
    op.create_index('idx_query_traces_env', 'query_traces', ['environment', 'created_at'])
    op.create_index('idx_query_traces_user', 'query_traces', ['user_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('idx_query_traces_user')
    op.drop_index('idx_query_traces_env')
    op.drop_index('idx_query_traces_tier')
    op.drop_index('idx_query_traces_created')
    op.drop_table('query_traces')
