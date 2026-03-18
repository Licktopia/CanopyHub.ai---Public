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
from shared.models.schemas import BundleRecord, CreateBundleRequest, ErrorResponse, SupersedeBundleRequest, UpdateBundleRequest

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
    bundle = service.create_bundle(
        title=body.title,
        program=body.program.value,
        is_draft=body.is_draft,
        predecessor_bundle_id=body.predecessor_bundle_id,
    )
    logger.info(
        "Created bundle %s (%r, program=%s, is_draft=%s)",
        bundle.bundle_id, bundle.title, body.program, body.is_draft,
    )
    return bundle


@router.get(
    "",
    response_model=list[BundleRecord],
    summary="List document bundles",
    description=(
        "Returns active non-draft bundles by default. "
        "Pass ?include_superseded=true to include archived bundles. "
        "Pass ?include_drafts=true to include draft bundles (ingestion UI only)."
    ),
)
async def list_bundles(
    include_superseded: bool = Query(
        default=False,
        description="Include superseded (archived) bundles in the response.",
    ),
    include_drafts: bool = Query(
        default=False,
        description="Include draft bundles (only for the ingestion UI).",
    ),
    service: IngestionService = Depends(_get_service),
) -> list[BundleRecord]:
    """Return bundles with member documents."""
    return service.list_bundles(include_superseded=include_superseded, include_drafts=include_drafts)


@router.get(
    "/{bundle_id}",
    response_model=BundleRecord,
    summary="Get a single bundle by ID",
    description="Returns a bundle regardless of whether it is active, archived, or a draft.",
    responses={
        404: {"model": ErrorResponse, "description": "Bundle not found"},
    },
)
async def get_bundle(
    bundle_id: str,
    service: IngestionService = Depends(_get_service),
) -> BundleRecord:
    """Return a single bundle by its ID."""
    bundles = service.list_bundles(include_superseded=True, include_drafts=True)
    bundle = next((b for b in bundles if b.bundle_id == bundle_id), None)
    if bundle is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bundle {bundle_id!r} not found.",
        )
    return bundle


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
    bundles = service.list_bundles(include_superseded=True, include_drafts=True)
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


@router.post(
    "/{bundle_id}/supersede",
    response_model=BundleRecord,
    summary="Mark a bundle as superseded by a newer version",
    description=(
        "Sets superseded_at = now() and superseded_by on the old bundle, and "
        "increments the new bundle's version to old.version + 1. "
        "Call this after creating a replacement bundle and assigning its documents. "
        "Idempotent: if already superseded by the same target, returns 200."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Bundle not found"},
        409: {"model": ErrorResponse, "description": "Bundle already superseded by a different bundle"},
        422: {"model": ErrorResponse, "description": "Cannot supersede a bundle with itself"},
    },
)
async def supersede_bundle(
    bundle_id: str,
    body: SupersedeBundleRequest,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> BundleRecord:
    """Mark bundle_id as superseded by body.superseded_by."""
    if bundle_id == body.superseded_by:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A bundle cannot supersede itself.",
        )
    try:
        return service.supersede_bundle(
            old_bundle_id=bundle_id,
            new_bundle_id=body.superseded_by,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        # Already superseded by a different bundle.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.post(
    "/{bundle_id}/promote",
    response_model=BundleRecord,
    summary="Promote a draft bundle to live",
    description=(
        "Clears is_draft on the bundle so it becomes visible in the query app. "
        "If the bundle has a predecessor_bundle_id set, that bundle is automatically "
        "superseded (archived) and the new bundle's version is incremented."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Bundle not found"},
        409: {"model": ErrorResponse, "description": "Bundle is not a draft"},
    },
)
async def promote_bundle(
    bundle_id: str,
    service: IngestionService = Depends(_get_service),
    _dm=Depends(require_document_manager),
) -> BundleRecord:
    """Promote a draft bundle to live status."""
    try:
        return service.promote_bundle(draft_bundle_id=bundle_id)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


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
    bundles = service.list_bundles(include_superseded=True, include_drafts=True)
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
