"""
Tests for the agent API route handler (POST /api/agent).

All tests use FastAPI's TestClient with mocked services and bypassed JWT auth.
The real app lifespan (DB, embedder) is NOT used — services are injected directly
so tests run without any database, GPU, or Redis.
"""

import json
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.auth import CurrentUser, require_document_manager


def _fake_document_manager() -> CurrentUser:
    """Return a fake CurrentUser for tests that need auth bypass."""
    return CurrentUser(
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        account_id=UUID("00000000-0000-0000-0000-000000000002"),
        cognito_sub="fake-sub",
        email="test@example.com",
        username="testuser",
        is_document_manager=True,
        tutorial_completed=False,
    )

from shared.models.schemas import (
    AgentResponse,
    ChunkType,
    SourceChunk,
)


def _make_source_chunk(chunk_id: str = "c-1") -> SourceChunk:
    return SourceChunk(
        chunk_id=chunk_id,
        document_id="doc-abc",
        document_name="Hawaii SIP",
        page_numbers=[10],
        doc_page_numbers=["3"],
        section_title="Chapter 2",
        text="BART analysis text.",
        chunk_type=ChunkType.TEXT,
    )


# ═══════════════════════════════════════════════════════════════════════════════
# agent_api
# ═══════════════════════════════════════════════════════════════════════════════


class TestAgentApi:
    """Tests for POST /api/agent."""

    @pytest.fixture
    def mock_service(self):
        return MagicMock()

    @pytest.fixture
    def client(self, mock_service):
        from shared.auth import require_auth
        from query.api.agent_api import router, _get_agent_service

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[_get_agent_service] = lambda: mock_service
        app.dependency_overrides[require_auth] = _fake_document_manager
        return TestClient(app)

    def _make_agent_response(self) -> AgentResponse:
        return AgentResponse(
            answer="BART for AES Hawaii requires SCR.",
            sources=[_make_source_chunk()],
            tool_calls=[],
            model="anthropic/claude-sonnet-4-6",
            query="What is BART for AES Hawaii?",
            document_id=None,
            turns_used=2,
        )

    def test_agent_happy_path_returns_200(self, client, mock_service):
        mock_service.query.return_value = self._make_agent_response()
        response = client.post("/api/agent", json={"query": "What is BART for AES Hawaii?"})
        assert response.status_code == 200

    def test_agent_returns_answer_and_sources(self, client, mock_service):
        mock_service.query.return_value = self._make_agent_response()
        response = client.post("/api/agent", json={"query": "q"})
        body = response.json()
        assert "answer" in body
        assert "sources" in body

    def test_agent_value_error_returns_422(self, client, mock_service):
        mock_service.query.side_effect = ValueError("bad param")
        response = client.post("/api/agent", json={"query": "q"})
        assert response.status_code == 422

    def test_agent_unexpected_exception_returns_500(self, client, mock_service):
        mock_service.query.side_effect = RuntimeError("LLM failure")
        response = client.post("/api/agent", json={"query": "q"})
        assert response.status_code == 500

    def test_agent_stream_returns_event_stream(self, client, mock_service):
        def _gen():
            yield 'data: {"type": "done"}\n\n'

        mock_service.stream_query.return_value = _gen()
        response = client.post("/api/agent?stream=true", json={"query": "q"})
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]

    def test_agent_stream_no_cache_control(self, client, mock_service):
        def _gen():
            yield 'data: {"type": "done"}\n\n'

        mock_service.stream_query.return_value = _gen()
        response = client.post("/api/agent?stream=true", json={"query": "q"})
        assert response.headers.get("cache-control") == "no-cache"

    def test_agent_missing_query_returns_422(self, client, mock_service):
        response = client.post("/api/agent", json={})
        assert response.status_code == 422


# ── /api/config endpoint ───────────────────────────────────────────────────────


class TestConfigEndpoint:
    """Tests for GET /api/config."""

    @pytest.fixture
    def client(self):
        from query.main import app
        return TestClient(app)

    def test_config_returns_200(self, client):
        response = client.get("/api/config")
        assert response.status_code == 200

    def test_config_includes_show_cost_in_ui(self, client):
        response = client.get("/api/config")
        body = response.json()
        assert "show_cost_in_ui" in body
        assert isinstance(body["show_cost_in_ui"], bool)

    def test_config_includes_standard_fields(self, client):
        response = client.get("/api/config")
        body = response.json()
        assert "enable_feedback" in body
        assert "voice_input_enabled" in body
        assert "version" in body
