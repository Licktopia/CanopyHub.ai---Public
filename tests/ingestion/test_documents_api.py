"""
Tests for ingestion API route handlers: documents_api and bundles_api.

All tests use FastAPI's TestClient with mocked services and bypassed JWT auth.
The real app lifespan (DB, embedder, Redis) is NOT used — services are injected
directly so tests run without any database, GPU, or Redis.

Tests cover:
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
    AssignDocumentRequest,
    BundleRecord,
    BundleRole,
    ChunkType,
    CreateBundleRequest,
    DocumentRecord,
    IngestionJobStatus,
    SourceChunk,
    UpdateDocumentRequest,
)


# ── Shared fixtures ────────────────────────────────────────────────────────────


def _make_doc_record(
    document_id: str = "doc-abc",
    filename: str = "hawaii_sip.pdf",
    document_name: str = "Hawaii SIP",
    page_count: int = 250,
    chunk_count: int = 400,
) -> DocumentRecord:
    return DocumentRecord(
        document_id=document_id,
        filename=filename,
        document_name=document_name,
        page_count=page_count,
        chunk_count=chunk_count,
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
# documents_api — _celery_result_to_response (pure function unit tests)
# ═══════════════════════════════════════════════════════════════════════════════


class TestCeleryResultToResponse:
    """Unit tests for the _celery_result_to_response helper (no HTTP needed)."""

    def _run(self, state: str, info=None, result=None, started_at=None) -> dict:
        import time
        from ingestion.api.documents_api import _celery_result_to_response

        async_result = MagicMock()
        async_result.state = state
        async_result.info = info or {}
        async_result.result = result or {}

        meta = {
            "document_id": "doc-abc",
            "filename": "hawaii.pdf",
            "started_at": started_at if started_at is not None else time.time(),
        }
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

    def test_stale_progress_maps_to_error(self):
        """A PROGRESS job older than 30 min is reported as stale/error."""
        info = {"status": IngestionJobStatus.EMBEDDING, "stage_label": "Embedding"}
        resp = self._run("PROGRESS", info=info, started_at=0)
        assert resp.status == IngestionJobStatus.ERROR
        assert "stale" in resp.error.lower()

    def test_stale_started_maps_to_error(self):
        """A STARTED job older than 30 min is reported as stale/error."""
        resp = self._run("STARTED", started_at=0)
        assert resp.status == IngestionJobStatus.ERROR
        assert "stale" in resp.error.lower()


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
        from shared.models.schemas import BundleDocumentEntry

        doc = _make_doc_record(document_id="doc-1")
        protected_bundle = _make_bundle_record("protected-bundle-id")
        protected_bundle.documents.append(BundleDocumentEntry(
            document_id="doc-1",
            filename="hawaii_sip.pdf",
            bundle_role="master",
            role=None,
            description=None,
        ))
        mock_service.list_documents.return_value = [doc]
        mock_service.list_bundles.return_value = [protected_bundle]
        with patch("ingestion.api.documents_api.settings") as mock_settings:
            mock_settings.protected_bundle_id_list = ["protected-bundle-id"]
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
        mock_service.assign_document_to_bundle.return_value = _make_doc_record("doc-1")
        body = {"bundle_id": "bundle-1", "bundle_role": "appendix"}
        response = client.put("/api/documents/doc-1/bundle", json=body)
        assert response.status_code == 200

    # ── DELETE /api/documents/{id}/bundle ─────────────────────────────────────

    def test_remove_from_bundle_not_found_returns_404(self, client, mock_service):
        mock_service.list_documents.return_value = []
        response = client.delete("/api/documents/no-such-doc/bundle")
        assert response.status_code == 404

    def test_remove_from_bundle_success_returns_200(self, client, mock_service):
        mock_service.list_documents.return_value = [_make_doc_record("doc-1")]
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
        mock_service.create_bundle.assert_called_once_with(title="My Bundle", program="regional_haze", is_draft=False, predecessor_bundle_id=None)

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

    # ── POST /api/bundles — draft params ───────────────────────────────────────

    def test_create_draft_bundle_passes_is_draft_true(self, client, mock_service):
        mock_service.create_bundle.return_value = _make_bundle_record()
        client.post("/api/bundles", json={"title": "Draft", "program": "regional_haze", "is_draft": True})
        mock_service.create_bundle.assert_called_once_with(
            title="Draft", program="regional_haze", is_draft=True, predecessor_bundle_id=None
        )

    def test_create_bundle_with_predecessor_passes_predecessor_id(self, client, mock_service):
        mock_service.create_bundle.return_value = _make_bundle_record()
        client.post(
            "/api/bundles",
            json={"title": "New Version", "program": "regional_haze", "is_draft": True, "predecessor_bundle_id": "old-bundle-id"},
        )
        mock_service.create_bundle.assert_called_once_with(
            title="New Version", program="regional_haze", is_draft=True, predecessor_bundle_id="old-bundle-id"
        )

    # ── GET /api/bundles — include_drafts param ────────────────────────────────

    def test_list_bundles_passes_include_drafts_false_by_default(self, client, mock_service):
        mock_service.list_bundles.return_value = []
        client.get("/api/bundles")
        mock_service.list_bundles.assert_called_once_with(include_superseded=False, include_drafts=False)

    def test_list_bundles_passes_include_drafts_true(self, client, mock_service):
        mock_service.list_bundles.return_value = []
        client.get("/api/bundles?include_drafts=true")
        mock_service.list_bundles.assert_called_once_with(include_superseded=False, include_drafts=True)

    # ── POST /api/bundles/{id}/promote ─────────────────────────────────────────

    def test_promote_bundle_returns_200(self, client, mock_service):
        mock_service.promote_bundle.return_value = _make_bundle_record("draft-1")
        response = client.post("/api/bundles/draft-1/promote")
        assert response.status_code == 200

    def test_promote_bundle_calls_service_with_bundle_id(self, client, mock_service):
        mock_service.promote_bundle.return_value = _make_bundle_record("draft-1")
        client.post("/api/bundles/draft-1/promote")
        mock_service.promote_bundle.assert_called_once_with(draft_bundle_id="draft-1")

    def test_promote_bundle_returns_promoted_record(self, client, mock_service):
        mock_service.promote_bundle.return_value = _make_bundle_record("draft-1", "Promoted SIP")
        response = client.post("/api/bundles/draft-1/promote")
        assert response.json()["bundle_id"] == "draft-1"
        assert response.json()["title"] == "Promoted SIP"

    def test_promote_bundle_not_found_returns_404(self, client, mock_service):
        mock_service.promote_bundle.side_effect = KeyError("Bundle 'no-such' not found.")
        response = client.post("/api/bundles/no-such/promote")
        assert response.status_code == 404

    def test_promote_bundle_not_a_draft_returns_409(self, client, mock_service):
        mock_service.promote_bundle.side_effect = ValueError("Bundle 'live-1' is not a draft.")
        response = client.post("/api/bundles/live-1/promote")
        assert response.status_code == 409
