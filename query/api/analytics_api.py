"""
Analytics API endpoints for the observability dashboard.

Provides aggregate metrics for cost, retrieval effectiveness, cache performance,
per-trace detail, and ingestion analytics. All endpoints require document_manager role.

Endpoints:
  GET /api/analytics/overview       — aggregate query/cost stats by tier
  GET /api/analytics/retrieval      — citation analytics (source breakdown, reranker)
  GET /api/analytics/cost-trend     — cost and volume over time
  GET /api/analytics/cache          — cache hit rates and savings
  GET /api/analytics/trace/{id}     — single-trace detail with retrieval events
  GET /api/analytics/ingestion/overview    — aggregate ingestion cost/doc stats
  GET /api/analytics/ingestion/cost-trend  — ingestion cost over time
  GET /api/analytics/ingestion/traces/recent — recent ingestion traces
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status

from shared.auth import require_document_manager
from shared.config import settings
from shared.db.vector_store import PGVectorStore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/analytics", tags=["analytics"])


# ── Dependency ─────────────────────────────────────────────────────────────────

def _get_analytics_store(request: Request):
    """Retrieve the AnalyticsStore from app state."""
    store = getattr(request.app.state, "analytics_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Analytics not enabled. Set LANGFUSE_ENABLED=true.",
        )
    return store


def _get_vector_store(request: Request) -> PGVectorStore:
    """Retrieve the PGVectorStore from app state."""
    store = getattr(request.app.state, "vector_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vector store not available.",
        )
    return store


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.get("/overview", summary="Aggregate query and cost metrics")
async def get_overview(
    days: int = 7,
    tier: str | None = None,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns total queries, cost, avg cost per query, breakdown by tier.
    Filterable by time range and quality tier.
    """
    return store.get_overview(
        days=days, tier=tier, environment=settings.environment,
    )


@router.get("/retrieval", summary="Retrieval pipeline analytics")
async def get_retrieval_analytics(
    days: int = 7,
    tier: str | None = None,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns citation rate, source breakdown (vector/fts/both),
    avg reranker position for cited vs. uncited chunks.
    """
    return store.get_retrieval_analytics(
        days=days, tier=tier, environment=settings.environment,
    )


@router.get("/cost-trend", summary="Cost and query volume over time")
async def get_cost_trend(
    days: int = 30,
    granularity: str = "day",
    tier: str | None = None,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns time-series data of query count, total cost, and avg cost
    grouped by day or hour.
    """
    if granularity not in ("day", "hour"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="granularity must be 'day' or 'hour'",
        )
    return store.get_cost_trend(
        days=days, granularity=granularity, tier=tier,
        environment=settings.environment,
    )


@router.get("/cache", summary="Cache effectiveness metrics")
async def get_cache_analytics(
    days: int = 7,
    tier: str | None = None,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns total prompt tokens, cache read/write tokens, hit rate,
    and estimated USD savings from caching.
    """
    return store.get_cache_analytics(
        days=days, tier=tier, environment=settings.environment,
    )


@router.get("/traces/recent", summary="Recent query traces")
async def get_recent_traces(
    limit: int = 20,
    offset: int = 0,
    tier: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    user_id: str | None = None,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns the most recent query traces for the Query Inspector list.
    Supports filtering by date range (start_date, end_date as ISO dates) and user_id.
    """
    return store.get_recent_traces(
        limit=limit, offset=offset, tier=tier, environment=settings.environment,
        start_date=start_date, end_date=end_date, user_id=user_id,
    )


@router.get("/trace/{trace_id}", summary="Single-trace detail")
async def get_trace_detail(
    trace_id: str,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns full detail for one trace: query context, cost, citations,
    and all retrieval_events with pipeline positions. Includes a
    langfuse_url for deep-linking to the Langfuse trace UI.
    """
    result = store.get_trace_detail(trace_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Trace {trace_id} not found",
        )
    # Add Langfuse deep-link
    result["langfuse_url"] = f"{settings.langfuse_base_url}/trace/{trace_id}"
    return result


# ── Langfuse observation tree ─────────────────────────────────────────────────

@router.get("/trace/{trace_id}/observations", summary="Langfuse observations for a trace")
async def get_trace_observations(
    trace_id: str,
    _user=Depends(require_document_manager),
):
    """
    Fetch the full observation tree (spans, generations, events) from
    the Langfuse Cloud API for a given trace.  Returns a nested tree
    with truncated input/output previews.
    """
    from shared.observability import fetch_langfuse_trace

    if not settings.langfuse_enabled:
        return {"observations": [], "langfuse_disabled": True}

    result = await fetch_langfuse_trace(trace_id)
    if result is None:
        return {"observations": [], "error": "Could not fetch observations from Langfuse"}
    return result


@router.get("/observation/{observation_id}", summary="Full observation input/output")
async def get_observation_detail(
    observation_id: str,
    _user=Depends(require_document_manager),
):
    """
    Fetch the full (non-truncated) input and output for a single
    Langfuse observation.  Used for drill-down on long payloads.
    """
    from shared.observability import fetch_langfuse_observation

    if not settings.langfuse_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Langfuse is not enabled",
        )

    result = await fetch_langfuse_observation(observation_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Observation {observation_id} not found",
        )
    return result


# ── Ingestion analytics ───────────────────────────────────────────────────────

@router.get("/ingestion/overview", summary="Aggregate ingestion cost metrics")
async def get_ingestion_overview(
    days: int = 7,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns total documents ingested, cost, avg cost per document,
    avg cost per page, breakdown by pipeline stage.
    """
    return store.get_ingestion_overview(
        days=days, environment=settings.environment,
    )


@router.get("/ingestion/cost-trend", summary="Ingestion cost over time")
async def get_ingestion_cost_trend(
    days: int = 30,
    granularity: str = "day",
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """Returns time-series of ingestion cost and document volume."""
    if granularity not in ("day", "hour"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="granularity must be 'day' or 'hour'",
        )
    return store.get_ingestion_cost_trend(
        days=days, granularity=granularity,
        environment=settings.environment,
    )


@router.get("/ingestion/traces/recent", summary="Recent ingestion traces")
async def get_recent_ingestion_traces(
    limit: int = 20,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """Returns the most recent ingestion traces for the inspector."""
    traces = store.get_recent_ingestion_traces(
        limit=limit, environment=settings.environment,
    )
    # Add Langfuse deep-links
    base = settings.langfuse_base_url
    for t in traces:
        t["langfuse_url"] = f"{base}/trace/{t['trace_id']}"
    return traces


@router.get("/chunk/{chunk_id}", summary="Chunk detail by ID")
async def get_chunk_detail(
    chunk_id: str,
    vector_store: PGVectorStore = Depends(_get_vector_store),
    _user=Depends(require_document_manager),
):
    """Return full text and metadata for a single chunk."""
    chunks = vector_store.get_chunks_by_ids([chunk_id])
    if not chunks:
        raise HTTPException(status_code=404, detail="Chunk not found")
    chunk = chunks[0]
    return {
        "chunk_id": chunk.metadata.chunk_id,
        "document_id": chunk.metadata.document_id,
        "document_name": chunk.metadata.document_name,
        "text": chunk.text,
        "page_numbers": chunk.metadata.page_numbers,
        "doc_page_numbers": chunk.metadata.doc_page_numbers,
        "section_title": chunk.metadata.section_title,
        "chunk_type": chunk.metadata.chunk_type.value if chunk.metadata.chunk_type else None,
        "token_count": chunk.metadata.token_count,
    }
