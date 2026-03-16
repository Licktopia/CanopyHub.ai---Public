"""
Bundle management API endpoints.

Provides REST endpoints for the document bundle lifecycle:
  POST   /api/bundles               — Create a new empty bundle
  GET    /api/bundles               — List all bundles with their member documents
  DELETE /api/bundles/{bundle_id}   — Delete a bundle (keep or delete its documents)

A bundle groups related PDFs that together constitute a single logical filing
(main SIP + appendices + EPA actions). Bundle-scoped queries retrieve from all
member documents and use the master document's abbreviations exclusively.

Dependency injection:
  _get_service() reads the IngestionService from app.state, which is populated
  during the FastAPI lifespan in main.py.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from ingestion.ingestion_service import IngestionService
from shared.auth import require_document_manager
from shared.config import settings
from shared.models.schemas import BundleRecord, CreateBundleRequest, ErrorResponse, UpdateBundleRequest

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/bundles", tags=["bundles"])


# ── Dependency ─────────────────────────────────────────────────────────────────

def _get_service(request: Request) -> IngestionService:
    return request.app.state.ingestion_service


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post(
    "",
    response_model=BundleRecord,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new document bundle",
    description=(
        "Create an empty named bundle. Documents can then be assigned to it via "
        "PUT /api/documents/{document_id}/bundle."
    ),
    responses={
        422: {"model": ErrorResponse, "description": "Missing required fields"},
    },
)
async def create_bundle(
    body: CreateBundleRequest,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> BundleRecord:
    """Create a new empty bundle."""
    bundle = service.create_bundle(title=body.title, program=body.program.value)
    logger.info("Created bundle %s (%r, program=%s)", bundle.bundle_id, bundle.title, body.program)
    return bundle


@router.get(
    "",
    response_model=list[BundleRecord],
    summary="List all document bundles",
    description="Returns all bundles, each hydrated with their member documents.",
)
async def list_bundles(
    service: IngestionService = Depends(_get_service),
) -> list[BundleRecord]:
    """Return all bundles with member documents."""
    return service.list_bundles()


@router.patch(
    "/{bundle_id}",
    response_model=BundleRecord,
    summary="Rename a bundle",
    responses={
        404: {"model": ErrorResponse, "description": "Bundle not found"},
    },
)
async def update_bundle(
    bundle_id: str,
    body: UpdateBundleRequest,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> BundleRecord:
    """Rename a bundle."""
    bundles = service.list_bundles()
    if not any(b.bundle_id == bundle_id for b in bundles):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bundle {bundle_id!r} not found.",
        )
    return service.update_bundle(
        bundle_id=bundle_id,
        title=body.title,
        program=body.program.value if body.program else None,
    )


@router.delete(
    "/{bundle_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a bundle",
    description=(
        "Delete a bundle. By default, member documents become standalone and are preserved. "
        "Set ?delete_documents=true to also delete all member documents from all stores."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Bundle not found"},
    },
)
async def delete_bundle(
    bundle_id: str,
    delete_documents: bool = Query(
        default=False,
        description="If true, delete all member documents as well as the bundle.",
    ),
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> None:
    """Delete a bundle, optionally deleting all its member documents."""
    bundles = service.list_bundles()
    if not any(b.bundle_id == bundle_id for b in bundles):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bundle {bundle_id!r} not found.",
        )
    if bundle_id in settings.protected_bundle_id_list:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This bundle is used for the tutorial and cannot be removed.",
        )
    service.delete_bundle(bundle_id=bundle_id, delete_documents=delete_documents)
