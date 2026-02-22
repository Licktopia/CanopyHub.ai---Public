"""
Embedding module — converts document chunks into dense vector representations.

The embedder is designed as a swappable interface so the underlying model can be
changed by config without touching any other code:

  - Phase 1-3: LocalEmbedder  — BAAI/bge-m3 running on local GPU (free, 8192-token context)
  - Phase 4+:  VoyageLawEmbedder — voyage-law-2 via Voyage AI API (legal-specific, 16K context)

Controlled by EMBEDDING_PROVIDER env var ("local" or "voyage").

Why swappable? The embedding model is the single most impactful component in a RAG
pipeline — it determines whether the right chunks are retrieved. Making it swappable
lets us benchmark alternatives (bge-m3 vs voyage-law-2 vs others) on the same data
without any code changes. See PROJECT_PLAN.md "Embedding Model Strategy" for details.
"""

import logging
from abc import ABC, abstractmethod

from app.config import settings
from app.models.schemas import DocumentChunk, EmbeddedChunk

logger = logging.getLogger(__name__)


# ── Abstract Interface ─────────────────────────────────────────────────────────

class BaseEmbedder(ABC):
    """
    Abstract base class for all embedding implementations.

    Defines the contract every embedder must fulfill:
      - embed_chunks: batch-embed a list of DocumentChunks
      - embed_query:  embed a single query string for retrieval
      - embedding_dim: the output vector size

    Callers (retriever, ingestion service) depend only on this interface.
    The concrete class (Local vs Voyage) is selected once by get_embedder()
    and is invisible to the rest of the system.
    """

    @property
    @abstractmethod
    def embedding_dim(self) -> int:
        """Dimensionality of the embedding vectors this model produces."""
        ...

    @abstractmethod
    def embed_chunks(self, chunks: list[DocumentChunk]) -> list[EmbeddedChunk]:
        """
        Embed a batch of document chunks.

        Args:
            chunks: DocumentChunk objects to embed (text + metadata).

        Returns:
            EmbeddedChunk objects, one per input chunk, in the same order.
        """
        ...

    @abstractmethod
    def embed_query(self, query: str) -> list[float]:
        """
        Embed a single query string for retrieval.

        Queries and documents may need different representations in some models
        (e.g., instruction-tuned models), so this is a separate method.

        Args:
            query: The user's natural-language search query.

        Returns:
            Dense embedding vector as a plain list[float].
        """
        ...


# ── Local Embedder (Phase 1-3) ─────────────────────────────────────────────────

class LocalEmbedder(BaseEmbedder):
    """
    Embedder using BAAI/bge-m3 via sentence-transformers, running on local GPU.

    bge-m3 is well-suited for this project:
      - 8192-token context window — important for longer legal sections
      - Strong performance on technical and domain-specific text
      - Natively supports dense, sparse, and ColBERT retrieval modes
        (we use dense only in Phase 1-3; sparse is added in Phase 4)
      - Runs on GPU for fast batch processing (RTX 4090 handles large batches easily)
      - Completely free — no API key, no cost

    The model is loaded once on instantiation and kept in memory.
    bge-m3 weighs ~570 MB; on an RTX 4090 this is negligible overhead.

    Embeddings are L2-normalized so cosine similarity equals the dot product.
    ChromaDB's default distance metric is cosine, so normalized vectors are required.
    """

    # bge-m3 dense embedding dimension. This is fixed for the model — not configurable.
    _EMBEDDING_DIM = 1024

    def __init__(
        self,
        model_name: str = settings.local_embedding_model,
        batch_size: int = 32,
        device: str | None = None,
    ) -> None:
        """
        Load the embedding model onto the target device.

        Args:
            model_name:  HuggingFace model identifier. Default: BAAI/bge-m3.
            batch_size:  Texts per GPU batch. 32 is a safe default for bge-m3 on
                         an RTX 4090 (~3-4 GB VRAM). Reduce if you hit OOM errors.
            device:      Torch device string ("cuda", "cpu", "mps").
                         Auto-detected if None: prefers CUDA, falls back to CPU.
        """
        # Lazy imports: sentence-transformers and torch are large (~500 MB combined).
        # Only importing them here (inside __init__) rather than at module level means
        # the rest of the app starts up instantly even if embeddings aren't needed yet.
        from sentence_transformers import SentenceTransformer
        import torch

        if device is None:
            device = "cuda" if torch.cuda.is_available() else "cpu"

        self._batch_size = batch_size
        self._device = device

        logger.info("Loading embedding model %s on device=%s", model_name, device)
        self._model = SentenceTransformer(model_name, device=device)
        logger.info("Embedding model loaded (dim=%d, device=%s)", self._EMBEDDING_DIM, device)

    @property
    def embedding_dim(self) -> int:
        return self._EMBEDDING_DIM

    def embed_chunks(self, chunks: list[DocumentChunk]) -> list[EmbeddedChunk]:
        """
        Embed a list of document chunks in batches.

        normalize_embeddings=True applies L2 normalization so all vectors lie on
        the unit hypersphere. This means cosine similarity == dot product, which is
        what ChromaDB's cosine distance metric computes.

        Args:
            chunks: Chunks from the Chunker.

        Returns:
            EmbeddedChunk list in the same order as the input.
        """
        if not chunks:
            return []

        texts = [chunk.text for chunk in chunks]
        logger.info("Embedding %d chunks (batch_size=%d, device=%s)", len(texts), self._batch_size, self._device)

        # encode() returns a numpy ndarray of shape (n, 1024).
        # .tolist() converts each row to a plain Python list[float], which is
        # required for Pydantic model validation and ChromaDB storage.
        vectors = self._model.encode(
            texts,
            batch_size=self._batch_size,
            normalize_embeddings=True,
            show_progress_bar=len(texts) > 50,  # only show bar for large batches
        )

        return [
            EmbeddedChunk(chunk=chunk, embedding=vector.tolist())
            for chunk, vector in zip(chunks, vectors)
        ]

    def embed_query(self, query: str) -> list[float]:
        """
        Embed a single query string for retrieval.

        bge-m3 is a symmetric model — it encodes queries and documents the same way,
        so no special instruction prefix is needed (unlike BGE-Large-EN-Instruct).

        Args:
            query: The raw user query string.

        Returns:
            1024-dimensional L2-normalized embedding vector.
        """
        vector = self._model.encode(
            query,
            normalize_embeddings=True,
        )
        return vector.tolist()


# ── Voyage Law Embedder (Phase 4+) ─────────────────────────────────────────────

class VoyageLawEmbedder(BaseEmbedder):
    """
    Embedder using voyage-law-2 via the Voyage AI API.  [Phase 4+ — not yet implemented]

    voyage-law-2 is purpose-built for legal retrieval:
      - Trained on massive legal corpora (case law, statutes, regulations)
      - Outperforms general-purpose models by ~6% on legal retrieval benchmarks
      - 16K token context window — handles the longest legal sections without truncation
      - Voyage provides 50M free tokens, enough for extensive testing

    Phase 4 plan:
      1. pip install voyageai
      2. Set VOYAGE_API_KEY in .env
      3. Replace this stub with a real implementation using voyageai.Client
      4. Benchmark against LocalEmbedder on the same SIP test queries

    To enable: set EMBEDDING_PROVIDER=voyage in .env.
    """

    _EMBEDDING_DIM = 1024  # voyage-law-2 output dimension

    def __init__(self) -> None:
        raise NotImplementedError(
            "VoyageLawEmbedder is a Phase 4+ feature and has not been implemented yet. "
            "Set EMBEDDING_PROVIDER=local in your .env to use the local bge-m3 embedder."
        )

    @property
    def embedding_dim(self) -> int:
        return self._EMBEDDING_DIM

    def embed_chunks(self, chunks: list[DocumentChunk]) -> list[EmbeddedChunk]:
        raise NotImplementedError("Phase 4+")

    def embed_query(self, query: str) -> list[float]:
        raise NotImplementedError("Phase 4+")


# ── Factory ────────────────────────────────────────────────────────────────────

def get_embedder() -> BaseEmbedder:
    """
    Return the configured embedder instance.

    Reads EMBEDDING_PROVIDER from settings and returns the appropriate implementation.
    This is the only function callers outside this module need — they receive a
    BaseEmbedder and never need to know which concrete class is running underneath.

    Provider values:
      "local"  — LocalEmbedder (BAAI/bge-m3 on GPU, Phase 1-3)
      "voyage" — VoyageLawEmbedder (voyage-law-2 API, Phase 4+)

    Returns:
        Configured BaseEmbedder implementation.

    Raises:
        ValueError:          If EMBEDDING_PROVIDER is set to an unknown value.
        NotImplementedError: If EMBEDDING_PROVIDER=voyage (Phase 4+ not yet built).
    """
    provider = settings.embedding_provider.lower()

    if provider == "local":
        return LocalEmbedder()
    elif provider == "voyage":
        return VoyageLawEmbedder()
    else:
        raise ValueError(
            f"Unknown embedding provider: {provider!r}. "
            "Expected 'local' or 'voyage' (controlled by EMBEDDING_PROVIDER env var)."
        )
