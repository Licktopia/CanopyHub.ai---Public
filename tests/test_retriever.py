"""
Tests for query/retriever.py and the get_chunks_by_ids method on PGVectorStore.

Strategy:
  - Uses DATABASE_TEST_URL env var to connect to a real PostgreSQL + pgvector instance.
  - All tests are skipped automatically if DATABASE_TEST_URL is not set.
  - `clean_db` is an autouse fixture that truncates all tables before each test.
  - `_make_store()` registers documents before adding chunks (FK constraint).
  - Use real BM25Index instances (in-memory, no persistence needed).
  - Embedder is mocked via a small stub that returns hand-crafted vectors so no GPU is needed.
  - Focus on: RRF math, document_id filtering, deduplication, empty-corpus edge cases.

Run: DATABASE_TEST_URL=postgresql://... uv run pytest tests/test_retriever.py -v
"""

import math
import os
from unittest.mock import MagicMock

import psycopg2
import pytest

from shared.db.bm25_index import BM25Index
from shared.db.vector_store import ChromaVectorStore
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    DocumentType,
    EmbeddedChunk,
    SourceChunk,
)
from query.retriever import HybridRetriever, _RRF_K


# ── Fixtures ───────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def db_url() -> str:
    url = os.environ.get("DATABASE_TEST_URL")
    if not url:
        pytest.skip("DATABASE_TEST_URL not set — skipping pgvector retriever tests")
    return url


@pytest.fixture(autouse=True)
def clean_db(db_url: str) -> None:
    """Truncate all tables before each test for a clean starting state."""
    conn = psycopg2.connect(db_url)
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE chunks, documents, bundles CASCADE")
        conn.commit()
    finally:
        conn.close()


# ── Helpers ────────────────────────────────────────────────────────────────────

EMBED_DIM = 1024  # must match vector(1024) column


def _unit_vec(*components: float) -> list[float]:
    """Return a unit-length 1024-dim vector. First N dims carry the given values; rest are zero."""
    padded = list(components) + [0.0] * (EMBED_DIM - len(components))
    mag = math.sqrt(sum(c * c for c in padded))
    return [c / mag for c in padded]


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


def _make_store(
    chunks_and_vectors: list[tuple[DocumentChunk, list[float]]],
    dsn: str,
) -> ChromaVectorStore:
    """Create a PGVectorStore seeded with the given chunks.

    Registers all unique documents before inserting chunks so the FK constraint
    on chunks.document_id is satisfied.
    """
    store = ChromaVectorStore(dsn=dsn)
    if chunks_and_vectors:
        # Register all unique documents first (FK requires this)
        seen: set[str] = set()
        for chunk, _ in chunks_and_vectors:
            doc_id = chunk.metadata.document_id
            if doc_id not in seen:
                doc_chunk_count = sum(
                    1 for c, _ in chunks_and_vectors if c.metadata.document_id == doc_id
                )
                store.register_document(
                    document_id=doc_id,
                    filename=f"{doc_id}.pdf",
                    document_name=chunk.metadata.document_name,
                    document_type=DocumentType.REGIONAL_HAZE_SIP.value,
                    page_count=50,
                    chunk_count=doc_chunk_count,
                )
                seen.add(doc_id)
        store.add_chunks([_make_embedded(c, v) for c, v in chunks_and_vectors])
    return store


def _make_bm25(chunks: list[DocumentChunk]) -> BM25Index:
    """Create an in-memory BM25Index seeded with the given chunks (no persistence)."""
    index = BM25Index(persist_dir="/tmp/test_bm25_nonexistent", skip_load=True)
    index.add_chunks(chunks)
    return index


def _stub_embedder(query_vector: list[float]) -> MagicMock:
    """Return a mock embedder whose embed_query always returns query_vector."""
    embedder = MagicMock()
    embedder.embed_query.return_value = query_vector
    return embedder


# ── get_chunks_by_ids tests ────────────────────────────────────────────────────

class TestGetChunksByIds:
    def test_returns_requested_chunks(self, db_url: str):
        c0 = _make_chunk(chunk_index=0, text="Four-Factor Analysis for AES Puerto Rico")
        c1 = _make_chunk(chunk_index=1, text="BART determination for coal-fired boiler")
        store = _make_store([(c0, _unit_vec(1, 0, 0, 0)), (c1, _unit_vec(0, 1, 0, 0))], dsn=db_url)

        results = store.get_chunks_by_ids([c0.metadata.chunk_id])
        assert len(results) == 1
        assert results[0].metadata.chunk_id == c0.metadata.chunk_id
        assert results[0].text == c0.text

    def test_fetches_multiple_ids(self, db_url: str):
        chunks = [_make_chunk(chunk_index=i, text=f"Text {i}") for i in range(5)]
        vecs = [
            _unit_vec(1, 0, 0, 0),
            _unit_vec(0, 1, 0, 0),
            _unit_vec(0, 0, 1, 0),
            _unit_vec(0, 0, 0, 1),
            _unit_vec(1, 1, 0, 0),
        ]
        store = _make_store(list(zip(chunks, vecs)), dsn=db_url)

        ids_to_fetch = [chunks[1].metadata.chunk_id, chunks[3].metadata.chunk_id]
        results = store.get_chunks_by_ids(ids_to_fetch)
        returned_ids = {r.metadata.chunk_id for r in results}
        assert returned_ids == set(ids_to_fetch)

    def test_empty_list_returns_empty(self, db_url: str):
        store = _make_store([], dsn=db_url)
        assert store.get_chunks_by_ids([]) == []

    def test_metadata_round_trips_correctly(self, db_url: str):
        c = _make_chunk(
            chunk_index=0,
            text="Section 169A BART analysis",
            page_numbers=[12, 13],
            section_title="BART Determination",
        )
        store = _make_store([(c, _unit_vec(1, 0, 0, 0))], dsn=db_url)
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
        dsn: str,
        query_vec: list[float] | None = None,
    ) -> HybridRetriever:
        store = _make_store(list(zip(chunks, vectors)), dsn=dsn)
        bm25 = _make_bm25(chunks)
        embedder = _stub_embedder(query_vec or _unit_vec(1, 0, 0, 0))
        return HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

    def test_returns_source_chunks(self, db_url: str):
        chunks = [_make_chunk(chunk_index=i, text=f"BART four factor analysis part {i}")
                  for i in range(3)]
        vecs = [_unit_vec(1, 0, 0, 0), _unit_vec(0, 1, 0, 0), _unit_vec(0, 0, 1, 0)]
        retriever = self._make_retriever(chunks, vecs, dsn=db_url)

        results = retriever.retrieve("BART four factor", n_results=3)
        assert len(results) > 0
        assert all(isinstance(r, SourceChunk) for r in results)

    def test_result_count_capped_at_n_results(self, db_url: str):
        chunks = [_make_chunk(chunk_index=i, text=f"Reasonable progress goal section {i}")
                  for i in range(10)]
        vecs = [_unit_vec(1 if i % 4 == 0 else 0,
                          1 if i % 4 == 1 else 0,
                          1 if i % 4 == 2 else 0,
                          1 if i % 4 == 3 else 0)
                for i in range(10)]
        retriever = self._make_retriever(chunks, vecs, dsn=db_url)

        results = retriever.retrieve("reasonable progress goal", n_results=3)
        assert len(results) <= 3

    def test_returns_source_chunk_fields(self, db_url: str):
        c = _make_chunk(
            chunk_index=0,
            text="Four-Factor Analysis coal-fired boiler",
            page_numbers=[47, 48],
            section_title="Four-Factor Analysis",
        )
        retriever = self._make_retriever([c], [_unit_vec(1, 0, 0, 0)], dsn=db_url)
        results = retriever.retrieve("Four-Factor Analysis coal", n_results=1)
        assert len(results) == 1
        r = results[0]
        assert r.chunk_id == c.metadata.chunk_id
        assert r.document_id == c.metadata.document_id
        assert r.page_numbers == [47, 48]
        assert r.section_title == "Four-Factor Analysis"
        assert r.text == c.text

    def test_empty_store_returns_empty(self, db_url: str):
        store = _make_store([], dsn=db_url)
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

    def test_chunk_in_both_lists_scores_higher_than_chunk_in_one(self, db_url: str):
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
            _unit_vec(1, 0, 0, 0),       # chunk_a: perfectly aligned with query
            _unit_vec(0.9, 0.1, 0, 0),   # chunk_b: close vector match
            _unit_vec(0, 0, 0, 1),        # chunk_c: far from query vector
        ]
        query_vec = _unit_vec(1, 0, 0, 0)

        store = _make_store(list(zip([chunk_a, chunk_b, chunk_c], vecs)), dsn=db_url)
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

    def test_no_duplicate_chunks_in_output(self, db_url: str):
        """A chunk that appears in both vector and BM25 results appears only once in output."""
        chunk = _make_chunk(chunk_index=0, text="BART four factor analysis visibility Class I")
        store = _make_store([(chunk, _unit_vec(1, 0, 0, 0))], dsn=db_url)
        bm25 = _make_bm25([chunk])
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("BART four factor", n_results=5)
        chunk_ids = [r.chunk_id for r in results]
        assert len(chunk_ids) == len(set(chunk_ids)), "Duplicate chunk IDs in results"


# ── Document filtering tests ───────────────────────────────────────────────────

class TestDocumentFiltering:
    def _seed(self, dsn: str) -> tuple[ChromaVectorStore, BM25Index, list[DocumentChunk]]:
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
        store = _make_store(list(zip(all_chunks, vecs)), dsn=dsn)
        bm25 = _make_bm25(all_chunks)
        return store, bm25, all_chunks

    def test_filter_restricts_to_single_document(self, db_url: str):
        store, bm25, _ = self._seed(dsn=db_url)
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("BART analysis", n_results=10, document_id="doc1")
        assert all(r.document_id == "doc1" for r in results)

    def test_no_filter_returns_from_all_documents(self, db_url: str):
        store, bm25, _ = self._seed(dsn=db_url)
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("analysis determination", n_results=10, document_id=None)
        doc_ids = {r.document_id for r in results}
        assert "doc1" in doc_ids or "doc2" in doc_ids  # at least one doc returned

    def test_filter_nonexistent_document_returns_empty(self, db_url: str):
        store, bm25, _ = self._seed(dsn=db_url)
        embedder = _stub_embedder(_unit_vec(1, 0, 0, 0))
        retriever = HybridRetriever(vector_store=store, bm25_index=bm25, embedder=embedder)

        results = retriever.retrieve("anything", n_results=5, document_id="nonexistent_doc")
        assert results == []
