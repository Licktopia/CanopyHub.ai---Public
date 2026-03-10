"""
Embedding module — converts document chunks into dense vector representations.

The embedder is designed as a swappable interface so the underlying model can be
changed by config without touching any other code. Currently the only supported
provider is VoyageEmbedder (voyage-law-2 via the Voyage AI API).

Controlled by EMBEDDING_PROVIDER env var (default: "voyage").
"""

import logging
import math
from abc import ABC, abstractmethod
from collections.abc import Callable

from shared.config import settings
from shared.models.schemas import DocumentChunk, EmbeddedChunk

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
    def embed_chunks(
        self,
        chunks: list[DocumentChunk],
        on_batch_progress: Callable[[int, int], None] | None = None,
    ) -> list[EmbeddedChunk]:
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


# ── Voyage Embedder ────────────────────────────────────────────────────────────

class VoyageEmbedder(BaseEmbedder):
    """
    Embedder using voyage-law-2 via the Voyage AI API.

    voyage-law-2 is purpose-built for legal retrieval:
      - Trained on massive legal corpora (case law, statutes, regulations)
      - Outperforms general-purpose models by ~6% on legal retrieval benchmarks
      - 16K token context window — handles the longest legal sections without truncation
      - Voyage provides 50M free tokens, enough for extensive testing

    Asymmetric embedding: chunks use input_type="document" at ingest time; queries
    use input_type="query" at retrieval time. Voyage's recommended practice — the
    model produces different representations optimized for each role, improving
    retrieval precision vs. using the same representation for both.

    No threading lock needed: Voyage calls are HTTP (network I/O), inherently
    thread-safe. Unlike LocalEmbedder, there is no shared CUDA state to protect.

    To enable: set EMBEDDING_PROVIDER=voyage and VOYAGE_API_KEY in .env.
    """

    _EMBED_BATCH_SIZE = 128   # Voyage API max texts per request
    _MAX_BATCH_TOKENS = 80_000  # Voyage API hard limit is 120k; use 80k to account for token estimation error

    def __init__(self) -> None:
        import voyageai
        if not settings.voyage_api_key:
            raise RuntimeError(
                "VOYAGE_API_KEY is not set. Add it to your .env file."
            )
        self._client = voyageai.Client(api_key=settings.voyage_api_key, max_retries=3)
        self._model = settings.voyage_embedding_model
        logger.info("VoyageEmbedder initialized: model=%s", self._model)

    @property
    def embedding_dim(self) -> int:
        # voyage-law-2 (and the voyage-3 family) output 1024-dimensional vectors.
        # Not runtime-queryable from the API, so it's a fixed constant.
        return 1024

    def embed_chunks(
        self,
        chunks: list[DocumentChunk],
        on_batch_progress: Callable[[int, int], None] | None = None,
    ) -> list[EmbeddedChunk]:
        """
        Embed a list of document chunks via the Voyage API.

        Sends texts in batches of up to 128 (Voyage API maximum). Uses
        input_type="document" so the model applies its document-optimized
        representation — the counterpart to input_type="query" used in embed_query().

        Args:
            chunks:             DocumentChunks to embed.
            on_batch_progress:  Optional callback invoked after each batch with
                                (batch_num, total_batches). Used by the API layer
                                to update the ingestion progress job entry.

        Returns:
            EmbeddedChunk list in the same order as the input.
        """
        if not chunks:
            return []

        results: list[EmbeddedChunk] = []

        # Build token-aware batches. Voyage enforces both a max-texts limit (128)
        # and a max-tokens limit (120k). Large legal chunks from 800+ page appendices
        # can blow the token limit even with far fewer than 128 texts. We estimate
        # tokens as len(text) // 3 (conservative chars-to-tokens approximation —
        # legal text with dense numbers, citations, and tables tokenizes more heavily
        # than general English, so // 4 underestimates and causes 120k limit errors).
        batches: list[list[DocumentChunk]] = []
        current_batch: list[DocumentChunk] = []
        current_tokens = 0
        for chunk in chunks:
            estimated_tokens = len(chunk.text) // 3
            if current_batch and (
                len(current_batch) >= self._EMBED_BATCH_SIZE
                or current_tokens + estimated_tokens > self._MAX_BATCH_TOKENS
            ):
                batches.append(current_batch)
                current_batch = []
                current_tokens = 0
            current_batch.append(chunk)
            current_tokens += estimated_tokens
        if current_batch:
            batches.append(current_batch)

        total_batches = len(batches)
        logger.info(
            "Embedding %d chunks via Voyage API in %d batches (model=%s)",
            len(chunks), total_batches, self._model,
        )

        for batch_idx, batch in enumerate(batches):
            texts = [c.text for c in batch]
            response = self._client.embed(texts, model=self._model, input_type="document")
            for chunk, vector in zip(batch, response.embeddings):
                results.append(EmbeddedChunk(chunk=chunk, embedding=vector))
            if on_batch_progress:
                on_batch_progress(batch_idx + 1, total_batches)
            logger.info("  batch %d/%d complete (%d chunks)", batch_idx + 1, total_batches, len(batch))

        logger.info("Embedding complete: %d chunks", len(chunks))
        return results

    def embed_query(self, query: str) -> list[float]:
        """
        Embed a single query string for retrieval via the Voyage API.

        Uses input_type="query" — Voyage produces a query-optimized representation
        that pairs with the document-optimized vectors stored at ingest time.

        Args:
            query: The raw user query string.

        Returns:
            1024-dimensional embedding vector as a plain list[float].
        """
        response = self._client.embed([query], model=self._model, input_type="query")
        return response.embeddings[0]


# ── Factory ────────────────────────────────────────────────────────────────────

def get_embedder() -> BaseEmbedder:
    """
    Return the configured embedder instance.

    Reads EMBEDDING_PROVIDER from settings and returns the appropriate implementation.
    This is the only function callers outside this module need — they receive a
    BaseEmbedder and never need to know which concrete class is running underneath.

    Provider values:
      "voyage" — VoyageEmbedder (voyage-law-2 API)

    Returns:
        Configured BaseEmbedder implementation.

    Raises:
        ValueError: If EMBEDDING_PROVIDER is set to an unknown value.
    """
    provider = settings.embedding_provider.lower()

    if provider == "voyage":
        return VoyageEmbedder()
    else:
        raise ValueError(
            f"Unknown embedding provider: {provider!r}. "
            "Expected 'voyage' (controlled by EMBEDDING_PROVIDER env var)."
        )
