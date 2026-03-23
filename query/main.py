"""
FastAPI application entry point.

Run with: uvicorn query.main:app --reload --port 8000

Lifespan:
  Heavy resources (embedding model, pgvector store) are initialized once
  at startup and stored in app.state. API endpoints access them via FastAPI's
  dependency injection (_get_service in app/api/documents.py). This ensures:
    - Startup cost is paid once, not per-request
    - Resources are properly released on shutdown
    - Dependencies are testable (tests can override app.state or use
      app.dependency_overrides to inject mocks)
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

import sentry_sdk
from shared.config import settings
from shared.logging_config import configure_logging

configure_logging("query")

if settings.sentry_dsn:
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        traces_sample_rate=0.1,
    )

from query.api import agent_api, analytics_api, conversations_api, feedback_api, voice_api
from shared.auth import require_auth
from shared.db.vector_store import PGVectorStore
from shared.embedder.embedder import get_embedder
from query.agent_service import AgentService
from query.conversation_service import ConversationService
from query.llm import get_llm_client
from query.reranker import get_reranker
from query.retriever import HybridRetriever

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Manages application startup and shutdown.

    The lifespan context manager is the modern FastAPI pattern (replacing
    @app.on_event handlers). Code before `yield` runs on startup; code
    after `yield` runs on shutdown.

    Startup order matters:
      1. Alembic migrations — apply any pending schema changes before touching the DB
      2. VectorStore — opens the PostgreSQL connection
      3. Embedder — loads the embedding model onto GPU (~2-5 seconds for bge-m3)
      4. HybridRetriever — wires vector store + embedder + optional reranker together
    """
    logger.info("SIP Document Analyzer starting up")

    # Run any pending Alembic migrations before the rest of startup touches the DB.
    # alembic.ini is at the project root; resolve relative to this file so the path
    # works regardless of the working directory the process was launched from.
    _alembic_cfg = AlembicConfig(str(Path(__file__).parent.parent / "alembic.ini"))
    alembic_command.upgrade(_alembic_cfg, "head")
    logger.info("Database migrations applied")

    vector_store = PGVectorStore()
    embedder = get_embedder()

    # Phase 4: reranker (optional — set RERANKER_ENABLED=false to bypass)
    reranker = get_reranker() if settings.reranker_enabled else None
    if reranker is None:
        logger.info("Reranker disabled — using RRF-only retrieval")

    # Phase 2: query pipeline
    llm_client = get_llm_client()
    retriever = HybridRetriever(
        vector_store=vector_store,
        embedder=embedder,
        reranker=reranker,
    )
    # Analytics store for retrieval event recording and dashboard queries.
    # Only instantiated when Langfuse is enabled — no overhead otherwise.
    analytics_store = None
    if settings.langfuse_enabled:
        from shared.db.analytics import AnalyticsStore
        analytics_store = AnalyticsStore()
        app.state.analytics_store = analytics_store

    app.state.vector_store = vector_store
    app.state.agent_service = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        vector_store=vector_store,
        analytics_store=analytics_store,
    )
    app.state.conversation_service = ConversationService(
        dsn=settings.database_url,
        llm_client=llm_client,
    )

    logger.info("SIP Document Analyzer ready")
    yield
    logger.info("SIP Document Analyzer shutting down")

    # Flush pending Langfuse events before the process exits.
    from shared.observability import shutdown_langfuse
    shutdown_langfuse()


app = FastAPI(
    title="SIP Document Analyzer",
    description="RAG-powered document analysis for environmental lawyers working with SIP documents",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",                              # query app (local dev)
        "http://localhost:5174",                              # ingestion app (local dev)
        "https://sipsquirrel.canopyhub.ai",                  # query app
        "https://ingester.canopyhub.ai",                     # ingestion app
        "https://canopyhub.ai",                              # root domain (redirects to sipsquirrel)
        "https://www.canopyhub.ai",                          # www subdomain
        "https://legal-document-analyzer-olive.vercel.app",  # query app (old — remove after cutover)
        "https://sip-squirrel-ingester.vercel.app",          # ingestion app (old — remove after cutover)
    ],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-Account-Id"],
)

# All API routes require a valid Cognito JWT Bearer token.
_auth = [Depends(require_auth)]
app.include_router(agent_api.router, prefix="/api", dependencies=_auth)
app.include_router(analytics_api.router, prefix="/api", dependencies=_auth)
app.include_router(conversations_api.router, prefix="/api", dependencies=_auth)
app.include_router(feedback_api.router, prefix="/api", dependencies=_auth)
app.include_router(voice_api.router, prefix="/api", dependencies=_auth)


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok"}


@app.get("/api/config")
async def get_config():
    """
    Runtime configuration for the query frontend.

    Public endpoint — no auth required. Returns feature flags that the
    frontend needs to decide which UI elements to render. Currently only
    exposes enable_feedback so the frontend can show/hide the feedback bar
    without a container rebuild.
    """
    import tomllib
    from pathlib import Path

    version = "0.0.0"
    for candidate in [Path("pyproject.toml"), Path(__file__).resolve().parents[1] / "pyproject.toml"]:
        if candidate.exists():
            with open(candidate, "rb") as f:
                version = tomllib.load(f)["project"]["version"]
            break

    return {
        "enable_feedback": settings.enable_feedback,
        "voice_input_enabled": settings.voice_input_enabled,
        "show_cost_in_ui": settings.show_cost_in_ui,
        "version": version,
    }
