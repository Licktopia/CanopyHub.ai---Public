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
import sys
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

# ── Logging configuration ──────────────────────────────────────────────────────
# uvicorn configures only its own loggers; the root logger defaults to WARNING
# with no handlers, so all our logger.info() calls in app.* would be dropped.
# We add our own handler on the "app" namespace logger so progress is visible.
_app_logger = logging.getLogger("services")
if not _app_logger.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter(
        "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    ))
    _app_logger.addHandler(_h)
    _app_logger.setLevel(logging.INFO)
    _app_logger.propagate = False  # don't double-log if root ever gets a handler

# Silence noisy third-party libraries
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("sentence_transformers").setLevel(logging.WARNING)
# ──────────────────────────────────────────────────────────────────────────────
from fastapi.middleware.cors import CORSMiddleware

from query.api import agent_api, auth_api, bundles_api, documents_api, queries_api
from query.auth import require_auth
from shared.config import settings
from shared.db.bm25_index import BM25Index
from shared.db.vector_store import PGVectorStore
from shared.embedder.embedder import get_embedder
from ingestion.entity_extractor import EntityExtractor
from ingestion.ingestion_service import IngestionService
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
      1. VectorStore — opens the ChromaDB connection (fast, just opens files)
      2. BM25Index(skip_load=True) — skips the pickle; corpus is empty until step 3
      3. rebuild_from_vector_store() — fetches all chunks from ChromaDB to fill BM25
      4. Embedder — loads the embedding model onto GPU (~2-5 seconds for bge-m3)
      5. IngestionService — wraps the above, wired together here
    """
    logger.info("SIP Document Analyzer starting up")

    vector_store = PGVectorStore()
    # skip_load=True: the query service never uses the pickle — it always
    # rebuilds BM25 from ChromaDB immediately below. Skipping the pickle load
    # avoids deserializing a potentially large file only to discard it.
    bm25_index = BM25Index(skip_load=True)
    bm25_index.rebuild_from_vector_store(vector_store)
    embedder = get_embedder()

    # Phase 4: entity extraction (optional — set ENTITY_EXTRACTION_ENABLED=false to bypass)
    entity_extractor = EntityExtractor() if settings.entity_extraction_enabled else None
    if entity_extractor is None:
        logger.info("Entity extraction disabled — skipping entity indexing during ingestion")

    app.state.ingestion_service = IngestionService(
        vector_store=vector_store,
        bm25_index=bm25_index,
        embedder=embedder,
        entity_extractor=entity_extractor,
    )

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
        "http://localhost:5173",  # query app (local dev)
        "http://localhost:5174",  # ingestion app (local dev)
        "https://legal-document-analyzer-olive.vercel.app",  # query app (production)
        "https://sip-squirrel-ingester.vercel.app",          # ingestion app (production)
    ],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)

# Auth router is public — no require_auth dependency.
app.include_router(auth_api.router, prefix="/api")

# All other API routes require a valid JWT Bearer token.
_auth = [Depends(require_auth)]
app.include_router(documents_api.router, prefix="/api", dependencies=_auth)
app.include_router(queries_api.router, prefix="/api", dependencies=_auth)
app.include_router(bundles_api.router, prefix="/api", dependencies=_auth)
app.include_router(agent_api.router, prefix="/api", dependencies=_auth)


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok"}
