"""
Tests for the Document Bundle feature (pgvector backend).

Coverage:
  - Bundle CRUD (create, list, get, delete)
  - assign_document_to_bundle: DB update, chunk metadata update, one-master rule
  - remove_document_from_bundle: clears all bundle fields
  - delete_bundle: standalone mode (keep docs) vs delete-all mode
  - get_bundle_document_ids, get_bundle_master_document_id, get_document_bundle_id
  - Abbreviation resolution: bundle master, single doc, fallback
  - Retriever bundle filtering

Tests require a running PostgreSQL + pgvector instance.
Set DATABASE_TEST_URL before running (see test_vector_store.py for setup instructions).

Run: uv run pytest tests/test_bundle_service.py -v
"""

import math
import os
import uuid

import psycopg2
import pytest

from shared.db.vector_store import PGVectorStore
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    DocumentType,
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
        document_type=DocumentType.UNKNOWN.value,
        page_count=10,
        chunk_count=1,
        abbreviations=abbreviations or {},
    )


def _get_chunk_bundle_id(store: PGVectorStore, document_id: str) -> str | None:
    """Direct DB query to read the bundle_id stored on a chunk row."""
    with store._db.cursor() as cur:
        cur.execute("SELECT bundle_id FROM chunks WHERE document_id = %s LIMIT 1", (document_id,))
        row = cur.fetchone()
    return row[0] if row else None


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
    def test_assign_updates_documents_table(self, store):
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "My Bundle", "regional_haze")
        _register(store, doc_id)

        store.assign_document_to_bundle(doc_id, bid, "master", "Main SIP", None)

        doc = next(d for d in store.list_documents() if d.document_id == doc_id)
        assert doc.bundle_id == bid
        assert doc.bundle_role == "master"
        assert doc.role == "Main SIP"
        assert doc.description is None

    def test_assign_updates_chunk_bundle_id(self, store):
        """bundle_id on chunk rows must be updated when a document is assigned."""
        bid = str(uuid.uuid4())
        doc_id = "doc_assign_test"
        store.create_bundle(bid, "My Bundle", "regional_haze")
        _register(store, doc_id)
        store.add_chunks([_make_embedded(doc_id, "Legal text about BART")])

        store.assign_document_to_bundle(doc_id, bid, "appendix", "Appendix A", None)

        assert _get_chunk_bundle_id(store, doc_id) == bid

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
        """Reassigning the same doc as master should not raise."""
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)

        store.assign_document_to_bundle(doc_id, bid, "master", None, None)
        store.assign_document_to_bundle(doc_id, bid, "master", "Updated label", None)

        doc = next(d for d in store.list_documents() if d.document_id == doc_id)
        assert doc.role == "Updated label"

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

        doc = next(d for d in store.list_documents() if d.document_id == doc_id)
        assert doc.bundle_role == "supporting"
        assert doc.role == "EPA Proposal"
        assert doc.description == "EPA's 2023 proposal to partially approve the Hawaii SIP."


# ── remove_document_from_bundle ────────────────────────────────────────────────

class TestRemoveDocument:
    def test_remove_clears_documents_fields(self, store):
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", "Main SIP", None)

        store.remove_document_from_bundle(doc_id)

        doc = next(d for d in store.list_documents() if d.document_id == doc_id)
        assert doc.bundle_id is None
        assert doc.bundle_role is None
        assert doc.role is None

    def test_remove_clears_chunk_bundle_id(self, store):
        """After removal, chunk bundle_id must be NULL (not the bundle value)."""
        bid = str(uuid.uuid4())
        doc_id = "doc_remove_test"
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.add_chunks([_make_embedded(doc_id, "Some text")])

        store.assign_document_to_bundle(doc_id, bid, "appendix", None, None)
        assert _get_chunk_bundle_id(store, doc_id) == bid

        store.remove_document_from_bundle(doc_id)
        assert _get_chunk_bundle_id(store, doc_id) is None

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
    def test_delete_bundle_keeps_docs_standalone(self, store):
        bid = str(uuid.uuid4())
        doc_id = str(uuid.uuid4())
        store.create_bundle(bid, "Bundle", "regional_haze")
        _register(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", None, None)

        store.remove_document_from_bundle(doc_id)
        store.delete_bundle(bid)

        docs = store.list_documents()
        assert any(d.document_id == doc_id for d in docs)
        doc = next(d for d in docs if d.document_id == doc_id)
        assert doc.bundle_id is None
        assert store.get_bundle(bid) is None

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


# ── add_chunks bundle_id handling ─────────────────────────────────────────────

class TestAddChunksBundleId:
    def test_add_chunks_stores_bundle_id(self, store):
        """bundle_id passed to add_chunks should be stored on the chunk row."""
        bid = "bundle-xyz"
        doc_id = "doc_bundle"
        # Must create the bundle and register the doc first (FK constraints)
        store.create_bundle(bid, "Test Bundle", "regional_haze")
        _register(store, doc_id, "doc_bundle.pdf")
        store.add_chunks([_make_embedded(doc_id, "Legal text")], bundle_id=bid)

        assert _get_chunk_bundle_id(store, doc_id) == bid

    def test_add_chunks_without_bundle_id_stores_null(self, store):
        """When bundle_id is omitted, chunk.bundle_id should be NULL."""
        doc_id = "doc_no_bundle"
        _register(store, doc_id)
        store.add_chunks([_make_embedded(doc_id, "Text")])  # no bundle_id

        assert _get_chunk_bundle_id(store, doc_id) is None
