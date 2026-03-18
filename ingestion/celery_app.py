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
from celery.schedules import crontab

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

# Nightly cleanup: delete superseded bundles past the retention window.
# Requires a Celery Beat scheduler running alongside the worker:
#   celery -A ingestion.celery_app beat --loglevel=info
celery_app.conf.beat_schedule = {
    "purge-expired-bundles": {
        "task": "ingestion.tasks.purge_expired_bundles",
        # 2 AM UTC nightly — low-traffic window, avoids overlap with business hours.
        "schedule": crontab(hour=2, minute=0),
    },
}

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # STARTED state lets the API distinguish "waiting in queue" from "running".
    task_track_started=True,
    # Clean up result records after 24 hours to prevent unbounded Redis growth.
    result_expires=86400,
    # Keep the broker (task queue) connection alive during long ingestion jobs.
    # Without keepalive, AWS VPC and NAT gateway drop idle TCP connections after
    # ~350 seconds, causing "Connection to Redis lost" mid-task. TCP keepalive
    # sends periodic probes so the connection is never truly idle.
    broker_transport_options={
        "socket_keepalive": True,
        "socket_connect_timeout": 30,
        "health_check_interval": 30,
    },
    # Same keepalive settings for the result backend (separate Redis connection
    # used to write PROGRESS/SUCCESS/FAILURE state back to Redis).
    result_backend_transport_options={
        "socket_keepalive": True,
        "socket_connect_timeout": 30,
        "health_check_interval": 30,
    },
    # Retry broker connection on startup (already default True in Celery 5, but
    # explicit here to document intent).
    broker_connection_retry_on_startup=True,
    # With acks_late=True, each worker must hold at most one reserved task at a
    # time. The default prefetch multiplier (4) allows a worker to reserve up to
    # 4 tasks before executing them — so with 2 workers and 2 jobs, one worker
    # can grab both tasks and run them sequentially while the other sits idle.
    # Setting this to 1 enforces fair distribution: each worker only picks up a
    # new task when it has finished its current one, so 2 workers = 2 parallel jobs.
    worker_prefetch_multiplier=1,
)
