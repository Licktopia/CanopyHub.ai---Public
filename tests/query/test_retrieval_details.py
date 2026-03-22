"""
Tests for RetrievalDetail tracking in the hybrid retriever.

Verifies that the retriever populates last_retrieval_details with accurate
per-chunk pipeline metadata (vector rank, FTS rank, RRF rank, source type).
"""

from unittest.mock import MagicMock, patch

import pytest

from query.retriever import HybridRetriever, RetrievalDetail, _RRF_K
from shared.models.schemas import ChunkType, SourceChunk


def _make_doc_chunk(chunk_id: str, text: str = "text") -> MagicMock:
    """Create a mock DocumentChunk (as returned by PGVectorStore.query/fts_search)."""
    chunk = MagicMock()
    chunk.metadata.chunk_id = chunk_id
    chunk.metadata.document_id = "doc-1"
    chunk.metadata.document_name = "TestDoc"
    chunk.metadata.page_numbers = [1]
    chunk.metadata.doc_page_numbers = ["1"]
    chunk.metadata.section_title = "Section"
    chunk.metadata.chunk_type = "text"
    chunk.metadata.file_format = "pdf"
    chunk.text = text
    return chunk


class TestRetrievalDetailTracking:
    """Tests for last_retrieval_details population."""

    def test_vector_only_chunk_source(self):
        """Chunk found only in vector search has source='vector'."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        chunk_v = _make_doc_chunk("c-vector")
        store.query.return_value = [chunk_v]
        store.fts_search.return_value = []

        retriever = HybridRetriever(vector_store=store, embedder=embedder)
        retriever.retrieve(query="test", n_results=5)

        details = retriever.last_retrieval_details
        assert len(details) == 1
        assert details[0].chunk_id == "c-vector"
        assert details[0].retrieval_source == "vector"
        assert details[0].vector_rank == 1
        assert details[0].fts_rank is None

    def test_fts_only_chunk_source(self):
        """Chunk found only in FTS has source='fts'."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        chunk_f = _make_doc_chunk("c-fts")
        store.query.return_value = []
        store.fts_search.return_value = [chunk_f]

        retriever = HybridRetriever(vector_store=store, embedder=embedder)
        retriever.retrieve(query="test", n_results=5)

        details = retriever.last_retrieval_details
        assert len(details) == 1
        assert details[0].retrieval_source == "fts"
        assert details[0].vector_rank is None
        assert details[0].fts_rank == 1

    def test_both_source_when_in_both(self):
        """Chunk found in both vector and FTS has source='both'."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        chunk = _make_doc_chunk("c-both")
        store.query.return_value = [chunk]
        store.fts_search.return_value = [chunk]

        retriever = HybridRetriever(vector_store=store, embedder=embedder)
        retriever.retrieve(query="test", n_results=5)

        details = retriever.last_retrieval_details
        assert len(details) == 1
        assert details[0].retrieval_source == "both"
        assert details[0].vector_rank == 1
        assert details[0].fts_rank == 1

    def test_rrf_rank_ordering(self):
        """Chunks are ranked by RRF score in details."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        # c-both appears in both (higher RRF score), c-vector only in vector
        c_both = _make_doc_chunk("c-both")
        c_vector = _make_doc_chunk("c-vector")
        store.query.return_value = [c_both, c_vector]
        store.fts_search.return_value = [c_both]

        retriever = HybridRetriever(vector_store=store, embedder=embedder)
        retriever.retrieve(query="test", n_results=5)

        details = retriever.last_retrieval_details
        assert len(details) == 2
        # c-both should be rank 1 (higher RRF score)
        assert details[0].chunk_id == "c-both"
        assert details[0].rrf_rank == 1
        assert details[1].chunk_id == "c-vector"
        assert details[1].rrf_rank == 2

    def test_rrf_score_computed_correctly(self):
        """RRF score is sum of reciprocal ranks from each source."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        chunk = _make_doc_chunk("c1")
        store.query.return_value = [chunk]  # vector rank 1
        store.fts_search.return_value = [chunk]  # FTS rank 1

        retriever = HybridRetriever(vector_store=store, embedder=embedder)
        retriever.retrieve(query="test", n_results=5)

        details = retriever.last_retrieval_details
        expected_score = 1.0 / (_RRF_K + 1) + 1.0 / (_RRF_K + 1)
        assert abs(details[0].rrf_score - expected_score) < 1e-6

    def test_rerank_positions_populated(self):
        """When reranker is active, rerank_position is set on surviving chunks."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        c1 = _make_doc_chunk("c1")
        c2 = _make_doc_chunk("c2")
        store.query.return_value = [c1, c2]
        store.fts_search.return_value = []

        # Reranker reverses the order
        reranker = MagicMock()
        sc1 = SourceChunk(chunk_id="c1", document_id="doc-1", document_name="TestDoc",
                          page_numbers=[1], doc_page_numbers=["1"], section_title="S",
                          text="text", chunk_type=ChunkType.TEXT)
        sc2 = SourceChunk(chunk_id="c2", document_id="doc-1", document_name="TestDoc",
                          page_numbers=[1], doc_page_numbers=["1"], section_title="S",
                          text="text", chunk_type=ChunkType.TEXT)
        reranker.rerank.return_value = [sc2, sc1]  # c2 first after reranking

        retriever = HybridRetriever(vector_store=store, embedder=embedder, reranker=reranker)
        retriever.retrieve(query="test", n_results=5)

        details = retriever.last_retrieval_details
        detail_by_id = {d.chunk_id: d for d in details}
        assert detail_by_id["c2"].rerank_position == 1
        assert detail_by_id["c1"].rerank_position == 2

    def test_no_reranker_leaves_rerank_fields_none(self):
        """Without a reranker, rerank_position and rerank_score are None."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        chunk = _make_doc_chunk("c1")
        store.query.return_value = [chunk]
        store.fts_search.return_value = []

        retriever = HybridRetriever(vector_store=store, embedder=embedder)
        retriever.retrieve(query="test", n_results=5)

        details = retriever.last_retrieval_details
        assert details[0].rerank_position is None
        assert details[0].rerank_score is None

    def test_details_reset_between_calls(self):
        """Each retrieve() call replaces the previous details."""
        store = MagicMock()
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1] * 128

        c1 = _make_doc_chunk("c1")
        c2 = _make_doc_chunk("c2")

        store.query.return_value = [c1]
        store.fts_search.return_value = []
        retriever = HybridRetriever(vector_store=store, embedder=embedder)
        retriever.retrieve(query="first", n_results=5)
        assert len(retriever.last_retrieval_details) == 1

        store.query.return_value = [c1, c2]
        retriever.retrieve(query="second", n_results=5)
        assert len(retriever.last_retrieval_details) == 2


class TestAnalyticsStore:
    """Tests for shared/db/analytics.py record/mark functions."""

    def test_record_events_handles_empty_details(self):
        """record_retrieval_events with empty details is a no-op."""
        from shared.db.analytics import AnalyticsStore

        store = AnalyticsStore(dsn="postgresql://fake:5432/test")
        # Should not raise or attempt a connection
        store.record_retrieval_events(
            trace_id="t1", quality_tier="focused", program=None,
            bundle_id=None, document_id=None, tool_query="test",
            call_index=0, details=[], returned_chunk_ids=set(),
            chunk_id_to_doc_name={}, chunk_id_to_excerpt_num={},
        )

    def test_mark_citations_handles_empty_set(self):
        """mark_citations with empty cited_chunk_ids is a no-op."""
        from shared.db.analytics import AnalyticsStore

        store = AnalyticsStore(dsn="postgresql://fake:5432/test")
        # Should not raise or attempt a connection
        store.mark_citations(trace_id="t1", cited_chunk_ids=set())

    def test_record_events_catches_connection_error(self):
        """record_retrieval_events logs warning on connection failure."""
        from shared.db.analytics import AnalyticsStore

        store = AnalyticsStore(dsn="postgresql://fake:5432/nonexistent")
        detail = RetrievalDetail(
            chunk_id="c1", retrieval_source="vector",
            vector_rank=1, fts_rank=None,
            rrf_rank=1, rrf_score=0.01,
            rerank_position=None, rerank_score=None,
        )
        # Should log warning, not raise
        store.record_retrieval_events(
            trace_id="t1", quality_tier="focused", program=None,
            bundle_id=None, document_id=None, tool_query="test",
            call_index=0, details=[detail], returned_chunk_ids={"c1"},
            chunk_id_to_doc_name={"c1": "TestDoc"},
            chunk_id_to_excerpt_num={"c1": 1},
        )

    def test_mark_citations_catches_connection_error(self):
        """mark_citations logs warning on connection failure."""
        from shared.db.analytics import AnalyticsStore

        store = AnalyticsStore(dsn="postgresql://fake:5432/nonexistent")
        # Should log warning, not raise
        store.mark_citations(trace_id="t1", cited_chunk_ids={"c1"})
