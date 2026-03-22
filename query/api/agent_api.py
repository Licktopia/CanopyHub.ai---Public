"""
Agentic query API endpoints.

Provides the REST endpoint for the agentic multi-step query pipeline:
  POST /api/agent          — Run an agent query, return cited answer
  POST /api/agent?stream=1 — Same, streamed as Server-Sent Events

Architecture note:
  This module is the interface layer — it handles HTTP concerns and delegates
  all business logic to AgentService. Handlers stay thin (~10 lines each).
  The /api/query endpoint is untouched; /api/agent is additive and permanent.

Streaming response format (SSE):
  data: {"type": "tool_call",   "tool_name": "...", "tool_input": {...}}
  data: {"type": "tool_result", "tool_name": "...", "excerpt_count": N, "result_summary": "..."}
  ... (one pair per tool call)
  data: {"type": "warning",     "message": "..."}         ← only when max_turns hit
  data: {"type": "sources",     "sources": [...]}          ← all accumulated sources
  data: {"type": "token",       "content": "..."}          ← final answer
  data: {"type": "sources_filter", "sources": [...]}       ← only cited sources
  data: {"type": "done"}
"""

import asyncio
import logging

import litellm
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from shared.auth import CurrentUser, require_auth
from shared.models.schemas import AgentRequest, AgentResponse, ErrorResponse
from query.agent_service import AgentService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["agent"])


# ── Dependency ─────────────────────────────────────────────────────────────────

def _get_agent_service(request: Request) -> AgentService:
    """
    FastAPI dependency that retrieves the AgentService from application state.

    Initialized once in main.py lifespan and stored in app.state.agent_service.
    Tests can override with:
        app.dependency_overrides[_get_agent_service] = lambda: MockAgentService()
    """
    return request.app.state.agent_service


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post(
    "",
    response_model=AgentResponse,
    summary="Agentic document research with tool-calling",
    description=(
        "Run an agentic multi-step query. Claude calls tools (query_documents, "
        "list_documents, get_document_sections) to gather evidence before writing "
        "a cited answer. Add ?stream=1 for Server-Sent Events that show tool calls "
        "in real time. The /api/query endpoint is unchanged and runs in parallel."
    ),
    responses={
        200: {
            "description": (
                "Non-streaming: AgentResponse JSON. "
                "Streaming (?stream=1): text/event-stream with tool_call/tool_result/"
                "sources/token/done events."
            )
        },
        422: {"model": ErrorResponse, "description": "Invalid request parameters"},
        500: {"model": ErrorResponse, "description": "Agent loop or LLM failure"},
    },
)
async def agent_query(
    body: AgentRequest,
    stream: bool = False,
    service: AgentService = Depends(_get_agent_service),
    current_user: CurrentUser = Depends(require_auth),
) -> AgentResponse | StreamingResponse:
    """
    Run the agentic pipeline and return a cited answer.

    Non-streaming (default):
        Runs the full agent loop in a threadpool and returns a complete
        AgentResponse once the LLM finishes all tool calls and synthesis.

    Streaming (?stream=true):
        Returns a text/event-stream response. Tool-call events are emitted
        as they happen; the final answer follows as a token event.
    """
    _uid = str(current_user.user_id)
    _aid = str(current_user.account_id)

    if stream:
        return StreamingResponse(
            service.stream_query(body, user_id=_uid, account_id=_aid),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",  # Disable Nginx buffering for SSE
            },
        )

    try:
        result = await asyncio.to_thread(service.query, body, _uid, _aid)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )
    except litellm.ContextWindowExceededError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "The conversation history has grown too long for this query. "
                "Please start a new conversation and ask your question again."
            ),
        )
    except Exception as exc:
        logger.exception("Agent pipeline failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Agent query failed: {exc}",
        )

    return result
