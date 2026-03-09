"""
Celery application for the ingestion service.

The ingestion pipeline (PDF parsing, chunking, embedding, entity extraction)
runs as Celery tasks rather than asyncio background tasks. This separates
long-running CPU/IO work from the FastAPI event loop and makes ingestion jobs:
  - Persistent: survive query-service restarts
  - Pollable: AsyncResult lets the query API report status without in-memory state
  - Scalable: workers can run on separate machines or be scaled horizontally

Broker and result backend: Redis (same server, two logical purposes).
  - Broker: task queue — the query API sends task messages here
  - Backend: result store — workers write status/result here; API polls it

Usage:
    Start a worker:
        celery -A services.ingestion.celery_app worker --loglevel=info

    Poll status from the query API:
        from celery.result import AsyncResult
        from ingestion.celery_app import celery_app
        result = AsyncResult(job_id, app=celery_app)
"""

import sentry_sdk
from celery import Celery

from shared.config import settings
from shared.logging_config import configure_logging

configure_logging("worker")

if settings.sentry_dsn:
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        traces_sample_rate=0.1,
    )


celery_app = Celery(
    "sip-ingestion",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["ingestion.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # STARTED state lets the API distinguish "waiting in queue" from "running".
    task_track_started=True,
    # Clean up result records after 24 hours to prevent unbounded Redis growth.
    result_expires=86400,
)
