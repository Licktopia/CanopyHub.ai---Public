"""
Tests for the conversations API and ConversationService.

All tests use FastAPI's TestClient with a mocked ConversationService.
No database, LLM, or filesystem access — services are injected directly.
"""

from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from shared.auth import CurrentUser, require_auth
from shared.models.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationListResponse,
    ConversationMessage,
    ConversationMessageCreate,
    ConversationSummary,
    ConversationSummaryResponse,
    ConversationTitleUpdate,
)
from query.api.conversations_api import router
from query.conversation_service import _truncate_title, _resolve_excerpt_tags
from shared.models.schemas import ConversationImport


# ── Test fixtures ──────────────────────────────────────────────────────────────

USER_ID = UUID("00000000-0000-0000-0000-000000000001")
ACCOUNT_ID = UUID("00000000-0000-0000-0000-000000000002")
CONV_ID = "aaaaaaaa-0000-0000-0000-000000000001"


def _fake_user() -> CurrentUser:
    return CurrentUser(
        user_id=USER_ID,
        account_id=ACCOUNT_ID,
        cognito_sub="fake-sub",
        email="lawyer@example.com",
        username="testlawyer",
        is_document_manager=False,
        tutorial_completed=True,
    )


def _make_message(turn_index: int = 0) -> ConversationMessage:
    return ConversationMessage(
        message_id=f"msg-{turn_index}",
        conversation_id=CONV_ID,
        turn_index=turn_index,
        query="What are the BART requirements?",
        answer="BART requires [Excerpt 1] analysis.",
        sources=[{
            "chunk_id": "c-1",
            "document_name": "Montana SIP",
            "page_numbers": [12],
            "doc_page_numbers": ["5"],
            "text": "BART analysis text.",
        }],
        is_agent_mode=True,
        created_at="2026-03-16T10:00:00+00:00",
    )


def _make_summary() -> ConversationSummary:
    return ConversationSummary(
        conversation_id=CONV_ID,
        title="BART Analysis — Montana SIP",
        message_count=2,
        last_message_at="2026-03-16T10:00:00+00:00",
        bundle_id="bundle-1",
        bundle_title="Montana RH SIP 2024",
        program="regional_haze",
        created_at="2026-03-16T09:00:00+00:00",
    )


def _make_detail() -> ConversationDetail:
    return ConversationDetail(
        conversation_id=CONV_ID,
        title="BART Analysis — Montana SIP",
        message_count=1,
        bundle_id="bundle-1",
        bundle_title="Montana RH SIP 2024",
        program="regional_haze",
        created_at="2026-03-16T09:00:00+00:00",
        updated_at="2026-03-16T10:00:00+00:00",
        messages=[_make_message()],
    )


def _make_app(mock_svc: MagicMock) -> FastAPI:
    """Build a minimal FastAPI app with the conversations router and mocked auth."""
    app = FastAPI()
    app.state.conversation_service = mock_svc
    app.dependency_overrides[require_auth] = _fake_user
    app.include_router(router, prefix="/api")
    return app


# ── ConversationService unit tests (pure logic, no DB) ────────────────────────

class TestTruncateTitle:
    def test_short_text_unchanged(self):
        assert _truncate_title("Short title") == "Short title"

    def test_truncates_at_word_boundary(self):
        text = "A" * 55 + " extra words here"
        result = _truncate_title(text)
        assert len(result) <= 60
        assert not result.endswith(" ")

    def test_exactly_60_chars_unchanged(self):
        text = "x" * 60
        assert _truncate_title(text) == text

    def test_custom_max_chars(self):
        result = _truncate_title("one two three four five", max_chars=10)
        assert len(result) <= 10


class TestResolveExcerptTags:
    def test_replaces_excerpt_tags_with_inline_citations(self):
        sources = [
            {"chunk_id": "c-1", "document_name": "SIP", "page_numbers": [5], "text": "excerpt text"},
        ]
        answer, inline = _resolve_excerpt_tags("The rule [Excerpt 1] applies here.", sources)
        assert "(1)" in answer
        assert "[Excerpt 1]" not in answer
        assert 1 in inline
        assert inline[1]["document_name"] == "SIP"

    def test_unknown_excerpt_tag_replaced_but_not_in_inline(self):
        answer, inline = _resolve_excerpt_tags("See [Excerpt 99].", sources=[])
        assert "(99)" in answer
        assert 99 not in inline

    def test_multiple_tags(self):
        sources = [
            {"chunk_id": "c-1", "document_name": "Doc A", "page_numbers": [1], "text": "a"},
            {"chunk_id": "c-2", "document_name": "Doc B", "page_numbers": [2], "text": "b"},
        ]
        answer, inline = _resolve_excerpt_tags("[Excerpt 1] and [Excerpt 2].", sources)
        assert "(1)" in answer
        assert "(2)" in answer
        assert len(inline) == 2

    def test_no_tags_returns_answer_unchanged(self):
        answer, inline = _resolve_excerpt_tags("No citations here.", sources=[])
        assert answer == "No citations here."
        assert inline == {}


# ── API endpoint tests ─────────────────────────────────────────────────────────

class TestCreateConversation:
    def test_returns_201_with_conversation_id(self):
        mock_svc = MagicMock()
        mock_svc.create_conversation.return_value = CONV_ID
        client = TestClient(_make_app(mock_svc))

        resp = client.post("/api/conversations", json={
            "title": "BART analysis",
            "bundle_id": "bundle-1",
            "program": "regional_haze",
        })
        assert resp.status_code == 201
        assert resp.json()["conversation_id"] == CONV_ID

    def test_returns_409_when_limit_reached(self):
        mock_svc = MagicMock()
        mock_svc.create_conversation.side_effect = ValueError("Conversation limit of 25 reached.")
        client = TestClient(_make_app(mock_svc))

        resp = client.post("/api/conversations", json={"title": "New", "bundle_id": None})
        assert resp.status_code == 409


class TestListConversations:
    def test_returns_list_with_limit(self):
        mock_svc = MagicMock()
        mock_svc.list_conversations.return_value = ConversationListResponse(
            conversations=[_make_summary()],
            total=1,
            limit=25,
        )
        client = TestClient(_make_app(mock_svc))

        resp = client.get("/api/conversations")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["limit"] == 25
        assert data["conversations"][0]["title"] == "BART Analysis — Montana SIP"

    def test_passes_user_id_to_service(self):
        mock_svc = MagicMock()
        mock_svc.list_conversations.return_value = ConversationListResponse(
            conversations=[], total=0, limit=25
        )
        client = TestClient(_make_app(mock_svc))
        client.get("/api/conversations")
        mock_svc.list_conversations.assert_called_once_with(user_id=str(USER_ID))


class TestGetConversation:
    def test_returns_200_with_messages(self):
        mock_svc = MagicMock()
        mock_svc.get_conversation.return_value = _make_detail()
        client = TestClient(_make_app(mock_svc))

        resp = client.get(f"/api/conversations/{CONV_ID}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["conversation_id"] == CONV_ID
        assert len(data["messages"]) == 1
        assert data["messages"][0]["query"] == "What are the BART requirements?"

    def test_returns_404_when_not_found(self):
        mock_svc = MagicMock()
        mock_svc.get_conversation.return_value = None
        client = TestClient(_make_app(mock_svc))

        resp = client.get(f"/api/conversations/{CONV_ID}")
        assert resp.status_code == 404


class TestUpdateTitle:
    def test_returns_200_on_success(self):
        mock_svc = MagicMock()
        mock_svc.update_title.return_value = True
        client = TestClient(_make_app(mock_svc))

        resp = client.patch(f"/api/conversations/{CONV_ID}", json={"title": "New Title"})
        assert resp.status_code == 200

    def test_returns_404_when_not_found(self):
        mock_svc = MagicMock()
        mock_svc.update_title.return_value = False
        client = TestClient(_make_app(mock_svc))

        resp = client.patch(f"/api/conversations/{CONV_ID}", json={"title": "X"})
        assert resp.status_code == 404


class TestDeleteConversation:
    def test_returns_204_on_success(self):
        mock_svc = MagicMock()
        mock_svc.delete_conversation.return_value = True
        client = TestClient(_make_app(mock_svc))

        resp = client.delete(f"/api/conversations/{CONV_ID}")
        assert resp.status_code == 204

    def test_returns_404_when_not_found(self):
        mock_svc = MagicMock()
        mock_svc.delete_conversation.return_value = False
        client = TestClient(_make_app(mock_svc))

        resp = client.delete(f"/api/conversations/{CONV_ID}")
        assert resp.status_code == 404


class TestAppendMessage:
    def test_returns_201_with_saved_message(self):
        mock_svc = MagicMock()
        mock_svc.append_message.return_value = _make_message()
        client = TestClient(_make_app(mock_svc))

        resp = client.post(f"/api/conversations/{CONV_ID}/messages", json={
            "query": "What are the BART requirements?",
            "answer": "BART requires [Excerpt 1] analysis.",
            "quality_tier": "focused",
            "model": "anthropic/claude-haiku-4-5",
            "is_agent_mode": True,
        })
        assert resp.status_code == 201
        data = resp.json()
        assert data["turn_index"] == 0
        assert data["query"] == "What are the BART requirements?"

    def test_returns_404_when_conversation_not_found(self):
        mock_svc = MagicMock()
        mock_svc.append_message.side_effect = ValueError("Conversation not found")
        client = TestClient(_make_app(mock_svc))

        resp = client.post(f"/api/conversations/{CONV_ID}/messages", json={
            "query": "q",
            "answer": "a",
        })
        assert resp.status_code == 404

    def test_passes_tool_steps_usage_warning_to_service(self):
        """tool_steps, usage, and warning are forwarded from the request to the service."""
        mock_svc = MagicMock()
        mock_svc.append_message.return_value = _make_message()
        client = TestClient(_make_app(mock_svc))

        usage_payload = {
            "cost_usd": 0.0012,
            "prompt_tokens": 1500,
            "completion_tokens": 300,
            "cache_read_tokens": 200,
            "cache_write_1h_tokens": 100,
            "cache_write_5m_tokens": 50,
            "model": "anthropic/claude-haiku-4-5-20251001",
        }
        tool_steps_payload = [
            {"tool_name": "query_documents", "tool_input": {"query": "BART"}, "result_summary": "3 excerpts found"},
        ]

        resp = client.post(f"/api/conversations/{CONV_ID}/messages", json={
            "query": "What are the BART requirements?",
            "answer": "BART requires SCR.",
            "quality_tier": "focused",
            "model": "anthropic/claude-haiku-4-5-20251001",
            "is_agent_mode": True,
            "tool_steps": tool_steps_payload,
            "usage": usage_payload,
            "warning": "Maximum turns reached.",
        })
        assert resp.status_code == 201

        # Verify the service received the new fields in the CreatePayload.
        payload: ConversationMessageCreate = mock_svc.append_message.call_args.kwargs["payload"]
        assert payload.tool_steps == tool_steps_payload
        assert payload.usage is not None
        assert payload.usage["model"] == "anthropic/claude-haiku-4-5-20251001"
        assert payload.warning == "Maximum turns reached."


class TestGenerateTitle:
    def test_returns_generated_title(self):
        mock_svc = MagicMock()
        mock_svc.get_conversation.return_value = _make_detail()
        mock_svc.generate_title.return_value = "BART Analysis — Sherburne Edwards Facility"
        client = TestClient(_make_app(mock_svc))

        resp = client.post(f"/api/conversations/{CONV_ID}/title")
        assert resp.status_code == 200
        assert resp.json()["title"] == "BART Analysis — Sherburne Edwards Facility"

    def test_returns_422_when_no_messages(self):
        detail = _make_detail()
        detail.messages = []
        mock_svc = MagicMock()
        mock_svc.get_conversation.return_value = detail
        client = TestClient(_make_app(mock_svc))

        resp = client.post(f"/api/conversations/{CONV_ID}/title")
        assert resp.status_code == 422

    def test_returns_404_when_not_found(self):
        mock_svc = MagicMock()
        mock_svc.get_conversation.return_value = None
        client = TestClient(_make_app(mock_svc))

        resp = client.post(f"/api/conversations/{CONV_ID}/title")
        assert resp.status_code == 404


class TestGenerateSummary:
    def test_returns_summary(self):
        mock_svc = MagicMock()
        mock_svc.generate_summary.return_value = ConversationSummaryResponse(
            summary="The lawyer researched BART requirements for Montana SIP.",
            summary_generated_at="2026-03-16T10:30:00+00:00",
        )
        client = TestClient(_make_app(mock_svc))

        resp = client.post(f"/api/conversations/{CONV_ID}/summary")
        assert resp.status_code == 200
        assert "BART" in resp.json()["summary"]

    def test_returns_422_on_value_error(self):
        mock_svc = MagicMock()
        mock_svc.generate_summary.side_effect = ValueError("No messages to summarise")
        client = TestClient(_make_app(mock_svc))

        resp = client.post(f"/api/conversations/{CONV_ID}/summary")
        assert resp.status_code == 422


class TestExport:
    def test_json_export_returns_json_file(self):
        mock_svc = MagicMock()
        mock_svc.export_json.return_value = {"conversation_id": CONV_ID, "title": "Test"}
        client = TestClient(_make_app(mock_svc))

        resp = client.get(f"/api/conversations/{CONV_ID}/export?format=json")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/json"
        assert "conversation_id" in resp.json()

    def test_invalid_format_returns_422(self):
        mock_svc = MagicMock()
        client = TestClient(_make_app(mock_svc))

        resp = client.get(f"/api/conversations/{CONV_ID}/export?format=csv")
        assert resp.status_code == 422

    def test_export_404_when_not_found(self):
        mock_svc = MagicMock()
        mock_svc.export_json.side_effect = ValueError("not found")
        client = TestClient(_make_app(mock_svc))

        resp = client.get(f"/api/conversations/{CONV_ID}/export?format=json")
        assert resp.status_code == 404

    def test_include_summary_triggers_generation_when_missing(self):
        mock_svc = MagicMock()
        detail = _make_detail()
        detail.summary = None
        mock_svc.get_conversation.return_value = detail
        mock_svc.export_json.return_value = {"conversation_id": CONV_ID}
        client = TestClient(_make_app(mock_svc))

        client.get(f"/api/conversations/{CONV_ID}/export?format=json&include_summary=true")
        mock_svc.generate_summary.assert_called_once_with(
            conversation_id=CONV_ID, user_id=str(USER_ID)
        )

    def test_include_summary_skips_generation_when_already_exists(self):
        mock_svc = MagicMock()
        detail = _make_detail()
        detail.summary = "Existing summary."
        mock_svc.get_conversation.return_value = detail
        mock_svc.export_json.return_value = {"conversation_id": CONV_ID}
        client = TestClient(_make_app(mock_svc))

        client.get(f"/api/conversations/{CONV_ID}/export?format=json&include_summary=true")
        mock_svc.generate_summary.assert_not_called()


class TestImport:
    def test_returns_201_with_conversation_id(self):
        mock_svc = MagicMock()
        mock_svc.import_conversation.return_value = CONV_ID
        client = TestClient(_make_app(mock_svc))

        resp = client.post("/api/conversations/import", json={
            "title": "Imported BART Analysis",
            "bundle_id": None,
            "messages": [
                {"query": "What are BART requirements?", "answer": "BART requires analysis.", "is_agent_mode": True},
            ],
        })
        assert resp.status_code == 201
        assert resp.json()["conversation_id"] == CONV_ID

    def test_calls_service_with_correct_payload(self):
        mock_svc = MagicMock()
        mock_svc.import_conversation.return_value = CONV_ID
        client = TestClient(_make_app(mock_svc))

        client.post("/api/conversations/import", json={
            "title": "Imported",
            "bundle_id": "bundle-1",
            "summary": "Summary text.",
            "messages": [{"query": "q", "answer": "a"}],
        })
        call_kwargs = mock_svc.import_conversation.call_args.kwargs
        assert call_kwargs["user_id"] == str(USER_ID)
        assert call_kwargs["account_id"] == str(ACCOUNT_ID)
        assert isinstance(call_kwargs["payload"], ConversationImport)
        assert call_kwargs["payload"].title == "Imported"
        assert call_kwargs["payload"].bundle_id == "bundle-1"

    def test_returns_409_when_limit_reached(self):
        mock_svc = MagicMock()
        mock_svc.import_conversation.side_effect = ValueError("Conversation limit of 25 reached.")
        client = TestClient(_make_app(mock_svc))

        resp = client.post("/api/conversations/import", json={
            "title": "New",
            "messages": [],
        })
        assert resp.status_code == 409


# ── Bundle supersede fields in conversation schemas ────────────────────────────

class TestBundleSupersededFields:
    """
    Verify that ConversationSummary and ConversationDetail expose
    bundle_superseded_at / bundle_expires_at and that the API passes them through.
    """

    def test_summary_with_superseded_bundle_exposes_fields(self):
        """A ConversationSummary can carry bundle_superseded_at and bundle_expires_at."""
        summary = ConversationSummary(
            conversation_id=CONV_ID,
            title="Old analysis",
            message_count=1,
            bundle_id="bundle-old",
            bundle_title="Hawaii SIP v1",
            program="regional_haze",
            created_at="2026-03-17T00:00:00+00:00",
            bundle_superseded_at="2026-03-17T12:00:00+00:00",
            bundle_expires_at="2026-09-13T12:00:00+00:00",
        )
        assert summary.bundle_superseded_at == "2026-03-17T12:00:00+00:00"
        assert summary.bundle_expires_at == "2026-09-13T12:00:00+00:00"

    def test_summary_defaults_to_none_when_active(self):
        """When a bundle is active, both expiry fields must be None."""
        summary = ConversationSummary(
            conversation_id=CONV_ID,
            title="Active analysis",
            message_count=0,
            bundle_id="bundle-active",
            bundle_title="Hawaii SIP v2",
            program="regional_haze",
            created_at="2026-03-17T00:00:00+00:00",
        )
        assert summary.bundle_superseded_at is None
        assert summary.bundle_expires_at is None

    def test_detail_with_superseded_bundle_exposes_fields(self):
        """A ConversationDetail can carry bundle_superseded_at and bundle_expires_at."""
        detail = ConversationDetail(
            conversation_id=CONV_ID,
            title="Archived",
            message_count=0,
            bundle_id="bundle-old",
            bundle_title="Hawaii SIP v1",
            program="regional_haze",
            created_at="2026-03-17T00:00:00+00:00",
            updated_at="2026-03-17T00:00:00+00:00",
            messages=[],
            bundle_superseded_at="2026-03-17T12:00:00+00:00",
            bundle_expires_at="2026-09-13T12:00:00+00:00",
        )
        assert detail.bundle_superseded_at == "2026-03-17T12:00:00+00:00"
        assert detail.bundle_expires_at == "2026-09-13T12:00:00+00:00"

    def test_list_endpoint_passes_through_superseded_fields(self):
        """GET /api/conversations serializes bundle_superseded_at and bundle_expires_at."""
        summary = ConversationSummary(
            conversation_id=CONV_ID,
            title="Superseded conv",
            message_count=1,
            bundle_id="bundle-old",
            bundle_title="v1",
            program="regional_haze",
            created_at="2026-03-17T00:00:00+00:00",
            bundle_superseded_at="2026-03-17T12:00:00+00:00",
            bundle_expires_at="2026-09-13T12:00:00+00:00",
        )
        mock_svc = MagicMock()
        mock_svc.list_conversations.return_value = ConversationListResponse(
            conversations=[summary], total=1, limit=25
        )
        client = TestClient(_make_app(mock_svc))

        resp = client.get("/api/conversations")
        assert resp.status_code == 200
        conv = resp.json()["conversations"][0]
        assert conv["bundle_superseded_at"] == "2026-03-17T12:00:00+00:00"
        assert conv["bundle_expires_at"] == "2026-09-13T12:00:00+00:00"

    def test_get_endpoint_passes_through_superseded_fields(self):
        """GET /api/conversations/{id} serializes bundle_superseded_at and bundle_expires_at."""
        detail = ConversationDetail(
            conversation_id=CONV_ID,
            title="Archived",
            message_count=0,
            bundle_id="bundle-old",
            bundle_title="v1",
            program="regional_haze",
            created_at="2026-03-17T00:00:00+00:00",
            updated_at="2026-03-17T00:00:00+00:00",
            messages=[],
            bundle_superseded_at="2026-03-17T12:00:00+00:00",
            bundle_expires_at="2026-09-13T12:00:00+00:00",
        )
        mock_svc = MagicMock()
        mock_svc.get_conversation.return_value = detail
        client = TestClient(_make_app(mock_svc))

        resp = client.get(f"/api/conversations/{CONV_ID}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["bundle_superseded_at"] == "2026-03-17T12:00:00+00:00"
        assert data["bundle_expires_at"] == "2026-09-13T12:00:00+00:00"
