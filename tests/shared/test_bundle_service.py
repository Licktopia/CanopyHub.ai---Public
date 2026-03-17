"""
Tests for the Document Bundle feature (pgvector backend).

Coverage:
  - Bundle CRUD (create, list, get, delete)
  - assign_document_to_bundle: bundle_documents join table, one-master rule
  - remove_document_from_bundle: clears membership
  - delete_bundle: standalone mode (keep docs) vs delete-all mode
  - get_bundle_document_ids, get_bundle_master_document_id, get_document_bundle_id
  - get_document_all_bundle_ids: multi-bundle membership
  - Abbreviation resolution: bundle master, single doc, fallback
  - Retriever bundle filtering
  - Bundle versioning: supersede_bundle, list_bundles(include_superseded),
    list_expired_bundles

Tests require a running PostgreSQL + pgvector instance.
Set DATABASE_TEST_URL before running (see test_vector_store.py for setup instructions).

Run: uv run pytest tests/shared/test_bundle_service.py -v
"""

import math
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from shared.db.vector_store import PGVectorStore
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    EmbeddedChunk,
)

# ── Test database connection ───────────────────────────────────────────────────

_TEST_DB_URL = os.environ.get("DATABASE_TEST_URL", "")


@pytest.fixture(scope="session")
def db_url() -> str:
    if not _TEST_DB_URL:
        pytest.skip(
            "DATABASE_TEST_URL not set — skipping pgvector tests. "
            "Set it to a PostgreSQL + pgvector DSN to enable."
        )
    return _TEST_DB_URL


@pytest.fixture
def store(db_url: str) -> PGVectorStore:
    """Fresh PGVectorStore per test; tables truncated after each test."""
    s = PGVectorStore(dsn=db_url)
    yield s
    with s._db.cursor() as cur:
        cur.execute("DELETE FROM chunks")
        cur.execute("DELETE FROM documents")
        cur.execute("DELETE FROM bundles")
    s._db.commit()
    s.close()


# ── Helpers ────────────────────────────────────────────────────────────────────

EMBED_DIM = 1024  # must match vector(1024) column


def _unit_vec(*components: float) -> list[float]:
    """Return a unit-length 1024-dim vector. First N dims carry the given values; rest are zero."""
    padded = list(components) + [0.0] * (EMBED_DIM - len(components))
    mag = math.sqrt(sum(c * c for c in padded))
    return [c / mag for c in padded]


def _make_chunk(document_id: str = "doc1", text: str = "Some legal text", chunk_index: int = 0) -> DocumentChunk:
    return DocumentChunk(
        text=text,
        metadata=ChunkMetadata(
            document_id=document_id,
            document_name=f"Doc {document_id}",
            chunk_id=f"{document_id}_{chunk_index:04d}",
            page_numbers=[1],
            doc_page_numbers=["1"],
            section_title="Section 1",
            chunk_type=ChunkType.TEXT,
            token_count=10,
        ),
    )


def _make_embedded(
    document_id: str = "doc1",
    text: str = "Some legal text",
    chunk_index: int = 0,
    vec: list[float] | None = None,
) -> EmbeddedChunk:
    return EmbeddedChunk(
        chunk=_make_chunk(document_id, text, chunk_index),
        embedding=vec or _unit_vec(1.0, 0.0, 0.0, 0.0),
    )


def _register(
    store: PGVectorStore,
    document_id: str,
    filename: str = "test.pdf",
    abbreviations: dict | None = None,
) -> None:
    """Register a document with minimal metadata (satisfies FK for add_chunks)."""
    store.register_document(
        document_id=document_id,
        filename=filename,
        document_name=f"Doc {document_id[:6]}",
        page_count=10,
        chunk_count=1,
        abbreviations=abbreviations or {},
    )


# ── Bundle CRUD ────────────────────────────────────────────────────────────────

class TestBundleCRUD:
    def test_create_bundle_returns_record(self, store):
        bundle_id = str(uuid.uuid4())
        record = store.create_bundle(bundle_id=bundle_id, title="Hawaii 2024 SIP", program="regional_haze")

        assert record.bundle_id == bundle_id
        assert record.title == "Hawaii 2024 SIP"
        assert record.master_document_id is None
        assert record.documents == []
        assert record.created_at  # non-empty ISO string
        assert record.version == 1
        assert record.superseded_at is None
        assert record.superseded_by is None

    def test_list_bundles_empty(self, store):
        assert store.list_bundles() == []

    def test_list_bundles_returns_created(self, store):
        bid1 = str(uuid.uuid4())
        bid2 = str(uuid.uuid4())
        store.create_bundle(bid1, "Bundle A", "regional_haze")
        store.create_bundle(bid2, "Bundle B", "regional_haze")

        bundles = store.list_bundles()
        assert len(bundles) == 2
        assert {b.title for b in bundles} == {"Bundle A", "Bundle B"}

    def test_get_bundle_returns_record(self, store):
        bid = str(uuid.uuid4())
        store.create_bundle(bid, "Test Bundle", "regional_haze")
        record = store.get_bundle(bid)
        assert record is not None
        assert record.bundle_id == bid

    def test_get_bundle_returns_none_for_missing(self, store):
        assert store.get_bundle("nonexistent") is None

    def test_delete_bundle_removes_from_table(self, store):
        bid = str(uuid.uuid4())
        store.create_bundle(bid, "To Delete", "regional_haze")
        store.delete_bundle(bid)

        assert store.get_bundle(bid) is None
        assert len(store.list_bundles()) == 0


# ── assign_document_to_bundle ──────────────────────────────────────────────────

class TestAssignDocument:
    def test_assign_creates_membership(self, store):
        """assign_document_to_bundle writes to bundle_documents, visible via get_bundle()."""
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "My Bundle", "regional_haze")
        _register(store, doc_id)

        store.assign_document_to_bundle(doc_id, bid, "master", "Main SIP", None)

        bundle = store.get_bundle(bid)
        assert bundle is not None
        assert bundle.master_document_id == doc_id
        entry = next((d for d in bundle.documents if d.document_id == doc_id), None)
        assert entry is not None
        assert entry.bundle_role == "master"
        assert entry.role == "Main SIP"

    def test_assign_enforces_one_master(self, store):
        bid = str(uuid.uuid4())
        doc1 = str(uuid.uuid4())
        doc2 = str(uuid.uuid4())
        store.create_bundle(bid, "My Bundle", "regional_haze")
        _register(store, doc1)
        _register(store, doc2)

        store.assign_document_to_bundle(doc1, bid, "master", None, None)

        with pytest.raises(ValueError, match="already has a master"):
            store.assign_document_to_bundle(doc2, bid, "master", None, None)

    def test_reassign_same_master_is_idempotent(self, store):
        """Reassigning the same doc as master should not raise and updates role label."""
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)

        store.assign_document_to_bundle(doc_id, bid, "master", None, None)
        store.assign_document_to_bundle(doc_id, bid, "master", "Updated label", None)

        bundle = store.get_bundle(bid)
        entry = next(d for d in bundle.documents if d.document_id == doc_id)
        assert entry.role == "Updated label"

    def test_assign_unregistered_doc_raises(self, store):
        bid = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")

        with pytest.raises(KeyError):
            store.assign_document_to_bundle("nonexistent", bid, "supporting", None, None)

    def test_supporting_doc_with_description(self, store):
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)

        store.assign_document_to_bundle(
            doc_id, bid, "supporting", "EPA Proposal",
            "EPA's 2023 proposal to partially approve the Hawaii SIP.",
        )

        bundle = store.get_bundle(bid)
        entry = next(d for d in bundle.documents if d.document_id == doc_id)
        assert entry.bundle_role == "supporting"
        assert entry.role == "EPA Proposal"
        assert entry.description == "EPA's 2023 proposal to partially approve the Hawaii SIP."

    def test_assign_document_to_multiple_bundles(self, store):
        """A document can belong to more than one bundle (shared across versions)."""
        bid1 = str(uuid.uuid4())
        bid2 = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid1, "Bundle v1", "regional_haze")
        store.create_bundle(bid2, "Bundle v2", "regional_haze")
        _register(store, doc_id)

        store.assign_document_to_bundle(doc_id, bid1, "appendix", "Appendix A", None)
        store.assign_document_to_bundle(doc_id, bid2, "appendix", "Appendix A", None)

        all_bundle_ids = set(store.get_document_all_bundle_ids(doc_id))
        assert bid1 in all_bundle_ids
        assert bid2 in all_bundle_ids


# ── remove_document_from_bundle ────────────────────────────────────────────────

class TestRemoveDocument:
    def test_remove_deletes_membership(self, store):
        """After removal, document should no longer appear in bundle.documents."""
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", "Main SIP", None)

        store.remove_document_from_bundle(doc_id, bid)

        bundle = store.get_bundle(bid)
        assert not any(d.document_id == doc_id for d in bundle.documents)

    def test_remove_all_memberships_when_no_bundle_id(self, store):
        """remove_document_from_bundle(doc_id) with no bundle_id removes all memberships."""
        bid1 = str(uuid.uuid4())
        bid2 = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid1, "Bundle 1", "regional_haze")
        store.create_bundle(bid2, "Bundle 2", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid1, "master", None, None)
        store.assign_document_to_bundle(doc_id, bid2, "appendix", None, None)

        store.remove_document_from_bundle(doc_id)  # no bundle_id → remove all

        assert store.get_document_all_bundle_ids(doc_id) == []

    def test_remove_unregistered_raises(self, store):
        with pytest.raises(KeyError):
            store.remove_document_from_bundle("nonexistent")


# ── Lookup helpers ─────────────────────────────────────────────────────────────

class TestLookupHelpers:
    def test_get_bundle_document_ids(self, store):
        bid = str(uuid.uuid4())
        bid2 = str(uuid.uuid4())
        doc1 = str(uuid.uuid4())
        doc2 = str(uuid.uuid4())
        doc3 = str(uuid.uuid4())

        store.create_bundle(bid, "Bundle 1", "regional_haze")
        store.create_bundle(bid2, "Bundle 2", "regional_haze")
        _register(store, doc1)
        _register(store, doc2)
        _register(store, doc3)

        store.assign_document_to_bundle(doc1, bid, "master", None, None)
        store.assign_document_to_bundle(doc2, bid, "appendix", None, None)
        store.assign_document_to_bundle(doc3, bid2, "master", None, None)

        assert set(store.get_bundle_document_ids(bid)) == {doc1, doc2}

    def test_get_bundle_document_ids_empty_bundle(self, store):
        bid = str(uuid.uuid4())
        store.create_bundle(bid, "Empty Bundle", "regional_haze")
        assert store.get_bundle_document_ids(bid) == []

    def test_get_bundle_master_document_id(self, store):
        bid = str(uuid.uuid4())
        master_id = str(uuid.uuid4())
        appendix_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, master_id)
        _register(store, appendix_id)

        store.assign_document_to_bundle(master_id, bid, "master", None, None)
        store.assign_document_to_bundle(appendix_id, bid, "appendix", None, None)

        assert store.get_bundle_master_document_id(bid) == master_id

    def test_get_bundle_master_no_master_returns_none(self, store):
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "appendix", None, None)

        assert store.get_bundle_master_document_id(bid) is None

    def test_get_document_bundle_id(self, store):
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", None, None)

        assert store.get_document_bundle_id(doc_id) == bid

    def test_get_document_bundle_id_standalone(self, store):
        doc_id = str(uuid.uuid4())
        _register(store, doc_id)
        assert store.get_document_bundle_id(doc_id) is None

    def test_get_document_all_bundle_ids_returns_all(self, store):
        """A document shared across two bundles should appear in both."""
        bid1 = str(uuid.uuid4())
        bid2 = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid1, "v1", "regional_haze")
        store.create_bundle(bid2, "v2", "regional_haze")
        _register(store, doc_id)

        store.assign_document_to_bundle(doc_id, bid1, "appendix", None, None)
        store.assign_document_to_bundle(doc_id, bid2, "appendix", None, None)

        all_ids = set(store.get_document_all_bundle_ids(doc_id))
        assert all_ids == {bid1, bid2}

    def test_get_document_all_bundle_ids_standalone(self, store):
        doc_id = str(uuid.uuid4())
        _register(store, doc_id)
        assert store.get_document_all_bundle_ids(doc_id) == []

    def test_get_document_bundle_id_ignores_superseded(self, store):
        """get_document_bundle_id() should return the active bundle, not a superseded one."""
        old_bid = str(uuid.uuid4())
        new_bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(new_bid, "v2", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, old_bid, "master", None, None)
        store.assign_document_to_bundle(doc_id, new_bid, "master", None, None)

        store.supersede_bundle(old_bid, new_bid)

        assert store.get_document_bundle_id(doc_id) == new_bid


# ── Bundle listing with hydrated docs ─────────────────────────────────────────

class TestBundleHydration:
    def test_list_bundles_includes_member_docs(self, store):
        bid = str(uuid.uuid4())
        master_id = str(uuid.uuid4())
        appendix_id = str(uuid.uuid4())
        store.create_bundle(bid, "Hawaii 2024", "regional_haze")
        _register(store, master_id, "hawaii_sip.pdf")
        _register(store, appendix_id, "appendix_a.pdf")

        store.assign_document_to_bundle(master_id, bid, "master", "Main SIP", None)
        store.assign_document_to_bundle(appendix_id, bid, "appendix", "Appendix A", None)

        bundles = store.list_bundles()
        assert len(bundles) == 1
        bundle = bundles[0]
        assert bundle.master_document_id == master_id
        assert len(bundle.documents) == 2

        master_entry = next(d for d in bundle.documents if d.bundle_role == "master")
        assert master_entry.document_id == master_id
        assert master_entry.role == "Main SIP"

    def test_get_bundle_hydrates_docs(self, store):
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Test Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "supporting", "EPA Proposal", "EPA's 2023 proposal.")

        bundle = store.get_bundle(bid)
        assert bundle is not None
        assert len(bundle.documents) == 1
        entry = bundle.documents[0]
        assert entry.bundle_role == "supporting"
        assert entry.role == "EPA Proposal"
        assert entry.description == "EPA's 2023 proposal."


# ── delete_bundle integration ──────────────────────────────────────────────────

class TestDeleteBundle:
    def test_delete_bundle_keeps_standalone_docs(self, store):
        """Docs are not deleted when their bundle is deleted."""
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", None, None)

        store.delete_bundle(bid)

        docs = store.list_documents()
        assert any(d.document_id == doc_id for d in docs)
        assert store.get_bundle(bid) is None

    def test_delete_bundle_removes_memberships(self, store):
        """bundle_documents rows for the deleted bundle should be gone."""
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", None, None)

        store.delete_bundle(bid)

        assert store.get_document_all_bundle_ids(doc_id) == []

    def test_delete_bundle_removes_entry(self, store):
        bid = str(uuid.uuid4())
        store.create_bundle(bid, "Temp Bundle", "regional_haze")
        store.delete_bundle(bid)

        assert store.get_bundle(bid) is None
        assert len(store.list_bundles()) == 0


# ── Abbreviation resolution ────────────────────────────────────────────────────

class TestAbbreviationResolution:
    def test_bundle_uses_master_abbreviations(self, store):
        """Abbreviations come from the master doc, not from appendices."""
        bid = str(uuid.uuid4())
        master_id = str(uuid.uuid4())
        appendix_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, master_id, abbreviations={"BART": "Best Available Retrofit Technology"})
        _register(store, appendix_id, abbreviations={"RPG": "Reasonable Progress Goal"})

        store.assign_document_to_bundle(master_id, bid, "master", None, None)
        store.assign_document_to_bundle(appendix_id, bid, "appendix", None, None)

        master_doc_id = store.get_bundle_master_document_id(bid)
        abbrevs = store.get_document_abbreviations(master_doc_id)
        assert "BART" in abbrevs
        assert "RPG" not in abbrevs

    def test_standalone_doc_uses_own_abbreviations(self, store):
        doc_id = str(uuid.uuid4())
        _register(store, doc_id, abbreviations={"FLM": "Federal Land Manager"})
        assert store.get_document_abbreviations(doc_id) == {"FLM": "Federal Land Manager"}

    def test_no_master_returns_none(self, store):
        bid = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle without master", "regional_haze")
        assert store.get_bundle_master_document_id(bid) is None


# ── query() with document_ids filter ──────────────────────────────────────────

class TestQueryWithDocumentIds:
    def test_query_with_document_ids_filters_results(self, store):
        doc_a, doc_b, doc_c = "doc_a", "doc_b", "doc_c"
        for d in (doc_a, doc_b, doc_c):
            _register(store, d)

        store.add_chunks([_make_embedded(doc_a, "BART analysis text", 0, _unit_vec(1, 0, 0, 0))])
        store.add_chunks([_make_embedded(doc_b, "Four-Factor analysis", 0, _unit_vec(0.9, 0.1, 0, 0))])
        store.add_chunks([_make_embedded(doc_c, "Unrelated document", 0, _unit_vec(0, 1, 0, 0))])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=5, document_ids=[doc_a, doc_b])
        returned = {c.metadata.document_id for c in results}
        assert returned.issubset({doc_a, doc_b})
        assert doc_c not in returned

    def test_query_with_empty_document_ids_returns_empty(self, store):
        doc_id = "doc_x"
        _register(store, doc_id)
        store.add_chunks([_make_embedded(doc_id)])

        assert store.query(_unit_vec(1, 0, 0, 0), n_results=5, document_ids=[]) == []


# ── Bundle versioning ──────────────────────────────────────────────────────────

class TestBundleVersioning:
    def test_supersede_sets_superseded_at_and_by(self, store):
        """supersede_bundle marks the old bundle and is visible via get_bundle()."""
        old_bid = str(uuid.uuid4())
        new_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(new_bid, "v2", "regional_haze")

        store.supersede_bundle(old_bid, new_bid)

        old = store.get_bundle(old_bid)
        assert old.superseded_at is not None
        assert old.superseded_by == new_bid

    def test_supersede_increments_new_bundle_version(self, store):
        old_bid = str(uuid.uuid4())
        new_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(new_bid, "v2", "regional_haze")

        store.supersede_bundle(old_bid, new_bid)

        new = store.get_bundle(new_bid)
        assert new.version == 2  # old was version 1, new becomes old.version + 1

    def test_supersede_idempotent(self, store):
        """Calling supersede_bundle again with the same pair is a no-op (no error)."""
        old_bid = str(uuid.uuid4())
        new_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(new_bid, "v2", "regional_haze")

        store.supersede_bundle(old_bid, new_bid)
        store.supersede_bundle(old_bid, new_bid)  # second call should not raise

        old = store.get_bundle(old_bid)
        assert old.superseded_by == new_bid

    def test_supersede_raises_when_already_superseded_by_different(self, store):
        old_bid = str(uuid.uuid4())
        new_bid_a = str(uuid.uuid4())
        new_bid_b = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(new_bid_a, "v2a", "regional_haze")
        store.create_bundle(new_bid_b, "v2b", "regional_haze")

        store.supersede_bundle(old_bid, new_bid_a)

        with pytest.raises(ValueError, match="already superseded"):
            store.supersede_bundle(old_bid, new_bid_b)

    def test_supersede_raises_when_same_id(self, store):
        bid = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")

        with pytest.raises(ValueError, match="itself"):
            store.supersede_bundle(bid, bid)

    def test_supersede_raises_when_old_not_found(self, store):
        new_bid = str(uuid.uuid4())
        store.create_bundle(new_bid, "v2", "regional_haze")

        with pytest.raises(KeyError):
            store.supersede_bundle("nonexistent", new_bid)

    def test_supersede_raises_when_new_not_found(self, store):
        old_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")

        with pytest.raises(KeyError):
            store.supersede_bundle(old_bid, "nonexistent")

    def test_list_bundles_excludes_superseded_by_default(self, store):
        active_bid = str(uuid.uuid4())
        old_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(active_bid, "v2", "regional_haze")
        store.supersede_bundle(old_bid, active_bid)

        bundles = store.list_bundles()  # default: include_superseded=False

        ids = {b.bundle_id for b in bundles}
        assert active_bid in ids
        assert old_bid not in ids

    def test_list_bundles_includes_superseded_when_requested(self, store):
        active_bid = str(uuid.uuid4())
        old_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(active_bid, "v2", "regional_haze")
        store.supersede_bundle(old_bid, active_bid)

        bundles = store.list_bundles(include_superseded=True)

        ids = {b.bundle_id for b in bundles}
        assert active_bid in ids
        assert old_bid in ids

    def test_list_expired_bundles_returns_old_superseded(self, store):
        old_bid = str(uuid.uuid4())
        new_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(new_bid, "v2", "regional_haze")
        store.supersede_bundle(old_bid, new_bid)

        # Use a cutoff far in the future — any superseded bundle qualifies.
        cutoff = datetime.now(timezone.utc) + timedelta(days=365)
        expired = store.list_expired_bundles(cutoff)

        assert old_bid in expired
        assert new_bid not in expired

    def test_list_expired_bundles_excludes_recent_superseded(self, store):
        """A bundle superseded after the cutoff should not be returned."""
        old_bid = str(uuid.uuid4())
        new_bid = str(uuid.uuid4())
        store.create_bundle(old_bid, "v1", "regional_haze")
        store.create_bundle(new_bid, "v2", "regional_haze")
        store.supersede_bundle(old_bid, new_bid)

        # Use a cutoff in the past — nothing was superseded before this.
        cutoff = datetime.now(timezone.utc) - timedelta(days=365)
        expired = store.list_expired_bundles(cutoff)

        assert old_bid not in expired

    def test_list_expired_bundles_excludes_active(self, store):
        """Active (never superseded) bundles must never appear in expired list."""
        active_bid = str(uuid.uuid4())
        store.create_bundle(active_bid, "Active Bundle", "regional_haze")

        cutoff = datetime.now(timezone.utc) + timedelta(days=365)
        expired = store.list_expired_bundles(cutoff)

        assert active_bid not in expired

    def test_bundle_deletion_sets_conversations_bundle_id_null(self, store, db_url):
        """
        ON DELETE SET NULL: deleting a bundle must NULL-out conversations.bundle_id
        so conversations survive as read-only records with JSONB citations intact.
        """
        import psycopg2
        import psycopg2.extras

        bid = str(uuid.uuid4())
        user_id = str(uuid.uuid4())
        account_id = str(uuid.uuid4())
        store.create_bundle(bid, "SIP v1", "regional_haze")

        conn = psycopg2.connect(db_url)
        conv_id = None
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Minimal user + account rows to satisfy FKs.
                cur.execute(
                    "INSERT INTO accounts (account_id, name) VALUES (%s, %s)",
                    (account_id, "Test Account"),
                )
                cur.execute(
                    """
                    INSERT INTO users (user_id, cognito_sub, email)
                    VALUES (%s, %s, %s)
                    """,
                    (user_id, f"sub-{user_id}", f"test-{user_id}@example.com"),
                )
                cur.execute(
                    """
                    INSERT INTO conversations (user_id, account_id, title, bundle_id)
                    VALUES (%s, %s, %s, %s)
                    RETURNING conversation_id
                    """,
                    (user_id, account_id, "Hawaii SIP Research", bid),
                )
                conv_id = cur.fetchone()["conversation_id"]
            conn.commit()

            # Delete the bundle — ON DELETE SET NULL must fire.
            store.delete_bundle(bid)

            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT bundle_id FROM conversations WHERE conversation_id = %s",
                    (conv_id,),
                )
                row = cur.fetchone()

            assert row is not None, "Conversation row should survive bundle deletion"
            assert row["bundle_id"] is None, \
                "bundle_id must be NULL after bundle deleted (ON DELETE SET NULL)"
        finally:
            with conn.cursor() as cur:
                if conv_id:
                    cur.execute("DELETE FROM conversations WHERE conversation_id = %s", (conv_id,))
                cur.execute("DELETE FROM users WHERE user_id = %s", (user_id,))
                cur.execute("DELETE FROM accounts WHERE account_id = %s", (account_id,))
            conn.commit()
            conn.close()

    def test_chunks_have_no_bundle_id_column(self, store, db_url):
        """
        Sanity check: the bundle_id column dropped in migration b2c3d4e5f6a1
        must not exist on the chunks table.
        """
        import psycopg2
        conn = psycopg2.connect(db_url)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_name = 'chunks'
                      AND column_name = 'bundle_id'
                    """,
                )
                row = cur.fetchone()
        finally:
            conn.close()

        assert row is None, \
            "chunks.bundle_id column still exists — migration b2c3d4e5f6a1 may not have run"
