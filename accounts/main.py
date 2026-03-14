"""
Accounts service FastAPI entry point.

Handles user profile management: GET/PATCH /api/me, future admin endpoints.
Runs on port 8002.

Run with: uvicorn accounts.main:app --reload --port 8002
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
import sentry_sdk
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from shared.config import settings
from shared.logging_config import configure_logging

configure_logging("accounts")

if settings.sentry_dsn:
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        traces_sample_rate=0.1,
    )

from accounts.api import user_api

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize accounts service resources.

    Startup:
      1. Run any pending Alembic migrations
    """
    logger.info("Accounts service starting up")

    _alembic_cfg = AlembicConfig(str(Path(__file__).parent.parent / "alembic.ini"))
    alembic_command.upgrade(_alembic_cfg, "head")
    logger.info("Database migrations applied")

    logger.info("Accounts service ready")
    yield
    logger.info("Accounts service shutting down")


app = FastAPI(
    title="SIP Document Analyzer — Accounts Service",
    description="User account management for the SIP Document Analyzer",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",                              # query app (local dev)
        "http://localhost:5174",                              # ingestion app (local dev)
        "http://localhost:5175",                              # landing page (local dev)
        "https://canopyhub.ai",                               # landing page
        "https://www.canopyhub.ai",                           # www subdomain
        "https://sipsquirrel.canopyhub.ai",                   # query app
        "https://ingester.canopyhub.ai",                      # ingestion app
    ],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-Account-Id"],
)

# User profile endpoints require auth (handled by require_auth inside each endpoint).
app.include_router(user_api.router, prefix="/api")


@app.get("/health")
async def health_check():
    """Basic health check endpoint."""
    return {"status": "ok"}
