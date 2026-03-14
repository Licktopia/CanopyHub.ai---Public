"""
Feedback API endpoint.

Provides POST /api/feedback for submitting lawyer ratings and flagged
answer selections. Stores feedback in PostgreSQL for iterative improvement.

Architecture note:
  This is the interface layer — the route handler is thin. All DB access
  goes through psycopg2 directly here because feedback is a simple append
  with no retrieval logic; adding a repository class would be over-engineering.

Behavior when disabled:
  If ENABLE_FEEDBACK=false in settings, the endpoint returns 404. This is a
  belt-and-suspenders guard — the frontend also checks /api/config and never
  renders the UI when feedback is disabled.
"""

import logging

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, status

from shared.auth import CurrentUser, require_auth
from shared.config import settings
from shared.models.schemas import FeedbackRequest

logger = logging.getLogger(__name__)

router = APIRouter(tags=["feedback"])


@router.post("/feedback", status_code=status.HTTP_201_CREATED)
async def submit_feedback(
    body: FeedbackRequest,
    user: CurrentUser = Depends(require_auth),
) -> dict[str, str]:
    """
    Record a lawyer's rating and optional flagged-answer selection.

    Validates the rating value and persists to the feedback table.
    Returns 404 when ENABLE_FEEDBACK=false so the frontend guard is mirrored
    server-side even if someone sends a direct request.
    """
    if not settings.enable_feedback:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback not enabled")

    if body.rating not in ("up", "down"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="rating must be 'up' or 'down'",
        )

    try:
        conn = psycopg2.connect(settings.database_url)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO feedback
                        (query, response, rating, flagged_answer, document_id, bundle_id, model, user_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        body.query,
                        body.response,
                        body.rating,
                        body.flagged_answer,
                        body.document_id,
                        body.bundle_id,
                        body.model,
                        str(user.user_id),
                    ),
                )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.exception("Failed to store feedback")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to store feedback",
        )

    logger.info(
        "Feedback stored: rating=%s flagged=%s",
        body.rating,
        bool(body.flagged_answer),
    )
    return {"status": "ok"}
