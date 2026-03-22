"""
Analytics API endpoints for the observability dashboard.

Provides aggregate metrics for cost, retrieval effectiveness, cache performance,
and per-trace detail. All endpoints require document_manager role.

Endpoints:
  GET /api/analytics/overview       — aggregate query/cost stats by tier
  GET /api/analytics/retrieval      — citation analytics (source breakdown, reranker)
  GET /api/analytics/cost-trend     — cost and volume over time
  GET /api/analytics/cache          — cache hit rates and savings
  GET /api/analytics/trace/{id}     — single-trace detail with retrieval events
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status

from shared.auth import require_document_manager
from shared.config import settings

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
    tier: str | None = None,
    store=Depends(_get_analytics_store),
    _user=Depends(require_document_manager),
):
    """
    Returns the most recent query traces for the Query Inspector list.
    """
    return store.get_recent_traces(
        limit=limit, tier=tier, environment=settings.environment,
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
