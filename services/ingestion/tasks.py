"""
Celery tasks for the ingestion pipeline.

Each task wraps a single IngestionService.ingest_document() call. The task
reports progress via self.update_state() (PROGRESS state) so the query API can
poll the job status using AsyncResult without needing in-memory job dictionaries.

Design notes:
  - Each task instantiates its own IngestionService with fresh dependencies.
    Worker processes are long-lived but tasks should be stateless, so we create
    new service instances per task rather than sharing a module-level singleton.
  - BM25Index is updated in-place by ingestion and persisted to disk via the
    shared volume mount — the query service picks it up on the next restart or
    index reload.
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
from pathlib import Path

from services.ingestion.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, name="services.ingestion.tasks.ingest_document")
def ingest_document_task(
    self,
    file_path: str,
    document_name: str | None,
    document_type: str,
    document_id: str,
    bundle_id: str | None,
    bundle_role: str | None,
    role: str | None,
    description: str | None,
) -> dict:
    """
    Celery task that runs the full ingestion pipeline for one PDF document.

    All parameters are serialised as JSON (Celery requirement), so complex types
    are passed as strings and reconstructed here. DocumentType and BundleRole are
    reconstructed from their string values before passing to IngestionService.

    Args:
        file_path:     Absolute path to the uploaded PDF on shared storage.
        document_name: Human-readable citation name for the document.
        document_type: DocumentType enum value as a string.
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
    from packages.shared.config import settings
    from packages.shared.db.bm25_index import BM25Index
    from packages.shared.db.vector_store import ChromaVectorStore
    from packages.shared.embedder.embedder import get_embedder
    from packages.shared.models.schemas import BundleRole as BundleRoleEnum, DocumentType
    from services.ingestion.entity_extractor import EntityExtractor
    from services.ingestion.ingestion_service import IngestionService

    logger.info(
        "ingest_document_task started: document_id=%s file=%s", document_id, file_path
    )

    vector_store = ChromaVectorStore()
    bm25_index = BM25Index()
    embedder = get_embedder()
    entity_extractor = EntityExtractor() if settings.entity_extraction_enabled else None
    service = IngestionService(vector_store, bm25_index, embedder, entity_extractor)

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
        document_type=DocumentType(document_type),
        document_id=document_id,
        on_progress=on_progress,
        bundle_id=bundle_id,
        bundle_role=BundleRoleEnum(bundle_role) if bundle_role else None,
        role=role,
        description=description,
    )

    logger.info("ingest_document_task complete: document_id=%s", document_id)
    return {"status": "complete", "document_id": document_id}
