"""
Tests for query/api/voice_api.py — GET /api/voice/token.

Strategy:
  - Minimal FastAPI app with just the voice router; auth dependency overridden.
  - httpx.AsyncClient.post patched so no real Deepgram calls are made.
  - PGVectorStore patched for abbreviation-fetch tests.
  - settings.voice_input_enabled patched per-test where needed.

Coverage:
  - 503 when voice input is disabled
  - 401 when not authenticated (auth dependency not overridden)
  - Happy path: token and keyterms returned
  - Deepgram HTTP error → 502
  - Deepgram network error → 502
  - Keyterm deduplication (dynamic abbrevs already in static list are skipped)
  - Bundle scope: master document abbreviations fetched
  - Single document scope: document abbreviations fetched
  - Single document with no abbreviations falls back to bundle master
  - Multi-document scope: merged abbreviations fetched
  - Multi-document with no abbreviations + shared bundle → bundle master fallback
  - No scope: only static keyterms returned
  - _assemble_keyterms abbreviation fetch failure → static base returned
  - Keyterms capped at _MAX_KEYTERMS (100)
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.auth import CurrentUser, require_auth
from query.api.voice_api import router, _assemble_keyterms, _fetch_abbreviations, _DEFAULT_PROGRAM, _MAX_KEYTERMS
from query.domain_context import format_keyterms


# ── Auth helper ───────────────────────────────────────────────────────────────

def _fake_user() -> CurrentUser:
    return CurrentUser(
        user_id=uuid4(),
        account_id=uuid4(),
        cognito_sub="fake-sub",
        email="lawyer@example.com",
        username="testlawyer",
        is_document_manager=False,
        tutorial_completed=False,
    )


# ── App factory ───────────────────────────────────────────────────────────────

def _make_app(override_auth: bool = True) -> FastAPI:
    """Build a minimal FastAPI app with the voice router."""
    app = FastAPI()
    app.include_router(router, prefix="/api")
    if override_auth:
        app.dependency_overrides[require_auth] = _fake_user
    return app


# ── Deepgram mock helpers ─────────────────────────────────────────────────────

def _mock_deepgram_ok(key: str = "dg-live-test-token"):
    """Patch httpx.AsyncClient.post to return a successful Deepgram key response."""
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json.return_value = {"key": key}
    return patch("query.api.voice_api.httpx.AsyncClient", return_value=AsyncMock(
        __aenter__=AsyncMock(return_value=AsyncMock(post=AsyncMock(return_value=mock_response))),
        __aexit__=AsyncMock(return_value=False),
    ))


def _mock_deepgram_http_error(status_code: int = 403):
    """Patch httpx.AsyncClient.post to raise an HTTPStatusError."""
    error_response = MagicMock()
    error_response.status_code = status_code
    error_response.text = "Forbidden"
    exc = httpx.HTTPStatusError("Forbidden", request=MagicMock(), response=error_response)
    return patch("query.api.voice_api.httpx.AsyncClient", return_value=AsyncMock(
        __aenter__=AsyncMock(return_value=AsyncMock(post=AsyncMock(side_effect=exc))),
        __aexit__=AsyncMock(return_value=False),
    ))


def _mock_deepgram_request_error():
    """Patch httpx.AsyncClient.post to raise a RequestError (network failure)."""
    exc = httpx.RequestError("Connection refused", request=MagicMock())
    return patch("query.api.voice_api.httpx.AsyncClient", return_value=AsyncMock(
        __aenter__=AsyncMock(return_value=AsyncMock(post=AsyncMock(side_effect=exc))),
        __aexit__=AsyncMock(return_value=False),
    ))


# ═══════════════════════════════════════════════════════════════════════════════
# GET /api/voice/token — integration-level tests
# ═══════════════════════════════════════════════════════════════════════════════


class TestGetVoiceToken:

    @pytest.fixture
    def client(self):
        return TestClient(_make_app())

    # ── Feature flag ──────────────────────────────────────────────────────────

    def test_returns_503_when_voice_disabled(self, client):
        with patch("query.api.voice_api.settings") as mock_settings:
            mock_settings.voice_input_enabled = False
            response = client.get("/api/voice/token")
        assert response.status_code == 503
        assert "not enabled" in response.json()["detail"]

    def test_returns_401_without_auth(self):
        # No auth override — require_auth will reject the request.
        unauthenticated = TestClient(_make_app(override_auth=False))
        with patch("query.api.voice_api.settings") as mock_settings:
            mock_settings.voice_input_enabled = True
            response = unauthenticated.get("/api/voice/token")
        assert response.status_code == 401

    # ── Happy path ────────────────────────────────────────────────────────────

    def test_returns_200_with_token_and_keyterms(self, client):
        with patch("query.api.voice_api.settings") as mock_settings:
            mock_settings.voice_input_enabled = True
            mock_settings.deepgram_project_id = "proj-123"
            mock_settings.deepgram_api_key = "secret"
            with _mock_deepgram_ok("live-token-abc"):
                response = client.get("/api/voice/token")

        assert response.status_code == 200
        body = response.json()
        assert body["token"] == "live-token-abc"
        assert body["expires_in"] == 30
        assert isinstance(body["keyterms"], list)
        assert len(body["keyterms"]) > 0

    def test_static_keyterms_always_present(self, client):
        with patch("query.api.voice_api.settings") as mock_settings:
            mock_settings.voice_input_enabled = True
            mock_settings.deepgram_project_id = "proj-123"
            mock_settings.deepgram_api_key = "secret"
            with _mock_deepgram_ok():
                response = client.get("/api/voice/token")

        keyterms = response.json()["keyterms"]
        # A sample of expected static terms
        for term in ["BART", "SIP", "Regional Haze", "deciview"]:
            assert term in keyterms

    # ── Deepgram error handling ───────────────────────────────────────────────

    def test_deepgram_http_error_returns_502(self, client):
        with patch("query.api.voice_api.settings") as mock_settings:
            mock_settings.voice_input_enabled = True
            mock_settings.deepgram_project_id = "proj-123"
            mock_settings.deepgram_api_key = "secret"
            with _mock_deepgram_http_error(403):
                response = client.get("/api/voice/token")

        assert response.status_code == 502
        assert "voice session" in response.json()["detail"].lower()

    def test_deepgram_network_error_returns_502(self, client):
        with patch("query.api.voice_api.settings") as mock_settings:
            mock_settings.voice_input_enabled = True
            mock_settings.deepgram_project_id = "proj-123"
            mock_settings.deepgram_api_key = "secret"
            with _mock_deepgram_request_error():
                response = client.get("/api/voice/token")

        assert response.status_code == 502
        assert "voice service" in response.json()["detail"].lower()


# ═══════════════════════════════════════════════════════════════════════════════
# _assemble_keyterms — unit tests
# ═══════════════════════════════════════════════════════════════════════════════


class TestAssembleKeyterms:

    def test_no_scope_returns_static_base_only(self):
        result = _assemble_keyterms(
            document_id=None, bundle_id=None, document_ids=None
        )
        assert result == format_keyterms(_DEFAULT_PROGRAM)

    def test_static_keyterms_are_always_included(self):
        result = _assemble_keyterms(
            document_id=None, bundle_id=None, document_ids=None
        )
        for term in format_keyterms(_DEFAULT_PROGRAM):
            assert term in result

    def test_dynamic_abbrevs_deduplicated_against_static(self):
        """Abbreviations already in the static list must not be appended again."""
        doc_id = uuid4()
        # "SIP" is in the static list — should not appear twice
        with patch("query.api.voice_api.PGVectorStore") as MockStore:
            mock_store = MockStore.return_value
            mock_store.get_document_abbreviations.return_value = {"SIP": "State Implementation Plan", "FCPP": "Four Corners Power Plant"}
            mock_store.get_document_bundle_id.return_value = None

            result = _assemble_keyterms(
                document_id=doc_id, bundle_id=None, document_ids=None
            )

        assert result.count("SIP") == 1
        assert "FCPP" in result

    def test_dynamic_abbrevs_appended_after_static(self):
        doc_id = uuid4()
        with patch("query.api.voice_api.PGVectorStore") as MockStore:
            mock_store = MockStore.return_value
            mock_store.get_document_abbreviations.return_value = {"NGS": "Navajo Generating Station"}
            mock_store.get_document_bundle_id.return_value = None

            result = _assemble_keyterms(
                document_id=doc_id, bundle_id=None, document_ids=None
            )

        assert "NGS" in result
        # Static terms precede dynamic terms
        static_idx = result.index("BART")
        ngs_idx = result.index("NGS")
        assert static_idx < ngs_idx

    def test_keyterms_capped_at_max(self):
        doc_id = uuid4()
        # Generate more than _MAX_KEYTERMS abbreviations
        many_abbrevs = {f"FAC{i:03d}": f"Facility {i}" for i in range(200)}
        with patch("query.api.voice_api.PGVectorStore") as MockStore:
            mock_store = MockStore.return_value
            mock_store.get_document_abbreviations.return_value = many_abbrevs
            mock_store.get_document_bundle_id.return_value = None

            result = _assemble_keyterms(
                document_id=doc_id, bundle_id=None, document_ids=None
            )

        assert len(result) <= _MAX_KEYTERMS

    def test_abbreviation_fetch_failure_returns_static_base(self):
        """DB errors during abbreviation fetch are caught; static base is returned."""
        doc_id = uuid4()
        with patch("query.api.voice_api.PGVectorStore") as MockStore:
            MockStore.side_effect = RuntimeError("DB connection refused")
            result = _assemble_keyterms(
                document_id=doc_id, bundle_id=None, document_ids=None
            )

        assert result == format_keyterms(_DEFAULT_PROGRAM)

    def test_priority_short_caps_before_long_mixed(self):
        """Short all-caps abbreviations (tier 1) should appear before long ones (tier 3)."""
        doc_id = uuid4()
        abbrevs = {
            "Navajo Generating Station": "NGS full name",  # tier 3 (long)
            "NGS": "Navajo Generating Station",             # tier 1 (short all-caps)
        }
        with patch("query.api.voice_api.PGVectorStore") as MockStore:
            mock_store = MockStore.return_value
            mock_store.get_document_abbreviations.return_value = abbrevs
            mock_store.get_document_bundle_id.return_value = None

            result = _assemble_keyterms(
                document_id=doc_id, bundle_id=None, document_ids=None
            )

        ngs_idx = result.index("NGS")
        long_idx = result.index("Navajo Generating Station")
        assert ngs_idx < long_idx


# ═══════════════════════════════════════════════════════════════════════════════
# _fetch_abbreviations — unit tests
# ═══════════════════════════════════════════════════════════════════════════════


class TestFetchAbbreviations:

    def _make_store(self):
        return MagicMock()

    # ── Bundle scope ──────────────────────────────────────────────────────────

    def test_bundle_scope_fetches_master_abbreviations(self):
        store = self._make_store()
        bundle_id = uuid4()
        master_id = str(uuid4())
        store.get_bundle_master_document_id.return_value = master_id
        store.get_document_abbreviations.return_value = {"BART": "Best Available Retrofit Technology"}

        result = _fetch_abbreviations(store, None, bundle_id, None)

        store.get_bundle_master_document_id.assert_called_once_with(str(bundle_id))
        store.get_document_abbreviations.assert_called_once_with(master_id)
        assert result == {"BART": "Best Available Retrofit Technology"}

    def test_bundle_scope_no_master_returns_empty(self):
        store = self._make_store()
        store.get_bundle_master_document_id.return_value = None

        result = _fetch_abbreviations(store, None, uuid4(), None)

        assert result == {}

    # ── Single document scope ─────────────────────────────────────────────────

    def test_document_scope_returns_document_abbreviations(self):
        store = self._make_store()
        doc_id = uuid4()
        store.get_document_abbreviations.return_value = {"NGS": "Navajo Generating Station"}

        result = _fetch_abbreviations(store, doc_id, None, None)

        store.get_document_abbreviations.assert_called_once_with(str(doc_id))
        assert result == {"NGS": "Navajo Generating Station"}

    def test_document_scope_no_abbrevs_falls_back_to_bundle_master(self):
        store = self._make_store()
        doc_id = uuid4()
        bundle_id = str(uuid4())
        master_id = str(uuid4())
        # First call (the doc itself) returns empty; subsequent call returns master abbrevs
        store.get_document_abbreviations.side_effect = [
            {},
            {"SIP": "State Implementation Plan"},
        ]
        store.get_document_bundle_id.return_value = bundle_id
        store.get_bundle_master_document_id.return_value = master_id

        result = _fetch_abbreviations(store, doc_id, None, None)

        store.get_document_bundle_id.assert_called_once_with(str(doc_id))
        store.get_bundle_master_document_id.assert_called_once_with(bundle_id)
        assert result == {"SIP": "State Implementation Plan"}

    def test_document_scope_no_abbrevs_no_bundle_returns_empty(self):
        store = self._make_store()
        doc_id = uuid4()
        store.get_document_abbreviations.return_value = {}
        store.get_document_bundle_id.return_value = None

        result = _fetch_abbreviations(store, doc_id, None, None)

        assert result == {}

    def test_document_scope_no_abbrevs_bundle_has_no_master_returns_empty(self):
        store = self._make_store()
        doc_id = uuid4()
        store.get_document_abbreviations.return_value = {}
        store.get_document_bundle_id.return_value = str(uuid4())
        store.get_bundle_master_document_id.return_value = None

        result = _fetch_abbreviations(store, doc_id, None, None)

        assert result == {}

    # ── Multi-document scope ──────────────────────────────────────────────────

    def test_document_ids_scope_merges_abbreviations(self):
        store = self._make_store()
        ids = [uuid4(), uuid4()]
        store.get_documents_abbreviations.return_value = {
            "NGS": "Navajo Generating Station",
            "FCPP": "Four Corners Power Plant",
        }

        result = _fetch_abbreviations(store, None, None, ids)

        store.get_documents_abbreviations.assert_called_once_with([str(ids[0]), str(ids[1])])
        assert "NGS" in result
        assert "FCPP" in result

    def test_document_ids_scope_empty_merge_shared_bundle_falls_back_to_master(self):
        store = self._make_store()
        ids = [uuid4(), uuid4()]
        shared_bundle_id = str(uuid4())
        master_id = str(uuid4())
        store.get_documents_abbreviations.return_value = {}
        store.get_document_bundle_id.return_value = shared_bundle_id
        store.get_bundle_master_document_id.return_value = master_id
        store.get_document_abbreviations.return_value = {"RPG": "Reasonable Progress Goal"}

        result = _fetch_abbreviations(store, None, None, ids)

        store.get_bundle_master_document_id.assert_called_once_with(shared_bundle_id)
        assert result == {"RPG": "Reasonable Progress Goal"}

    def test_document_ids_scope_empty_merge_multiple_bundles_returns_empty(self):
        """No fallback when docs span different bundles."""
        store = self._make_store()
        ids = [uuid4(), uuid4()]
        store.get_documents_abbreviations.return_value = {}
        # Each doc belongs to a different bundle
        store.get_document_bundle_id.side_effect = [str(uuid4()), str(uuid4())]

        result = _fetch_abbreviations(store, None, None, ids)

        store.get_bundle_master_document_id.assert_not_called()
        assert result == {}

    def test_document_ids_scope_empty_ids_list_returns_empty(self):
        store = self._make_store()
        result = _fetch_abbreviations(store, None, None, [])
        assert result == {}

    def test_no_scope_returns_empty(self):
        store = self._make_store()
        result = _fetch_abbreviations(store, None, None, None)
        assert result == {}
