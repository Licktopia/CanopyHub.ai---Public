"""
Tests for app/ingestion/embedder.py

Covers:
  - Factory function: returns correct embedder type, raises on unknown / unimplemented provider
  - LocalEmbedder unit tests (model is mocked — no GPU or model download required)
      - embedding_dim property
      - embed_chunks: output length, ordering, metadata preservation, vector shape
      - embed_chunks: returns Python floats (not numpy scalars) for JSON serialization
      - embed_chunks: empty input returns empty list without calling the model
      - embed_query: returns list[float] of correct length
      - normalize_embeddings=True is always requested
  - Integration tests (marked slow — actually loads bge-m3, ~30s first run)
      - Model loads without error
      - embed_query returns correctly shaped, normalized vector
      - embed_chunks returns correctly shaped, normalized vectors
      - Semantically different texts produce different embedding vectors
      - Semantically similar texts have high cosine similarity

Run fast tests only: pytest tests/test_embedder.py -m "not slow"
Run all (including GPU): pytest tests/test_embedder.py -m slow
"""

import numpy as np
import pytest
from unittest.mock import MagicMock, patch

from packages.shared.embedder.embedder import LocalEmbedder, VoyageEmbedder, get_embedder
from packages.shared.models.schemas import ChunkMetadata, ChunkType, DocumentChunk, EmbeddedChunk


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


def cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """Dot product of two L2-normalized vectors == cosine similarity."""
    return sum(a * b for a, b in zip(v1, v2))


# ── Fixtures ───────────────────────────────────────────────────────────────────

@pytest.fixture
def mock_embedder():
    """
    LocalEmbedder with a mocked SentenceTransformer — no GPU or model download needed.

    The mock encode() returns deterministic-shaped numpy arrays that match real
    bge-m3 output dimensions, so we can test all pipeline logic without I/O.

    Yielded as (embedder, mock_model) so individual tests can inspect mock calls.
    """
    # We patch at the source module so that the lazy `from sentence_transformers import
    # SentenceTransformer` inside LocalEmbedder.__init__ picks up the mock.
    with patch("sentence_transformers.SentenceTransformer") as MockST:
        mock_model = MagicMock()
        MockST.return_value = mock_model

        def fake_encode(texts, **kwargs):
            # Return correctly shaped numpy array regardless of input type.
            if isinstance(texts, list):
                return np.random.rand(len(texts), 1024).astype(np.float32)
            else:
                # Single string (embed_query path)
                return np.random.rand(1024).astype(np.float32)

        mock_model.encode.side_effect = fake_encode

        # Force CPU so this test never fails on machines without CUDA.
        with patch("torch.cuda.is_available", return_value=False):
            embedder = LocalEmbedder(model_name="BAAI/bge-m3", device="cpu")

        yield embedder, mock_model


# ── Factory tests ──────────────────────────────────────────────────────────────

def test_get_embedder_returns_local_embedder(monkeypatch):
    """Factory returns a LocalEmbedder when EMBEDDING_PROVIDER=local."""
    monkeypatch.setattr("packages.shared.embedder.embedder.settings.embedding_provider", "local")
    with patch("packages.shared.embedder.embedder.LocalEmbedder") as MockLocal:
        instance = MagicMock(spec=LocalEmbedder)
        MockLocal.return_value = instance
        result = get_embedder()
    MockLocal.assert_called_once()
    assert result is instance


def test_get_embedder_raises_for_unknown_provider(monkeypatch):
    """Factory raises ValueError for any provider value that isn't recognized."""
    monkeypatch.setattr("packages.shared.embedder.embedder.settings.embedding_provider", "openai")
    with pytest.raises(ValueError, match="Unknown embedding provider"):
        get_embedder()


def test_get_embedder_returns_voyage_embedder(monkeypatch):
    """Factory returns a VoyageEmbedder when EMBEDDING_PROVIDER=voyage."""
    monkeypatch.setattr("packages.shared.embedder.embedder.settings.embedding_provider", "voyage")
    with patch("packages.shared.embedder.embedder.VoyageEmbedder") as MockVoyage:
        instance = MagicMock(spec=VoyageEmbedder)
        MockVoyage.return_value = instance
        result = get_embedder()
    MockVoyage.assert_called_once()
    assert result is instance


def test_get_embedder_case_insensitive(monkeypatch):
    """Provider name comparison is case-insensitive (LOCAL == local == Local)."""
    monkeypatch.setattr("packages.shared.embedder.embedder.settings.embedding_provider", "LOCAL")
    with patch("packages.shared.embedder.embedder.LocalEmbedder") as MockLocal:
        MockLocal.return_value = MagicMock()
        get_embedder()
    MockLocal.assert_called_once()


# ── embedding_dim ──────────────────────────────────────────────────────────────

def test_embedding_dim_is_1024(mock_embedder):
    """LocalEmbedder.embedding_dim returns 1024 (bge-m3 dense output size)."""
    embedder, _ = mock_embedder
    assert embedder.embedding_dim == 1024


# ── embed_chunks ───────────────────────────────────────────────────────────────

def test_embed_chunks_returns_one_per_input(mock_embedder):
    """embed_chunks returns exactly one EmbeddedChunk per input chunk."""
    embedder, _ = mock_embedder
    chunks = [make_chunk("text one", "doc_0001"), make_chunk("text two", "doc_0002")]
    result = embedder.embed_chunks(chunks)
    assert len(result) == 2
    assert all(isinstance(r, EmbeddedChunk) for r in result)


def test_embed_chunks_preserves_order(mock_embedder):
    """Output chunks are in the same order as input chunks."""
    embedder, _ = mock_embedder
    chunks = [make_chunk(f"chunk {i}", f"doc_{i:04d}") for i in range(5)]
    result = embedder.embed_chunks(chunks)
    for i, embedded in enumerate(result):
        assert embedded.chunk.metadata.chunk_id == f"doc_{i:04d}"


def test_embed_chunks_preserves_metadata(mock_embedder):
    """Metadata fields pass through the embedding step unchanged."""
    embedder, _ = mock_embedder
    chunk = make_chunk("BART analysis text", "doc_0042")
    result = embedder.embed_chunks([chunk])
    meta = result[0].chunk.metadata
    assert meta.chunk_id == "doc_0042"
    assert meta.document_name == "Test Document"
    assert result[0].chunk.text == "BART analysis text"


def test_embed_chunks_vector_length_is_1024(mock_embedder):
    """Each embedding vector has exactly 1024 elements (bge-m3 output dimension)."""
    embedder, _ = mock_embedder
    result = embedder.embed_chunks([make_chunk("test text")])
    assert len(result[0].embedding) == 1024


def test_embed_chunks_returns_python_floats(mock_embedder):
    """
    Embedding vectors contain plain Python floats, not numpy scalars.

    This matters because Pydantic serializes list[float] to JSON, and numpy
    scalars (np.float32) are not JSON-serializable without extra conversion.
    """
    embedder, _ = mock_embedder
    result = embedder.embed_chunks([make_chunk("test text")])
    assert all(isinstance(v, float) for v in result[0].embedding)


def test_embed_chunks_empty_input(mock_embedder):
    """embed_chunks with an empty list returns [] without calling the model."""
    embedder, mock_model = mock_embedder
    result = embedder.embed_chunks([])
    assert result == []
    mock_model.encode.assert_not_called()


def test_embed_chunks_requests_normalization(mock_embedder):
    """
    embed_chunks always passes normalize_embeddings=True.

    L2 normalization is required for ChromaDB's cosine distance metric.
    """
    embedder, mock_model = mock_embedder
    embedder.embed_chunks([make_chunk("test")])
    kwargs = mock_model.encode.call_args.kwargs
    assert kwargs.get("normalize_embeddings") is True


def test_embed_chunks_manual_batching(mock_embedder):
    """
    embed_chunks manually slices input into batches of _batch_size and calls
    encode() once per batch — it does NOT pass batch_size to encode().

    Manual batching allows releasing the thread lock between batches so
    concurrent query embeddings can interleave with long ingestion jobs.
    """
    embedder, mock_model = mock_embedder
    # Create _batch_size + 1 chunks so two encode() calls are expected.
    chunks = [make_chunk(f"text {i}") for i in range(embedder._batch_size + 1)]
    embedder.embed_chunks(chunks)
    assert mock_model.encode.call_count == 2
    # First call gets exactly _batch_size texts; second gets the remainder (1).
    first_call_batch = mock_model.encode.call_args_list[0][0][0]
    assert len(first_call_batch) == embedder._batch_size


# ── embed_query ────────────────────────────────────────────────────────────────

def test_embed_query_returns_list_of_floats(mock_embedder):
    """embed_query returns a plain list[float] (not a numpy array)."""
    embedder, _ = mock_embedder
    result = embedder.embed_query("What BART determinations does this SIP make?")
    assert isinstance(result, list)
    assert all(isinstance(v, float) for v in result)


def test_embed_query_vector_length_is_1024(mock_embedder):
    """embed_query returns a 1024-dimensional vector."""
    embedder, _ = mock_embedder
    result = embedder.embed_query("What are the visibility impairment findings?")
    assert len(result) == 1024


def test_embed_query_requests_normalization(mock_embedder):
    """embed_query passes normalize_embeddings=True."""
    embedder, mock_model = mock_embedder
    embedder.embed_query("What is the four-factor analysis conclusion?")
    kwargs = mock_model.encode.call_args.kwargs
    assert kwargs.get("normalize_embeddings") is True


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

        with patch("packages.shared.embedder.embedder.settings.voyage_api_key", "test-key"), \
             patch("packages.shared.embedder.embedder.settings.voyage_embedding_model", "voyage-law-2"):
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
        with patch("packages.shared.embedder.embedder.settings.voyage_api_key", ""):
            with pytest.raises(RuntimeError, match="VOYAGE_API_KEY"):
                VoyageEmbedder()


# ── Integration tests (slow) ───────────────────────────────────────────────────

@pytest.mark.slow
def test_local_embedder_loads_without_error():
    """Integration: bge-m3 model loads on available device without error."""
    embedder = LocalEmbedder()
    assert embedder.embedding_dim == 1024


@pytest.mark.slow
def test_embed_query_real_shape_and_normalization():
    """Integration: embed_query returns a 1024-dim L2-normalized vector."""
    embedder = LocalEmbedder()
    result = embedder.embed_query("What are the BART requirements for this facility?")
    assert len(result) == 1024
    # L2 norm of a normalized vector should be ~1.0
    norm = sum(v * v for v in result) ** 0.5
    assert abs(norm - 1.0) < 1e-4


@pytest.mark.slow
def test_embed_chunks_real_shape_and_normalization():
    """Integration: embed_chunks returns 1024-dim normalized vectors for all chunks."""
    embedder = LocalEmbedder()
    chunks = [
        make_chunk("BART stands for Best Available Retrofit Technology.", "doc_0001"),
        make_chunk("States must demonstrate reasonable progress toward Class I area visibility goals.", "doc_0002"),
        make_chunk("The Four-Factor Analysis considers cost, energy impact, environmental impact, and remaining useful life.", "doc_0003"),
    ]
    result = embedder.embed_chunks(chunks)
    assert len(result) == 3
    for embedded in result:
        assert len(embedded.embedding) == 1024
        norm = sum(v * v for v in embedded.embedding) ** 0.5
        assert abs(norm - 1.0) < 1e-4


@pytest.mark.slow
def test_embed_chunks_real_different_texts_differ():
    """Integration: semantically unrelated texts produce different embedding vectors."""
    embedder = LocalEmbedder()
    chunk1 = make_chunk("BART requires the best available retrofit technology for existing sources.", "doc_0001")
    chunk2 = make_chunk("Reasonable progress goals apply to Class I areas for regional haze visibility.", "doc_0002")
    result = embedder.embed_chunks([chunk1, chunk2])
    assert result[0].embedding != result[1].embedding


@pytest.mark.slow
def test_embed_chunks_real_similar_texts_have_high_similarity():
    """
    Integration: paraphrases of the same legal concept score cosine similarity > 0.85.

    This is a sanity check that the model captures semantic meaning — two sentences
    describing BART compliance should be much more similar to each other than to an
    unrelated sentence.
    """
    embedder = LocalEmbedder()
    chunk1 = make_chunk("The facility must comply with BART emission limits.", "doc_0001")
    chunk2 = make_chunk("BART compliance requires the facility to meet specific emission standards.", "doc_0002")
    chunk3 = make_chunk("The state must submit a reasonable progress report for Class I areas.", "doc_0003")

    result = embedder.embed_chunks([chunk1, chunk2, chunk3])
    sim_related = cosine_similarity(result[0].embedding, result[1].embedding)
    sim_unrelated = cosine_similarity(result[0].embedding, result[2].embedding)

    assert sim_related > 0.85, f"Expected similar texts to score > 0.85, got {sim_related:.3f}"
    assert sim_related > sim_unrelated, "Related pair should outscore unrelated pair"
