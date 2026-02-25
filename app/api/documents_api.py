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
  immediately with a job_id and runs the pipeline in a background asyncio task.
  The frontend polls GET /jobs/{job_id} every 2 s to show stage + progress.

Dependency injection:
  _get_service() reads the IngestionService from app.state, which is populated
  during the FastAPI lifespan in main.py.
"""

import asyncio
import logging
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse

from app.config import settings
from app.ingestion.ingestion_service import IngestionService
from app.models.schemas import (
    AssignDocumentRequest,
    BundleRole,
    DocumentRecord,
    DocumentType,
    ErrorResponse,
    IngestionJobResponse,
    IngestionJobStatus,
    UploadAcceptedResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])


# ── Dependency ─────────────────────────────────────────────────────────────────

def _get_service(request: Request) -> IngestionService:
    return request.app.state.ingestion_service


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_job(job_id: str, document_id: str, filename: str) -> dict:
    """Create a fresh job dict for the in-memory registry."""
    return {
        "job_id":          job_id,
        "document_id":     document_id,
        "filename":        filename,
        "status":          IngestionJobStatus.QUEUED,
        "stage_label":     "Queued",
        "progress":        0,
        "total":           0,
        "started_at":      time.time(),
        "elapsed_seconds": 0.0,
        "error":           None,
    }


def _job_to_response(job: dict) -> IngestionJobResponse:
    return IngestionJobResponse(
        job_id=job["job_id"],
        document_id=job["document_id"],
        filename=job["filename"],
        status=job["status"],
        stage_label=job["stage_label"],
        progress=job["progress"],
        total=job["total"],
        elapsed_seconds=job["elapsed_seconds"],
        error=job["error"],
    )


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post(
    "/upload",
    response_model=UploadAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload and ingest a PDF document",
    description=(
        "Save the PDF and start the ingestion pipeline in the background. "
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
    document_type: DocumentType = Form(DocumentType.UNKNOWN),
    # Optional bundle assignment — when provided, bundle_role is required.
    bundle_id: str | None = Form(None),
    bundle_role: BundleRole | None = Form(None),
    role: str | None = Form(None),
    description: str | None = Form(None),
    service: IngestionService = Depends(_get_service),
) -> UploadAcceptedResponse:
    """Save the PDF and start background ingestion, optionally into a bundle."""
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only PDF files are accepted.",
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

    # Create job entry
    job_id = str(uuid.uuid4())
    document_id = str(uuid.uuid4())
    job = _make_job(job_id, document_id, file.filename)
    request.app.state.ingestion_jobs[job_id] = job

    def update(status_val: str, label: str, progress: int = 0, total: int = 0) -> None:
        """Thread-safe dict update — CPython GIL makes individual key writes atomic."""
        job["status"] = status_val
        job["stage_label"] = label
        job["progress"] = progress
        job["total"] = total
        job["elapsed_seconds"] = time.time() - job["started_at"]

    async def run_ingestion() -> None:
        try:
            await asyncio.to_thread(
                service.ingest_document,
                file_path=file_path,
                document_name=document_name,
                document_type=document_type,
                document_id=document_id,
                on_progress=update,
                bundle_id=bundle_id,
                bundle_role=bundle_role,
                role=role,
                description=description,
            )
            update(IngestionJobStatus.COMPLETE, "Ingestion complete")
            logger.info("Background ingestion complete: %s (job=%s)", file.filename, job_id)
        except Exception as exc:
            logger.exception("Background ingestion failed: %s (job=%s)", file.filename, job_id)
            update(IngestionJobStatus.ERROR, f"Error: {exc}")

    asyncio.create_task(run_ingestion())

    return UploadAcceptedResponse(
        job_id=job_id,
        document_id=document_id,
        filename=file.filename,
    )


@router.get(
    "/jobs/{job_id}",
    response_model=IngestionJobResponse,
    summary="Poll ingestion job progress",
    description="Returns the current stage, progress, and elapsed time for a background ingestion job.",
    responses={
        404: {"model": ErrorResponse, "description": "Job not found"},
    },
)
async def get_job(job_id: str, request: Request) -> IngestionJobResponse:
    """Return current progress for a background ingestion job."""
    job = request.app.state.ingestion_jobs.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id!r} not found.",
        )
    # Keep elapsed_seconds current even between progress updates
    if job["status"] not in (IngestionJobStatus.COMPLETE, IngestionJobStatus.ERROR):
        job["elapsed_seconds"] = time.time() - job["started_at"]
    return _job_to_response(job)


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
            detail=f"PDF file for document {document_id!r} not found on disk.",
        )
    return FileResponse(path=str(file_path), media_type="application/pdf")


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
) -> None:
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    service.delete_document(document_id)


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
) -> DocumentRecord:
    """Remove a document from its bundle."""
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )
    return service.remove_document_from_bundle(document_id)
