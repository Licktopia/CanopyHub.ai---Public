"""
Tests for the analytics API endpoints (GET /api/analytics/*).

All tests use FastAPI's TestClient with mocked AnalyticsStore and bypassed auth.
No database required.
"""

from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.auth import CurrentUser, require_auth, require_document_manager


def _fake_document_manager() -> CurrentUser:
    return CurrentUser(
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        account_id=UUID("00000000-0000-0000-0000-000000000002"),
        cognito_sub="fake-sub",
        email="admin@example.com",
        username="admin",
        is_document_manager=True,
        tutorial_completed=False,
    )


def _fake_non_manager() -> CurrentUser:
    return CurrentUser(
        user_id=UUID("00000000-0000-0000-0000-000000000003"),
        account_id=UUID("00000000-0000-0000-0000-000000000002"),
        cognito_sub="fake-sub-2",
        email="user@example.com",
        username="user",
        is_document_manager=False,
        tutorial_completed=False,
    )


@pytest.fixture
def mock_store():
    store = MagicMock()
    store.get_overview.return_value = {
        "total_queries": 42,
        "total_cost": 3.50,
        "avg_cost_per_query": 0.083,
        "avg_turns": 2.5,
        "avg_citation_rate": 0.45,
        "forced_synthesis_count": 3,
        "avg_chunks_retrieved": 8.2,
        "avg_chunks_cited": 3.7,
        "by_tier": {
            "focused": {"query_count": 30, "total_cost": 1.50},
            "analytical": {"query_count": 12, "total_cost": 2.00},
        },
    }
    store.get_retrieval_analytics.return_value = {
        "total_chunks": 350,
        "total_cited": 120,
        "citation_rate": 0.343,
        "vector_only": 100,
        "fts_only": 50,
        "both_sources": 200,
    }
    store.get_cost_trend.return_value = [
        {"period": "2026-03-21T00:00:00", "query_count": 10, "total_cost": 1.0, "avg_cost": 0.1},
        {"period": "2026-03-22T00:00:00", "query_count": 15, "total_cost": 1.5, "avg_cost": 0.1},
    ]
    store.get_cache_analytics.return_value = {
        "total_prompt_tokens": 100000,
        "total_cache_read": 60000,
        "total_cache_write": 10000,
        "cache_hit_rate": 0.6,
        "estimated_savings_usd": 0.043,
    }
    store.get_trace_detail.return_value = {
        "trace_id": "t-123",
        "quality_tier": "focused",
        "created_at": "2026-03-22T12:00:00",
        "retrieval_events": [],
    }
    return store


@pytest.fixture
def client(mock_store):
    from query.api.analytics_api import router

    app = FastAPI()
    app.state.analytics_store = mock_store
    app.include_router(router, prefix="/api")
    app.dependency_overrides[require_auth] = _fake_document_manager
    app.dependency_overrides[require_document_manager] = _fake_document_manager
    return TestClient(app)


class TestOverview:
    def test_returns_200(self, client, mock_store):
        response = client.get("/api/analytics/overview")
        assert response.status_code == 200
        data = response.json()
        assert data["total_queries"] == 42
        assert "by_tier" in data

    def test_filters_by_tier(self, client, mock_store):
        client.get("/api/analytics/overview?tier=focused&days=14")
        mock_store.get_overview.assert_called_once()
        call_kwargs = mock_store.get_overview.call_args[1]
        assert call_kwargs["tier"] == "focused"
        assert call_kwargs["days"] == 14


class TestRetrieval:
    def test_returns_200(self, client, mock_store):
        response = client.get("/api/analytics/retrieval")
        assert response.status_code == 200
        data = response.json()
        assert data["total_chunks"] == 350
        assert data["citation_rate"] == 0.343


class TestCostTrend:
    def test_returns_200(self, client, mock_store):
        response = client.get("/api/analytics/cost-trend")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2
        assert data[0]["query_count"] == 10

    def test_invalid_granularity_returns_422(self, client):
        response = client.get("/api/analytics/cost-trend?granularity=week")
        assert response.status_code == 422


class TestCache:
    def test_returns_200(self, client, mock_store):
        response = client.get("/api/analytics/cache")
        assert response.status_code == 200
        data = response.json()
        assert data["cache_hit_rate"] == 0.6


class TestTraceDetail:
    def test_returns_200(self, client, mock_store):
        response = client.get("/api/analytics/trace/t-123")
        assert response.status_code == 200
        data = response.json()
        assert data["trace_id"] == "t-123"
        assert "langfuse_url" in data

    def test_not_found_returns_404(self, client, mock_store):
        mock_store.get_trace_detail.return_value = None
        response = client.get("/api/analytics/trace/nonexistent")
        assert response.status_code == 404


class TestAuthGating:
    def test_non_manager_gets_403(self, mock_store):
        """Analytics endpoints require document_manager role."""
        from query.api.analytics_api import router

        app = FastAPI()
        app.state.analytics_store = mock_store
        app.include_router(router, prefix="/api")
        # Override auth to return a non-manager user
        app.dependency_overrides[require_auth] = _fake_non_manager
        # Don't override require_document_manager — let it check is_document_manager
        client = TestClient(app)

        response = client.get("/api/analytics/overview")
        assert response.status_code == 403

    def test_no_store_returns_503(self):
        """When Langfuse is disabled, analytics endpoints return 503."""
        from query.api.analytics_api import router

        app = FastAPI()
        # Don't set app.state.analytics_store
        app.include_router(router, prefix="/api")
        app.dependency_overrides[require_auth] = _fake_document_manager
        app.dependency_overrides[require_document_manager] = _fake_document_manager
        client = TestClient(app)

        response = client.get("/api/analytics/overview")
        assert response.status_code == 503


class TestQueryTraceSummary:
    """Test the QueryTraceSummary dataclass."""

    def test_dataclass_construction(self):
        from shared.db.analytics import QueryTraceSummary

        summary = QueryTraceSummary(
            trace_id="t-1",
            quality_tier="focused",
            program="regional_haze",
            environment="development",
            user_id="u-1",
            account_id="a-1",
            bundle_id="b-1",
            document_id=None,
            query_preview="What is BART?",
            turns_used=2,
            max_turns=4,
            forced_synthesis=False,
            nudge_injected=True,
            total_cost_usd=0.05,
            prompt_tokens=5000,
            completion_tokens=1000,
            cache_read_tokens=3000,
            cache_write_tokens=500,
            chunks_retrieved=10,
            chunks_cited=4,
            citation_rate=0.4,
            synthesis_model="anthropic/claude-haiku-4-5",
            synthesis_condensed=True,
            answer_length=2000,
            answer_preview="BART stands for Best Available Retrofit Technology...",
        )
        assert summary.trace_id == "t-1"
        assert summary.citation_rate == 0.4
        assert summary.nudge_injected is True


class TestTraceObservations:
    """Tests for GET /api/analytics/trace/{id}/observations."""

    def test_returns_empty_when_langfuse_disabled(self, client):
        """Returns empty observations with langfuse_disabled flag."""
        from unittest.mock import patch
        with patch("query.api.analytics_api.settings") as mock_settings:
            mock_settings.langfuse_enabled = False
            response = client.get("/api/analytics/trace/t-123/observations")
            assert response.status_code == 200
            data = response.json()
            assert data["observations"] == []
            assert data["langfuse_disabled"] is True

    def test_returns_observations_on_success(self, client):
        """Returns observation tree when Langfuse API succeeds."""
        from unittest.mock import AsyncMock, patch

        mock_tree = {
            "observations": [
                {
                    "id": "span-1",
                    "parent_id": None,
                    "type": "SPAN",
                    "name": "agent_query",
                    "duration_ms": 5000,
                    "children": [],
                },
            ],
        }

        with patch("query.api.analytics_api.settings") as mock_settings, \
             patch("shared.observability.fetch_langfuse_trace", new_callable=AsyncMock, return_value=mock_tree):
            mock_settings.langfuse_enabled = True
            response = client.get("/api/analytics/trace/t-123/observations")
            assert response.status_code == 200
            data = response.json()
            assert len(data["observations"]) == 1
            assert data["observations"][0]["name"] == "agent_query"

    def test_returns_error_when_langfuse_unavailable(self, client):
        """Returns error message when Langfuse API returns None."""
        from unittest.mock import AsyncMock, patch

        with patch("query.api.analytics_api.settings") as mock_settings, \
             patch("shared.observability.fetch_langfuse_trace", new_callable=AsyncMock, return_value=None):
            mock_settings.langfuse_enabled = True
            response = client.get("/api/analytics/trace/t-123/observations")
            assert response.status_code == 200
            data = response.json()
            assert data["observations"] == []
            assert "error" in data
