"""
Document management API endpoints.

Provides REST endpoints for the document ingestion lifecycle:
  POST   /api/documents/upload              — Upload a PDF; returns 202 immediately
  GET    /api/documents/jobs/{job_id}       — Poll ingestion progress
  GET    /api/documents                     — List all indexed documents
  GET    /api/documents/{id}/file           — Serve the raw PDF
  DELETE /api/documents/{id}               — Remove a document from all stores
  PUT    /api/documents/{id}/bundle        — Assign document to a bundle
  DELETE /api/documents/{id}/bundle        — Remove document from its bundle

Architecture note:
  Ingestion is long-running (minutes for large SIPs), so POST /upload returns
  immediately with a job_id and dispatches a Celery task that runs in the worker
  process. The frontend polls GET /jobs/{job_id} every 2 s to show stage + progress.
  Job status is polled via Celery AsyncResult (Redis backend). Job metadata
  (filename, document_id, started_at) is stored in Redis at key job_meta:{job_id}
  at dispatch time, since AsyncResult does not retain task kwargs.

Dependency injection:
  _get_service() reads the IngestionService from app.state, which is populated
  during the FastAPI lifespan in main.py.
"""

import json
import logging
import time
import uuid
from pathlib import Path

import redis as redis_module
from celery.result import AsyncResult
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, Response

from shared.auth import require_document_manager
from shared.config import settings
from ingestion.celery_app import celery_app
from ingestion.ingestion_service import IngestionService
from ingestion.tasks import ingest_document_task
from shared.models.schemas import (
    AssignDocumentRequest,
    BundleRole,
    CitationMetadata,
    DocumentRecord,
    ErrorResponse,
    IngestionJobResponse,
    IngestionJobStatus,
    QualityNotesUpdate,
    UpdateDocumentRequest,
    UploadAcceptedResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])

# Redis TTL for job metadata entries (24 hours — matches Celery result_expires).
_JOB_META_TTL_SECONDS = 86400

# If a non-terminal job has been running longer than this, treat it as stale.
# When a deploy kills a worker mid-task, the Celery result backend retains the
# last PROGRESS state indefinitely. Without a staleness threshold the frontend
# would poll a frozen progress bar forever. 30 minutes is well above the worst-
# case ingestion time (~10–15 min for a 300-page SIP with entity extraction).
_STALE_JOB_THRESHOLD_SECONDS = 1800  # 30 minutes


# ── Dependency ─────────────────────────────────────────────────────────────────

def _get_service(request: Request) -> IngestionService:
    return request.app.state.ingestion_service


# ── Redis job metadata helpers ─────────────────────────────────────────────────

_redis_client: redis_module.Redis | None = None


def _get_redis() -> redis_module.Redis:
    """
    Return a lazily-initialised Redis client.

    Uses the REDIS_URL from settings so the same config works for both local dev
    (redis://localhost:6379/0) and Docker Compose (redis://redis:6379/0).
    """
    global _redis_client
    if _redis_client is None:
        # health_check_interval sends a PING every 30 s on idle connections,
        # preventing AWS VPC from silently dropping the TCP connection during
        # long gaps between uploads (which would cause .delay() to hang → 504).
        _redis_client = redis_module.Redis.from_url(
            settings.redis_url,
            socket_keepalive=True,
            health_check_interval=30,
        )
    return _redis_client


def _store_job_meta(
    job_id: str,
    document_id: str,
    filename: str,
    *,
    file_path: str | None = None,
    document_name: str | None = None,
    bundle_id: str | None = None,
    bundle_role: str | None = None,
    role: str | None = None,
    description: str | None = None,
) -> None:
    """Persist job metadata so get_job and retry can return/reuse them for any Celery state."""
    payload = json.dumps({
        "document_id": document_id,
        "filename": filename,
        "started_at": time.time(),
        # Upload params stored for retry support.
        "file_path": file_path,
        "document_name": document_name,
        "bundle_id": bundle_id,
        "bundle_role": bundle_role,
        "role": role,
        "description": description,
    })
    _get_redis().setex(f"job_meta:{job_id}", _JOB_META_TTL_SECONDS, payload)


def _load_job_meta(job_id: str) -> dict | None:
    """Retrieve stored job metadata, or None if the key has expired / never existed."""
    raw = _get_redis().get(f"job_meta:{job_id}")
    if raw is None:
        return None
    return json.loads(raw)


# ── Celery state → IngestionJobResponse ───────────────────────────────────────

def _celery_result_to_response(
    job_id: str,
    result: AsyncResult,
    meta: dict | None,
) -> IngestionJobResponse:
    """
    Map a Celery AsyncResult + stored metadata to an IngestionJobResponse.

    Celery state transitions:
      PENDING  → queued (not yet picked up by a worker)
      STARTED  → parsing (worker started but no PROGRESS update yet)
      PROGRESS → active pipeline stage (info dict from on_progress callback)
      SUCCESS  → complete
      FAILURE  → error

    Args:
        job_id:  The Celery task ID (== our job_id).
        result:  AsyncResult object for this task.
        meta:    Stored job metadata dict from Redis (may be None for very old jobs).
    """
    document_id = (meta or {}).get("document_id", "")
    filename = (meta or {}).get("filename", "")
    started_at = (meta or {}).get("started_at", time.time())
    elapsed = time.time() - started_at

    state = result.state
    info = result.info or {}

    if state == "PENDING":
        return IngestionJobResponse(
            job_id=job_id,
            document_id=document_id,
            filename=filename,
            status=IngestionJobStatus.QUEUED,
            stage_label="Queued",
            progress=0,
            total=0,
            elapsed_seconds=elapsed,
            error=None,
        )

    # Staleness detection: if the worker was killed mid-task (e.g. by a deploy),
    # the Celery result backend retains the last PROGRESS/STARTED state forever.
    # If elapsed time exceeds the threshold, report the job as failed so the
    # frontend shows cancel/retry instead of a frozen progress bar.
    if state in ("PROGRESS", "STARTED") and elapsed > _STALE_JOB_THRESHOLD_SECONDS:
        return IngestionJobResponse(
            job_id=job_id,
            document_id=document_id,
            filename=filename,
            status=IngestionJobStatus.ERROR,
            stage_label="Error",
            progress=0,
            total=0,
            elapsed_seconds=elapsed,
            error=(
                f"Job appears stale — no completion after {int(elapsed // 60)} minutes. "
                "The worker may have been interrupted. Use retry to re-run."
            ),
        )

    if state == "STARTED":
        return IngestionJobResponse(
            job_id=job_id,
            document_id=document_id,
            filename=filename,
            status=IngestionJobStatus.PARSING,
            stage_label="Starting",
            progress=0,
            total=0,
            elapsed_seconds=elapsed,
            error=None,
        )

    if state == "PROGRESS":
        # info is the meta dict from self.update_state(..., meta={...})
        return IngestionJobResponse(
            job_id=job_id,
            document_id=document_id,
            filename=filename,
            status=info.get("status", IngestionJobStatus.PARSING),
            stage_label=info.get("stage_label", ""),
            progress=info.get("progress", 0),
            total=info.get("total", 0),
            elapsed_seconds=elapsed,
            error=None,
        )

    if state == "SUCCESS":
        result_data = result.result or {}
        return IngestionJobResponse(
            job_id=job_id,
            document_id=result_data.get("document_id", document_id),
            filename=filename,
            status=IngestionJobStatus.COMPLETE,
            stage_label="Ingestion complete",
            progress=0,
            total=0,
            elapsed_seconds=elapsed,
            error=None,
        )

    # FAILURE (or any unrecognised state)
    error_msg = str(info) if info else "Unknown error"
    return IngestionJobResponse(
        job_id=job_id,
        document_id=document_id,
        filename=filename,
        status=IngestionJobStatus.ERROR,
        stage_label="Error",
        progress=0,
        total=0,
        elapsed_seconds=elapsed,
        error=error_msg,
    )


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post(
    "/upload",
    response_model=UploadAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload and ingest a PDF document",
    description=(
        "Save the PDF and dispatch the ingestion pipeline as a Celery task. "
        "Returns immediately with a job_id — poll GET /documents/jobs/{job_id} "
        "for progress updates. Optionally assign to a bundle at upload time."
    ),
    responses={
        422: {"model": ErrorResponse, "description": "Invalid file or parameters"},
    },
)
async def upload_document(
    request: Request,
    file: UploadFile = File(..., description="PDF document to ingest"),
    document_name: str | None = Form(None),
    # Optional bundle assignment — when provided, bundle_role is required.
    bundle_id: str | None = Form(None),
    bundle_role: BundleRole | None = Form(None),
    role: str | None = Form(None),
    description: str | None = Form(None),
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> UploadAcceptedResponse:
    """Save the file and dispatch a Celery ingestion task, optionally into a bundle."""
    _ALLOWED_EXTENSIONS = (".pdf", ".xlsx")
    if not file.filename or not any(file.filename.lower().endswith(ext) for ext in _ALLOWED_EXTENSIONS):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only PDF (.pdf) and Excel (.xlsx) files are accepted.",
        )

    if bundle_id and not bundle_role:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="bundle_role is required when bundle_id is provided.",
        )

    # Save to disk
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_path = upload_dir / file.filename
    content = await file.read()
    try:
        with open(file_path, "wb") as f:
            f.write(content)
        logger.info("Saved uploaded file: %s (%d bytes)", file_path, len(content))
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save uploaded file: {exc}",
        )

    # Dispatch Celery task — returns immediately; ingestion runs in worker process
    document_id = str(uuid.uuid4())
    celery_result = ingest_document_task.delay(
        file_path=str(file_path),
        document_name=document_name,
        document_id=document_id,
        bundle_id=bundle_id,
        bundle_role=bundle_role.value if bundle_role else None,
        role=role,
        description=description,
    )
    job_id = celery_result.id  # Celery task ID is the canonical job_id

    # Persist filename + document_id + upload params so get_job can return them
    # for all Celery states and retry can re-dispatch with the same parameters.
    _store_job_meta(
        job_id,
        document_id,
        file.filename,
        file_path=str(file_path),
        document_name=document_name,
        bundle_id=bundle_id,
        bundle_role=bundle_role.value if bundle_role else None,
        role=role,
        description=description,
    )

    logger.info("Ingestion task dispatched: job_id=%s document_id=%s file=%s",
                job_id, document_id, file.filename)

    return UploadAcceptedResponse(
        job_id=job_id,
        document_id=document_id,
        filename=file.filename,
    )


@router.get(
    "/jobs/{job_id}",
    response_model=IngestionJobResponse,
    summary="Poll ingestion job progress",
    description="Returns the current stage, progress, and elapsed time for an ingestion job.",
    responses={
        404: {"model": ErrorResponse, "description": "Job not found"},
    },
)
async def get_job(job_id: str) -> IngestionJobResponse:
    """Return current progress for a Celery ingestion task."""
    result = AsyncResult(job_id, app=celery_app)
    meta = _load_job_meta(job_id)

    # PENDING can mean "never existed" or "genuinely queued" — distinguish via Redis metadata.
    # If there's no metadata entry, the job_id was never registered by this API.
    if result.state == "PENDING" and meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id!r} not found.",
        )

    return _celery_result_to_response(job_id, result, meta)


@router.post(
    "/jobs/{job_id}/cancel",
    summary="Cancel a running ingestion job",
    description=(
        "Revoke the Celery task (sends SIGTERM to the worker) and clean up Redis "
        "metadata. The job will transition to 'error' status with a cancellation message."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Job not found"},
    },
)
async def cancel_job(
    job_id: str,
    _dm=Depends(require_document_manager),
) -> dict:
    """Revoke a Celery task and mark it as cancelled."""
    meta = _load_job_meta(job_id)
    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id!r} not found.",
        )

    # Revoke with terminate=True sends SIGTERM to the worker running this task.
    celery_app.control.revoke(job_id, terminate=True)

    # Overwrite the Celery result so polling returns an error state immediately
    # rather than a stale PROGRESS state.
    result = AsyncResult(job_id, app=celery_app)
    result.backend.store_result(
        job_id,
        result=None,
        state="FAILURE",
        traceback="Job cancelled by user.",
    )

    logger.info("Cancelled ingestion job: job_id=%s", job_id)
    return {"status": "cancelled", "job_id": job_id}


@router.post(
    "/jobs/{job_id}/retry",
    response_model=UploadAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed or stuck ingestion job",
    description=(
        "Re-dispatch the ingestion pipeline for a job that failed or got stuck. "
        "Uses the original upload parameters stored in Redis. The original file "
        "must still exist on disk. Returns a new job_id."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Job not found or file missing"},
    },
)
async def retry_job(
    job_id: str,
    _dm=Depends(require_document_manager),
) -> UploadAcceptedResponse:
    """Re-dispatch ingestion for a previously uploaded file."""
    meta = _load_job_meta(job_id)
    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id!r} not found — metadata may have expired.",
        )

    file_path = meta.get("file_path")
    if not file_path or not Path(file_path).exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Original file no longer exists on disk. Please re-upload.",
        )

    # Generate a fresh document_id for the retry.
    document_id = str(uuid.uuid4())

    celery_result = ingest_document_task.delay(
        file_path=file_path,
        document_name=meta.get("document_name"),
        document_id=document_id,
        bundle_id=meta.get("bundle_id"),
        bundle_role=meta.get("bundle_role"),
        role=meta.get("role"),
        description=meta.get("description"),
    )
    new_job_id = celery_result.id

    # Store metadata for the new job.
    _store_job_meta(
        new_job_id,
        document_id,
        meta["filename"],
        file_path=file_path,
        document_name=meta.get("document_name"),
        bundle_id=meta.get("bundle_id"),
        bundle_role=meta.get("bundle_role"),
        role=meta.get("role"),
        description=meta.get("description"),
    )

    logger.info(
        "Retried ingestion job: old_job_id=%s new_job_id=%s document_id=%s",
        job_id, new_job_id, document_id,
    )

    return UploadAcceptedResponse(
        job_id=new_job_id,
        document_id=document_id,
        filename=meta["filename"],
    )


@router.get(
    "",
    response_model=list[DocumentRecord],
    summary="List all indexed documents",
)
async def list_documents(
    service: IngestionService = Depends(_get_service),
) -> list[DocumentRecord]:
    return service.list_documents()


@router.get(
    "/{document_id}/file",
    summary="Serve the raw PDF file for in-browser viewing",
    description=(
        "Returns the original PDF binary so the frontend can embed it in an iframe. "
        "The caller can append a #page=N URL fragment to open at a specific page."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document or file not found"},
    },
)
async def get_document_file(
    document_id: str,
    service: IngestionService = Depends(_get_service),
) -> FileResponse:
    """Serve the raw PDF for the given document_id."""
    docs = service.list_documents()
    record = next((d for d in docs if d.document_id == document_id), None)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    file_path = Path(settings.upload_dir) / record.filename
    if not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File for document {document_id!r} not found on disk.",
        )
    media_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if file_path.suffix.lower() == ".xlsx"
        else "application/pdf"
    )
    # Files are immutable once uploaded — tell the browser to cache for 1 hour.
    # "private" ensures CDN/proxy nodes don't cache JWT-gated responses.
    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600, immutable"},
    )


@router.get(
    "/{document_id}/pages/{page_number}/image",
    summary="Render a single PDF page as a PNG image",
    description=(
        "Server-side page rendering using PyMuPDF. Used as a fallback when PDF.js "
        "cannot render certain pages (e.g. JPEG 2000 images with indexed colorspace)."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document, file, or page not found"},
    },
)
async def get_page_image(
    document_id: str,
    page_number: int,
    service: IngestionService = Depends(_get_service),
) -> Response:
    """Render PDF page *page_number* (1-indexed) as a PNG image."""
    import fitz  # PyMuPDF — imported here to avoid top-level dep in the API module

    docs = service.list_documents()
    record = next((d for d in docs if d.document_id == document_id), None)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    file_path = Path(settings.upload_dir) / record.filename
    if not file_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"File for document {document_id!r} not found on disk.",
        )
    if file_path.suffix.lower() != ".pdf":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Page image rendering is only supported for PDF documents.",
        )
    with fitz.open(str(file_path)) as pdf:
        if page_number < 1 or page_number > len(pdf):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Page {page_number} out of range (1–{len(pdf)}).",
            )
        page = pdf[page_number - 1]
        # 2× zoom produces sharp text at typical viewer widths (~600–800 px).
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        image_bytes = pix.tobytes(output="png")

    return Response(
        content=image_bytes,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=3600, immutable"},
    )


@router.get(
    "/{document_id}/sections",
    summary="Get section outline for a document",
    description=(
        "Returns the section outline reconstructed from chunk section_title metadata. "
        "Works for all documents, including those without a formal TOC — font-based "
        "header detection still populates section titles during parsing."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def get_document_sections(
    document_id: str,
    service: IngestionService = Depends(_get_service),
) -> list[dict]:
    """Return the section outline for a document."""
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    return service.get_document_sections(document_id)


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a document",
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def delete_document(
    document_id: str,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> None:
    documents = service.list_documents()
    doc = next((d for d in documents if d.document_id == document_id), None)
    if doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    doc_bundle_ids = {
        b.bundle_id
        for b in service.list_bundles(include_superseded=True)
        if any(d.document_id == document_id for d in b.documents)
    }
    if doc_bundle_ids & set(settings.protected_bundle_id_list):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This document is part of the tutorial bundle and cannot be removed.",
        )
    service.delete_document(document_id)


@router.patch(
    "/{document_id}",
    response_model=DocumentRecord,
    summary="Update document name or role label",
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def update_document(
    document_id: str,
    body: UpdateDocumentRequest,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> DocumentRecord:
    """Update a document's display name and/or role label."""
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    return service.update_document_name(
        document_id=document_id,
        document_name=body.document_name,
        description=body.description,
    )


@router.put(
    "/{document_id}/bundle",
    response_model=DocumentRecord,
    summary="Assign a document to a bundle",
    description=(
        "Assign or reassign a document to a bundle with a specified structural role. "
        "Updates the document registry and all ChromaDB chunk metadata in-place — "
        "no re-embedding required. Enforces the one-master-per-bundle rule."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
        409: {"model": ErrorResponse, "description": "Bundle already has a master document"},
    },
)
async def assign_to_bundle(
    document_id: str,
    body: AssignDocumentRequest,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> DocumentRecord:
    """Assign a document to a bundle."""
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    try:
        return service.assign_document_to_bundle(
            document_id=document_id,
            bundle_id=body.bundle_id,
            bundle_role=body.bundle_role,
            role=body.role,
            description=body.description,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )


@router.delete(
    "/{document_id}/bundle",
    response_model=DocumentRecord,
    summary="Remove a document from its bundle",
    description=(
        "Make a document standalone by clearing its bundle assignment. "
        "The document data (chunks, embeddings) is preserved — only the bundle "
        "association is removed."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def remove_from_bundle(
    document_id: str,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> DocumentRecord:
    """Remove a document from its bundle."""
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    return service.remove_document_from_bundle(document_id)


@router.patch(
    "/{document_id}/quality",
    response_model=DocumentRecord,
    summary="Update per-signal quality note dismissals",
    description=(
        "Merge per-signal dismissal entries into the document's quality_notes. "
        "Only the signal keys present in the request body are updated; all other "
        "existing entries are preserved. Pass dismissed=true with an optional note "
        "to acknowledge a warning, or dismissed=false to reactivate it."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def update_quality_notes(
    document_id: str,
    body: QualityNotesUpdate,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> DocumentRecord:
    """Dismiss (or reactivate) one or more quality signal warnings for a document."""
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    # Convert Pydantic models to plain dicts for the JSON merge.
    signals_dict = {k: v.model_dump() for k, v in body.signals.items()}
    service.update_quality_notes(document_id, signals_dict)
    # Re-fetch so the response reflects the merged state.
    updated = next(
        doc for doc in service.list_documents() if doc.document_id == document_id
    )
    return updated


@router.patch(
    "/{document_id}/citation-metadata",
    response_model=DocumentRecord,
    summary="Update citation metadata for a document",
    description=(
        "Replace the Bluebook citation metadata on a document. Used by the "
        "ingestion UI after a lawyer reviews and corrects auto-extracted fields."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def update_citation_metadata(
    document_id: str,
    body: CitationMetadata,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> DocumentRecord:
    """Store validated Bluebook citation metadata on a document."""
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    service.update_citation_metadata(document_id, body)
    updated = next(
        doc for doc in service.list_documents() if doc.document_id == document_id
    )
    return updated
