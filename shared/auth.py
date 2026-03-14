"""
Authentication for the SIP Document Analyzer API.

Uses AWS Cognito for all authentication:
  - RS256 JWT validation against Cognito JWKS
  - Automatic user/account provisioning in PostgreSQL on first login
  - Role-based access control (is_document_manager gates ingestion UI)

python-jose is used for RS256 JWT validation as recommended in the FastAPI docs.
"""

import logging
from dataclasses import dataclass
from uuid import UUID

import boto3
import httpx
import psycopg2
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwk, jwt

from shared.config import settings

logger = logging.getLogger(__name__)

_bearer = HTTPBearer()

# ── JWKS cache ────────────────────────────────────────────────────────────────
# Module-level cache for Cognito JWKS keys. Populated lazily on first request,
# refreshed once if an incoming token has a `kid` we haven't seen (handles
# key rotation).

_jwks_keys: list[dict] | None = None


def _get_jwks_url() -> str:
    """Return the JWKS URL for the configured Cognito User Pool."""
    region = settings.cognito_region
    pool_id = settings.cognito_user_pool_id
    return f"https://cognito-idp.{region}.amazonaws.com/{pool_id}/.well-known/jwks.json"


def _fetch_jwks() -> list[dict]:
    """Fetch JWKS from Cognito and return the keys list."""
    url = _get_jwks_url()
    resp = httpx.get(url, timeout=10.0)
    resp.raise_for_status()
    return resp.json()["keys"]


def _get_signing_key(kid: str, *, force_refresh: bool = False) -> dict:
    """Find the JWK matching `kid`, refreshing the cache once if needed.

    Raises HTTPException(401) if the key is not found even after refresh.
    """
    global _jwks_keys

    if _jwks_keys is None or force_refresh:
        _jwks_keys = _fetch_jwks()

    for key in _jwks_keys:
        if key["kid"] == kid:
            return key

    # kid not found — try one refresh (Cognito may have rotated keys)
    if not force_refresh:
        return _get_signing_key(kid, force_refresh=True)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Unable to find appropriate signing key",
        headers={"WWW-Authenticate": "Bearer"},
    )


# ── Cognito JWT validation ────────────────────────────────────────────────────


def validate_cognito_token(token: str) -> dict:
    """Decode and validate a Cognito access token (RS256).

    Checks:
      - Signature matches a known Cognito JWKS key
      - Issuer matches the configured User Pool
      - Token is not expired
      - token_use is "access"
      - client_id is in the allowed list (if configured)

    Returns the decoded claims dict on success.
    Raises HTTPException(401) on any validation failure.
    """
    _401 = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        # Decode header to get kid (without verifying signature yet)
        unverified_header = jwt.get_unverified_header(token)
        kid = unverified_header.get("kid")
        if not kid:
            raise _401

        # Get the matching public key from JWKS
        signing_key = _get_signing_key(kid)
        public_key = jwk.construct(signing_key)

        # Expected issuer for this Cognito User Pool
        issuer = f"https://cognito-idp.{settings.cognito_region}.amazonaws.com/{settings.cognito_user_pool_id}"

        # Cognito access tokens use "client_id" claim (not "aud") for audience.
        # python-jose's `audience` check looks at "aud", which Cognito access
        # tokens don't have. We verify client_id manually below.
        payload = jwt.decode(
            token,
            signing_key,
            algorithms=["RS256"],
            issuer=issuer,
            options={"verify_aud": False},
        )

        # Verify token_use
        if payload.get("token_use") != "access":
            raise _401

        # Verify client_id against allowed list (if configured)
        allowed_clients = settings.cognito_app_client_id_list
        if allowed_clients:
            if payload.get("client_id") not in allowed_clients:
                raise _401

        # Verify required claims exist
        if not payload.get("sub"):
            raise _401

        return payload

    except HTTPException:
        raise
    except (JWTError, Exception) as e:
        logger.debug("Token validation failed: %s", e)
        raise _401


# ── CurrentUser ───────────────────────────────────────────────────────────────


@dataclass
class CurrentUser:
    """Authenticated user context, available in all protected endpoints."""
    user_id: UUID
    account_id: UUID
    cognito_sub: str
    email: str
    username: str | None
    is_document_manager: bool
    tutorial_completed: bool


# ── Cognito user attributes ──────────────────────────────────────────────────


def _fetch_cognito_user_attrs(cognito_sub: str) -> tuple[str | None, str | None]:
    """Fetch email and name from Cognito for a user.

    Called only during new-user provisioning to populate the profile with
    the actual email/name, since Cognito access tokens don't carry these claims.
    Returns (email, name) — either may be None if the attribute isn't set.
    """
    try:
        client = boto3.client("cognito-idp", region_name=settings.cognito_region)
        resp = client.admin_get_user(
            UserPoolId=settings.cognito_user_pool_id,
            Username=cognito_sub,
        )
        attrs = {a["Name"]: a["Value"] for a in resp.get("UserAttributes", [])}
        return attrs.get("email"), attrs.get("name")
    except Exception as e:
        logger.warning("Failed to fetch Cognito user attributes for %s: %s", cognito_sub, e)
        return None, None


# ── User auto-provisioning ────────────────────────────────────────────────────


def _get_or_create_user(
    cognito_sub: str,
    email: str,
    username: str | None,
) -> CurrentUser:
    """Find or create a user record, updating last_login.

    On first request from a new Cognito sub:
      1. INSERT into users
      2. INSERT into accounts (one personal account)
      3. INSERT into account_users (owner role)

    On subsequent requests:
      - SELECT existing user + first account
      - UPDATE last_login

    Returns a CurrentUser with the user's first account as the default.
    Direct psycopg2 usage matches existing patterns in the codebase
    (e.g. feedback_api.py, vector_store.py).
    """
    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor() as cur:
            # Try to find existing user
            cur.execute(
                """
                SELECT u.user_id, u.email, u.username, u.is_document_manager, u.tutorial_completed,
                       au.account_id
                FROM users u
                JOIN account_users au ON au.user_id = u.user_id
                WHERE u.cognito_sub = %s AND u.deleted_at IS NULL
                ORDER BY au.joined_at ASC
                LIMIT 1
                """,
                (cognito_sub,),
            )
            row = cur.fetchone()

            if row:
                user_id, db_email, db_username, is_document_manager, tutorial_completed, account_id = row

                # Access tokens don't carry email/name. If we only have a
                # sub UUID (no '@'), use the DB value or fetch from Cognito.
                effective_email = email
                effective_name = username
                if "@" not in email:
                    # Prefer DB value; if that's also bad, fetch from Cognito
                    if db_email and "@" in db_email:
                        effective_email = db_email
                    else:
                        cognito_email, cognito_name = _fetch_cognito_user_attrs(cognito_sub)
                        effective_email = cognito_email or db_email or email
                        effective_name = cognito_name or username

                # Update last_login and email/name if we have real values
                cur.execute(
                    """
                    UPDATE users
                    SET last_login = now(),
                        email = CASE WHEN %s LIKE '%%@%%' THEN %s ELSE email END,
                        username = COALESCE(%s, username)
                    WHERE cognito_sub = %s
                    """,
                    (effective_email, effective_email, effective_name, cognito_sub),
                )
                conn.commit()

                return CurrentUser(
                    user_id=user_id,
                    account_id=account_id,
                    cognito_sub=cognito_sub,
                    email=effective_email,
                    username=effective_name or db_username,
                    is_document_manager=is_document_manager,
                    tutorial_completed=tutorial_completed,
                )

            # New user — fetch real email/name from Cognito (access tokens
            # don't carry these claims) and create user + account + link.
            cognito_email, cognito_name = _fetch_cognito_user_attrs(cognito_sub)
            email = cognito_email or email
            username = cognito_name or username

            cur.execute(
                """
                INSERT INTO users (cognito_sub, email, username, last_login)
                VALUES (%s, %s, %s, now())
                RETURNING user_id
                """,
                (cognito_sub, email, username),
            )
            user_id = cur.fetchone()[0]

            account_name = username or email.split("@")[0]
            cur.execute(
                """
                INSERT INTO accounts (name)
                VALUES (%s)
                RETURNING account_id
                """,
                (account_name,),
            )
            account_id = cur.fetchone()[0]

            cur.execute(
                """
                INSERT INTO account_users (user_id, account_id, role)
                VALUES (%s, %s, 'owner')
                """,
                (user_id, account_id),
            )
            conn.commit()

            logger.info("Auto-provisioned user %s (email=%s)", user_id, email)

            return CurrentUser(
                user_id=user_id,
                account_id=account_id,
                cognito_sub=cognito_sub,
                email=email,
                username=username,
                is_document_manager=False,
                tutorial_completed=False,
            )
    finally:
        conn.close()


def _resolve_account_id(user_id: UUID, requested_account_id: str | None) -> UUID:
    """Validate that the user belongs to the requested account.

    If no X-Account-Id header is provided, returns the user's first account.
    Raises 403 if the user is not a member of the requested account.
    """
    if not requested_account_id:
        return None  # caller will use default from _get_or_create_user

    try:
        account_uuid = UUID(requested_account_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid X-Account-Id header",
        )

    conn = psycopg2.connect(settings.database_url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM account_users WHERE user_id = %s AND account_id = %s",
                (str(user_id), str(account_uuid)),
            )
            if not cur.fetchone():
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Not a member of this account",
                )
        return account_uuid
    finally:
        conn.close()


# ── FastAPI dependencies ──────────────────────────────────────────────────────


async def require_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
) -> CurrentUser:
    """FastAPI dependency that validates a Cognito Bearer token and returns a CurrentUser.

    Validates the RS256 JWT, extracts sub/email/name from claims, and
    auto-provisions user+account in the database on first login.

    Account context:
      Reads X-Account-Id header to determine which account the user is
      operating as. If missing, uses the user's first (default) account.
    """
    _401 = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    token = credentials.credentials
    claims = validate_cognito_token(token)

    cognito_sub = claims["sub"]
    email = claims.get("email", "")
    cognito_name = claims.get("name")

    # Cognito access tokens don't carry email/name claims. Fall back to
    # username (which is the sub UUID when email is the sign-in alias).
    # The actual email/name are fetched from Cognito during user creation.
    if not email:
        email = claims.get("username", "")

    user = _get_or_create_user(cognito_sub, email, cognito_name)

    # Check X-Account-Id header for multi-account support
    requested_account_id = request.headers.get("X-Account-Id")
    if requested_account_id:
        resolved_account_id = _resolve_account_id(user.user_id, requested_account_id)
        user = CurrentUser(
            user_id=user.user_id,
            account_id=resolved_account_id,
            cognito_sub=user.cognito_sub,
            email=user.email,
            username=user.username,
            is_document_manager=user.is_document_manager,
            tutorial_completed=user.tutorial_completed,
        )

    return user


async def require_document_manager(
    user: CurrentUser = Depends(require_auth),
) -> CurrentUser:
    """FastAPI dependency that gates access to document management endpoints.

    Calls require_auth first, then checks is_document_manager. Returns 403 if the
    user is not a document manager (e.g., a regular SipSquirrel user trying to
    access the ingestion UI).
    """
    if not user.is_document_manager:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Document manager access required",
        )
    return user
