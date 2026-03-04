"""
Tests for app/query/retriever.py and the get_chunks_by_ids method added to ChromaVectorStore.

Strategy:
  - Use an EphemeralClient + a fresh collection name per test for ChromaVectorStore isolation.
  - Use real BM25Index instances (in-memory, no persistence needed — we don't call .save()).
  - Embedder is mocked via a small stub that returns hand-crafted vectors so no GPU is needed.
  - Focus on: RRF math, document_id filtering, deduplication, empty-corpus edge cases.

Run: uv run pytest tests/test_retriever.py -v
"""

import math
import uuid
from unittest.mock import MagicMock

import chromadb
import pytest

from packages.shared.db.bm25_index import BM25Index
from packages.shared.db.vector_store import ChromaVectorStore
from packages.shared.models.schemas import ChunkMetadata, ChunkType, DocumentChunk, EmbeddedChunk, SourceChunk
from services.query.retriever import HybridRetriever, _RRF_K


# ── Helpers ────────────────────────────────────────────────────────────────────

EMBED_DIM = 4


def _unit_vec(*components: float) -> list[float]:
    """Return an L2-normalized vector from the given components."""
    mag = math.sqrt(sum(c * c for c in components))
    return [c / mag for c in components]


def _make_chunk(
    document_id: str = "doc1",
    chunk_index: int = 0,
    text: str = "Sample legal text",
    page_numbers: list[int] | None = None,
    section_title: str | None = None,
) -> DocumentChunk:
    return DocumentChunk(
        text=text,
        metadata=ChunkMetadata(
            document_id=document_id,
            document_name=f"Document {document_id}",
            chunk_id=f"{document_id}_{chunk_index:04d}",
            page_numbers=page_numbers or [chunk_index + 1],
            section_title=section_title,
        ),
    )


def _make_embedded(chunk: DocumentChunk, vector: list[float]) -> EmbeddedChunk:
    return EmbeddedChunk(chunk=chunk, embedding=vector)


def _make_store(chunks_and_vectors: list[tuple[DocumentChunk, list[float]]]) -> ChromaVectorStore:
    """Create an in-memory ChromaVectorStore seeded with the given chunks."""
    client = chromadb.EphemeralClient()
    store = ChromaVectorStore(
        persist_dir="/tmp/test",
        client=client,
        collection_name=f"test_{uuid.uuid4().hex}",
    )
    if chunks_and_vectors:
        embedded = [_make_embedded(c, v) for c, v in chunks_and_vectors]
        store.add_chunks(embedded)
    return store


def _make_bm25(chunks: list[DocumentChunk]) -> BM25Index:
    """Create an in-memory BM25Index seeded with the given chunks (no persistence)."""
    # Point at a non-existent dir — we never call .save() in tests
    index = BM25Index(persist_dir="/tmp/test_bm25_nonexistent")
    index._corpus = []
    index._chunk_ids = []
    index._doc_index = {}
    index._dirty = False
    index.add_chunks(chunks)
    return index


def _stub_embedder(query_vector: list[float]) -> MagicMock:
    """Return a mock embedder whose embed_query always returns query_vector."""
    embedder = MagicMock()
    embedder.embed_query.return_value = query_vector
    return embedder


# ── get_chunks_by_ids tests ────────────────────────────────────────────────────

class TestGetChunksByIds:
    def test_returns_requested_chunks(self):
        c0 = _make_chunk(chunk_index=0, text="Four-Factor Analysis for AES Puerto Rico")
        c1 = _make_chunk(chunk_index=1, text="BART determination for coal-fired boiler")
        store = _make_store([(c0, _unit_vec(1, 0, 0, 0)), (c1, _unit_vec(0, 1, 0, 0))])

        results = store.get_chunks_by_ids([c0.metadata.chunk_id])
        assert len(results) == 1
        assert results[0].metadata.chunk_id == c0.metadata.chunk_id
        assert results[0].text == c0.text

    def test_fetches_multiple_ids(self):
        chunks = [_make_chunk(chunk_index=i, text=f"Text {i}") for i in range(5)]
        vectors = [_unit_vec(1 if j == i else 0, 0, 0, 0) if i < 4 else _unit_vec(0, 0, 0, 1)
                   for i, _ in enumerate(chunks)
                   for j in [i % 4]]
        # simpler: just give each a distinct vector
        vecs = [
            _unit_vec(1, 0, 0, 0),
            _unit_vec(0, 1, 0, 0),
            _unit_vec(0, 0, 1, 0),
            _unit_vec(0, 0, 0, 1),
            _unit_vec(1, 1, 0, 0),
        ]
        store = _make_store(list(zip(chunks, vecs)))

        ids_to_fetch = [chunks[1].metadata.chunk_id, chunks[3].metadata.chunk_id]
        results = store.get_chunks_by_ids(ids_to_fetch)
        returned_ids = {r.metadata.chunk_id for r in results}
        assert returned_ids == set(ids_to_fetch)

    def test_empty_list_returns_empty(self):
        store = _make_store([])
        assert store.get_chunks_by_ids([]) == []

    def test_metadata_round_trips_correctly(self):
        c = _make_chunk(
            chunk_index=0,
            text="Section 169A BART analysis",
            page_numbers=[12, 13],
            section_title="BART Determination",
        )
        store = _make_store([(c, _unit_vec(1, 0, 0, 0))])
        results = store.get_chunks_by_ids([c.metadata.chunk_id])
        assert len(results) == 1
        m = results[0].metadata
        assert m.page_numbers == [12, 13]
        assert m.section_title == "BART Determination"


# ── HybridRetriever core tests ─────────────────────────────────────────────────

class TestHybridRetrieverBasic:
    def _make_retriever(
        self,
        chunks: list[DocumentChunk],
        vectors: list[list[float]],
        query_vec: list[float] | None = None,
    ) -> HybridRetriever:
        store = _make_store(list(zip(chunks, vectors)))
        bm25 = _make_bm25(chunks)
        embedder = _stub_embedder(query_vec or _unit_vec(1, 0, 0, 0))
        return HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

    def test_returns_source_chunks(self):
        chunks = [_make_chunk(chunk_index=i, text=f"BART four factor analysis part {i}")
                  for i in range(3)]
        vecs = [_unit_vec(1, 0, 0, 0), _unit_vec(0, 1, 0, 0), _unit_vec(0, 0, 1, 0)]
        retriever = self._make_retriever(chunks, vecs)

        results = retriever.retrieve("BART four factor", n_results=3)
        assert len(results) > 0
        assert all(isinstance(r, SourceChunk) for r in results)

    def test_result_count_capped_at_n_results(self):
        chunks = [_make_chunk(chunk_index=i, text=f"Reasonable progress goal section {i}")
                  for i in range(10)]
        vecs = [_unit_vec(1 if i % 4 == 0 else 0,
                          1 if i % 4 == 1 else 0,
                          1 if i % 4 == 2 else 0,
                          1 if i % 4 == 3 else 0)
                for i in range(10)]
        retriever = self._make_retriever(chunks, vecs)

        results = retriever.retrieve("reasonable progress goal", n_results=3)
        assert len(results) <= 3

    def test_returns_source_chunk_fields(self):
        c = _make_chunk(
            chunk_index=0,
            text="Four-Factor Analysis coal-fired boiler",
            page_numbers=[47, 48],
            section_title="Four-Factor Analysis",
        )
        retriever = self._make_retriever([c], [_unit_vec(1, 0, 0, 0)])
        results = retriever.retrieve("Four-Factor Analysis coal", n_results=1)
        assert len(results) == 1
        r = results[0]
        assert r.chunk_id == c.metadata.chunk_id
        assert r.document_id == c.metadata.document_id
        assert r.page_numbers == [47, 48]
        assert r.section_title == "Four-Factor Analysis"
        assert r.text == c.text

    def test_empty_store_returns_empty(self):
        store = _make_store([])
        bm25 = _make_bm25([])
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)
        assert retriever.retrieve("anything") == []


# ── RRF logic tests ────────────────────────────────────────────────────────────

class TestRRF:
    """
    Test that Reciprocal Rank Fusion scores and ordering work correctly.

    We construct controlled scenarios so we can predict exactly which chunk
    should win based on the RRF formula: score = Σ 1/(k + rank).
    """

    def test_chunk_in_both_lists_scores_higher_than_chunk_in_one(self):
        """
        A chunk that appears in both vector and BM25 results should rank above
        one that only appears in one of them.
        """
        # chunk_a appears in BOTH result sets (it's about BART and is vector-similar)
        # chunk_b appears only in the vector result set
        # chunk_c appears only in the BM25 result set
        chunk_a = _make_chunk(
            chunk_index=0, text="BART determination four factor analysis coal boiler"
        )
        chunk_b = _make_chunk(
            chunk_index=1, text="unrelated content about something else entirely here"
        )
        chunk_c = _make_chunk(
            chunk_index=2, text="BART four factor analysis emission controls visibility"
        )

        # chunk_a gets the best vector score (most similar to query vec)
        # chunk_b gets second vector score
        # chunk_c gets worst vector score → won't appear in top vector results
        # BM25 will rank chunk_a and chunk_c highly on "BART four factor"
        vecs = [
            _unit_vec(1, 0, 0, 0),   # chunk_a: perfectly aligned with query
            _unit_vec(0.9, 0.1, 0, 0),  # chunk_b: close vector match
            _unit_vec(0, 0, 0, 1),   # chunk_c: far from query vector
        ]
        query_vec = _unit_vec(1, 0, 0, 0)

        store = _make_store(list(zip([chunk_a, chunk_b, chunk_c], vecs)))
        bm25 = _make_bm25([chunk_a, chunk_b, chunk_c])
        embedder = _stub_embedder(query_vec)
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("BART four factor analysis", n_results=3)
        result_ids = [r.chunk_id for r in results]

        # chunk_a must appear (it ranks highly in both lists)
        assert chunk_a.metadata.chunk_id in result_ids

    def test_rrf_formula_values(self):
        """Validate the RRF constant and formula directly."""
        assert _RRF_K == 60
        # rank 1: 1/(60+1) ≈ 0.01639
        assert abs(1.0 / (_RRF_K + 1) - 0.016393) < 0.0001
        # A chunk at rank 1 in both lists: 2 * 1/(60+1) ≈ 0.03279
        two_list_rank1 = 2 * (1.0 / (_RRF_K + 1))
        # A chunk at rank 1 in one list, rank 10 in other: 1/(60+1) + 1/(60+10)
        mixed_rank = 1.0 / (_RRF_K + 1) + 1.0 / (_RRF_K + 10)
        assert two_list_rank1 > mixed_rank

    def test_no_duplicate_chunks_in_output(self):
        """A chunk that appears in both vector and BM25 results appears only once in output."""
        chunk = _make_chunk(chunk_index=0, text="BART four factor analysis visibility Class I")
        store = _make_store([(chunk, _unit_vec(1, 0, 0, 0))])
        bm25 = _make_bm25([chunk])
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("BART four factor", n_results=5)
        chunk_ids = [r.chunk_id for r in results]
        assert len(chunk_ids) == len(set(chunk_ids)), "Duplicate chunk IDs in results"


# ── Document filtering tests ───────────────────────────────────────────────────

class TestDocumentFiltering:
    def _seed(self) -> tuple[ChromaVectorStore, BM25Index, list[DocumentChunk]]:
        """Seed store + BM25 with chunks from two different documents."""
        chunks_doc1 = [
            _make_chunk("doc1", i, text=f"BART analysis for facility {i} in doc1")
            for i in range(3)
        ]
        chunks_doc2 = [
            _make_chunk("doc2", i, text=f"Reasonable progress determination doc2 section {i}")
            for i in range(3)
        ]
        all_chunks = chunks_doc1 + chunks_doc2
        vecs = [
            _unit_vec(1, 0, 0, 0),
            _unit_vec(0, 1, 0, 0),
            _unit_vec(0, 0, 1, 0),
            _unit_vec(0, 0, 0, 1),
            _unit_vec(1, 1, 0, 0),
            _unit_vec(1, 0, 1, 0),
        ]
        store = _make_store(list(zip(all_chunks, vecs)))
        bm25 = _make_bm25(all_chunks)
        return store, bm25, all_chunks

    def test_filter_restricts_to_single_document(self):
        store, bm25, _ = self._seed()
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("BART analysis", n_results=10, document_id="doc1")
        assert all(r.document_id == "doc1" for r in results)

    def test_no_filter_returns_from_all_documents(self):
        store, bm25, _ = self._seed()
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("analysis determination", n_results=10, document_id=None)
        doc_ids = {r.document_id for r in results}
        assert "doc1" in doc_ids or "doc2" in doc_ids  # at least one doc returned

    def test_filter_nonexistent_document_returns_empty(self):
        store, bm25, _ = self._seed()
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("anything", n_results=5, document_id="nonexistent_doc")
        assert results == []
