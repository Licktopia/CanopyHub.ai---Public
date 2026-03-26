"""
Conversations API.

Provides CRUD endpoints for multi-conversation threads:

  POST   /api/conversations                         Create a new conversation
  GET    /api/conversations                         List user's conversations
  GET    /api/conversations/{id}                    Get conversation + messages
  PATCH  /api/conversations/{id}                    Rename conversation
  PATCH  /api/conversations/{id}/scope              Update active document subset
  DELETE /api/conversations/{id}                    Delete conversation

  POST   /api/conversations/{id}/messages           Append a completed turn
  POST   /api/conversations/{id}/title              Generate Haiku title
  POST   /api/conversations/{id}/summary            Generate AI summary
  PATCH  /api/conversations/{id}/summary            Save a manually-edited summary
  GET    /api/conversations/{id}/export             Export (pdf | docx | json)

All endpoints require a valid Cognito JWT (applied at router include in main.py).
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response

from shared.auth import CurrentUser, require_auth
from shared.models.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationImport,
    ConversationListResponse,
    ConversationMessage,
    ConversationMessageCreate,
    ConversationMessageUpdate,
    ConversationScopeUpdate,
    ConversationSummaryResponse,
    ConversationSummaryUpdate,
    ConversationTitleUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["conversations"])


def _get_service(request: Request):
    """Dependency: retrieve ConversationService from app.state."""
    return request.app.state.conversation_service


# ── Conversation CRUD ──────────────────────────────────────────────────────────

@router.post("/conversations", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: ConversationCreate,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> dict[str, str]:
    """
    Create a new conversation.

    The conversation is created in the DB when the user sends their first
    message (not on "New conversation" click). The title should be the first
    60 chars of the first query — it will be replaced by a Haiku-generated
    title after the first turn via POST /api/conversations/{id}/title.

    Returns 409 if the user has reached the 25-conversation limit.
    """
    svc = _get_service(request)
    try:
        conversation_id = svc.create_conversation(
            user_id=str(user.user_id),
            account_id=str(user.account_id),
            payload=body,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return {"conversation_id": conversation_id}


@router.get("/conversations", response_model=ConversationListResponse)
async def list_conversations(
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> ConversationListResponse:
    """
    List all conversations for the current user, most-recent-first.

    Always includes `limit` (25) so the frontend knows when to show the
    limit-reached modal.
    """
    svc = _get_service(request)
    return svc.list_conversations(user_id=str(user.user_id))


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: str,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> ConversationDetail:
    """
    Get a conversation with all message turns.

    Returns 404 if the conversation doesn't exist or belongs to another user.
    """
    svc = _get_service(request)
    detail = svc.get_conversation(conversation_id=conversation_id, user_id=str(user.user_id))
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return detail


@router.patch("/conversations/{conversation_id}", status_code=status.HTTP_200_OK)
async def update_conversation_title(
    conversation_id: str,
    body: ConversationTitleUpdate,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> dict[str, str]:
    """Rename a conversation."""
    svc = _get_service(request)
    updated = svc.update_title(
        conversation_id=conversation_id,
        user_id=str(user.user_id),
        title=body.title,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return {"status": "ok"}


@router.patch("/conversations/{conversation_id}/scope", status_code=status.HTTP_200_OK)
async def update_conversation_scope(
    conversation_id: str,
    body: ConversationScopeUpdate,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> dict[str, str]:
    """
    Update the active document subset for a conversation.

    Keeps document_ids in sync with the frontend scope state throughout a
    conversation (rule 3 of the scope-tracking contract). Called by the
    frontend whenever the user changes scope mid-conversation.

    document_ids=null resets to full-bundle scope.
    Returns 404 if the conversation is not found or owned by another user.
    """
    svc = _get_service(request)
    updated = svc.update_scope(
        conversation_id=conversation_id,
        user_id=str(user.user_id),
        document_ids=body.document_ids,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return {"status": "ok"}


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> None:
    """Delete a conversation and all its messages."""
    svc = _get_service(request)
    deleted = svc.delete_conversation(
        conversation_id=conversation_id,
        user_id=str(user.user_id),
    )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")


# ── Messages ───────────────────────────────────────────────────────────────────

@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=ConversationMessage,
    status_code=status.HTTP_201_CREATED,
)
async def append_message(
    conversation_id: str,
    body: ConversationMessageCreate,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> ConversationMessage:
    """
    Append a completed Q&A turn to a conversation.

    Called by the frontend after streaming completes and citations are parsed.
    """
    svc = _get_service(request)
    try:
        return svc.append_message(
            conversation_id=conversation_id,
            user_id=str(user.user_id),
            payload=body,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.put(
    "/conversations/{conversation_id}/messages/{message_id}",
    response_model=ConversationMessage,
)
async def update_message(
    conversation_id: str,
    message_id: str,
    body: ConversationMessageUpdate,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> ConversationMessage:
    """
    Update an existing message turn (e.g. after continuation appends new
    research to the same logical turn).
    """
    svc = _get_service(request)
    try:
        return svc.update_message(
            conversation_id=conversation_id,
            message_id=message_id,
            user_id=str(user.user_id),
            payload=body,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


# ── Title generation ───────────────────────────────────────────────────────────

@router.post("/conversations/{conversation_id}/title", status_code=status.HTTP_200_OK)
async def generate_title(
    conversation_id: str,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> dict[str, str]:
    """
    Generate a Haiku title for the conversation.

    Called once after the first turn completes. Reads the first query from
    the saved messages, generates a 6–8 word title, and updates the DB.
    The placeholder title (truncated first query) is already in place while
    this runs — the frontend can update the sidebar title on response.
    """
    svc = _get_service(request)
    detail = svc.get_conversation(conversation_id=conversation_id, user_id=str(user.user_id))
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    if not detail.messages:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No messages to generate title from",
        )
    first_query = detail.messages[0].query
    title = svc.generate_title(
        conversation_id=conversation_id,
        user_id=str(user.user_id),
        first_query=first_query,
    )
    return {"title": title}


# ── Import ─────────────────────────────────────────────────────────────────────

@router.post("/conversations/import", status_code=status.HTTP_201_CREATED)
async def import_conversation(
    body: ConversationImport,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> dict[str, str]:
    """
    Import a conversation from a JSON export.

    Accepts the format produced by GET /api/conversations/{id}/export?format=json.
    Assigns a fresh conversation_id — the original is ignored.
    Returns 409 if the user's conversation limit is already reached.
    """
    svc = _get_service(request)
    try:
        conversation_id = svc.import_conversation(
            user_id=str(user.user_id),
            account_id=str(user.account_id),
            payload=body,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return {"conversation_id": conversation_id}


# ── Summary ────────────────────────────────────────────────────────────────────

@router.post(
    "/conversations/{conversation_id}/summary",
    response_model=ConversationSummaryResponse,
    status_code=status.HTTP_200_OK,
)
async def generate_summary(
    conversation_id: str,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> ConversationSummaryResponse:
    """
    Generate an AI summary of the conversation using Haiku.

    Stores the result in conversations.summary. Returns 422 if the
    conversation has no messages yet.
    """
    svc = _get_service(request)
    try:
        return svc.generate_summary(
            conversation_id=conversation_id,
            user_id=str(user.user_id),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.patch(
    "/conversations/{conversation_id}/summary",
    response_model=ConversationSummaryResponse,
    status_code=status.HTTP_200_OK,
)
async def update_summary(
    conversation_id: str,
    body: ConversationSummaryUpdate,
    request: Request,
    user: CurrentUser = Depends(require_auth),
) -> ConversationSummaryResponse:
    """Save a manually-edited summary verbatim (no LLM call)."""
    svc = _get_service(request)
    try:
        return svc.update_summary(
            conversation_id=conversation_id,
            user_id=str(user.user_id),
            summary=body.summary,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


# ── Export ─────────────────────────────────────────────────────────────────────

@router.get("/conversations/{conversation_id}/export")
async def export_conversation(
    conversation_id: str,
    format: str = "json",
    include_summary: bool = False,
    request: Request = None,
    user: CurrentUser = Depends(require_auth),
) -> Response:
    """
    Export a conversation as PDF, DOCX, or JSON.

    Query params:
      format:          "pdf" | "docx" | "json"  (default: "json")
      include_summary: If true and no summary exists, generate one first.

    Returns the file as a download with the appropriate Content-Type.
    """
    svc = _get_service(request)

    if format not in ("pdf", "docx", "json"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="format must be one of: pdf, docx, json",
        )

    # Optionally generate summary before export.
    if include_summary:
        detail = svc.get_conversation(conversation_id=conversation_id, user_id=str(user.user_id))
        if detail is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
        if not detail.summary and detail.messages:
            try:
                svc.generate_summary(conversation_id=conversation_id, user_id=str(user.user_id))
            except Exception:
                logger.warning("Summary generation failed before export — continuing without it")

    try:
        if format == "json":
            import json as json_mod
            data = svc.export_json(conversation_id=conversation_id, user_id=str(user.user_id))
            return Response(
                content=json_mod.dumps(data, indent=2, default=str),
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="conversation-{conversation_id[:8]}.json"'},
            )

        if format == "pdf":
            pdf_bytes = svc.export_pdf(conversation_id=conversation_id, user_id=str(user.user_id))
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="conversation-{conversation_id[:8]}.pdf"'},
            )

        if format == "docx":
            docx_bytes = svc.export_docx(conversation_id=conversation_id, user_id=str(user.user_id))
            return Response(
                content=docx_bytes,
                media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                headers={"Content-Disposition": f'attachment; filename="conversation-{conversation_id[:8]}.docx"'},
            )

    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=f"Export dependency not installed: {exc}",
        )
