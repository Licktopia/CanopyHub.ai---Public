"""add accounts and users tables

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-03-13

Adds three tables for multi-tenancy / user account management:
  - accounts: organizational units (one per user initially)
  - users: individual user records linked to Cognito identities
  - account_users: many-to-many junction with role

Also adds a nullable user_id FK on the existing feedback table so
feedback records can be attributed to specific users.

All DDL is safe (no row rewrites):
  - CREATE TABLE / CREATE INDEX / ADD COLUMN (nullable, no default)
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: Union[str, None] = "b2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── accounts table ─────────────────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            account_id  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            name        TEXT,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)

    # ── users table ────────────────────────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            cognito_sub         TEXT        NOT NULL UNIQUE,
            email               TEXT        NOT NULL,
            username            TEXT,
            is_document_manager BOOLEAN     NOT NULL DEFAULT FALSE,
            tutorial_completed  BOOLEAN     NOT NULL DEFAULT FALSE,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_login          TIMESTAMPTZ,
            deleted_at          TIMESTAMPTZ
        )
    """)

    op.execute("CREATE INDEX IF NOT EXISTS idx_users_cognito_sub ON users (cognito_sub)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_users_email ON users (email)")

    # ── account_users junction table ───────────────────────────────────────
    op.execute("""
        CREATE TABLE IF NOT EXISTS account_users (
            user_id     UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            account_id  UUID NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
            role        TEXT NOT NULL DEFAULT 'owner',
            joined_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, account_id)
        )
    """)

    op.execute("CREATE INDEX IF NOT EXISTS idx_account_users_account_id ON account_users (account_id)")

    # ── feedback.user_id FK ────────────────────────────────────────────────
    # Nullable column, no default = O(1) catalog update.
    op.execute("""
        ALTER TABLE feedback
            ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(user_id) ON DELETE SET NULL
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE feedback DROP COLUMN IF EXISTS user_id")
    op.execute("DROP INDEX IF EXISTS idx_account_users_account_id")
    op.execute("DROP TABLE IF EXISTS account_users")
    op.execute("DROP INDEX IF EXISTS idx_users_email")
    op.execute("DROP INDEX IF EXISTS idx_users_cognito_sub")
    op.execute("DROP TABLE IF EXISTS users")
    op.execute("DROP TABLE IF EXISTS accounts")
