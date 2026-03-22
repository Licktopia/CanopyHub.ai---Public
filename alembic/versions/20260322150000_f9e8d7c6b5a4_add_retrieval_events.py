"""add retrieval_events table for citation analytics

Revision ID: f9e8d7c6b5a4
Revises: 71a62d827abf
Create Date: 2026-03-22 15:00:00.000000

Adds the retrieval_events table for observability and citation analytics.
Each row records one chunk's journey through the retrieval pipeline — from
vector/FTS search through RRF fusion and reranking — and whether it was
ultimately cited in the final answer.

This data enables tuning of:
  - Vector vs. FTS fetch counts (which source contributes more cited chunks?)
  - RRF k parameter (how does rank fusion affect citation rate?)
  - Reranker top_k (what positions do cited chunks land at?)
  - Per-tier retrieval parameters (which tier settings produce the best ROI?)

Safe DDL: CREATE TABLE is a metadata-only operation. No existing tables touched.
"""

from typing import Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f9e8d7c6b5a4'
down_revision: Union[str, None] = '71a62d827abf'
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.create_table(
        'retrieval_events',
        sa.Column('id', sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column('trace_id', sa.Text, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),

        # Query context
        sa.Column('quality_tier', sa.Text, nullable=False),
        sa.Column('program', sa.Text, nullable=True),
        sa.Column('bundle_id', sa.dialects.postgresql.UUID, nullable=True),
        sa.Column('document_id', sa.dialects.postgresql.UUID, nullable=True),
        sa.Column('tool_query', sa.Text, nullable=False),
        sa.Column('call_index', sa.SmallInteger, nullable=False),

        # Chunk identity
        sa.Column('chunk_id', sa.dialects.postgresql.UUID, nullable=False),
        sa.Column('document_name', sa.Text, nullable=False),

        # Retrieval pipeline positions
        sa.Column('retrieval_source', sa.Text, nullable=False),
        sa.Column('vector_rank', sa.SmallInteger, nullable=True),
        sa.Column('fts_rank', sa.SmallInteger, nullable=True),
        sa.Column('rrf_rank', sa.SmallInteger, nullable=False),
        sa.Column('rrf_score', sa.Float, nullable=False),
        sa.Column('rerank_position', sa.SmallInteger, nullable=True),
        sa.Column('rerank_score', sa.Float, nullable=True),

        # Outcome
        sa.Column('returned_to_agent', sa.Boolean, nullable=False),
        sa.Column('cited_in_answer', sa.Boolean, nullable=False, server_default=sa.text('false')),
        sa.Column('global_excerpt_num', sa.SmallInteger, nullable=True),
    )

    # Indexes for dashboard queries
    op.create_index('idx_retrieval_events_trace', 'retrieval_events', ['trace_id'])
    op.create_index('idx_retrieval_events_tier', 'retrieval_events', ['quality_tier', 'created_at'])
    op.create_index('idx_retrieval_events_cited', 'retrieval_events', ['cited_in_answer', 'created_at'])
    op.create_index('idx_retrieval_events_source', 'retrieval_events', ['retrieval_source', 'created_at'])


def downgrade() -> None:
    op.drop_index('idx_retrieval_events_source')
    op.drop_index('idx_retrieval_events_cited')
    op.drop_index('idx_retrieval_events_tier')
    op.drop_index('idx_retrieval_events_trace')
    op.drop_table('retrieval_events')
