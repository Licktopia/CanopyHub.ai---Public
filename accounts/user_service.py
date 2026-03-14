"""
User profile service.

Handles reads and updates to the `users` table for the authenticated user.
This is the service layer — all DB access goes through psycopg2 directly
(same pattern as other services in this project).
"""

import logging
from uuid import UUID

import psycopg2

from shared.config import settings

logger = logging.getLogger(__name__)


def get_user_profile(user_id: UUID) -> dict:
    """Fetch a user's profile and their account memberships.

    Returns a dict with user fields and an `accounts` list containing
    each account the user belongs to with their role.
    """
    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, cognito_sub, email, username, is_document_manager,
                       tutorial_completed, created_at, last_login
                FROM users
                WHERE user_id = %s AND deleted_at IS NULL
                """,
                (str(user_id),),
            )
            row = cur.fetchone()
            if not row:
                return None

            user = {
                "user_id": str(row[0]),
                "cognito_sub": row[1],
                "email": row[2],
                "username": row[3],
                "is_document_manager": row[4],
                "tutorial_completed": row[5],
                "created_at": row[6].isoformat() if row[6] else None,
                "last_login": row[7].isoformat() if row[7] else None,
            }

            # Fetch account memberships
            cur.execute(
                """
                SELECT a.account_id, a.name, au.role, au.joined_at
                FROM account_users au
                JOIN accounts a ON a.account_id = au.account_id
                WHERE au.user_id = %s
                ORDER BY au.joined_at ASC
                """,
                (str(user_id),),
            )
            user["accounts"] = [
                {
                    "account_id": str(r[0]),
                    "account_name": r[1],
                    "role": r[2],
                    "joined_at": r[3].isoformat() if r[3] else None,
                }
                for r in cur.fetchall()
            ]

            return user
    finally:
        conn.close()


def update_user_profile(user_id: UUID, updates: dict) -> dict | None:
    """Update allowed fields on a user's profile.

    Currently supports: name, tutorial_completed.
    Returns the updated profile dict, or None if user not found.
    """
    allowed_fields = {"username", "tutorial_completed"}
    filtered = {k: v for k, v in updates.items() if k in allowed_fields}

    if not filtered:
        return get_user_profile(user_id)

    set_clauses = []
    values = []
    for field, value in filtered.items():
        set_clauses.append(f"{field} = %s")
        values.append(value)
    values.append(str(user_id))

    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"UPDATE users SET {', '.join(set_clauses)} WHERE user_id = %s",
                values,
            )
            if cur.rowcount == 0:
                return None
        conn.commit()
    finally:
        conn.close()

    return get_user_profile(user_id)
