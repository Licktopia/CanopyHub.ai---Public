"""
FastAPI application entry point.

Run with: uvicorn app.main:app --reload --port 8000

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

from fastapi import FastAPI

from app.api import documents
from app.db.bm25_index import BM25Index
from app.db.vector_store import ChromaVectorStore
from app.ingestion.embedder import get_embedder
from app.ingestion.ingestion_service import IngestionService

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
      2. BM25Index — loads the pickled corpus from disk (fast)
      3. Embedder — loads the embedding model onto GPU (~2-5 seconds for bge-m3)
      4. IngestionService — wraps the above three, wired together here
    """
    logger.info("SIP Document Analyzer starting up")

    vector_store = ChromaVectorStore()
    bm25_index = BM25Index()
    embedder = get_embedder()

    app.state.ingestion_service = IngestionService(
        vector_store=vector_store,
        bm25_index=bm25_index,
        embedder=embedder,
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

app.include_router(documents.router, prefix="/api")

# Phase 2: query router will be added here
# from app.api import queries
# app.include_router(queries.router, prefix="/api")


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok"}
