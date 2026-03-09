"""
Tests for query/auth.py

Tests cover:
  - create_access_token: valid JWT, correct sub claim, exp claim present,
    wrong key rejected, expiry reflects settings.access_token_expire_minutes
  - verify_password: correct, incorrect, empty, case-sensitive comparisons
  - require_auth: accepts valid tokens, rejects invalid signature, expired,
    missing sub claim, and malformed tokens
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from jose import jwt

from shared.auth import create_access_token, require_auth, verify_password
from shared.config import settings


# ── create_access_token ────────────────────────────────────────────────────────


def test_create_access_token_returns_string():
    token = create_access_token()
    assert isinstance(token, str)
    assert len(token) > 0


def test_create_access_token_is_decodable():
    token = create_access_token()
    payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    assert payload["sub"] == "lawyer"


def test_create_access_token_has_exp_claim():
    token = create_access_token()
    payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    assert "exp" in payload


def test_create_access_token_wrong_key_rejected():
    """A token signed with the real key must not be decodable with a different key."""
    from jose import JWTError

    token = create_access_token()
    with pytest.raises(JWTError):
        jwt.decode(token, "totally-wrong-secret", algorithms=["HS256"])


def test_create_access_token_respects_expire_minutes():
    """Token expiry should be approximately access_token_expire_minutes from now."""
    expire_minutes = 30
    with patch.object(settings, "access_token_expire_minutes", expire_minutes):
        token = create_access_token()

    payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    exp = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
    now = datetime.now(timezone.utc)
    delta_minutes = (exp - now).total_seconds() / 60

    # Within 1-minute tolerance to account for test execution time
    assert expire_minutes - 1 < delta_minutes < expire_minutes + 1


def test_create_access_token_default_expiry_is_future():
    """Default expiry (1440 min = 24 h) should be far in the future."""
    token = create_access_token()
    payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    exp = datetime.fromtimestamp(payload["exp"], tz=timezone.utc)
    assert exp > datetime.now(timezone.utc)


def test_create_access_token_is_hs256():
    """Token header algorithm must be HS256."""
    token = create_access_token()
    # jwt.get_unverified_header decodes the header without verifying the signature
    header = jwt.get_unverified_header(token)
    assert header["alg"] == "HS256"


# ── verify_password ────────────────────────────────────────────────────────────


def test_verify_password_correct():
    with patch.object(settings, "app_password", "secret123"):
        assert verify_password("secret123") is True


def test_verify_password_incorrect():
    with patch.object(settings, "app_password", "secret123"):
        assert verify_password("wrong-password") is False


def test_verify_password_empty_input():
    with patch.object(settings, "app_password", "secret123"):
        assert verify_password("") is False


def test_verify_password_case_sensitive():
    with patch.object(settings, "app_password", "Secret123"):
        assert verify_password("secret123") is False


def test_verify_password_empty_app_password():
    """When APP_PASSWORD is empty, only an empty string matches."""
    with patch.object(settings, "app_password", ""):
        assert verify_password("") is True
        assert verify_password("anything") is False


# ── require_auth ───────────────────────────────────────────────────────────────


def _run(coro):
    """Synchronous helper to run a coroutine in tests without pytest-asyncio."""
    return asyncio.get_event_loop().run_until_complete(coro)


def test_require_auth_valid_token_returns_sub():
    token = create_access_token()
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    result = _run(require_auth(credentials=creds))
    assert result == "lawyer"


def test_require_auth_invalid_signature_raises_401():
    """Token signed with wrong key must be rejected."""
    bad_token = jwt.encode(
        {"sub": "lawyer", "exp": 9_999_999_999},
        "wrong-key",
        algorithm="HS256",
    )
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=bad_token)
    with pytest.raises(HTTPException) as exc_info:
        _run(require_auth(credentials=creds))
    assert exc_info.value.status_code == 401


def test_require_auth_expired_token_raises_401():
    expired_exp = datetime.now(timezone.utc) - timedelta(minutes=5)
    expired_token = jwt.encode(
        {"sub": "lawyer", "exp": expired_exp},
        settings.secret_key,
        algorithm="HS256",
    )
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=expired_token)
    with pytest.raises(HTTPException) as exc_info:
        _run(require_auth(credentials=creds))
    assert exc_info.value.status_code == 401


def test_require_auth_missing_sub_claim_raises_401():
    """A token with no 'sub' claim must be rejected even if the signature is valid."""
    token = jwt.encode(
        {"exp": 9_999_999_999},
        settings.secret_key,
        algorithm="HS256",
    )
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    with pytest.raises(HTTPException) as exc_info:
        _run(require_auth(credentials=creds))
    assert exc_info.value.status_code == 401


def test_require_auth_malformed_token_raises_401():
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="not.a.real.token")
    with pytest.raises(HTTPException) as exc_info:
        _run(require_auth(credentials=creds))
    assert exc_info.value.status_code == 401


def test_require_auth_401_includes_www_authenticate_header():
    """RFC 6750: 401 responses must include a WWW-Authenticate header."""
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="garbage")
    with pytest.raises(HTTPException) as exc_info:
        _run(require_auth(credentials=creds))
    assert "WWW-Authenticate" in exc_info.value.headers
