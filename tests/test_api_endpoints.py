"""
Tests for FastAPI API route handlers.

All tests use FastAPI's TestClient with mocked services and bypassed JWT auth.
The real app lifespan (DB, embedder, BM25 rebuild) is NOT used — services are
injected directly so tests run without any database, GPU, or Redis.

Tests cover:
  - queries_api:   POST /api/query → 200, ValueError → 422, Exception → 500, stream
  - agent_api:     POST /api/agent → 200, ValueError → 422, Exception → 500, stream
  - documents_api: GET /api/documents, DELETE (404/403/204), PATCH (404/200),
                   PUT/DELETE bundle (404/409/200), upload validation,
                   _celery_result_to_response state mapping
  - bundles_api:   POST 201, GET 200, PATCH (404/200), DELETE (404/403/204)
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
    AssignDocumentRequest,
    BundleRecord,
    BundleRole,
    ChunkType,
    CreateBundleRequest,
    DocumentRecord,
    DocumentType,
    IngestionJobStatus,
    QueryRequest,
    QueryResponse,
    SourceChunk,
    UpdateDocumentRequest,
)


# ── Shared fixtures ────────────────────────────────────────────────────────────


def _make_doc_record(
    document_id: str = "doc-abc",
    filename: str = "hawaii_sip.pdf",
    document_name: str = "Hawaii SIP",
    bundle_id: str | None = None,
    bundle_role: str | None = None,
    page_count: int = 250,
    chunk_count: int = 400,
) -> DocumentRecord:
    return DocumentRecord(
        document_id=document_id,
        filename=filename,
        document_name=document_name,
        document_type=DocumentType.REGIONAL_HAZE_SIP,
        page_count=page_count,
        chunk_count=chunk_count,
        bundle_id=bundle_id,
        bundle_role=bundle_role,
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


def _make_bundle_record(bundle_id: str = "bundle-123", title: str = "Hawaii SIP Bundle") -> BundleRecord:
    return BundleRecord(
        bundle_id=bundle_id,
        title=title,
        created_at=datetime.now(timezone.utc).isoformat(),
        documents=[],
        program="regional_haze",
    )


# ═══════════════════════════════════════════════════════════════════════════════
# queries_api
# ═══════════════════════════════════════════════════════════════════════════════


class TestQueriesApi:
    """Tests for POST /api/query."""

    @pytest.fixture
    def mock_service(self):
        return MagicMock()

    @pytest.fixture
    def client(self, mock_service):
        from query.api.queries_api import router, _get_query_service

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[_get_query_service] = lambda: mock_service
        return TestClient(app)

    def _make_query_response(self) -> QueryResponse:
        return QueryResponse(
            answer="The document states X on page 5.",
            sources=[_make_source_chunk()],
            model="anthropic/claude-sonnet-4-6",
            query="What is BART?",
            document_id=None,
        )

    def test_query_happy_path_returns_200(self, client, mock_service):
        mock_service.query.return_value = self._make_query_response()
        response = client.post("/api/query", json={"query": "What is BART?"})
        assert response.status_code == 200

    def test_query_returns_answer_and_sources(self, client, mock_service):
        mock_service.query.return_value = self._make_query_response()
        response = client.post("/api/query", json={"query": "What is BART?"})
        body = response.json()
        assert "answer" in body
        assert "sources" in body
        assert len(body["sources"]) == 1

    def test_query_value_error_returns_422(self, client, mock_service):
        mock_service.query.side_effect = ValueError("Invalid template_key 'bad'")
        response = client.post("/api/query", json={"query": "q"})
        assert response.status_code == 422
        assert "Invalid template_key" in response.json()["detail"]

    def test_query_unexpected_exception_returns_500(self, client, mock_service):
        mock_service.query.side_effect = RuntimeError("DB connection failed")
        response = client.post("/api/query", json={"query": "q"})
        assert response.status_code == 500

    def test_query_stream_returns_event_stream(self, client, mock_service):
        def _gen():
            yield 'data: {"type": "token", "content": "Hello"}\n\n'
            yield 'data: {"type": "done"}\n\n'

        mock_service.stream_query.return_value = _gen()
        response = client.post("/api/query?stream=true", json={"query": "q"})
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]

    def test_query_stream_no_cache_control(self, client, mock_service):
        def _gen():
            yield 'data: {"type": "done"}\n\n'

        mock_service.stream_query.return_value = _gen()
        response = client.post("/api/query?stream=true", json={"query": "q"})
        assert response.headers.get("cache-control") == "no-cache"

    def test_query_missing_query_field_returns_422(self, client, mock_service):
        response = client.post("/api/query", json={})
        assert response.status_code == 422

    def test_query_passes_body_to_service(self, client, mock_service):
        mock_service.query.return_value = self._make_query_response()
        body = {"query": "What is BART?", "document_id": "doc-abc"}
        client.post("/api/query", json=body)
        call_args = mock_service.query.call_args
        req: QueryRequest = call_args.args[0]
        assert req.query == "What is BART?"
        assert req.document_id == "doc-abc"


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
        from query.api.agent_api import router, _get_agent_service

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[_get_agent_service] = lambda: mock_service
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


# ═══════════════════════════════════════════════════════════════════════════════
# documents_api — _celery_result_to_response (pure function unit tests)
# ═══════════════════════════════════════════════════════════════════════════════


class TestCeleryResultToResponse:
    """Unit tests for the _celery_result_to_response helper (no HTTP needed)."""

    def _run(self, state: str, info=None, result=None) -> dict:
        from ingestion.api.documents_api import _celery_result_to_response

        async_result = MagicMock()
        async_result.state = state
        async_result.info = info or {}
        async_result.result = result or {}

        meta = {"document_id": "doc-abc", "filename": "hawaii.pdf", "started_at": 0}
        resp = _celery_result_to_response("job-123", async_result, meta)
        return resp

    def test_pending_state_maps_to_queued(self):
        resp = self._run("PENDING")
        assert resp.status == IngestionJobStatus.QUEUED
        assert resp.job_id == "job-123"

    def test_started_state_maps_to_parsing(self):
        resp = self._run("STARTED")
        assert resp.status == IngestionJobStatus.PARSING

    def test_progress_state_uses_info_dict(self):
        info = {
            "status": IngestionJobStatus.EMBEDDING,
            "stage_label": "Embedding chunks",
            "progress": 50,
            "total": 100,
        }
        resp = self._run("PROGRESS", info=info)
        assert resp.status == IngestionJobStatus.EMBEDDING
        assert resp.stage_label == "Embedding chunks"
        assert resp.progress == 50
        assert resp.total == 100

    def test_success_state_maps_to_complete(self):
        resp = self._run("SUCCESS", result={"document_id": "doc-xyz"})
        assert resp.status == IngestionJobStatus.COMPLETE
        assert resp.document_id == "doc-xyz"

    def test_failure_state_maps_to_error(self):
        resp = self._run("FAILURE", info="Connection refused")
        assert resp.status == IngestionJobStatus.ERROR
        assert resp.error is not None

    def test_unknown_state_maps_to_error(self):
        resp = self._run("REVOKED")
        assert resp.status == IngestionJobStatus.ERROR

    def test_meta_none_does_not_crash(self):
        from ingestion.api.documents_api import _celery_result_to_response

        async_result = MagicMock()
        async_result.state = "PENDING"
        async_result.info = {}
        async_result.result = {}

        resp = _celery_result_to_response("job-123", async_result, meta=None)
        assert resp.status == IngestionJobStatus.QUEUED
        assert resp.document_id == ""
        assert resp.filename == ""


# ═══════════════════════════════════════════════════════════════════════════════
# documents_api — HTTP endpoints
# ═══════════════════════════════════════════════════════════════════════════════


class TestDocumentsApi:
    """Tests for /api/documents endpoints."""

    @pytest.fixture
    def mock_service(self):
        return MagicMock()

    @pytest.fixture
    def client(self, mock_service):
        from ingestion.api.documents_api import router, _get_service

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[_get_service] = lambda: mock_service
        app.dependency_overrides[require_document_manager] = _fake_document_manager
        return TestClient(app)

    # ── GET /api/documents ─────────────────────────────────────────────────────

    def test_list_documents_returns_200(self, client, mock_service):
        mock_service.list_documents.return_value = []
        response = client.get("/api/documents")
        assert response.status_code == 200

    def test_list_documents_returns_list(self, client, mock_service):
        mock_service.list_documents.return_value = [_make_doc_record()]
        response = client.get("/api/documents")
        assert isinstance(response.json(), list)
        assert len(response.json()) == 1

    def test_list_documents_empty(self, client, mock_service):
        mock_service.list_documents.return_value = []
        response = client.get("/api/documents")
        assert response.json() == []

    # ── DELETE /api/documents/{id} ─────────────────────────────────────────────

    def test_delete_document_not_found_returns_404(self, client, mock_service):
        mock_service.list_documents.return_value = []
        response = client.delete("/api/documents/no-such-doc")
        assert response.status_code == 404

    def test_delete_document_protected_bundle_returns_403(self, client, mock_service):
        from shared.config import settings

        doc = _make_doc_record(document_id="doc-1", bundle_id="protected-bundle-id")
        mock_service.list_documents.return_value = [doc]
        # Patch the raw string; protected_bundle_id_list (property) returns ["protected-bundle-id"]
        with patch.object(settings, "protected_bundle_ids", "protected-bundle-id"):
            response = client.delete("/api/documents/doc-1")
        assert response.status_code == 403

    def test_delete_document_success_returns_204(self, client, mock_service):
        mock_service.list_documents.return_value = [_make_doc_record("doc-1")]
        response = client.delete("/api/documents/doc-1")
        assert response.status_code == 204
        mock_service.delete_document.assert_called_once_with("doc-1")

    # ── PATCH /api/documents/{id} ──────────────────────────────────────────────

    def test_update_document_not_found_returns_404(self, client, mock_service):
        mock_service.list_documents.return_value = []
        response = client.patch("/api/documents/no-such-doc", json={"document_name": "New Name"})
        assert response.status_code == 404

    def test_update_document_success_returns_200(self, client, mock_service):
        mock_service.list_documents.return_value = [_make_doc_record("doc-1")]
        mock_service.update_document_name.return_value = _make_doc_record("doc-1")
        response = client.patch("/api/documents/doc-1", json={"document_name": "New Name"})
        assert response.status_code == 200
        assert response.json()["document_id"] == "doc-1"

    # ── PATCH /api/documents/{id}/quality ─────────────────────────────────────

    def test_update_quality_notes_not_found_returns_404(self, client, mock_service):
        mock_service.list_documents.return_value = []
        body = {"signals": {"no_toc": {"dismissed": True, "note": "expected"}}}
        response = client.patch("/api/documents/no-such-doc/quality", json=body)
        assert response.status_code == 404

    def test_update_quality_notes_success_returns_200(self, client, mock_service):
        doc = _make_doc_record("doc-1")
        mock_service.list_documents.return_value = [doc]
        mock_service.update_quality_notes.return_value = None
        body = {"signals": {"no_toc": {"dismissed": True, "note": "intentional"}}}
        response = client.patch("/api/documents/doc-1/quality", json=body)
        assert response.status_code == 200
        assert response.json()["document_id"] == "doc-1"
        mock_service.update_quality_notes.assert_called_once_with(
            "doc-1",
            {"no_toc": {"dismissed": True, "note": "intentional"}},
        )

    # ── PUT /api/documents/{id}/bundle ─────────────────────────────────────────

    def test_assign_to_bundle_not_found_returns_404(self, client, mock_service):
        mock_service.list_documents.return_value = []
        body = {"bundle_id": "bundle-1", "bundle_role": "appendix"}
        response = client.put("/api/documents/no-such-doc/bundle", json=body)
        assert response.status_code == 404

    def test_assign_to_bundle_conflict_returns_409(self, client, mock_service):
        mock_service.list_documents.return_value = [_make_doc_record("doc-1")]
        mock_service.assign_document_to_bundle.side_effect = ValueError("Bundle already has master")
        body = {"bundle_id": "bundle-1", "bundle_role": "master"}
        response = client.put("/api/documents/doc-1/bundle", json=body)
        assert response.status_code == 409

    def test_assign_to_bundle_success_returns_200(self, client, mock_service):
        mock_service.list_documents.return_value = [_make_doc_record("doc-1")]
        updated = _make_doc_record("doc-1", bundle_id="bundle-1", bundle_role="appendix")
        mock_service.assign_document_to_bundle.return_value = updated
        body = {"bundle_id": "bundle-1", "bundle_role": "appendix"}
        response = client.put("/api/documents/doc-1/bundle", json=body)
        assert response.status_code == 200

    # ── DELETE /api/documents/{id}/bundle ─────────────────────────────────────

    def test_remove_from_bundle_not_found_returns_404(self, client, mock_service):
        mock_service.list_documents.return_value = []
        response = client.delete("/api/documents/no-such-doc/bundle")
        assert response.status_code == 404

    def test_remove_from_bundle_success_returns_200(self, client, mock_service):
        mock_service.list_documents.return_value = [_make_doc_record("doc-1", bundle_id="b-1")]
        mock_service.remove_document_from_bundle.return_value = _make_doc_record("doc-1")
        response = client.delete("/api/documents/doc-1/bundle")
        assert response.status_code == 200

    # ── POST /api/documents/upload — validation only ───────────────────────────

    def test_upload_non_pdf_returns_422(self, client, mock_service):
        """Non-PDF uploads must be rejected before any Celery/Redis interaction."""
        files = {"file": ("report.docx", b"fake content", "application/octet-stream")}
        response = client.post("/api/documents/upload", files=files)
        assert response.status_code == 422
        assert "PDF" in response.json()["detail"]

    def test_upload_bundle_id_without_bundle_role_returns_422(self, client, mock_service):
        """bundle_role is required when bundle_id is provided."""
        files = {"file": ("report.pdf", b"%PDF-1.4", "application/pdf")}
        data = {"bundle_id": "bundle-123"}
        with patch("ingestion.api.documents_api.ingest_document_task") as _:
            response = client.post("/api/documents/upload", files=files, data=data)
        assert response.status_code == 422
        assert "bundle_role" in response.json()["detail"]

    def test_upload_success_returns_202(self, client, mock_service, tmp_path):
        """Happy path: valid PDF → 202 accepted with job_id."""
        with (
            patch("ingestion.api.documents_api.ingest_document_task") as mock_task,
            patch("ingestion.api.documents_api._store_job_meta"),
            patch("ingestion.api.documents_api.settings") as mock_settings,
        ):
            mock_settings.upload_dir = str(tmp_path)
            mock_task.delay.return_value = MagicMock(id="job-abc-123")
            files = {"file": ("document.pdf", b"%PDF-1.4", "application/pdf")}
            response = client.post("/api/documents/upload", files=files)

        assert response.status_code == 202
        body = response.json()
        assert "job_id" in body
        assert body["filename"] == "document.pdf"


# ═══════════════════════════════════════════════════════════════════════════════
# bundles_api
# ═══════════════════════════════════════════════════════════════════════════════


class TestBundlesApi:
    """Tests for /api/bundles endpoints."""

    @pytest.fixture
    def mock_service(self):
        return MagicMock()

    @pytest.fixture
    def client(self, mock_service):
        from ingestion.api.bundles_api import router, _get_service

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[_get_service] = lambda: mock_service
        app.dependency_overrides[require_document_manager] = _fake_document_manager
        return TestClient(app)

    # ── POST /api/bundles ──────────────────────────────────────────────────────

    def test_create_bundle_returns_201(self, client, mock_service):
        mock_service.create_bundle.return_value = _make_bundle_record()
        response = client.post("/api/bundles", json={"title": "Hawaii SIP Bundle", "program": "regional_haze"})
        assert response.status_code == 201

    def test_create_bundle_returns_bundle_record(self, client, mock_service):
        mock_service.create_bundle.return_value = _make_bundle_record(title="Hawaii SIP")
        response = client.post("/api/bundles", json={"title": "Hawaii SIP", "program": "regional_haze"})
        body = response.json()
        assert "bundle_id" in body
        assert body["title"] == "Hawaii SIP"

    def test_create_bundle_calls_service_with_title(self, client, mock_service):
        mock_service.create_bundle.return_value = _make_bundle_record()
        client.post("/api/bundles", json={"title": "My Bundle", "program": "regional_haze"})
        mock_service.create_bundle.assert_called_once_with(title="My Bundle", program="regional_haze")

    def test_create_bundle_missing_title_returns_422(self, client, mock_service):
        response = client.post("/api/bundles", json={})
        assert response.status_code == 422

    # ── GET /api/bundles ───────────────────────────────────────────────────────

    def test_list_bundles_returns_200(self, client, mock_service):
        mock_service.list_bundles.return_value = []
        response = client.get("/api/bundles")
        assert response.status_code == 200

    def test_list_bundles_returns_list(self, client, mock_service):
        mock_service.list_bundles.return_value = [
            _make_bundle_record("b-1", "Bundle 1"),
            _make_bundle_record("b-2", "Bundle 2"),
        ]
        response = client.get("/api/bundles")
        body = response.json()
        assert len(body) == 2
        assert body[0]["bundle_id"] == "b-1"

    # ── PATCH /api/bundles/{id} ────────────────────────────────────────────────

    def test_update_bundle_not_found_returns_404(self, client, mock_service):
        mock_service.list_bundles.return_value = []
        response = client.patch("/api/bundles/no-such-bundle", json={"title": "New Title"})
        assert response.status_code == 404

    def test_update_bundle_success_returns_200(self, client, mock_service):
        mock_service.list_bundles.return_value = [_make_bundle_record("b-1")]
        mock_service.update_bundle.return_value = _make_bundle_record("b-1", "New Title")
        response = client.patch("/api/bundles/b-1", json={"title": "New Title"})
        assert response.status_code == 200
        assert response.json()["title"] == "New Title"

    def test_update_bundle_calls_service_with_correct_args(self, client, mock_service):
        mock_service.list_bundles.return_value = [_make_bundle_record("b-1")]
        mock_service.update_bundle.return_value = _make_bundle_record("b-1", "Renamed")
        client.patch("/api/bundles/b-1", json={"title": "Renamed"})
        mock_service.update_bundle.assert_called_once_with(bundle_id="b-1", title="Renamed", program=None)

    # ── DELETE /api/bundles/{id} ───────────────────────────────────────────────

    def test_delete_bundle_not_found_returns_404(self, client, mock_service):
        mock_service.list_bundles.return_value = []
        response = client.delete("/api/bundles/no-such-bundle")
        assert response.status_code == 404

    def test_delete_bundle_protected_returns_403(self, client, mock_service):
        from shared.config import settings

        mock_service.list_bundles.return_value = [_make_bundle_record("protected-id")]
        with patch("ingestion.api.bundles_api.settings") as mock_settings:
            mock_settings.protected_bundle_id_list = ["protected-id"]
            response = client.delete("/api/bundles/protected-id")
        assert response.status_code == 403

    def test_delete_bundle_success_returns_204(self, client, mock_service):
        mock_service.list_bundles.return_value = [_make_bundle_record("b-1")]
        with patch("ingestion.api.bundles_api.settings") as mock_settings:
            mock_settings.protected_bundle_id_list = []
            response = client.delete("/api/bundles/b-1")
        assert response.status_code == 204
        mock_service.delete_bundle.assert_called_once_with(bundle_id="b-1", delete_documents=False)

    def test_delete_bundle_with_delete_documents_flag(self, client, mock_service):
        mock_service.list_bundles.return_value = [_make_bundle_record("b-1")]
        with patch("ingestion.api.bundles_api.settings") as mock_settings:
            mock_settings.protected_bundle_id_list = []
            client.delete("/api/bundles/b-1?delete_documents=true")
        mock_service.delete_bundle.assert_called_once_with(bundle_id="b-1", delete_documents=True)
