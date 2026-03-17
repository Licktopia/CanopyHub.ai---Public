"""add conversations and conversation_messages tables

Revision ID: d4e5f6a7b8c9
Revises: 73779a789f7f
Create Date: 2026-03-16

Adds persistent conversation storage for the multi-conversation threads
feature. Two new tables:

  conversations         — one row per conversation thread (metadata + title
                          + optional AI-generated summary)
  conversation_messages — one row per completed Q&A turn within a conversation

Design notes:

  - Both are CREATE TABLE only — no modifications to existing tables.
    This is safe DDL with no row rewrites and no table locks on existing data.

  - conversations.bundle_id is TEXT (not UUID) to match bundles.bundle_id TEXT.

  - conversations.message_count is maintained by the application layer on
    each turn append, not via a trigger, to avoid additional lock complexity.

  - conversations.updated_at and last_message_at are both updated by the
    application on each new message. updated_at covers any PATCH (e.g. title
    rename); last_message_at is only set on new message turns.

  - conversation_messages.answer is nullable — it is NULL while a turn is
    pending (streaming in progress) and set once the turn completes.

  - UNIQUE (conversation_id, turn_index) enforces ordering integrity and
    prevents duplicate turns being written on retry.

  - summary_generated_at tracks when the AI summary was last generated so
    the frontend can show a "stale" indicator when new messages have been
    added since the last summary.
"""
from typing import Sequence, Union

from alembic import op


revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, None] = "73779a789f7f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── conversations ──────────────────────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS conversations (
            conversation_id      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id              UUID        NOT NULL
                                             REFERENCES users(user_id)
                                             ON DELETE CASCADE,
            account_id           UUID        NOT NULL
                                             REFERENCES accounts(account_id),
            title                TEXT        NOT NULL,
            -- TEXT FK to match bundles.bundle_id TEXT PRIMARY KEY.
            -- SET NULL so the conversation survives bundle deletion.
            bundle_id            TEXT
                                 REFERENCES bundles(bundle_id)
                                 ON DELETE SET NULL,
            program              TEXT,
            summary              TEXT,
            summary_generated_at TIMESTAMPTZ,
            message_count        INT         NOT NULL DEFAULT 0,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_message_at      TIMESTAMPTZ
        )
    """)

    # Primary access pattern: list a user's conversations sorted by recency.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_conversations_user_id
        ON conversations (user_id, last_message_at DESC)
    """)

    # Secondary: account-scoped admin queries.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_conversations_account_id
        ON conversations (account_id)
    """)

    # ── conversation_messages ──────────────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS conversation_messages (
            message_id       UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            conversation_id  UUID        NOT NULL
                                         REFERENCES conversations(conversation_id)
                                         ON DELETE CASCADE,
            turn_index       INT         NOT NULL,
            query            TEXT        NOT NULL,
            answer           TEXT,
            sources          JSONB,
            tool_steps       JSONB,
            usage            JSONB,
            quality_tier     TEXT,
            model            TEXT,
            is_agent_mode    BOOLEAN     NOT NULL DEFAULT TRUE,
            warning          TEXT,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (conversation_id, turn_index)
        )
    """)

    # Primary access pattern: load all turns for a conversation in order.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_conversation_messages_conversation_id
        ON conversation_messages (conversation_id, turn_index)
    """)


def downgrade() -> None:
    # Drop in reverse dependency order.
    op.execute("DROP TABLE IF EXISTS conversation_messages")
    op.execute("DROP TABLE IF EXISTS conversations")
