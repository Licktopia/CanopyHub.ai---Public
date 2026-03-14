"""
Tests for shared/auth.py — Cognito-only (RS256 JWT validation).

Tests cover:
  - validate_cognito_token: valid token, expired, wrong issuer, wrong audience,
    unknown kid → JWKS refresh → 401, malformed, missing sub, wrong token_use
  - Auto-provisioning: first request creates account+user; second returns existing;
    last_login updated; email/name synced from Cognito claims
  - Document manager gating: require_document_manager with is_document_manager=true → passes;
    is_document_manager=false → 403
  - Account resolution: X-Account-Id valid → accepted; invalid → 403; missing → default
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from jose import jwt

from shared.auth import (
    CurrentUser,
    require_auth,
    require_document_manager,
    validate_cognito_token,
)
from shared.config import settings

# ── Test RSA key pair for Cognito mode tests ──────────────────────────────────

_TEST_RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

_TEST_PRIVATE_PEM = _TEST_RSA_KEY.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
)

_TEST_PUBLIC_KEY = _TEST_RSA_KEY.public_key()
_TEST_PUBLIC_PEM = _TEST_PUBLIC_KEY.public_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PublicFormat.SubjectPublicKeyInfo,
)

# Build a JWK dict from the test public key (for mock JWKS response)
_TEST_PUBLIC_NUMBERS = _TEST_PUBLIC_KEY.public_numbers()


def _int_to_base64url(n: int, length: int) -> str:
    """Convert an integer to base64url-encoded string."""
    import base64
    return base64.urlsafe_b64encode(n.to_bytes(length, "big")).rstrip(b"=").decode()


_TEST_KID = "test-kid-001"
_TEST_JWKS_KEY = {
    "kty": "RSA",
    "kid": _TEST_KID,
    "use": "sig",
    "alg": "RS256",
    "n": _int_to_base64url(_TEST_PUBLIC_NUMBERS.n, 256),
    "e": _int_to_base64url(_TEST_PUBLIC_NUMBERS.e, 3),
}

_TEST_POOL_ID = "us-east-1_TestPool"
_TEST_REGION = "us-east-1"
_TEST_CLIENT_ID = "test-client-id"
_TEST_ISSUER = f"https://cognito-idp.{_TEST_REGION}.amazonaws.com/{_TEST_POOL_ID}"


def _make_cognito_token(
    sub: str = "cognito-sub-123",
    email: str = "test@example.com",
    name: str = "Test User",
    client_id: str = _TEST_CLIENT_ID,
    token_use: str = "access",
    exp: datetime | None = None,
    iss: str | None = None,
    kid: str = _TEST_KID,
    include_sub: bool = True,
) -> str:
    """Create a signed RS256 JWT mimicking Cognito access tokens."""
    if exp is None:
        exp = datetime.now(timezone.utc) + timedelta(hours=1)

    payload = {
        "token_use": token_use,
        "client_id": client_id,
        "exp": exp,
        "iss": iss or _TEST_ISSUER,
        "username": email,
    }
    if include_sub:
        payload["sub"] = sub
    if email:
        payload["email"] = email
    if name:
        payload["name"] = name

    return jwt.encode(
        payload,
        _TEST_PRIVATE_PEM,
        algorithm="RS256",
        headers={"kid": kid},
    )


def _cognito_patches():
    """Return a dict of patches needed to enable Cognito mode in tests."""
    return {
        "pool_id": patch.object(settings, "cognito_user_pool_id", _TEST_POOL_ID),
        "region": patch.object(settings, "cognito_region", _TEST_REGION),
        "clients": patch.object(settings, "cognito_app_client_ids", _TEST_CLIENT_ID),
    }


def _patch_jwks():
    """Patch _fetch_jwks to return test JWKS keys."""
    return patch("shared.auth._fetch_jwks", return_value=[_TEST_JWKS_KEY])


def _run(coro):
    """Synchronous helper to run a coroutine in tests without pytest-asyncio."""
    return asyncio.get_event_loop().run_until_complete(coro)


# ══════════════════════════════════════════════════════════════════════════════
# COGNITO TOKEN VALIDATION
# ══════════════════════════════════════════════════════════════════════════════


class TestValidateCognitoToken:
    """Tests for validate_cognito_token (RS256 Cognito JWT validation)."""

    def setup_method(self):
        """Reset JWKS cache before each test."""
        import shared.auth
        shared.auth._jwks_keys = None

    def test_valid_token(self):
        token = _make_cognito_token()
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            claims = validate_cognito_token(token)
        assert claims["sub"] == "cognito-sub-123"
        assert claims["email"] == "test@example.com"
        assert claims["token_use"] == "access"

    def test_expired_token_raises_401(self):
        token = _make_cognito_token(exp=datetime.now(timezone.utc) - timedelta(minutes=5))
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                validate_cognito_token(token)
        assert exc_info.value.status_code == 401

    def test_wrong_issuer_raises_401(self):
        token = _make_cognito_token(iss="https://wrong-issuer.example.com")
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                validate_cognito_token(token)
        assert exc_info.value.status_code == 401

    def test_wrong_client_id_raises_401(self):
        token = _make_cognito_token(client_id="wrong-client")
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                validate_cognito_token(token)
        assert exc_info.value.status_code == 401

    def test_unknown_kid_refreshes_jwks_then_401(self):
        token = _make_cognito_token(kid="unknown-kid")
        patches = _cognito_patches()
        mock_fetch = MagicMock(return_value=[_TEST_JWKS_KEY])
        with patches["pool_id"], patches["region"], patches["clients"], \
             patch("shared.auth._fetch_jwks", mock_fetch):
            with pytest.raises(HTTPException) as exc_info:
                validate_cognito_token(token)
        assert exc_info.value.status_code == 401
        # Should have been called twice: initial fetch + refresh attempt
        assert mock_fetch.call_count == 2

    def test_malformed_token_raises_401(self):
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                validate_cognito_token("not.a.real.token")
        assert exc_info.value.status_code == 401

    def test_missing_sub_raises_401(self):
        token = _make_cognito_token(include_sub=False)
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                validate_cognito_token(token)
        assert exc_info.value.status_code == 401

    def test_wrong_token_use_raises_401(self):
        token = _make_cognito_token(token_use="id")
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                validate_cognito_token(token)
        assert exc_info.value.status_code == 401

    def test_no_client_id_check_when_not_configured(self):
        """When cognito_app_client_ids is empty, any client_id is accepted."""
        token = _make_cognito_token(client_id="any-client")
        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], \
             patch.object(settings, "cognito_app_client_ids", ""), _patch_jwks():
            claims = validate_cognito_token(token)
        assert claims["sub"] == "cognito-sub-123"


# ══════════════════════════════════════════════════════════════════════════════
# AUTO-PROVISIONING
# ══════════════════════════════════════════════════════════════════════════════


class TestAutoProvisioning:
    """Tests for _get_or_create_user (user auto-provisioning)."""

    def setup_method(self):
        import shared.auth
        shared.auth._jwks_keys = None

    def test_new_user_creates_user_account_and_link(self):
        """First request from a new cognito_sub creates user + account + account_users."""
        from shared.auth import _get_or_create_user

        user_id = uuid4()
        account_id = uuid4()

        mock_cursor = MagicMock()
        # First SELECT returns None (new user)
        # Then three INSERTs: user, account, account_users
        mock_cursor.fetchone = MagicMock(side_effect=[
            None,           # SELECT existing user → not found
            (user_id,),     # INSERT user RETURNING user_id
            (account_id,),  # INSERT account RETURNING account_id
        ])
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)

        mock_conn = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        with patch("shared.auth.psycopg2.connect", return_value=mock_conn):
            user = _get_or_create_user("sub-new", "new@example.com", "New User")

        assert user.user_id == user_id
        assert user.account_id == account_id
        assert user.cognito_sub == "sub-new"
        assert user.email == "new@example.com"
        assert user.username == "New User"
        assert user.is_document_manager is False
        assert user.tutorial_completed is False

    def test_existing_user_returns_existing_and_updates_login(self):
        """Second request from same cognito_sub returns existing user."""
        from shared.auth import _get_or_create_user

        user_id = uuid4()
        account_id = uuid4()

        mock_cursor = MagicMock()
        mock_cursor.fetchone = MagicMock(return_value=(
            user_id, "existing@example.com", "Existing User", True, True, account_id,
        ))
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)

        mock_conn = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        with patch("shared.auth.psycopg2.connect", return_value=mock_conn):
            user = _get_or_create_user("sub-existing", "existing@example.com", None)

        assert user.user_id == user_id
        assert user.account_id == account_id
        assert user.is_document_manager is True
        assert user.tutorial_completed is True
        # last_login UPDATE should have been called
        assert mock_cursor.execute.call_count == 2  # SELECT + UPDATE


# ══════════════════════════════════════════════════════════════════════════════
# REQUIRE_AUTH
# ══════════════════════════════════════════════════════════════════════════════


class TestRequireAuth:
    """Tests for require_auth (Cognito RS256 JWT validation)."""

    def setup_method(self):
        import shared.auth
        shared.auth._jwks_keys = None

    def test_valid_cognito_token_returns_current_user(self):
        token = _make_cognito_token()
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        request = MagicMock()
        request.headers = {}

        user_id = uuid4()
        account_id = uuid4()
        mock_user = CurrentUser(
            user_id=user_id,
            account_id=account_id,
            cognito_sub="cognito-sub-123",
            email="test@example.com",
            username="Test User",
            is_document_manager=False,
            tutorial_completed=False,
        )

        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], \
             _patch_jwks(), \
             patch("shared.auth._get_or_create_user", return_value=mock_user):
            result = _run(require_auth(request=request, credentials=creds))

        assert result.user_id == user_id
        assert result.email == "test@example.com"

    def test_invalid_cognito_token_raises_401(self):
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="garbage")
        request = MagicMock()
        request.headers = {}

        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                _run(require_auth(request=request, credentials=creds))
        assert exc_info.value.status_code == 401

    def test_401_includes_www_authenticate_header(self):
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="garbage")
        request = MagicMock()
        request.headers = {}

        patches = _cognito_patches()
        with patches["pool_id"], patches["region"], patches["clients"], _patch_jwks():
            with pytest.raises(HTTPException) as exc_info:
                _run(require_auth(request=request, credentials=creds))
        assert "WWW-Authenticate" in exc_info.value.headers


# ══════════════════════════════════════════════════════════════════════════════
# DOCUMENT MANAGER GATING
# ══════════════════════════════════════════════════════════════════════════════


class TestRequireDocumentManager:
    """Tests for require_document_manager dependency."""

    def test_document_manager_passes(self):
        user = CurrentUser(
            user_id=uuid4(),
            account_id=uuid4(),
            cognito_sub="sub",
            email="manager@example.com",
            username="Doc Manager",
            is_document_manager=True,
            tutorial_completed=False,
        )
        result = _run(require_document_manager(user=user))
        assert result.is_document_manager is True

    def test_non_document_manager_raises_403(self):
        user = CurrentUser(
            user_id=uuid4(),
            account_id=uuid4(),
            cognito_sub="sub",
            email="user@example.com",
            username="Regular User",
            is_document_manager=False,
            tutorial_completed=False,
        )
        with pytest.raises(HTTPException) as exc_info:
            _run(require_document_manager(user=user))
        assert exc_info.value.status_code == 403


# ══════════════════════════════════════════════════════════════════════════════
# ACCOUNT RESOLUTION
# ══════════════════════════════════════════════════════════════════════════════


class TestAccountResolution:
    """Tests for X-Account-Id header validation."""

    def test_valid_account_id_header_accepted(self):
        from shared.auth import _resolve_account_id

        user_id = uuid4()
        account_id = uuid4()

        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = (1,)
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)

        mock_conn = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        with patch("shared.auth.psycopg2.connect", return_value=mock_conn):
            result = _resolve_account_id(user_id, str(account_id))
        assert result == account_id

    def test_invalid_account_membership_raises_403(self):
        from shared.auth import _resolve_account_id

        user_id = uuid4()
        account_id = uuid4()

        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = None  # not a member
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)

        mock_conn = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        with patch("shared.auth.psycopg2.connect", return_value=mock_conn):
            with pytest.raises(HTTPException) as exc_info:
                _resolve_account_id(user_id, str(account_id))
        assert exc_info.value.status_code == 403

    def test_invalid_uuid_header_raises_400(self):
        from shared.auth import _resolve_account_id

        with pytest.raises(HTTPException) as exc_info:
            _resolve_account_id(uuid4(), "not-a-uuid")
        assert exc_info.value.status_code == 400

    def test_missing_header_returns_none(self):
        from shared.auth import _resolve_account_id

        result = _resolve_account_id(uuid4(), None)
        assert result is None
