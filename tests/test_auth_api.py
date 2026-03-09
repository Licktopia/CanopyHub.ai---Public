"""
Tests for query/api/auth_api.py

Tests cover:
  - POST /auth/login with correct password → 200, returns access_token + token_type
  - POST /auth/login with wrong password → 401
  - The returned token is a valid, decodable JWT
  - token_type is always "bearer"
"""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from query.api.auth_api import router
from shared.auth import verify_password
from shared.config import settings


# ── Fixture ────────────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    """TestClient with just the auth router — no lifespan, no other dependencies."""
    test_app = FastAPI()
    test_app.include_router(router, prefix="/api")
    return TestClient(test_app)


# ── POST /api/auth/login ───────────────────────────────────────────────────────


def test_login_correct_password_returns_200(client):
    with patch.object(settings, "app_password", "hunter2"):
        response = client.post("/api/auth/login", json={"password": "hunter2"})
    assert response.status_code == 200


def test_login_correct_password_returns_access_token(client):
    with patch.object(settings, "app_password", "hunter2"):
        response = client.post("/api/auth/login", json={"password": "hunter2"})
    body = response.json()
    assert "access_token" in body
    assert isinstance(body["access_token"], str)
    assert len(body["access_token"]) > 0


def test_login_correct_password_token_type_is_bearer(client):
    with patch.object(settings, "app_password", "hunter2"):
        response = client.post("/api/auth/login", json={"password": "hunter2"})
    assert response.json()["token_type"] == "bearer"


def test_login_correct_password_token_is_valid_jwt(client):
    """The returned token must be a decodable HS256 JWT with sub='lawyer'."""
    from jose import jwt as jose_jwt

    with patch.object(settings, "app_password", "hunter2"):
        response = client.post("/api/auth/login", json={"password": "hunter2"})
    token = response.json()["access_token"]
    payload = jose_jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    assert payload["sub"] == "lawyer"


def test_login_wrong_password_returns_401(client):
    with patch.object(settings, "app_password", "hunter2"):
        response = client.post("/api/auth/login", json={"password": "wrong"})
    assert response.status_code == 401


def test_login_wrong_password_detail_message(client):
    with patch.object(settings, "app_password", "hunter2"):
        response = client.post("/api/auth/login", json={"password": "wrong"})
    assert "Incorrect password" in response.json()["detail"]


def test_login_empty_password_returns_401_when_password_set(client):
    with patch.object(settings, "app_password", "hunter2"):
        response = client.post("/api/auth/login", json={"password": ""})
    assert response.status_code == 401


def test_login_missing_password_field_returns_422(client):
    """Missing required field should produce a validation error."""
    response = client.post("/api/auth/login", json={})
    assert response.status_code == 422


def test_login_non_json_body_returns_422(client):
    response = client.post("/api/auth/login", content=b"not json", headers={"Content-Type": "application/json"})
    assert response.status_code == 422
