"""add all_sources column to conversation_messages

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-03-16

Adds a nullable JSONB column `all_sources` to conversation_messages.

Background:
  When an agent response is streamed, the frontend builds two source lists:
    - allSources: the full retrieval set (all excerpts gathered across all
      tool calls, in original retrieval order). The [Excerpt N] numbers in
      the LLM answer text reference 1-based indices into this list.
    - sources: only the excerpts Claude actually cited in the final answer
      (a filtered subset).

  Previously only `sources` was persisted. When a conversation was reloaded
  from the DB, allSources was set equal to sources — so [Excerpt 8] would
  fail to resolve if fewer than 8 sources were cited, and even cited sources
  would have the wrong badge (wrong index mapping).

  Storing allSources fixes citation badges on conversation reload.

DDL safety:
  ADD COLUMN <nullable, no default> is O(1) in PostgreSQL 11+.
  No row rewrites, no table lock beyond the catalog update.
"""
from typing import Sequence, Union

from alembic import op


revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE conversation_messages
        ADD COLUMN IF NOT EXISTS all_sources JSONB
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE conversation_messages
        DROP COLUMN IF EXISTS all_sources
    """)
