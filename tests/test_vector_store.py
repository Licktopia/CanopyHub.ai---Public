"""
Tests for app/db/vector_store.py (ChromaDB repository layer).

Strategy:
  - All tests use an EphemeralClient (in-memory ChromaDB) and a tmp_path
    fixture for the document registry JSON — no filesystem side effects.
  - Embedding vectors are hand-crafted (small lists of floats) so no GPU
    or model loading is needed. Vector values only matter for directional
    similarity in query tests.
  - Tests cover: add → query → delete → list roundtrips, metadata
    serialization of every field type, and edge-case guards.

Run: uv run pytest tests/test_vector_store.py -v
"""

import json
import math
import uuid

import chromadb
import pytest

from app.db.vector_store import (
    ChromaVectorStore,
    _chroma_to_metadata,
    _metadata_to_chroma,
)
from app.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    DocumentRecord,
    DocumentType,
    EmbeddedChunk,
)


# ── Fixtures ───────────────────────────────────────────────────────────────────

EMBED_DIM = 4  # tiny vectors for tests — direction matters, magnitude doesn't


def _unit_vec(*components: float) -> list[float]:
    """Return a unit-length vector (L2-normalized) from the given components."""
    mag = math.sqrt(sum(c * c for c in components))
    return [c / mag for c in components]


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
) -> DocumentChunk:
    """Build a DocumentChunk with the given parameters (defaults fill the rest)."""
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
    )
    return DocumentChunk(text=text, metadata=meta)


def _make_embedded(chunk: DocumentChunk, embedding: list[float]) -> EmbeddedChunk:
    return EmbeddedChunk(chunk=chunk, embedding=embedding)


@pytest.fixture
def store(tmp_path):
    """
    ChromaVectorStore backed by an ephemeral (in-memory) ChromaDB client.

    A unique collection name is generated per fixture instance because
    EphemeralClient() shares its in-memory database across the entire test
    process — without isolation, chunks from one test leak into another.
    """
    client = chromadb.EphemeralClient()
    collection_name = f"test_{uuid.uuid4().hex}"
    return ChromaVectorStore(persist_dir=str(tmp_path), client=client, collection_name=collection_name)


# ── Metadata Serialization ─────────────────────────────────────────────────────

class TestMetadataSerialization:
    """Unit tests for _metadata_to_chroma / _chroma_to_metadata roundtrips."""

    def test_roundtrip_minimal(self):
        """Chunk with only required fields — no optional metadata set."""
        chunk = _make_chunk()
        chroma_dict = _metadata_to_chroma(chunk.metadata)
        recovered = _chroma_to_metadata(chroma_dict)

        assert recovered.document_id == chunk.metadata.document_id
        assert recovered.chunk_id == chunk.metadata.chunk_id
        assert recovered.page_numbers == chunk.metadata.page_numbers
        assert recovered.doc_page_numbers is None
        assert recovered.section_title is None
        assert recovered.chunk_type == ChunkType.TEXT
        assert recovered.has_figure is False
        assert recovered.figure_caption is None
        assert recovered.page_bboxes is None

    def test_roundtrip_with_doc_page_numbers(self):
        """doc_page_numbers should survive serialization as a list."""
        chunk = _make_chunk(doc_page_numbers=["1", "2", "3"])
        recovered = _chroma_to_metadata(_metadata_to_chroma(chunk.metadata))
        assert recovered.doc_page_numbers == ["1", "2", "3"]

    def test_roundtrip_with_page_bboxes(self):
        """page_bboxes dict with tuple values should survive JSON roundtrip."""
        bboxes = {
            "5": (72.0, 100.0, 540.0, 692.0),
            "6": (72.0, 50.0, 540.0, 750.0),
        }
        chunk = _make_chunk(page_bboxes=bboxes)
        recovered = _chroma_to_metadata(_metadata_to_chroma(chunk.metadata))
        assert recovered.page_bboxes == bboxes

    def test_roundtrip_with_section_title(self):
        """section_title is optional; empty string is the None sentinel."""
        chunk = _make_chunk(section_title="4.1 BART Determination for Unit 5")
        recovered = _chroma_to_metadata(_metadata_to_chroma(chunk.metadata))
        assert recovered.section_title == "4.1 BART Determination for Unit 5"

    def test_section_title_none_serializes_to_empty_string(self):
        """None section_title must serialize to "" (ChromaDB rejects None)."""
        chunk = _make_chunk(section_title=None)
        chroma_dict = _metadata_to_chroma(chunk.metadata)
        assert chroma_dict["section_title"] == ""

    def test_roundtrip_table_chunk_type(self):
        chunk = _make_chunk(chunk_type=ChunkType.TABLE)
        recovered = _chroma_to_metadata(_metadata_to_chroma(chunk.metadata))
        assert recovered.chunk_type == ChunkType.TABLE

    def test_roundtrip_figure_metadata(self):
        """Figure chunks carry has_figure flag and optional caption."""
        chunk = _make_chunk(
            has_figure=True,
            figure_caption="Figure 3-1: Annual average visibility at Grand Canyon",
        )
        recovered = _chroma_to_metadata(_metadata_to_chroma(chunk.metadata))
        assert recovered.has_figure is True
        assert "Grand Canyon" in (recovered.figure_caption or "")

    def test_no_none_values_in_chroma_dict(self):
        """ChromaDB rejects None values — every field must be a scalar."""
        chunk = _make_chunk()
        chroma_dict = _metadata_to_chroma(chunk.metadata)
        for key, value in chroma_dict.items():
            assert value is not None, f"Field {key!r} is None — ChromaDB will reject it"

    def test_multi_page_numbers(self):
        """page_numbers spanning multiple pages should roundtrip correctly."""
        chunk = _make_chunk(page_numbers=[10, 11, 12])
        recovered = _chroma_to_metadata(_metadata_to_chroma(chunk.metadata))
        assert recovered.page_numbers == [10, 11, 12]


# ── add_chunks ─────────────────────────────────────────────────────────────────

class TestAddChunks:
    def test_add_single_chunk(self, store):
        chunk = _make_chunk()
        ec = _make_embedded(chunk, _unit_vec(1, 0, 0, 0))
        store.add_chunks([ec])
        assert store.get_chunk_count("doc1") == 1

    def test_add_multiple_chunks_same_document(self, store):
        chunks = [_make_chunk(chunk_index=i, text=f"Text {i}") for i in range(5)]
        ecs = [_make_embedded(c, _unit_vec(1, 0, 0, 0)) for c in chunks]
        store.add_chunks(ecs)
        assert store.get_chunk_count("doc1") == 5

    def test_add_chunks_for_two_documents(self, store):
        chunks_a = [_make_embedded(_make_chunk("docA", i), _unit_vec(1, 0, 0, 0)) for i in range(3)]
        chunks_b = [_make_embedded(_make_chunk("docB", i), _unit_vec(0, 1, 0, 0)) for i in range(2)]
        store.add_chunks(chunks_a)
        store.add_chunks(chunks_b)
        assert store.get_chunk_count("docA") == 3
        assert store.get_chunk_count("docB") == 2

    def test_add_empty_list_is_a_no_op(self, store):
        store.add_chunks([])
        assert store.get_chunk_count("doc1") == 0


# ── query ──────────────────────────────────────────────────────────────────────

class TestQuery:
    def test_query_returns_most_similar_chunk(self, store):
        """Chunk A should rank higher than chunk B when query is closer to A."""
        # Chunk A embedding is close to [1, 0, 0, 0]
        # Chunk B embedding is close to [0, 1, 0, 0]
        chunk_a = _make_chunk("doc1", 0, text="BART determination for Unit 5")
        chunk_b = _make_chunk("doc1", 1, text="Reasonable progress goals RPG")
        store.add_chunks([
            _make_embedded(chunk_a, _unit_vec(1.0, 0.1, 0, 0)),
            _make_embedded(chunk_b, _unit_vec(0.1, 1.0, 0, 0)),
        ])

        # Query closer to chunk_a's direction
        results = store.query(_unit_vec(1, 0, 0, 0), n_results=2)
        assert len(results) == 2
        assert results[0].metadata.chunk_id == chunk_a.metadata.chunk_id

    def test_query_returns_text_and_metadata(self, store):
        chunk = _make_chunk(text="Four-Factor Analysis for emissions")
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])

        results = store.query(_unit_vec(1, 0, 0, 0), n_results=1)
        assert len(results) == 1
        assert results[0].text == "Four-Factor Analysis for emissions"
        assert results[0].metadata.document_id == "doc1"

    def test_query_with_document_filter(self, store):
        """When document_id is given, only chunks from that document should appear."""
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
        """Asking for more results than exist should not raise an error."""
        chunk = _make_chunk()
        store.add_chunks([_make_embedded(chunk, _unit_vec(1, 0, 0, 0))])
        results = store.query(_unit_vec(1, 0, 0, 0), n_results=100)
        assert len(results) == 1

    def test_query_metadata_roundtrip(self, store):
        """Metadata stored in ChromaDB should be faithfully recovered."""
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


# ── get_document_chunks ────────────────────────────────────────────────────────

class TestGetDocumentChunks:
    def test_returns_all_chunks_for_document(self, store):
        chunks = [_make_chunk("doc1", i) for i in range(4)]
        ecs = [_make_embedded(c, _unit_vec(1, 0, 0, 0)) for c in chunks]
        store.add_chunks(ecs)

        retrieved = store.get_document_chunks("doc1")
        assert len(retrieved) == 4
        ids = {c.metadata.chunk_id for c in retrieved}
        expected_ids = {c.metadata.chunk_id for c in chunks}
        assert ids == expected_ids

    def test_returns_empty_for_unknown_document(self, store):
        assert store.get_document_chunks("nonexistent") == []


# ── register_document / list_documents ────────────────────────────────────────

class TestDocumentRegistry:
    def test_register_and_list(self, store):
        store.register_document(
            document_id="doc123",
            filename="test.pdf",
            document_name="Test SIP",
            document_type=DocumentType.REGIONAL_HAZE_SIP.value,
            page_count=50,
            chunk_count=120,
        )

        docs = store.list_documents()
        assert len(docs) == 1
        assert docs[0].document_id == "doc123"
        assert docs[0].filename == "test.pdf"
        assert docs[0].document_type == DocumentType.REGIONAL_HAZE_SIP
        assert docs[0].page_count == 50
        assert docs[0].chunk_count == 120

    def test_list_multiple_documents(self, store):
        for i in range(3):
            store.register_document(
                document_id=f"doc{i}",
                filename=f"doc{i}.pdf",
                document_name=f"Document {i}",
                document_type=DocumentType.UNKNOWN.value,
                page_count=10,
                chunk_count=20,
            )
        assert len(store.list_documents()) == 3

    def test_list_empty_when_no_documents(self, store):
        assert store.list_documents() == []


# ── delete_document ────────────────────────────────────────────────────────────

class TestDeleteDocument:
    def test_delete_removes_chunks(self, store):
        chunks = [_make_embedded(_make_chunk("doc1", i), _unit_vec(1, 0, 0, 0)) for i in range(3)]
        store.add_chunks(chunks)
        assert store.get_chunk_count("doc1") == 3

        store.delete_document("doc1")
        assert store.get_chunk_count("doc1") == 0

    def test_delete_removes_registry_entry(self, store):
        store.register_document("doc1", "test.pdf", "Test", DocumentType.UNKNOWN.value, 10, 5)
        assert len(store.list_documents()) == 1

        store.delete_document("doc1")
        assert len(store.list_documents()) == 0

    def test_delete_only_affects_target_document(self, store):
        chunks_a = [_make_embedded(_make_chunk("docA", i), _unit_vec(1, 0, 0, 0)) for i in range(2)]
        chunks_b = [_make_embedded(_make_chunk("docB", i), _unit_vec(0, 1, 0, 0)) for i in range(3)]
        store.add_chunks(chunks_a + chunks_b)

        store.delete_document("docA")

        assert store.get_chunk_count("docA") == 0
        assert store.get_chunk_count("docB") == 3

    def test_delete_nonexistent_document_does_not_raise(self, store):
        """Deleting a document that doesn't exist should be a silent no-op."""
        store.delete_document("does_not_exist")  # should not raise


# ── register_document with abbreviations / get_document_abbreviations ─────────

class TestDocumentAbbreviations:
    """Tests for abbreviation storage in the document registry."""

    def test_register_with_abbreviations_stores_them(self, store):
        """Abbreviations passed to register_document() appear in the registry."""
        abbrevs = {"HRS": "Hawaii Revised Statutes", "EPA": "Environmental Protection Agency"}
        store.register_document(
            document_id="doc1",
            filename="hawaii.pdf",
            document_name="Hawaii SIP",
            document_type=DocumentType.REGIONAL_HAZE_SIP.value,
            page_count=156,
            chunk_count=400,
            abbreviations=abbrevs,
        )
        result = store.get_document_abbreviations("doc1")
        assert result == abbrevs

    def test_register_without_abbreviations_stores_empty_dict(self, store):
        """When abbreviations is omitted, an empty dict is stored (not None)."""
        store.register_document(
            document_id="doc1",
            filename="test.pdf",
            document_name="Test Document",
            document_type=DocumentType.UNKNOWN.value,
            page_count=10,
            chunk_count=20,
        )
        result = store.get_document_abbreviations("doc1")
        assert result == {}

    def test_register_with_none_abbreviations_stores_empty_dict(self, store):
        """Passing abbreviations=None is treated the same as omitting it."""
        store.register_document(
            document_id="doc1",
            filename="test.pdf",
            document_name="Test Document",
            document_type=DocumentType.UNKNOWN.value,
            page_count=10,
            chunk_count=20,
            abbreviations=None,
        )
        result = store.get_document_abbreviations("doc1")
        assert result == {}

    def test_get_abbreviations_unknown_document_returns_empty(self, store):
        """Requesting abbreviations for a document that was never registered returns {}."""
        result = store.get_document_abbreviations("does_not_exist")
        assert result == {}

    def test_abbreviations_survive_registry_roundtrip(self, store, tmp_path):
        """Abbreviations must persist to disk and reload correctly.

        Creates a PersistentClient-backed store (persist_registry=True), registers
        a document with abbreviations, then constructs a new store instance pointed
        at the same directory to verify the JSON was written and re-read correctly.
        """
        import chromadb
        abbrevs = {"BART": "Best Available Retrofit Technology", "SIP": "State Implementation Plan"}
        # Use a real PersistentClient so _persist_registry=True and the JSON is written
        persistent_store = ChromaVectorStore(persist_dir=str(tmp_path))
        persistent_store.register_document(
            document_id="doc_persist",
            filename="sip.pdf",
            document_name="Test SIP",
            document_type=DocumentType.REGIONAL_HAZE_SIP.value,
            page_count=50,
            chunk_count=100,
            abbreviations=abbrevs,
        )
        # Create a fresh instance reading the same directory
        store2 = ChromaVectorStore(persist_dir=str(tmp_path))
        result = store2.get_document_abbreviations("doc_persist")
        assert result == abbrevs
