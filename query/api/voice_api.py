"""
Voice input API endpoint.

Provides GET /api/voice/token — issues a short-lived Deepgram token so the
browser can open a WebSocket directly to Deepgram Nova-3 for real-time
speech-to-text transcription. Audio never passes through our backend.

Why browser-direct:
  Proxying audio through our backend would add latency, waste ECS bandwidth,
  and complicate streaming. Deepgram's short-lived token system was designed
  for exactly this browser-direct WebSocket pattern.

Token TTL (30 seconds):
  The token only needs to stay valid long enough to open the WebSocket — once
  the connection is established the session is unlimited. 30 seconds is the
  Deepgram-recommended TTL and provides adequate headroom for slow connections.

Keyterm assembly:
  The endpoint also assembles and returns the keyterm list for Deepgram's
  Keyterm Prompting feature. This keeps all vocabulary logic on the backend —
  the frontend passes keyterms through verbatim when opening the WebSocket.
  See _assemble_keyterms() for the static + dynamic assembly logic.

Behavior when disabled:
  If VOICE_INPUT_ENABLED=false, the endpoint returns 503. The frontend also
  checks /api/config and hides the mic button entirely — this is a
  belt-and-suspenders guard for direct API calls.
"""

import logging
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from shared.auth import CurrentUser, require_auth
from shared.config import settings
from shared.db.vector_store import PGVectorStore
from query.domain_context import format_keyterms

logger = logging.getLogger(__name__)

router = APIRouter(tags=["voice"])

# Deepgram REST API base URL for key management.
_DEEPGRAM_API_BASE = "https://api.deepgram.com/v1"

# Short-lived token TTL in seconds. Long enough to open the WebSocket;
# short enough that a leaked token is nearly useless to an attacker.
_TOKEN_TTL_SECONDS = 30

# Default program used for keyterm loading when no bundle scope is provided.
# Ensures voice input has useful vocabulary even for standalone document queries.
_DEFAULT_PROGRAM = "regional_haze"

# Deepgram's documented cap: 100 keyterms / 500 tokens per session.
_MAX_KEYTERMS = 100


class VoiceTokenResponse(BaseModel):
    """Response from GET /api/voice/token."""

    token: str
    expires_in: int
    keyterms: list[str]


@router.get("/voice/token", response_model=VoiceTokenResponse)
async def get_voice_token(
    document_id: UUID | None = Query(default=None),
    bundle_id: UUID | None = Query(default=None),
    document_ids: list[UUID] | None = Query(default=None),
    user: CurrentUser = Depends(require_auth),
) -> VoiceTokenResponse:
    """
    Issue a short-lived Deepgram token for browser-direct WebSocket streaming.

    The browser uses the returned token to open a WebSocket to Deepgram Nova-3
    and stream audio directly. The token expires in 30 seconds — enough to
    establish the connection — but the session itself is unlimited once open.

    Also assembles and returns the keyterm list for Deepgram's Keyterm
    Prompting feature, combining a static base of environmental law vocabulary
    with dynamic terms from the document/bundle abbreviation glossary.

    Scope priority (pass at most one):
        bundle_id    — uses the bundle master document's abbreviation glossary.
        document_id  — uses that document's glossary; falls back to the bundle
                       master if the document itself has no abbreviations.
        document_ids — merges abbreviations across all selected documents; falls
                       back to the bundle master if they share one and the merge
                       is empty.

    Returns:
        VoiceTokenResponse with token, expires_in, and assembled keyterms.

    Raises:
        503: Voice input is not enabled (VOICE_INPUT_ENABLED=false).
        502: Deepgram API call failed.
    """
    if not settings.voice_input_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Voice input is not enabled.",
        )

    token = await _create_deepgram_token()

    # Resolve bundle program for program-aware keyterm loading.
    program: str = _DEFAULT_PROGRAM
    if bundle_id is not None or document_id is not None or document_ids:
        try:
            store = PGVectorStore()
            program = _resolve_program(store, document_id, bundle_id, document_ids)
        except Exception:
            logger.warning(
                "Failed to resolve program for voice keyterms — using default %r",
                _DEFAULT_PROGRAM,
                exc_info=True,
            )

    keyterms = _assemble_keyterms(
        document_id=document_id,
        bundle_id=bundle_id,
        document_ids=document_ids,
        program=program,
    )

    return VoiceTokenResponse(
        token=token,
        expires_in=_TOKEN_TTL_SECONDS,
        keyterms=keyterms,
    )


async def _create_deepgram_token() -> str:
    """
    Call the Deepgram key management API to create a short-lived token.

    Scoped to usage:write only — the minimum permission needed to open a
    streaming WebSocket. The project ID identifies which Deepgram project
    the usage is billed to.

    Returns:
        The short-lived token string.

    Raises:
        HTTPException 502 if Deepgram returns an error.
    """
    url = f"{_DEEPGRAM_API_BASE}/projects/{settings.deepgram_project_id}/keys"

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                url,
                headers={"Authorization": f"Token {settings.deepgram_api_key}"},
                json={
                    "comment": "voice-input-session",
                    "scopes": ["usage:write"],
                    "time_to_live_in_seconds": _TOKEN_TTL_SECONDS,
                },
                timeout=10.0,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            logger.error(
                "Deepgram key creation failed: status=%d body=%s",
                e.response.status_code,
                e.response.text,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to create voice session. Please try again.",
            )
        except httpx.RequestError as e:
            logger.error("Deepgram key creation request error: %s", e)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to reach voice service. Please try again.",
            )

    data = response.json()
    return data["key"]


def _assemble_keyterms(
    document_id: UUID | None,
    bundle_id: UUID | None,
    document_ids: list[UUID] | None,
    program: str = _DEFAULT_PROGRAM,
) -> list[str]:
    """
    Assemble the keyterm list for Deepgram Keyterm Prompting.

    Combines two layers:
      1. Program keyterms (loaded from query/domain/programs/{program}/keyterms.yaml)
         — environmental law vocabulary for the specific regulatory program.
      2. Dynamic — abbreviation keys fetched from PostgreSQL based on scope,
         prioritized by mishear risk and deduplicated against the program base.

    Abbreviation resolution strategy:
      bundle_id    → master document abbreviations.
      document_id  → that document's abbreviations; if empty, falls back to the
                     bundle master (the document may be an appendix with no
                     abbreviation section of its own).
      document_ids → merged abbreviations across all selected documents; if
                     empty and all docs share one bundle, falls back to that
                     bundle's master abbreviations.

    Returns:
        List of keyterm strings, capped at _MAX_KEYTERMS (Deepgram's limit).
    """
    base_keyterms = format_keyterms(program)
    keyterms: list[str] = list(base_keyterms)
    static_lower = {t.lower() for t in base_keyterms}
    remaining_slots = _MAX_KEYTERMS - len(keyterms)

    no_scope = document_id is None and bundle_id is None and not document_ids
    if remaining_slots <= 0 or no_scope:
        return keyterms

    try:
        store = PGVectorStore()
        abbreviations = _fetch_abbreviations(store, document_id, bundle_id, document_ids)
    except Exception:
        logger.warning(
            "Failed to fetch abbreviations for voice keyterms "
            "(document_id=%s, bundle_id=%s, document_ids=%s) — using static base only",
            document_id,
            bundle_id,
            document_ids,
            exc_info=True,
        )
        return keyterms

    if not abbreviations:
        return keyterms

    # Prioritize abbreviations by mishear risk:
    #   Tier 1 — all-caps, 2–6 chars (e.g. NGS, FCPP, CEMS)
    #   Tier 2 — mixed-case, 2–6 chars (e.g. dv)
    #   Tier 3 — longer abbreviations and facility short names
    # Within each tier, prefer shorter strings (more likely to be misrecognized).
    def _priority(abbrev: str) -> tuple[int, int]:
        length = len(abbrev)
        if abbrev.isupper() and 2 <= length <= 6:
            return (0, length)
        if length <= 6:
            return (1, length)
        return (2, length)

    candidates = sorted(abbreviations.keys(), key=_priority)

    for abbrev in candidates:
        if remaining_slots <= 0:
            break
        if abbrev.lower() in static_lower:
            continue
        keyterms.append(abbrev)
        static_lower.add(abbrev.lower())
        remaining_slots -= 1

    return keyterms


def _resolve_program(
    store: PGVectorStore,
    document_id: UUID | None,
    bundle_id: UUID | None,
    document_ids: list[UUID] | None,
) -> str:
    """
    Resolve the regulatory program for the given document scope.

    Looks up the bundle associated with the scope and returns its program slug.
    Falls back to _DEFAULT_PROGRAM if no bundle is found or the bundle has no
    program set.
    """
    resolved_bundle_id: str | None = None

    if bundle_id is not None:
        resolved_bundle_id = str(bundle_id)
    elif document_id is not None:
        resolved_bundle_id = store.get_document_bundle_id(str(document_id))
    elif document_ids:
        # If all selected documents share one bundle, use that bundle's program.
        bundle_ids: set[str] = set()
        for doc_id in document_ids:
            bid = store.get_document_bundle_id(str(doc_id))
            if bid:
                bundle_ids.add(bid)
        if len(bundle_ids) == 1:
            resolved_bundle_id = bundle_ids.pop()

    if resolved_bundle_id:
        bundle = store.get_bundle(resolved_bundle_id)
        if bundle and bundle.program:
            return bundle.program

    return _DEFAULT_PROGRAM


def _fetch_abbreviations(
    store: PGVectorStore,
    document_id: UUID | None,
    bundle_id: UUID | None,
    document_ids: list[UUID] | None,
) -> dict[str, str]:
    """
    Fetch document abbreviations from PostgreSQL based on scope, with fallbacks.

    Separated from _assemble_keyterms so the DB logic is easy to test in isolation.
    """
    if bundle_id is not None:
        # Bundle scope: always use the master document's abbreviation glossary.
        master_id = store.get_bundle_master_document_id(str(bundle_id))
        if not master_id:
            return {}
        return store.get_document_abbreviations(master_id)

    if document_id is not None:
        # Single document: fetch its abbreviations first.
        abbreviations = store.get_document_abbreviations(str(document_id))
        if abbreviations:
            return abbreviations
        # Document has no abbreviations (common for appendices) — fall back to
        # the bundle master so the user still gets the filing's vocabulary.
        parent_bundle_id = store.get_document_bundle_id(str(document_id))
        if not parent_bundle_id:
            return {}
        master_id = store.get_bundle_master_document_id(parent_bundle_id)
        if not master_id:
            return {}
        return store.get_document_abbreviations(master_id)

    if document_ids:
        # Multi-document scope: merge abbreviations across all selected docs.
        abbreviations = store.get_documents_abbreviations([str(d) for d in document_ids])
        if abbreviations:
            return abbreviations
        # All selected docs have no abbreviations — if they all share one bundle,
        # fall back to that bundle's master.
        parent_bundle_ids: set[str] = set()
        for doc_id in document_ids:
            bid = store.get_document_bundle_id(str(doc_id))
            if bid:
                parent_bundle_ids.add(bid)
        if len(parent_bundle_ids) != 1:
            return {}
        master_id = store.get_bundle_master_document_id(parent_bundle_ids.pop())
        if not master_id:
            return {}
        return store.get_document_abbreviations(master_id)

    return {}
