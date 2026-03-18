"""
Tests for shared/db/vector_store.py (PostgreSQL + pgvector repository layer).

Strategy:
  - Tests require a running PostgreSQL instance with the pgvector extension.
    Set DATABASE_TEST_URL to point to it (e.g. a local Docker container).
    All tests are skipped automatically when the env var is absent.
  - Each test gets a fresh PGVectorStore; all tables are TRUNCATED after each
    test so they start clean without recreating the schema on every run.
  - Embedding vectors are hand-crafted small floats — direction matters for
    the similarity ranking tests, magnitude doesn't.
  - Tests cover: add → query → delete → list roundtrips, metadata fidelity,
    bundle management, entity index storage, and edge-case guards.

Setup (one-time):
  docker run -d --name pgvector-test -p 5432:5432 \\
    -e POSTGRES_PASSWORD=test pgvector/pgvector:pg16
  export DATABASE_TEST_URL="postgresql://postgres:test@localhost:5432/postgres"

Run: uv run pytest tests/test_vector_store.py -v
"""

import math
import os

import psycopg2
import pytest

from shared.db.vector_store import PGVectorStore
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    DocumentEntityIndex,
    DocumentRecord,
    EmbeddedChunk,
    EntityIndexEntry,
)

# ── Test database connection ───────────────────────────────────────────────────

_TEST_DB_URL = os.environ.get("DATABASE_TEST_URL", "")


@pytest.fixture(scope="session")
def db_url() -> str:
    """
    Return the test database URL, skipping the entire module if unset.

    Set DATABASE_TEST_URL in your shell before running these tests:
      export DATABASE_TEST_URL="postgresql://postgres:test@localhost:5432/postgres"
    """
    if not _TEST_DB_URL:
        pytest.skip(
            "DATABASE_TEST_URL not set — skipping pgvector tests. "
            "Run a local pgvector container and set DATABASE_TEST_URL to enable."
        )
    return _TEST_DB_URL


@pytest.fixture
def store(db_url: str) -> "PGVectorStore":
    """
    PGVectorStore for a single test. Creates schema on first use (idempotent),
    then truncates all tables after the test so the next test starts clean.
    """
    s = PGVectorStore(dsn=db_url)
    yield s
    with s._db.cursor() as cur:
        cur.execute("DELETE FROM chunks")
        cur.execute("DELETE FROM documents")
        cur.execute("DELETE FROM bundles")
    s._db.commit()
    s.close()


# ── Vector / chunk helpers ─────────────────────────────────────────────────────

EMBED_DIM = 1024  # must match vector(1024) column — pgvector rejects dimension mismatches


def _unit_vec(*components: float) -> list[float]:
    """Return a unit-length 1024-dim vector (L2-normalised).

    The first len(components) dimensions carry the given values; the remaining
    dimensions are zero. This preserves direction-based test logic (e.g. two
    chunks pointing in orthogonal directions) while satisfying the fixed-dimension
    column requirement.
    """
    padded = list(components) + [0.0] * (EMBED_DIM - len(components))
    mag = math.sqrt(sum(c * c for c in padded))
    return [c / mag for c in padded]


def _make_chunk(
    document_id: str = "doc1",
    chunk_index: int = 0,
    text: str = "Sample legal text",
    page_numbers: list[int] | None = None,
    doc_page_numbers: list[str] | None = None,
    section_title: str | None = None,
    chunk_type: ChunkType = ChunkType.TEXT,
    page_bboxes: dict[str, tuple[float, float, float, float]] | None = None,
    has_figure: bool = False,
    figure_caption: str | None = None,
    entity_mentions: dict[str, list[str]] | None = None,
) -> DocumentChunk:
    """Build a DocumentChunk with given parameters; defaults fill the rest."""
    meta = ChunkMetadata(
        document_id=document_id,
        document_name=f"Document {document_id}",
        chunk_id=f"{document_id}_{chunk_index:04d}",
        page_numbers=page_numbers or [chunk_index + 1],
        doc_page_numbers=doc_page_numbers,
        section_title=section_title,
        chunk_type=chunk_type,
        token_count=len(text.split()),
        page_bboxes=page_bboxes,
        has_figure=has_figure,
        figure_caption=figure_caption,
        entity_mentions=entity_mentions,
    )
    return DocumentChunk(text=text, metadata=meta)


def _make_entity_index(
    document_id: str,
    entries: list[tuple[str, str, int, list[str]]],
) -> DocumentEntityIndex:
    """Build a DocumentEntityIndex from (name, entity_type, count, pages) tuples."""
    from datetime import datetime, timezone
    return DocumentEntityIndex(
        document_id=document_id,
        entities=[
            EntityIndexEntry(name=n, entity_type=t, mention_count=c, pages=p)
            for n, t, c, p in entries
        ],
        extracted_at=datetime.now(timezone.utc).isoformat(),
    )


def _make_embedded(chunk: DocumentChunk, embedding: list[float]) -> EmbeddedChunk:
    return EmbeddedChunk(chunk=chunk, embedding=embedding)


def _register(store: PGVectorStore, document_id: str = "doc1") -> None:
    """Register a minimal document so FK constraints on chunks are satisfied."""
    store.register_document(
        document_id=document_id,
        filename=f"{document_id}.pdf",
        document_name=f"Document {document_id}",

        page_count=50,
        chunk_count=0,
    )



# ── add_chunks ─────────────────────────────────────────────────────────────────

class TestAddChunks:
    def test_add_single_chunk(self, store):
        _register(store)
        chunk = _make_chunk()
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])
        assert store.get_chunk_count("doc1") == 1

    def test_add_multiple_chunks_same_document(self, store):
        _register(store)
        chunks = [_make_chunk(chunk_index=i, text=f"Text {i}") for i in range(5)]
        store.add_chunks([_make_embedded(c, _unit_vec(1, 0, 0, 0)) for c in chunks])
        assert store.get_chunk_count("doc1") == 5

    def test_add_chunks_for_two_documents(self, store):
        _register(store, "docA")
        _register(store, "docB")
        chunks_a = [_make_embedded(_make_chunk("docA", i), _unit_vec(1, 0, 0, 0)) for i in range(3)]
        chunks_b = [_make_embedded(_make_chunk("docB", i), _unit_vec(0, 1, 0, 0)) for i in range(2)]
        store.add_chunks(chunks_a)
        store.add_chunks(chunks_b)
        assert store.get_chunk_count("docA") == 3
        assert store.get_chunk_count("docB") == 2

    def test_add_empty_list_is_a_no_op(self, store):
        store.add_chunks([])
        assert store.get_chunk_count("doc1") == 0

    def test_add_chunks_is_idempotent(self, store):
        """Re-inserting the same chunk_id should update, not duplicate."""
        _register(store)
        chunk = _make_chunk(text="original")
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])
        updated = _make_chunk(text="updated")  # same chunk_id
        store.add_chunks([_make_embedded(updated, _unit_vec(0, 1, 0, 0))])
        assert store.get_chunk_count("doc1") == 1
        results = store.get_document_chunks("doc1")
        assert results[0].text == "updated"


# ── query ──────────────────────────────────────────────────────────────────────

class TestQuery:
    def test_query_returns_most_similar_chunk(self, store):
        """Chunk A should rank higher than B when the query is closer to A."""
        _register(store)
        chunk_a = _make_chunk("doc1", 0, text="BART determination for Unit 5")
        chunk_b = _make_chunk("doc1", 1, text="Reasonable progress goals RPG")
        store.add_chunks([
            _make_embedded(chunk_a, _unit_vec(1.0, 0.1, 0, 0)),
            _make_embedded(chunk_b, _unit_vec(0.1, 1.0, 0, 0)),
        ])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=2)
        assert len(results) == 2
        assert results[0].metadata.chunk_id == chunk_a.metadata.chunk_id

    def test_query_returns_text_and_metadata(self, store):
        _register(store)
        chunk = _make_chunk(text="Four-Factor Analysis for emissions")
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=1)
        assert len(results) == 1
        assert results[0].text == "Four-Factor Analysis for emissions"
        assert results[0].metadata.document_id == "doc1"

    def test_query_with_document_filter(self, store):
        """document_id filter restricts results to that document only."""
        _register(store, "docA")
        _register(store, "docB")
        chunks_a = [_make_embedded(_make_chunk("docA", i), _unit_vec(1, 0, 0, 0)) for i in range(3)]
        chunks_b = [_make_embedded(_make_chunk("docB", i), _unit_vec(1, 0, 0, 0)) for i in range(2)]
        store.add_chunks(chunks_a + chunks_b)

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=10, document_id="docA")
        assert all(r.metadata.document_id == "docA" for r in results)
        assert len(results) == 3

    def test_query_empty_collection_returns_empty_list(self, store):
        results = store.query(_unit_vec(1, 0, 0, 0), n_results=5)
        assert results == []

    def test_query_n_results_capped_at_collection_size(self, store):
        """Asking for more results than exist should not raise."""
        _register(store)
        chunk = _make_chunk()
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])
        results = store.query(_unit_vec(1, 0, 0, 0), n_results=100)
        assert len(results) == 1

    def test_query_metadata_roundtrip(self, store):
        """All metadata fields should survive storage and retrieval."""
        _register(store, "docX")
        bboxes = {"5": (10.0, 20.0, 300.0, 400.0)}
        chunk = _make_chunk(
            document_id="docX",
            chunk_index=7,
            doc_page_numbers=["12", "13"],
            section_title="3.2 Four-Factor Analysis",
            chunk_type=ChunkType.TABLE,
            page_bboxes=bboxes,
        )
        store.add_chunks([_make_embedded(chunk, _unit_vec(0, 0, 1, 0))])

        results = store.query(_unit_vec(0, 0, 1, 0), n_results=1)
        recovered = results[0].metadata
        assert recovered.doc_page_numbers == ["12", "13"]
        assert recovered.section_title == "3.2 Four-Factor Analysis"
        assert recovered.chunk_type == ChunkType.TABLE
        assert recovered.page_bboxes == bboxes

    def test_query_with_document_ids_filter(self, store):
        """document_ids filter restricts to a set of documents (bundle scope)."""
        for doc in ("docA", "docB", "docC"):
            _register(store, doc)
        for doc, i in [("docA", 0), ("docB", 1), ("docC", 2)]:
            store.add_chunks([_make_embedded(_make_chunk(doc, 0), _unit_vec(1, 0, 0, 0))])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=10, document_ids=["docA", "docB"])
        result_docs = {r.metadata.document_id for r in results}
        assert result_docs == {"docA", "docB"}

    def test_query_empty_document_ids_returns_empty(self, store):
        assert store.query(_unit_vec(1, 0, 0, 0), n_results=5, document_ids=[]) == []

    def test_query_with_entity_mentions_metadata(self, store):
        """entity_mentions dict should survive storage and retrieval."""
        _register(store)
        mentions = {"facilities": ["Navajo Generating Station"], "pollutants": ["SO2", "NOx"]}
        chunk = _make_chunk(entity_mentions=mentions)
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=1)
        assert results[0].metadata.entity_mentions == mentions

    def test_query_entity_mentions_none_stays_none(self, store):
        """entity_mentions=None (extraction not run) must not become {} on retrieval."""
        _register(store)
        chunk = _make_chunk(entity_mentions=None)
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=1)
        assert results[0].metadata.entity_mentions is None

    def test_query_entity_mentions_empty_dict_preserved(self, store):
        """entity_mentions={} (ran, found nothing) is distinct from None."""
        _register(store)
        chunk = _make_chunk(entity_mentions={})
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=1)
        assert results[0].metadata.entity_mentions == {}
        assert results[0].metadata.entity_mentions is not None


# ── get_document_chunks ────────────────────────────────────────────────────────

class TestGetDocumentChunks:
    def test_returns_all_chunks_for_document(self, store):
        _register(store)
        chunks = [_make_chunk("doc1", i) for i in range(4)]
        store.add_chunks([_make_embedded(c, _unit_vec(1, 0, 0, 0)) for c in chunks])

        retrieved = store.get_document_chunks("doc1")
        assert len(retrieved) == 4
        assert {c.metadata.chunk_id for c in retrieved} == {c.metadata.chunk_id for c in chunks}

    def test_returns_empty_for_unknown_document(self, store):
        assert store.get_document_chunks("nonexistent") == []


# ── get_chunks_by_ids ──────────────────────────────────────────────────────────

class TestGetChunksByIds:
    def test_returns_requested_chunks_in_order(self, store):
        _register(store)
        chunks = [_make_chunk("doc1", i, text=f"Text {i}") for i in range(4)]
        store.add_chunks([_make_embedded(c, _unit_vec(1, 0, 0, 0)) for c in chunks])

        ids = ["doc1_0002", "doc1_0000"]
        results = store.get_chunks_by_ids(ids)
        assert len(results) == 2
        # Order must match the requested ids
        assert results[0].metadata.chunk_id == "doc1_0002"
        assert results[1].metadata.chunk_id == "doc1_0000"

    def test_empty_ids_returns_empty(self, store):
        assert store.get_chunks_by_ids([]) == []

    def test_missing_ids_are_silently_skipped(self, store):
        _register(store)
        store.add_chunks([_make_embedded(_make_chunk("doc1", 0), _unit_vec(1, 0, 0, 0))])
        results = store.get_chunks_by_ids(["doc1_0000", "nonexistent_9999"])
        assert len(results) == 1


# ── register_document / list_documents ────────────────────────────────────────

class TestDocumentRegistry:
    def test_register_and_list(self, store):
        store.register_document(
            document_id="doc123",
            filename="test.pdf",
            document_name="Test SIP",
    
            page_count=50,
            chunk_count=120,
        )
        docs = store.list_documents()
        assert len(docs) == 1
        doc = docs[0]
        assert doc.document_id == "doc123"
        assert doc.filename == "test.pdf"
        assert doc.page_count == 50
        assert doc.chunk_count == 120

    def test_list_multiple_documents(self, store):
        for i in range(3):
            store.register_document(
                document_id=f"doc{i}",
                filename=f"doc{i}.pdf",
                document_name=f"Document {i}",
        
                page_count=10,
                chunk_count=20,
            )
        assert len(store.list_documents()) == 3

    def test_list_empty_when_no_documents(self, store):
        assert store.list_documents() == []

    def test_register_is_idempotent(self, store):
        """Re-registering the same document_id updates the row (no duplicate)."""
        store.register_document("doc1", "a.pdf", "Doc A", 10, 5)
        store.register_document("doc1", "a.pdf", "Doc A Updated", 10, 50)
        docs = store.list_documents()
        assert len(docs) == 1
        assert docs[0].chunk_count == 50


# ── update_quality_notes ───────────────────────────────────────────────────────

class TestUpdateQualityNotes:
    def test_merge_new_signal(self, store):
        """Dismissing a signal writes it into quality_notes."""
        store.register_document("doc1", "a.pdf", "Doc A", 10, 5)
        store.update_quality_notes("doc1", {"no_toc": {"dismissed": True, "note": "expected"}})
        doc = next(d for d in store.list_documents() if d.document_id == "doc1")
        assert doc.quality_notes["no_toc"].dismissed is True
        assert doc.quality_notes["no_toc"].note == "expected"

    def test_merge_preserves_existing_signals(self, store):
        """Updating one signal must not overwrite other existing signals."""
        store.register_document("doc1", "a.pdf", "Doc A", 10, 5)
        store.update_quality_notes("doc1", {"no_toc": {"dismissed": True, "note": ""}})
        store.update_quality_notes("doc1", {"vision_errors": {"dismissed": True, "note": "1 page"}})
        doc = next(d for d in store.list_documents() if d.document_id == "doc1")
        assert "no_toc" in doc.quality_notes
        assert "vision_errors" in doc.quality_notes
        assert doc.quality_notes["vision_errors"].note == "1 page"

    def test_update_existing_signal(self, store):
        """Re-updating a signal key merges (overwrites) that key's value."""
        store.register_document("doc1", "a.pdf", "Doc A", 10, 5)
        store.update_quality_notes("doc1", {"no_toc": {"dismissed": True, "note": "first"}})
        store.update_quality_notes("doc1", {"no_toc": {"dismissed": False, "note": "reconsidered"}})
        doc = next(d for d in store.list_documents() if d.document_id == "doc1")
        assert doc.quality_notes["no_toc"].dismissed is False
        assert doc.quality_notes["no_toc"].note == "reconsidered"

    def test_raises_for_unknown_document(self, store):
        """update_quality_notes must raise ValueError for a non-existent document."""
        with pytest.raises(ValueError, match="not found"):
            store.update_quality_notes("no-such-doc", {"no_toc": {"dismissed": True, "note": ""}})


# ── delete_document ────────────────────────────────────────────────────────────

class TestDeleteDocument:
    def test_delete_removes_chunks(self, store):
        _register(store)
        store.add_chunks([_make_embedded(_make_chunk("doc1", i), _unit_vec(1, 0, 0, 0)) for i in range(3)])
        assert store.get_chunk_count("doc1") == 3

        store.delete_document("doc1")
        assert store.get_chunk_count("doc1") == 0

    def test_delete_removes_registry_entry(self, store):
        store.register_document("doc1", "test.pdf", "Test", 10, 5)
        assert len(store.list_documents()) == 1

        store.delete_document("doc1")
        assert len(store.list_documents()) == 0

    def test_delete_cascades_to_chunks(self, store):
        """Deleting via documents table should cascade to chunks (FK ON DELETE CASCADE)."""
        _register(store)
        store.add_chunks([_make_embedded(_make_chunk("doc1", 0), _unit_vec(1, 0, 0, 0))])
        store.delete_document("doc1")
        assert store.get_chunk_count("doc1") == 0

    def test_delete_only_affects_target_document(self, store):
        _register(store, "docA")
        _register(store, "docB")
        store.add_chunks([_make_embedded(_make_chunk("docA", i), _unit_vec(1, 0, 0, 0)) for i in range(2)])
        store.add_chunks([_make_embedded(_make_chunk("docB", i), _unit_vec(0, 1, 0, 0)) for i in range(3)])

        store.delete_document("docA")

        assert store.get_chunk_count("docA") == 0
        assert store.get_chunk_count("docB") == 3

    def test_delete_nonexistent_document_does_not_raise(self, store):
        store.delete_document("does_not_exist")  # should not raise


# ── Abbreviations ─────────────────────────────────────────────────────────────

class TestDocumentAbbreviations:
    def test_register_with_abbreviations(self, store):
        abbrevs = {"HRS": "Hawaii Revised Statutes", "EPA": "Environmental Protection Agency"}
        store.register_document(
            document_id="doc1",
            filename="hawaii.pdf",
            document_name="Hawaii SIP",
    
            page_count=156,
            chunk_count=400,
            abbreviations=abbrevs,
        )
        assert store.get_document_abbreviations("doc1") == abbrevs

    def test_register_without_abbreviations_stores_empty_dict(self, store):
        store.register_document(
            document_id="doc1",
            filename="test.pdf",
            document_name="Test Document",
    
            page_count=10,
            chunk_count=20,
        )
        assert store.get_document_abbreviations("doc1") == {}

    def test_get_abbreviations_unknown_document_returns_empty(self, store):
        assert store.get_document_abbreviations("does_not_exist") == {}

    def test_get_documents_abbreviations_merges(self, store):
        store.register_document("d1", "a.pdf", "A", 1, 1,
                                 abbreviations={"BART": "Best Available Retrofit Technology"})
        store.register_document("d2", "b.pdf", "B", 1, 1,
                                 abbreviations={"SIP": "State Implementation Plan"})
        merged = store.get_documents_abbreviations(["d1", "d2"])
        assert merged == {
            "BART": "Best Available Retrofit Technology",
            "SIP": "State Implementation Plan",
        }


# ── Entity Index ───────────────────────────────────────────────────────────────

class TestEntityIndex:
    def test_store_and_get_roundtrip(self, store):
        _register(store)
        index = _make_entity_index("doc1", [
            ("Navajo Generating Station", "facilities", 5, ["3", "7", "12"]),
            ("SO2", "pollutants", 8, ["3", "5"]),
        ])
        store.store_entity_index(index)

        recovered = store.get_entity_index("doc1")
        assert recovered is not None
        assert recovered.document_id == "doc1"
        assert {e.name for e in recovered.entities} == {"Navajo Generating Station", "SO2"}

    def test_get_returns_none_when_no_index(self, store):
        _register(store)
        assert store.get_entity_index("doc1") is None

    def test_get_returns_none_for_unknown_document(self, store):
        assert store.get_entity_index("nonexistent") is None

    def test_store_raises_for_unregistered_document(self, store):
        index = _make_entity_index("ghost_doc", [])
        with pytest.raises(KeyError, match="ghost_doc"):
            store.store_entity_index(index)

    def test_store_overwrites_previous(self, store):
        """Second store() call replaces the first (no duplicate accumulation)."""
        _register(store)
        store.store_entity_index(_make_entity_index("doc1", [("SO2", "pollutants", 3, ["1"])]))
        store.store_entity_index(_make_entity_index("doc1", [("NOx", "pollutants", 7, ["2", "3"])]))

        recovered = store.get_entity_index("doc1")
        assert len(recovered.entities) == 1
        assert recovered.entities[0].name == "NOx"

    def test_entity_index_entry_fields(self, store):
        _register(store)
        store.store_entity_index(_make_entity_index("doc1", [
            ("Grand Canyon NP", "class_i_areas", 4, ["1", "2", "10"]),
        ]))

        entry = store.get_entity_index("doc1").entities[0]
        assert entry.name == "Grand Canyon NP"
        assert entry.entity_type == "class_i_areas"
        assert entry.mention_count == 4
        assert entry.pages == ["1", "2", "10"]

    def test_entity_index_persists_across_connections(self, db_url):
        """Data stored in one PGVectorStore instance is visible in a new one."""
        s1 = PGVectorStore(dsn=db_url)
        try:
            s1.register_document(
                document_id="doc_persist",
                filename="sip.pdf",
                document_name="Test SIP",
        
                page_count=50,
                chunk_count=100,
            )
            s1.store_entity_index(_make_entity_index(
                "doc_persist", [("EPA", "agencies", 12, ["1", "5"])]
            ))
        finally:
            s1.close()

        s2 = PGVectorStore(dsn=db_url)
        try:
            recovered = s2.get_entity_index("doc_persist")
            assert recovered is not None
            assert recovered.entities[0].name == "EPA"
            assert recovered.entities[0].mention_count == 12
            # Cleanup
            with s2._db.cursor() as cur:
                cur.execute("DELETE FROM chunks")
                cur.execute("DELETE FROM documents")
                cur.execute("DELETE FROM bundles")
            s2._db.commit()
        finally:
            s2.close()


# ── list_entities ──────────────────────────────────────────────────────────────

class TestListEntities:
    def _register_and_index(
        self,
        store,
        document_id: str,
        entries: list[tuple[str, str, int, list[str]]],
        bundle_id: str | None = None,
    ) -> None:
        store.register_document(
            document_id=document_id,
            filename=f"{document_id}.pdf",
            document_name=f"Document {document_id}",
    
            page_count=50,
            chunk_count=100,
        )
        if bundle_id is not None:
            store.assign_document_to_bundle(document_id, bundle_id, "supporting", None, None)
        store.store_entity_index(_make_entity_index(document_id, entries))

    def test_list_all_entities_no_filter(self, store):
        self._register_and_index(store, "doc1", [("SO2", "pollutants", 3, ["1"])])
        self._register_and_index(store, "doc2", [("NOx", "pollutants", 5, ["2"])])

        names = {e.name for e in store.list_entities()}
        assert "SO2" in names
        assert "NOx" in names

    def test_list_entities_by_document_id(self, store):
        self._register_and_index(store, "doc1", [("SO2", "pollutants", 3, ["1"])])
        self._register_and_index(store, "doc2", [("NOx", "pollutants", 5, ["2"])])

        entries = store.list_entities(document_id="doc1")
        assert len(entries) == 1
        assert entries[0].name == "SO2"

    def test_list_entities_by_entity_type(self, store):
        self._register_and_index(store, "doc1", [
            ("SO2", "pollutants", 3, ["1"]),
            ("Grand Canyon NP", "class_i_areas", 2, ["3"]),
        ])

        entries = store.list_entities(entity_type="pollutants")
        assert all(e.entity_type == "pollutants" for e in entries)
        assert entries[0].name == "SO2"

    def test_list_entities_merges_across_documents(self, store):
        self._register_and_index(store, "doc1", [("SO2", "pollutants", 3, ["1", "2"])])
        self._register_and_index(store, "doc2", [("SO2", "pollutants", 5, ["3", "4"])])

        entries = store.list_entities()
        so2 = next(e for e in entries if e.name == "SO2")
        assert so2.mention_count == 8
        assert sorted(so2.pages) == ["1", "2", "3", "4"]

    def test_list_entities_bundle_scope(self, store):
        bundle_id = "bundle-abc"
        store.create_bundle(bundle_id, "Test Bundle", "regional_haze")
        self._register_and_index(store, "doc1", [("SO2", "pollutants", 3, ["1"])], bundle_id=bundle_id)
        self._register_and_index(store, "doc2", [("NOx", "pollutants", 5, ["2"])])

        names = {e.name for e in store.list_entities(bundle_id=bundle_id)}
        assert "SO2" in names
        assert "NOx" not in names

    def test_list_entities_empty_when_no_index(self, store):
        store.register_document(
            document_id="doc1",
            filename="doc1.pdf",
            document_name="Doc 1",
    
            page_count=10,
            chunk_count=20,
        )
        assert store.list_entities() == []

    def test_list_entities_sorted_by_type_then_count_desc(self, store):
        self._register_and_index(store, "doc1", [
            ("SO2", "pollutants", 10, ["1"]),
            ("NOx", "pollutants", 3, ["2"]),
            ("Grand Canyon NP", "class_i_areas", 7, ["3"]),
        ])

        entries = store.list_entities()
        assert entries[0].entity_type == "class_i_areas"   # alphabetically first
        assert entries[1].entity_type == "pollutants"
        assert entries[1].name == "SO2"    # higher count first
        assert entries[2].name == "NOx"


# ── get_bundle_membership_for_documents ───────────────────────────────────────


class TestGetBundleMembershipForDocuments:
    """Tests for the batch bundle-membership lookup used by tool_list_documents."""

    def _reg(self, store: PGVectorStore, doc_id: str) -> None:
        store.register_document(
            document_id=doc_id,
            filename=f"{doc_id}.pdf",
            document_name=doc_id,
    
            page_count=10,
            chunk_count=20,
        )

    def test_returns_membership_for_all_bundle_members(self, store):
        store.create_bundle("bun-1", "Bundle One", "regional_haze")
        self._reg(store, "doc-a")
        self._reg(store, "doc-b")
        store.assign_document_to_bundle("doc-a", "bun-1", "master", "main", None)
        store.assign_document_to_bundle("doc-b", "bun-1", "supporting", "Appendix A", None)

        result = store.get_bundle_membership_for_documents(["doc-a", "doc-b"])

        assert "doc-a" in result
        assert result["doc-a"][0] == "bun-1"
        assert result["doc-a"][1] == "master"
        assert result["doc-a"][2] == "main"

        assert "doc-b" in result
        assert result["doc-b"][0] == "bun-1"
        assert result["doc-b"][1] == "supporting"
        assert result["doc-b"][2] == "Appendix A"

    def test_standalone_document_omitted(self, store):
        self._reg(store, "standalone")
        result = store.get_bundle_membership_for_documents(["standalone"])
        assert "standalone" not in result

    def test_mixed_bundle_and_standalone(self, store):
        store.create_bundle("bun-2", "Bundle Two", "regional_haze")
        self._reg(store, "doc-member")
        self._reg(store, "doc-alone")
        store.assign_document_to_bundle("doc-member", "bun-2", "master", None, None)

        result = store.get_bundle_membership_for_documents(["doc-member", "doc-alone"])

        assert "doc-member" in result
        assert "doc-alone" not in result

    def test_empty_input_returns_empty_dict(self, store):
        result = store.get_bundle_membership_for_documents([])
        assert result == {}

    def test_superseded_bundle_excluded(self, store):
        store.create_bundle("bun-old", "Old", "regional_haze")
        store.create_bundle("bun-new", "New", "regional_haze")
        self._reg(store, "doc-x")
        store.assign_document_to_bundle("doc-x", "bun-old", "master", None, None)
        store.supersede_bundle("bun-old", "bun-new")

        result = store.get_bundle_membership_for_documents(["doc-x"])

        # doc-x is only in the superseded bundle — should be omitted
        assert "doc-x" not in result


class TestDraftBundles:
    """Tests for draft bundle state: create, list filtering, and promotion."""

    def test_create_bundle_is_draft_stored(self, store):
        bundle = store.create_bundle("draft-1", "Draft SIP", "regional_haze", is_draft=True)
        assert bundle.is_draft is True

    def test_create_bundle_not_draft_by_default(self, store):
        bundle = store.create_bundle("live-1", "Live SIP", "regional_haze")
        assert bundle.is_draft is False

    def test_create_bundle_predecessor_stored(self, store):
        store.create_bundle("pred-1", "Predecessor", "regional_haze")
        bundle = store.create_bundle("draft-2", "Draft v2", "regional_haze", is_draft=True, predecessor_bundle_id="pred-1")
        assert bundle.predecessor_bundle_id == "pred-1"

    def test_list_bundles_excludes_drafts_by_default(self, store):
        store.create_bundle("live-2", "Live", "regional_haze")
        store.create_bundle("draft-3", "Draft", "regional_haze", is_draft=True)

        bundles = store.list_bundles()
        ids = {b.bundle_id for b in bundles}
        assert "live-2" in ids
        assert "draft-3" not in ids

    def test_list_bundles_includes_drafts_when_requested(self, store):
        store.create_bundle("live-3", "Live", "regional_haze")
        store.create_bundle("draft-4", "Draft", "regional_haze", is_draft=True)

        bundles = store.list_bundles(include_drafts=True)
        ids = {b.bundle_id for b in bundles}
        assert "live-3" in ids
        assert "draft-4" in ids

    def test_promote_bundle_clears_is_draft(self, store):
        store.create_bundle("draft-5", "Draft SIP", "regional_haze", is_draft=True)

        promoted = store.promote_bundle("draft-5")

        assert promoted.is_draft is False
        # Verify persisted, not just the return value.
        reloaded = store.get_bundle("draft-5")
        assert reloaded.is_draft is False

    def test_promote_bundle_supersedes_predecessor(self, store):
        store.create_bundle("pred-2", "SIP v1", "regional_haze")
        store.create_bundle("draft-6", "SIP v2", "regional_haze", is_draft=True, predecessor_bundle_id="pred-2")

        promoted = store.promote_bundle("draft-6")

        # New bundle is now live.
        assert promoted.is_draft is False
        # Predecessor is archived.
        predecessor = store.get_bundle("pred-2")
        assert predecessor.superseded_at is not None
        assert predecessor.superseded_by == "draft-6"
        # New bundle's version is incremented (predecessor was v1, new is v2).
        assert promoted.version == 2

    def test_promote_bundle_without_predecessor_leaves_version_at_1(self, store):
        store.create_bundle("draft-7", "Standalone Draft", "regional_haze", is_draft=True)

        promoted = store.promote_bundle("draft-7")

        assert promoted.version == 1

    def test_promote_bundle_raises_key_error_for_missing_bundle(self, store):
        with pytest.raises(KeyError):
            store.promote_bundle("nonexistent-bundle")

    def test_promote_bundle_raises_value_error_for_live_bundle(self, store):
        store.create_bundle("live-4", "Already Live", "regional_haze")

        with pytest.raises(ValueError):
            store.promote_bundle("live-4")

    def test_draft_bundle_fields_roundtrip_via_list(self, store):
        store.create_bundle("pred-3", "Predecessor", "regional_haze")
        store.create_bundle("draft-8", "Draft", "regional_haze", is_draft=True, predecessor_bundle_id="pred-3")

        bundles = store.list_bundles(include_drafts=True)
        draft = next(b for b in bundles if b.bundle_id == "draft-8")
        assert draft.is_draft is True
        assert draft.predecessor_bundle_id == "pred-3"
