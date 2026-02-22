"""
Document management API endpoints.

Provides REST endpoints for the document ingestion lifecycle:
  POST   /api/documents/upload     — Upload and ingest a PDF
  GET    /api/documents            — List all indexed documents
  DELETE /api/documents/{id}       — Remove a document from all stores

Architecture note:
  This module is the interface layer — it handles HTTP concerns (file upload,
  response codes, error formatting) and delegates all business logic to the
  IngestionService. Handlers should stay thin (~10 lines of logic each).

Dependency injection:
  _get_service() reads the IngestionService from app.state, which is populated
  during the FastAPI lifespan in main.py. This pattern keeps service initialization
  in one place (the lifespan) and makes the dependency easily override-able in tests.
"""

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status

from app.config import settings
from app.ingestion.ingestion_service import IngestionService
from app.models.schemas import (
    DocumentRecord,
    DocumentType,
    DocumentUploadResponse,
    ErrorResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])


# ── Dependency ─────────────────────────────────────────────────────────────────

def _get_service(request: Request) -> IngestionService:
    """
    FastAPI dependency that retrieves the IngestionService from application state.

    The service is initialized once during the lifespan in main.py and stored
    in app.state.ingestion_service. Tests can override this with:
        app.dependency_overrides[_get_service] = lambda: MockIngestionService()
    """
    return request.app.state.ingestion_service


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload and ingest a PDF document",
    description=(
        "Upload a PDF file and run it through the full ingestion pipeline "
        "(parse → chunk → embed → store). The document will be available for "
        "querying as soon as this endpoint returns."
    ),
    responses={
        422: {"model": ErrorResponse, "description": "Invalid file or parameters"},
        500: {"model": ErrorResponse, "description": "Ingestion pipeline failure"},
    },
)
async def upload_document(
    file: UploadFile = File(..., description="PDF document to ingest"),
    document_name: str | None = Form(
        None,
        description=(
            "Human-readable name used in citations (e.g. 'Hawaii SIP Appendix C'). "
            "Defaults to the filename stem if not provided."
        ),
    ),
    document_type: DocumentType = Form(
        DocumentType.UNKNOWN,
        description="Document classification for metadata tagging",
    ),
    service: IngestionService = Depends(_get_service),
) -> DocumentUploadResponse:
    """
    Upload a PDF and run the full ingestion pipeline.

    The file is saved to the upload directory, then processed synchronously
    in a thread pool (to avoid blocking the async event loop during GPU inference).
    """
    # Validate file type
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Only PDF files are accepted. Please upload a .pdf file.",
        )

    # Save the uploaded file to the upload directory.
    # We use the original filename — the document_id (UUID) is assigned by the
    # ingestion service so we don't need to prefix the file here.
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    file_path = upload_dir / file.filename
    content = await file.read()

    try:
        with open(file_path, "wb") as f:
            f.write(content)
        logger.info("Saved uploaded file: %s (%d bytes)", file_path, len(content))
    except OSError as exc:
        logger.error("Failed to save uploaded file %s: %s", file.filename, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save uploaded file: {exc}",
        )

    # Run the blocking ingestion pipeline in a thread pool.
    # asyncio.to_thread() is the modern Python 3.9+ equivalent of
    # loop.run_in_executor() — it runs a sync function without blocking the loop.
    try:
        result = await asyncio.to_thread(
            service.ingest_document,
            file_path=file_path,
            document_name=document_name,
            document_type=document_type,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )
    except Exception as exc:
        logger.exception("Ingestion pipeline failed for %s", file.filename)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Ingestion failed: {exc}",
        )

    return result


@router.get(
    "",
    response_model=list[DocumentRecord],
    summary="List all indexed documents",
    description="Return a summary record for every document that has been ingested.",
)
async def list_documents(
    service: IngestionService = Depends(_get_service),
) -> list[DocumentRecord]:
    """Return a lightweight record for every indexed document."""
    return service.list_documents()


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a document",
    description=(
        "Remove a document and all its chunks from the vector store and BM25 index. "
        "This cannot be undone — the document must be re-uploaded to query it again."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def delete_document(
    document_id: str,
    service: IngestionService = Depends(_get_service),
) -> None:
    """
    Delete a document and all its stored chunks.

    Does not delete the original PDF file from the upload directory.
    """
    # Verify the document exists before attempting deletion
    documents = service.list_documents()
    if not any(doc.document_id == document_id for doc in documents):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {document_id!r} not found.",
        )

    service.delete_document(document_id)
