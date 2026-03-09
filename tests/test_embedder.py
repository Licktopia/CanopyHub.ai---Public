"""
Tests for shared/embedder/embedder.py

Covers:
  - Factory function: returns VoyageEmbedder for "voyage", raises on unknown provider
  - VoyageEmbedder unit tests (mocked voyageai.Client — no real API calls)
      - embedding_dim property
      - embed_chunks: batching, output shape, metadata preservation
      - embed_query: input_type="query", returns list[float]
      - raises RuntimeError when VOYAGE_API_KEY is unset

Run: pytest tests/test_embedder.py -v
"""

import pytest
from unittest.mock import MagicMock, patch

from shared.embedder.embedder import VoyageEmbedder, get_embedder
from shared.models.schemas import ChunkMetadata, ChunkType, DocumentChunk, EmbeddedChunk


# ── Helpers ────────────────────────────────────────────────────────────────────

def make_chunk(text: str, chunk_id: str = "doc_0001") -> DocumentChunk:
    """Create a minimal DocumentChunk for testing."""
    return DocumentChunk(
        text=text,
        metadata=ChunkMetadata(
            document_id="doc",
            document_name="Test Document",
            chunk_id=chunk_id,
            page_numbers=[1],
            doc_page_numbers=["1"],
            section_title="Section 1",
            chunk_type=ChunkType.TEXT,
            token_count=len(text.split()),
        ),
    )


# ── Factory tests ──────────────────────────────────────────────────────────────

def test_get_embedder_raises_for_unknown_provider(monkeypatch):
    """Factory raises ValueError for any provider value that isn't recognized."""
    monkeypatch.setattr("shared.embedder.embedder.settings.embedding_provider", "openai")
    with pytest.raises(ValueError, match="Unknown embedding provider"):
        get_embedder()


def test_get_embedder_returns_voyage_embedder(monkeypatch):
    """Factory returns a VoyageEmbedder when EMBEDDING_PROVIDER=voyage."""
    monkeypatch.setattr("shared.embedder.embedder.settings.embedding_provider", "voyage")
    with patch("shared.embedder.embedder.VoyageEmbedder") as MockVoyage:
        instance = MagicMock(spec=VoyageEmbedder)
        MockVoyage.return_value = instance
        result = get_embedder()
    MockVoyage.assert_called_once()
    assert result is instance


# ── VoyageEmbedder unit tests ──────────────────────────────────────────────────

@pytest.fixture
def mock_voyage_client():
    """
    VoyageEmbedder with a mocked voyageai.Client — no real API calls.

    The mock embed() returns a response-like object whose .embeddings attribute
    is a list of 1024-element float lists, matching the real Voyage API shape.

    Yielded as (embedder, mock_client) so tests can inspect call arguments.
    """
    def make_response(n: int):
        resp = MagicMock()
        resp.embeddings = [[float(i) / 1024 for i in range(1024)] for _ in range(n)]
        return resp

    with patch("voyageai.Client") as MockClient:
        mock_client = MagicMock()
        MockClient.return_value = mock_client
        mock_client.embed.side_effect = lambda texts, **kwargs: make_response(len(texts))

        with patch("shared.embedder.embedder.settings.voyage_api_key", "test-key"), \
             patch("shared.embedder.embedder.settings.voyage_embedding_model", "voyage-law-2"):
            embedder = VoyageEmbedder()

        yield embedder, mock_client


class TestVoyageEmbedder:

    def test_embedding_dim_is_1024(self, mock_voyage_client):
        """VoyageEmbedder.embedding_dim returns 1024."""
        embedder, _ = mock_voyage_client
        assert embedder.embedding_dim == 1024

    def test_embed_query_calls_voyage_with_query_input_type(self, mock_voyage_client):
        """embed_query passes input_type='query' to the Voyage client."""
        embedder, mock_client = mock_voyage_client
        embedder.embed_query("What BART determinations does this SIP make?")
        call_kwargs = mock_client.embed.call_args.kwargs
        assert call_kwargs.get("input_type") == "query"

    def test_embed_chunks_calls_voyage_with_document_input_type(self, mock_voyage_client):
        """embed_chunks passes input_type='document' to the Voyage client."""
        embedder, mock_client = mock_voyage_client
        embedder.embed_chunks([make_chunk("BART analysis text")])
        call_kwargs = mock_client.embed.call_args.kwargs
        assert call_kwargs.get("input_type") == "document"

    def test_embed_chunks_batches_correctly(self, mock_voyage_client):
        """embed_chunks splits input into batches of at most 128 and calls embed() once per batch."""
        embedder, mock_client = mock_voyage_client
        # 130 chunks should produce 2 batches: 128 + 2
        chunks = [make_chunk(f"text {i}", f"doc_{i:04d}") for i in range(130)]
        embedder.embed_chunks(chunks)
        assert mock_client.embed.call_count == 2
        # First batch gets exactly 128 texts
        first_batch_texts = mock_client.embed.call_args_list[0][0][0]
        assert len(first_batch_texts) == 128
        # Second batch gets the remaining 2
        second_batch_texts = mock_client.embed.call_args_list[1][0][0]
        assert len(second_batch_texts) == 2

    def test_embed_chunks_returns_embedded_chunks_with_correct_metadata(self, mock_voyage_client):
        """embed_chunks returns EmbeddedChunks preserving chunk text and metadata."""
        embedder, _ = mock_voyage_client
        chunk = make_chunk("BART analysis text", "doc_0042")
        result = embedder.embed_chunks([chunk])
        assert len(result) == 1
        assert isinstance(result[0], EmbeddedChunk)
        assert result[0].chunk.text == "BART analysis text"
        assert result[0].chunk.metadata.chunk_id == "doc_0042"
        assert len(result[0].embedding) == 1024

    def test_embed_chunks_empty_returns_empty(self, mock_voyage_client):
        """embed_chunks with an empty list returns [] without calling the Voyage client."""
        embedder, mock_client = mock_voyage_client
        result = embedder.embed_chunks([])
        assert result == []
        mock_client.embed.assert_not_called()

    def test_embed_query_returns_list_of_floats(self, mock_voyage_client):
        """embed_query returns a 1024-element list of floats."""
        embedder, _ = mock_voyage_client
        result = embedder.embed_query("What visibility impairment findings are documented?")
        assert isinstance(result, list)
        assert len(result) == 1024
        assert all(isinstance(v, float) for v in result)

    def test_raises_if_no_api_key(self):
        """VoyageEmbedder raises RuntimeError when VOYAGE_API_KEY is empty."""
        with patch("shared.embedder.embedder.settings.voyage_api_key", ""):
            with pytest.raises(RuntimeError, match="VOYAGE_API_KEY"):
                VoyageEmbedder()


