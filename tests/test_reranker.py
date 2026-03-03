"""
Tests for app/query/reranker.py.

Strategy:
  - LocalReranker unit tests use the real CrossEncoder model (bge-reranker-v2-m3).
    CrossEncoder inference on short text pairs is fast (<1s on GPU), so no `slow`
    mark is needed. Tests use short, distinctive texts with obvious relevance signals.
  - Retriever integration tests inject a mock reranker into HybridRetriever to
    verify the wiring without loading any ML models.
  - VoyageReranker stub test verifies it raises NotImplementedError on init.
  - Factory tests verify get_reranker() returns the right type and raises on bad input.

Run: uv run pytest tests/test_reranker.py -v
"""

from unittest.mock import MagicMock, patch

import pytest

from packages.shared.models.schemas import ChunkMetadata, ChunkType, SourceChunk
from services.query.reranker import BaseReranker, LocalReranker, VoyageReranker, get_reranker


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_source_chunk(
    chunk_id: str = "doc1_0000",
    text: str = "Sample legal text",
    document_id: str = "doc1",
) -> SourceChunk:
    return SourceChunk(
        chunk_id=chunk_id,
        document_id=document_id,
        document_name="Test Document",
        page_numbers=[1],
        doc_page_numbers=["1"],
        section_title=None,
        text=text,
        chunk_type=ChunkType.TEXT,
    )


# ── LocalReranker unit tests ───────────────────────────────────────────────────

class TestLocalRerankerUnit:
    """Unit tests for LocalReranker using the real bge-reranker-v2-m3 model."""

    @pytest.fixture(scope="class")
    def reranker(self) -> LocalReranker:
        """Load the reranker once per test class — model load is expensive."""
        return LocalReranker()

    def test_returns_exactly_top_k_chunks(self, reranker: LocalReranker):
        """rerank() must return exactly top_k chunks (not more, not fewer)."""
        chunks = [_make_source_chunk(f"doc1_{i:04d}", f"Chunk text {i}") for i in range(10)]
        result = reranker.rerank(query="BART determination", chunks=chunks, top_k=3)
        assert len(result) == 3

    def test_results_are_source_chunks(self, reranker: LocalReranker):
        """Every item returned must be a SourceChunk."""
        chunks = [_make_source_chunk(f"doc1_{i:04d}", f"Text {i}") for i in range(5)]
        result = reranker.rerank(query="Four-Factor Analysis", chunks=chunks, top_k=2)
        for item in result:
            assert isinstance(item, SourceChunk)

    def test_most_relevant_chunk_ranks_first(self, reranker: LocalReranker):
        """
        The most clearly relevant chunk should rank first.

        We use an obvious signal: one chunk discusses the exact query topic,
        the others are about completely unrelated subjects. The cross-encoder
        should confidently rank the on-topic chunk highest.
        """
        on_topic = _make_source_chunk(
            chunk_id="doc1_0000",
            text=(
                "The BART determination for this facility concludes that the best "
                "available retrofit technology is low-NOx burners."
            ),
        )
        off_topic_1 = _make_source_chunk(
            chunk_id="doc1_0001",
            text="The water table elevation varies seasonally by approximately 2 meters.",
        )
        off_topic_2 = _make_source_chunk(
            chunk_id="doc1_0002",
            text="Annual precipitation in this region averages 45 inches per year.",
        )

        chunks = [off_topic_1, off_topic_2, on_topic]  # on_topic not first in input
        result = reranker.rerank(
            query="What is the BART determination for the facility?",
            chunks=chunks,
            top_k=3,
        )

        assert result[0].chunk_id == on_topic.chunk_id, (
            f"Expected on-topic chunk first, got chunk_id={result[0].chunk_id!r}"
        )

    def test_top_k_larger_than_chunks_returns_all(self, reranker: LocalReranker):
        """top_k >= len(chunks) must return all chunks, not raise."""
        chunks = [_make_source_chunk(f"doc1_{i:04d}", f"Legal text {i}") for i in range(3)]
        result = reranker.rerank(query="Class I area visibility", chunks=chunks, top_k=100)
        assert len(result) == 3

    def test_empty_chunks_returns_empty(self, reranker: LocalReranker):
        """Passing an empty list must return an empty list, not raise."""
        result = reranker.rerank(query="BART", chunks=[], top_k=5)
        assert result == []

    def test_chunk_ids_are_preserved(self, reranker: LocalReranker):
        """Chunk IDs must survive reranking unchanged."""
        original_ids = {f"doc1_{i:04d}" for i in range(5)}
        chunks = [_make_source_chunk(cid, f"Text about topic {i}") for i, cid in enumerate(sorted(original_ids))]
        result = reranker.rerank(query="visibility impairment", chunks=chunks, top_k=5)
        returned_ids = {c.chunk_id for c in result}
        assert returned_ids == original_ids


# ── Retriever integration with mock reranker ───────────────────────────────────

class TestRerankerIntegrationWithRetriever:
    """
    Verify HybridRetriever correctly wires the reranker.

    We mock both the reranker and the underlying retrieval stores so this test
    runs without GPU, ChromaDB, or any real data. The focus is on wiring:
    does the retriever call rerank() with the right arguments and return its output?
    """

    def _make_retriever_with_mock_reranker(self, mock_reranker: MagicMock):
        """Build a HybridRetriever with all stores mocked, plus the mock reranker."""
        from services.query.retriever import HybridRetriever

        # Stub SourceChunks that the mock stores will return
        rrf_chunks = [
            _make_source_chunk(f"doc1_{i:04d}", f"RRF result {i}")
            for i in range(5)
        ]
        reranked_chunks = rrf_chunks[:2]  # reranker trims to 2

        # Mock embedder
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1, 0.2, 0.3, 0.4]

        # Mock vector store
        vector_store = MagicMock()
        vector_store.get_bundle_document_ids.return_value = []
        # vector search returns DocumentChunk-like objects with metadata
        from packages.shared.models.schemas import ChunkMetadata, DocumentChunk
        dc_chunks = []
        for i, sc in enumerate(rrf_chunks):
            dc = MagicMock()
            dc.metadata = ChunkMetadata(
                document_id=sc.document_id,
                document_name=sc.document_name,
                chunk_id=sc.chunk_id,
                page_numbers=sc.page_numbers,
                doc_page_numbers=sc.doc_page_numbers,
                section_title=sc.section_title,
                chunk_type=sc.chunk_type.value,
            )
            dc.text = sc.text
            dc_chunks.append(dc)
        vector_store.query.return_value = dc_chunks
        vector_store.get_chunks_by_ids.return_value = dc_chunks

        # Mock BM25 index — returns (chunk_id, score) pairs
        bm25_index = MagicMock()
        bm25_index.search.return_value = [
            (sc.chunk_id, 0.9 - i * 0.1) for i, sc in enumerate(rrf_chunks)
        ]

        # Configure mock reranker to return a trimmed list
        mock_reranker.rerank.return_value = reranked_chunks

        retriever = HybridRetriever(
            vector_store=vector_store,
            bm25_index=bm25_index,
            embedder=embedder,
            reranker=mock_reranker,
        )
        return retriever, reranked_chunks

    def test_reranker_called_with_query_and_chunks(self):
        """reranker.rerank() must be called with the user query and RRF results."""
        mock_reranker = MagicMock(spec=BaseReranker)
        mock_reranker.rerank.return_value = []
        retriever, _ = self._make_retriever_with_mock_reranker(mock_reranker)

        retriever.retrieve(query="BART determination for AES Puerto Rico")

        assert mock_reranker.rerank.called
        call_kwargs = mock_reranker.rerank.call_args
        # query should be passed
        assert call_kwargs.kwargs.get("query") == "BART determination for AES Puerto Rico" or \
               (call_kwargs.args and call_kwargs.args[0] == "BART determination for AES Puerto Rico")

    def test_retriever_returns_reranker_output(self):
        """retrieve() must return exactly what the reranker returns."""
        mock_reranker = MagicMock(spec=BaseReranker)
        retriever, expected_chunks = self._make_retriever_with_mock_reranker(mock_reranker)

        result = retriever.retrieve(query="Four-Factor Analysis for Plant X")

        assert result == expected_chunks

    def test_reranker_receives_top_k_rerank_param(self):
        """reranker.rerank() top_k is min(n_results, settings.top_k_rerank).

        When the caller requests more results than the rerank cap, the reranker
        is called with top_k=top_k_rerank. When n_results < top_k_rerank, the
        reranker respects n_results so the caller gets exactly what they asked for.
        """
        from packages.shared.config import settings

        mock_reranker = MagicMock(spec=BaseReranker)
        mock_reranker.rerank.return_value = []
        retriever, _ = self._make_retriever_with_mock_reranker(mock_reranker)

        # Request more than the cap → reranker receives top_k_rerank
        retriever.retrieve(query="visibility impairment", n_results=settings.top_k_rerank + 5)

        call_kwargs = mock_reranker.rerank.call_args
        top_k_arg = call_kwargs.kwargs.get("top_k") or call_kwargs.args[2]
        assert top_k_arg == settings.top_k_rerank

    def test_no_reranker_skips_reranking(self):
        """When reranker=None, HybridRetriever uses RRF-only path (no rerank call)."""
        from services.query.retriever import HybridRetriever
        from packages.shared.models.schemas import ChunkMetadata, DocumentChunk

        # Minimal mocks for the no-reranker path
        embedder = MagicMock()
        embedder.embed_query.return_value = [0.1, 0.2, 0.3, 0.4]

        sc = _make_source_chunk("doc1_0000", "Test text")
        dc = MagicMock()
        dc.metadata = ChunkMetadata(
            document_id=sc.document_id,
            document_name=sc.document_name,
            chunk_id=sc.chunk_id,
            page_numbers=sc.page_numbers,
            doc_page_numbers=sc.doc_page_numbers,
            section_title=sc.section_title,
            chunk_type=sc.chunk_type.value,
        )
        dc.text = sc.text

        vector_store = MagicMock()
        vector_store.query.return_value = [dc]
        vector_store.get_chunks_by_ids.return_value = [dc]

        bm25_index = MagicMock()
        bm25_index.search.return_value = [(sc.chunk_id, 0.9)]

        retriever = HybridRetriever(
            vector_store=vector_store,
            bm25_index=bm25_index,
            embedder=embedder,
            reranker=None,  # explicitly no reranker
        )

        result = retriever.retrieve(query="test query", n_results=5)
        # Should return SourceChunks from RRF, not crash
        assert len(result) >= 1
        assert isinstance(result[0], SourceChunk)


# ── VoyageReranker unit tests ──────────────────────────────────────────────────

class TestVoyageRerankerUnit:
    """Unit tests for VoyageReranker with a mocked voyageai.Client."""

    def _make_mock_voyage_client(self, relevance_scores: list[float]):
        """
        Build a mock voyageai.Client whose rerank() returns results in descending
        order of the provided relevance_scores.

        Voyage returns results already sorted descending. We simulate this by
        creating RerankingResult-like objects with .index and .relevance_score.
        """
        from unittest.mock import MagicMock

        # Build mock rerank results sorted descending by score
        indexed = sorted(enumerate(relevance_scores), key=lambda t: t[1], reverse=True)

        mock_results = []
        for idx, score in indexed:
            r = MagicMock()
            r.index = idx
            r.relevance_score = score
            mock_results.append(r)

        mock_response = MagicMock()
        mock_response.results = mock_results

        mock_client = MagicMock()
        mock_client.rerank.return_value = mock_response
        return mock_client

    def test_init_raises_if_no_api_key(self):
        """VoyageReranker.__init__ must raise RuntimeError when VOYAGE_API_KEY is unset."""
        with patch("services.query.reranker.settings") as mock_settings:
            mock_settings.voyage_api_key = ""
            import sys
            import types
            # Ensure voyageai is importable without a real install
            fake_voyageai = types.ModuleType("voyageai")
            fake_voyageai.Client = MagicMock()
            with patch.dict(sys.modules, {"voyageai": fake_voyageai}):
                with pytest.raises(RuntimeError, match="VOYAGE_API_KEY"):
                    VoyageReranker()

    def test_rerank_calls_voyage_with_correct_args(self):
        """rerank() must call client.rerank() with query, texts, model, and top_k."""
        mock_client = self._make_mock_voyage_client([0.9, 0.7, 0.5])
        chunks = [_make_source_chunk(f"doc1_{i:04d}", f"Chunk {i}") for i in range(3)]

        import sys, types
        fake_voyageai = types.ModuleType("voyageai")
        fake_voyageai.Client = MagicMock(return_value=mock_client)

        with patch.dict(sys.modules, {"voyageai": fake_voyageai}):
            with patch("services.query.reranker.settings") as mock_settings:
                mock_settings.voyage_api_key = "test-key"
                mock_settings.voyage_rerank_model = "rerank-2.5"
                reranker = VoyageReranker()

        reranker.rerank(query="BART determination", chunks=chunks, top_k=3)

        mock_client.rerank.assert_called_once_with(
            "BART determination",
            ["Chunk 0", "Chunk 1", "Chunk 2"],
            model="rerank-2.5",
            top_k=3,
        )

    def test_rerank_returns_chunks_sorted_by_relevance(self):
        """rerank() must return chunks in descending relevance order."""
        # chunk index 2 has highest score, then 0, then 1
        mock_client = self._make_mock_voyage_client([0.7, 0.3, 0.9])
        chunks = [_make_source_chunk(f"doc1_{i:04d}", f"Chunk {i}") for i in range(3)]

        import sys, types
        fake_voyageai = types.ModuleType("voyageai")
        fake_voyageai.Client = MagicMock(return_value=mock_client)

        with patch.dict(sys.modules, {"voyageai": fake_voyageai}):
            with patch("services.query.reranker.settings") as mock_settings:
                mock_settings.voyage_api_key = "test-key"
                mock_settings.voyage_rerank_model = "rerank-2.5"
                reranker = VoyageReranker()

        result = reranker.rerank(query="BART", chunks=chunks, top_k=3)

        assert len(result) == 3
        assert result[0].chunk_id == "doc1_0002"  # highest score
        assert result[1].chunk_id == "doc1_0000"  # second
        assert result[2].chunk_id == "doc1_0001"  # lowest

    def test_rerank_respects_top_k(self):
        """rerank() must pass min(top_k, len(chunks)) to the API and return at most top_k."""
        mock_client = self._make_mock_voyage_client([0.9, 0.7, 0.5, 0.3, 0.1])
        chunks = [_make_source_chunk(f"doc1_{i:04d}", f"Chunk {i}") for i in range(5)]

        import sys, types
        fake_voyageai = types.ModuleType("voyageai")
        fake_voyageai.Client = MagicMock(return_value=mock_client)

        # Trim mock_client to return only top_k=2 results
        mock_client.rerank.return_value.results = mock_client.rerank.return_value.results[:2]

        with patch.dict(sys.modules, {"voyageai": fake_voyageai}):
            with patch("services.query.reranker.settings") as mock_settings:
                mock_settings.voyage_api_key = "test-key"
                mock_settings.voyage_rerank_model = "rerank-2.5"
                reranker = VoyageReranker()

        result = reranker.rerank(query="Four-Factor Analysis", chunks=chunks, top_k=2)

        # Verify top_k was passed to API
        call_args = mock_client.rerank.call_args
        assert call_args.kwargs.get("top_k") == 2 or call_args.args[3] == 2

        assert len(result) == 2

    def test_rerank_empty_input_returns_empty(self):
        """rerank() with an empty chunks list must return [] without calling the API."""
        import sys, types
        fake_voyageai = types.ModuleType("voyageai")
        mock_client = MagicMock()
        fake_voyageai.Client = MagicMock(return_value=mock_client)

        with patch.dict(sys.modules, {"voyageai": fake_voyageai}):
            with patch("services.query.reranker.settings") as mock_settings:
                mock_settings.voyage_api_key = "test-key"
                mock_settings.voyage_rerank_model = "rerank-2.5"
                reranker = VoyageReranker()

        result = reranker.rerank(query="BART", chunks=[], top_k=5)

        assert result == []
        mock_client.rerank.assert_not_called()


# ── Factory function ───────────────────────────────────────────────────────────

class TestGetReranker:
    def test_returns_local_reranker_for_local_provider(self):
        """get_reranker() with RERANKER_PROVIDER=local must return a LocalReranker."""
        with patch("services.query.reranker.settings") as mock_settings:
            mock_settings.reranker_provider = "local"
            mock_settings.local_rerank_model = "BAAI/bge-reranker-v2-m3"
            # Patch LocalReranker.__init__ to avoid loading the real model
            with patch.object(LocalReranker, "__init__", return_value=None):
                result = get_reranker()
        assert isinstance(result, LocalReranker)

    def test_raises_value_error_for_unknown_provider(self):
        """get_reranker() must raise ValueError for an unrecognised provider string."""
        with patch("services.query.reranker.settings") as mock_settings:
            mock_settings.reranker_provider = "unknown_provider_xyz"
            with pytest.raises(ValueError, match="Unknown reranker provider"):
                get_reranker()

    def test_get_reranker_returns_voyage_reranker(self):
        """get_reranker() with RERANKER_PROVIDER=voyage must return a VoyageReranker."""
        import sys, types
        fake_voyageai = types.ModuleType("voyageai")
        fake_voyageai.Client = MagicMock()

        with patch.dict(sys.modules, {"voyageai": fake_voyageai}):
            with patch("services.query.reranker.settings") as mock_settings:
                mock_settings.reranker_provider = "voyage"
                mock_settings.voyage_api_key = "test-key"
                mock_settings.voyage_rerank_model = "rerank-2.5"
                result = get_reranker()
        assert isinstance(result, VoyageReranker)

    def test_provider_comparison_is_case_insensitive(self):
        """Provider string must be lowercased before comparison."""
        with patch("services.query.reranker.settings") as mock_settings:
            mock_settings.reranker_provider = "LOCAL"  # uppercase
            mock_settings.local_rerank_model = "BAAI/bge-reranker-v2-m3"
            with patch.object(LocalReranker, "__init__", return_value=None):
                result = get_reranker()
        assert isinstance(result, LocalReranker)
