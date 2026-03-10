"""
FastAPI application entry point.

Run with: uvicorn query.main:app --reload --port 8000

Lifespan:
  Heavy resources (embedding model, ChromaDB, BM25 index) are initialized once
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

from query.api import agent_api, auth_api, feedback_api, queries_api
from shared.auth import require_auth
from shared.db.bm25_index import BM25Index
from shared.db.vector_store import PGVectorStore
from shared.embedder.embedder import get_embedder
from query.agent_service import AgentService
from query.llm import get_llm_client
from query.query_service import QueryService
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
      3. BM25Index(skip_load=True) — skips the pickle; corpus is empty until step 4
      4. rebuild_from_vector_store() — fetches all chunks from PostgreSQL to fill BM25
      5. Embedder — loads the embedding model onto GPU (~2-5 seconds for bge-m3)
      6. IngestionService — wraps the above, wired together here
    """
    logger.info("SIP Document Analyzer starting up")

    # Run any pending Alembic migrations before the rest of startup touches the DB.
    # alembic.ini is at the project root; resolve relative to this file so the path
    # works regardless of the working directory the process was launched from.
    _alembic_cfg = AlembicConfig(str(Path(__file__).parent.parent / "alembic.ini"))
    alembic_command.upgrade(_alembic_cfg, "head")
    logger.info("Database migrations applied")

    vector_store = PGVectorStore()
    # skip_load=True: the query service never uses the pickle — it always
    # rebuilds BM25 from ChromaDB immediately below. Skipping the pickle load
    # avoids deserializing a potentially large file only to discard it.
    bm25_index = BM25Index(skip_load=True)
    bm25_index.rebuild_from_vector_store(vector_store)
    embedder = get_embedder()

    # Phase 4: reranker (optional — set RERANKER_ENABLED=false to bypass)
    reranker = get_reranker() if settings.reranker_enabled else None
    if reranker is None:
        logger.info("Reranker disabled — using RRF-only retrieval")

    # Phase 2: query pipeline
    llm_client = get_llm_client()
    retriever = HybridRetriever(
        vector_store=vector_store,
        bm25_index=bm25_index,
        embedder=embedder,
        reranker=reranker,
    )
    app.state.query_service = QueryService(
        retriever=retriever,
        llm_client=llm_client,
        vector_store=vector_store,
    )

    # Phase 4: agentic query brain
    app.state.agent_service = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        vector_store=vector_store,
    )

    logger.info("SIP Document Analyzer ready")
    yield
    logger.info("SIP Document Analyzer shutting down")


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
    allow_headers=["Content-Type", "Authorization"],
)

# Auth router is public — no require_auth dependency.
app.include_router(auth_api.router, prefix="/api")

# All other API routes require a valid JWT Bearer token.
_auth = [Depends(require_auth)]
app.include_router(queries_api.router, prefix="/api", dependencies=_auth)
app.include_router(agent_api.router, prefix="/api", dependencies=_auth)
app.include_router(feedback_api.router, prefix="/api", dependencies=_auth)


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
    return {"enable_feedback": settings.enable_feedback}
