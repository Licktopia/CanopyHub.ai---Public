"""
Ingestion service FastAPI entry point.

Handles document and bundle management: upload, list, delete, bundle assignment.
Ingestion pipeline runs as a Celery worker (see Dockerfile.worker); this service
dispatches tasks to that worker and polls job status.

Run with: uvicorn ingestion.main:app --reload --port 8001
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
import sentry_sdk
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from shared.auth import require_document_manager
from shared.config import settings
from shared.logging_config import configure_logging

configure_logging("ingestion")

if settings.sentry_dsn:
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        traces_sample_rate=0.1,
    )

from ingestion.api import bundles_api, documents_api
from ingestion.entity_extractor import EntityExtractor
from ingestion.ingestion_service import IngestionService
from shared.db.vector_store import PGVectorStore
from shared.embedder.embedder import get_embedder

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Initialize shared resources needed by the ingestion API.

    The IngestionService is used by the API for synchronous operations
    (list, delete, bundle assignment, document registry reads). The actual
    ingestion pipeline runs in the Celery worker — this service only
    dispatches tasks and reads registry state.

    Startup order:
      1. VectorStore — opens the PostgreSQL connection
      2. Embedder — not used for retrieval here, but IngestionService requires it
      3. EntityExtractor — optional; controls whether entity indexing runs
      4. IngestionService — wired together
    """
    logger.info("Ingestion service starting up")

    # Run any pending Alembic migrations before touching the DB.
    _alembic_cfg = AlembicConfig(str(Path(__file__).parent.parent / "alembic.ini"))
    alembic_command.upgrade(_alembic_cfg, "head")
    logger.info("Database migrations applied")

    vector_store = PGVectorStore()
    embedder = get_embedder()

    entity_extractor = EntityExtractor() if settings.entity_extraction_enabled else None
    if entity_extractor is None:
        logger.info("Entity extraction disabled")

    from ingestion.citation_extractor import CitationExtractor
    citation_extractor = CitationExtractor()

    app.state.ingestion_service = IngestionService(
        vector_store=vector_store,
        embedder=embedder,
        entity_extractor=entity_extractor,
        citation_extractor=citation_extractor,
    )

    logger.info("Ingestion service ready")
    yield
    logger.info("Ingestion service shutting down")

    from shared.observability import shutdown_langfuse
    shutdown_langfuse()


app = FastAPI(
    title="SIP Document Analyzer — Ingestion Service",
    description="Document and bundle management for the SIP Document Analyzer",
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

# All endpoints require authentication. Write operations additionally require
# document manager access — enforced per-endpoint via require_document_manager.
from shared.auth import require_auth
_auth = [Depends(require_auth)]
app.include_router(documents_api.router, prefix="/api", dependencies=_auth)
app.include_router(bundles_api.router, prefix="/api", dependencies=_auth)


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok"}
