"""
JWT authentication for the SIP Document Analyzer API.

Single-tenant design: one shared APP_PASSWORD gates access to the app.
A valid password exchange returns a signed JWT; all /api/* routes require
that token as a Bearer credential. The /api/auth/login and /health endpoints
are intentionally excluded from the require_auth dependency.

Why python-jose over PyJWT?
  python-jose supports the full JOSE spec and is the library recommended in the
  FastAPI docs. For HS256 tokens (our only use case) either works, but staying
  consistent with the FastAPI docs makes the pattern easier to follow.
"""

import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt

from shared.config import settings

_bearer = HTTPBearer()


def create_access_token() -> str:
    """Return a signed HS256 JWT valid for settings.access_token_expire_minutes."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    return jwt.encode({"sub": "lawyer", "exp": expire}, settings.secret_key, algorithm="HS256")


def verify_password(password: str) -> bool:
    """Return True if password matches APP_PASSWORD using a timing-safe comparison.

    secrets.compare_digest prevents timing attacks that could reveal the
    password length by measuring how long the comparison takes.
    """
    return secrets.compare_digest(password, settings.app_password)


async def require_auth(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> str:
    """FastAPI dependency that validates a Bearer JWT token.

    Apply to any router or endpoint that should be protected:
        router = APIRouter(dependencies=[Depends(require_auth)])

    Raises HTTP 401 if the token is missing, expired, or has an invalid
    signature. Returns the subject claim on success.
    """
    exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(credentials.credentials, settings.secret_key, algorithms=["HS256"])
        if payload.get("sub") is None:
            raise exc
        return payload["sub"]
    except JWTError:
        raise exc
