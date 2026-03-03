"""
Query API endpoints.

Provides the REST endpoint for the RAG query pipeline:
  POST /api/query          — Run a query, return cited answer
  POST /api/query?stream=1 — Same, streamed as Server-Sent Events

Architecture note:
  This module is the interface layer — it handles HTTP concerns and delegates
  all business logic to QueryService. Handlers stay thin (~10 lines each).

Streaming response format (SSE):
  data: {"type": "sources", "sources": [...]}   ← retrieved chunks
  data: {"type": "token",   "content": "..."}   ← LLM response token
  data: {"type": "done"}                        ← stream complete

Non-streaming response:
  QueryResponse JSON object (answer + sources + model metadata).
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from packages.shared.models.schemas import ErrorResponse, QueryRequest, QueryResponse
from services.query.query_service import QueryService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/query", tags=["query"])


# ── Dependency ─────────────────────────────────────────────────────────────────

def _get_query_service(request: Request) -> QueryService:
    """
    FastAPI dependency that retrieves the QueryService from application state.

    Initialized once in main.py lifespan and stored in app.state.query_service.
    Tests can override with:
        app.dependency_overrides[_get_query_service] = lambda: MockQueryService()
    """
    return request.app.state.query_service


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post(
    "",
    response_model=QueryResponse,
    summary="Query documents with natural language",
    description=(
        "Run a natural language query against ingested documents. "
        "Returns a cited answer with exact page references and the source "
        "chunks used to generate it. Add ?stream=1 for Server-Sent Events."
    ),
    responses={
        200: {
            "description": (
                "Non-streaming: QueryResponse JSON. "
                "Streaming (?stream=1): text/event-stream with sources/token/done events."
            )
        },
        422: {"model": ErrorResponse, "description": "Invalid template ID or missing params"},
        500: {"model": ErrorResponse, "description": "Retrieval or LLM failure"},
    },
)
async def query_documents(
    body: QueryRequest,
    stream: bool = False,
    service: QueryService = Depends(_get_query_service),
) -> QueryResponse | StreamingResponse:
    """
    Query the document corpus and return an answer with citations.

    Non-streaming (default):
        Runs the full pipeline in a threadpool (retrieval + LLM) and returns
        a complete QueryResponse once the LLM finishes.

    Streaming (?stream=true):
        Returns a text/event-stream response. Sources are emitted immediately;
        the LLM answer follows as a sequence of token events.
    """
    if stream:
        # Starlette's StreamingResponse wraps sync generators via run_in_threadpool,
        # so blocking I/O inside stream_query() does not block the event loop.
        return StreamingResponse(
            service.stream_query(body),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",  # Disable Nginx buffering for SSE
            },
        )

    try:
        result = await asyncio.to_thread(service.query, body)
    except ValueError as exc:
        # Invalid template_key or missing template params
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )
    except Exception as exc:
        logger.exception("Query pipeline failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Query failed: {exc}",
        )

    return result