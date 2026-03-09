"""Login endpoint — exchange the shared app password for a JWT access token."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from shared.auth import create_access_token, verify_password

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


@router.post("/login", response_model=TokenResponse)
async def login(request: LoginRequest) -> TokenResponse:
    """Authenticate with the shared app password and receive a JWT access token.

    The token is valid for settings.access_token_expire_minutes (default 24h).
    Include it on subsequent requests as: Authorization: Bearer <token>
    """
    if not verify_password(request.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect password",
        )
    return TokenResponse(access_token=create_access_token())
