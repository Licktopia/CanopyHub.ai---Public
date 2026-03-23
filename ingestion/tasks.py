"""
Celery tasks for the ingestion pipeline.

Each task wraps a single IngestionService.ingest_document() call. The task
reports progress via self.update_state() (PROGRESS state) so the query API can
poll the job status using AsyncResult without needing in-memory job dictionaries.

Design notes:
  - Each task instantiates its own IngestionService with fresh dependencies.
    Worker processes are long-lived but tasks should be stateless, so we create
    new service instances per task rather than sharing a module-level singleton.
  - Full-text search is handled by a PostgreSQL tsvector generated column on
    the chunks table — no separate index step; the DB maintains it automatically.
  - on_progress maps pipeline stages to Celery PROGRESS state updates, which
    replaces the previous in-memory app.state.ingestion_jobs dict.

State transitions visible to the query API:
    PENDING  → task is in the queue, not yet picked up by a worker
    STARTED  → worker picked it up (requires task_track_started=True)
    PROGRESS → worker is actively running; meta contains stage details
    SUCCESS  → ingestion complete; result contains {"status": "complete", ...}
    FAILURE  → unhandled exception; result.info is the exception
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ingestion.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(
    bind=True,
    name="ingestion.tasks.ingest_document",
    acks_late=True,
    reject_on_worker_lost=True,
)
def ingest_document_task(
    self,
    file_path: str,
    document_name: str | None,
    document_id: str,
    bundle_id: str | None,
    bundle_role: str | None,
    role: str | None,
    description: str | None,
) -> dict:
    """
    Celery task that runs the full ingestion pipeline for one PDF document.

    All parameters are serialised as JSON (Celery requirement), so complex types
    are passed as strings and reconstructed here. BundleRole is reconstructed from
    its string value before passing to IngestionService.

    Args:
        file_path:     Absolute path to the uploaded PDF on shared storage.
        document_name: Human-readable citation name for the document.
        document_id:   Pre-assigned UUID (matches the job_id returned to the caller).
        bundle_id:     Optional bundle UUID to assign the document to.
        bundle_role:   BundleRole enum value as a string, if bundle_id is set.
        role:          Free-text role label within the bundle.
        description:   Optional longer description for the document.

    Returns:
        Dict with {"status": "complete", "document_id": <id>} on success.

    Raises:
        Any exception from IngestionService.ingest_document() propagates to
        Celery's FAILURE state and is accessible via AsyncResult.info.
    """
    # Lazy imports — these are only needed when the task runs, not at import time.
    # This keeps Celery worker startup fast and avoids importing heavy ML deps
    # (sentence-transformers, torch) in the query API process.
    from shared.config import settings
    from shared.db.vector_store import PGVectorStore
    from shared.embedder.embedder import get_embedder
    from shared.models.schemas import BundleRole as BundleRoleEnum
    from ingestion.entity_extractor import EntityExtractor
    from ingestion.ingestion_service import IngestionService

    logger.info(
        "ingest_document_task started: document_id=%s file=%s", document_id, file_path
    )

    vector_store = PGVectorStore()

    # ── Idempotency guard ────────────────────────────────────────────────
    # With acks_late=True, Celery may redeliver the task if the worker
    # crashes after completing but before ACKing.  Check whether this
    # document was already ingested to avoid double-processing (and
    # double cost).
    existing = vector_store.get_document_chunks(document_id)
    if existing:
        logger.warning(
            "ingest_document_task skipped (already ingested): document_id=%s "
            "(%d chunks exist)",
            document_id,
            len(existing),
        )
        return {"status": "complete", "document_id": document_id, "skipped": True}

    from shared.db.analytics import AnalyticsStore
    embedder = get_embedder()
    entity_extractor = EntityExtractor() if settings.entity_extraction_enabled else None
    analytics_store = AnalyticsStore()
    from ingestion.citation_extractor import CitationExtractor
    citation_extractor = CitationExtractor()
    service = IngestionService(
        vector_store, embedder, entity_extractor,
        analytics_store=analytics_store,
        citation_extractor=citation_extractor,
    )

    def on_progress(status_val: str, label: str, progress: int = 0, total: int = 0) -> None:
        """Forward pipeline stage updates to Celery PROGRESS state."""
        self.update_state(
            state="PROGRESS",
            meta={
                "status": status_val,
                "stage_label": label,
                "progress": progress,
                "total": total,
            },
        )

    service.ingest_document(
        file_path=Path(file_path),
        document_name=document_name,
        document_id=document_id,
        on_progress=on_progress,
        bundle_id=bundle_id,
        bundle_role=BundleRoleEnum(bundle_role) if bundle_role else None,
        role=role,
        description=description,
        celery_task_id=self.request.id,
    )

    logger.info("ingest_document_task complete: document_id=%s", document_id)
    return {"status": "complete", "document_id": document_id}


@celery_app.task(name="ingestion.tasks.purge_expired_bundles")
def purge_expired_bundles() -> dict:
    """
    Delete superseded bundles whose retention period has elapsed.

    Runs nightly via Celery Beat (registered in celery_app.py). Safe:
      - bundle_documents rows are CASCADE-deleted with the bundle.
      - conversations.bundle_id is SET NULL on bundle deletion — they survive
        as read-only research archives with JSONB citation snapshots intact.
      - Documents that belong to other bundles are NOT deleted.

    Returns a dict with counts for monitoring/logging.
    """
    from shared.config import settings
    from shared.db.vector_store import PGVectorStore
    from shared.embedder.embedder import get_embedder
    from ingestion.ingestion_service import IngestionService

    vector_store = PGVectorStore()
    embedder = get_embedder()
    service = IngestionService(vector_store, embedder, entity_extractor=None)

    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.bundle_retention_days)
    expired = vector_store.list_expired_bundles(cutoff)

    deleted_count = 0
    error_count = 0
    for bundle_id in expired:
        try:
            logger.info(
                "Purging expired bundle %s (superseded >%d days ago)",
                bundle_id,
                settings.bundle_retention_days,
            )
            service.delete_bundle(bundle_id, delete_documents=True)
            deleted_count += 1
        except Exception:
            logger.exception("Failed to purge bundle %s", bundle_id)
            error_count += 1

    logger.info(
        "purge_expired_bundles complete: deleted=%d errors=%d", deleted_count, error_count
    )
    return {"deleted": deleted_count, "errors": error_count}
