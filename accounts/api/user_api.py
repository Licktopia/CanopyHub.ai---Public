"""
User profile API endpoints.

GET  /api/me  — fetch the authenticated user's profile + account list
PATCH /api/me — update profile fields (name, tutorial_completed)
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from shared.auth import CurrentUser, require_auth
from accounts.user_service import get_user_profile, update_user_profile

router = APIRouter(tags=["users"])


class UserProfileUpdate(BaseModel):
    """Allowed fields for PATCH /api/me."""
    username: str | None = None
    tutorial_completed: bool | None = None


@router.get("/me")
async def get_me(user: CurrentUser = Depends(require_auth)) -> dict:
    """Return the authenticated user's profile and account memberships.

    The frontend uses this on load to:
    - Get the user's account list (for X-Account-Id header)
    - Check tutorial_completed (for tutorial welcome modal)
    - Display user name/email in the UI
    """
    profile = get_user_profile(user.user_id)
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return profile


@router.patch("/me")
async def update_me(
    body: UserProfileUpdate,
    user: CurrentUser = Depends(require_auth),
) -> dict:
    """Update the authenticated user's profile.

    Currently supports:
    - name: update display name
    - tutorial_completed: mark tutorial as completed (server-side persistence)
    """
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No fields to update",
        )

    profile = update_user_profile(user.user_id, updates)
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return profile
