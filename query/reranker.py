"""
Reranking module — cross-encoder reranking of hybrid retrieval results.

Why rerank?
  Vector similarity and BM25 both score query and document independently (bi-encoders).
  Cross-encoders see the query AND document together, making much finer relevance
  distinctions at the cost of speed. The two-stage pattern (broad hybrid retrieval →
  precise reranking) gets the best of both worlds:
    - Stage 1: retrieve broadly (top 50) via hybrid search — fast, high recall
    - Stage 2: rerank with cross-encoder (top 50 → top 15) — slower, high precision

  This is the standard production RAG pattern; studies show it can reduce hallucinations
  by ~35% by ensuring the most relevant chunks are what Claude actually reads.

Swappable interface:
  BaseReranker ABC with concrete implementations controlled by RERANKER_PROVIDER env var:
    - "voyage" → VoyageReranker (rerank-2.5 API)
"""

import logging
from abc import ABC, abstractmethod

from shared.config import settings
from shared.models.schemas import SourceChunk

logger = logging.getLogger(__name__)


# ── Abstract Interface ─────────────────────────────────────────────────────────

class BaseReranker(ABC):
    """
    Abstract base class for all reranker implementations.

    The reranker sits between hybrid retrieval and the LLM:
      HybridRetriever → (top_k_retrieval chunks) → BaseReranker → (top_k_rerank chunks) → Claude

    Callers depend only on this interface; the concrete implementation (local cross-encoder
    vs. Voyage API) is invisible to the rest of the system.
    """

    @abstractmethod
    def rerank(
        self,
        query: str,
        chunks: list[SourceChunk],
        top_k: int,
    ) -> list[SourceChunk]:
        """
        Score and reorder chunks by relevance to the query using a cross-encoder.

        Args:
            query:   The user's natural language question.
            chunks:  Candidate chunks from hybrid retrieval (already deduplicated + RRF-ranked).
            top_k:   Number of chunks to return after reranking.
                     If top_k >= len(chunks), all chunks are returned (sorted by score).

        Returns:
            Top-k SourceChunks, sorted descending by cross-encoder relevance score.
        """
        ...


# ── Voyage Reranker ────────────────────────────────────────────────────────────

class VoyageReranker(BaseReranker):
    """
    Reranker using Voyage AI's rerank-2.5 model via API.

    rerank-2.5 is purpose-built for legal retrieval precision:
      - State-of-the-art cross-encoder trained on legal + general corpora
      - REST API call — no GPU memory required at inference time
      - Pairs naturally with voyage-law-2 embeddings in a full Voyage stack

    No threading lock needed: Voyage calls are HTTP (network I/O), inherently
    thread-safe. Unlike LocalReranker, there is no shared CUDA state to protect.

    To enable: set RERANKER_PROVIDER=voyage and VOYAGE_API_KEY in .env.
    """

    def __init__(self) -> None:
        import voyageai  # lazy import — only loaded when reranker is instantiated

        if not settings.voyage_api_key:
            raise RuntimeError(
                "VOYAGE_API_KEY is not set. Add it to your .env file."
            )
        self._client = voyageai.Client(api_key=settings.voyage_api_key)
        self._model = settings.voyage_rerank_model
        logger.info("VoyageReranker initialized: model=%s", self._model)

    def rerank(
        self,
        query: str,
        chunks: list[SourceChunk],
        top_k: int,
    ) -> list[SourceChunk]:
        """
        Rerank chunks by relevance using Voyage rerank-2.5.

        The Voyage API accepts the query and document texts, runs a cross-encoder
        over all (query, doc) pairs, and returns results sorted descending by
        relevance_score. We use the returned index to reconstruct SourceChunks in
        ranked order rather than re-parsing document text.

        Args:
            query:   The user's natural language question.
            chunks:  Candidate SourceChunks from hybrid retrieval.
            top_k:   Number of chunks to return. If top_k >= len(chunks), all are returned.

        Returns:
            Top-k SourceChunks sorted descending by cross-encoder relevance score.
        """
        if not chunks:
            return []

        effective_top_k = min(top_k, len(chunks))
        result = self._client.rerank(
            query,
            [chunk.text for chunk in chunks],
            model=self._model,
            top_k=effective_top_k,
        )

        # result.results is already sorted descending by relevance_score.
        # Each RerankingResult carries .index (position in the input list) and
        # .relevance_score. We use .index to look up the original SourceChunk.
        reranked = [chunks[r.index] for r in result.results]

        top_score = result.results[0].relevance_score if result.results else float("nan")
        bottom_score = result.results[-1].relevance_score if result.results else float("nan")
        logger.info(
            "VoyageReranker: %d → %d chunks (top score=%.4f, bottom=%.4f)",
            len(chunks), len(reranked), top_score, bottom_score,
        )

        return reranked


# ── Factory ────────────────────────────────────────────────────────────────────

def get_reranker() -> BaseReranker:
    """
    Return the configured reranker instance.

    Reads RERANKER_PROVIDER from settings and returns the appropriate implementation.
    This is the only function callers outside this module need.

    Provider values:
      "voyage" — VoyageReranker (rerank-2.5 API)

    Returns:
        Configured BaseReranker implementation.

    Raises:
        ValueError:   If RERANKER_PROVIDER is set to an unknown value.
        RuntimeError: If VOYAGE_API_KEY is not set.
    """
    provider = settings.reranker_provider.lower()

    if provider == "voyage":
        return VoyageReranker()
    else:
        raise ValueError(
            f"Unknown reranker provider: {provider!r}. "
            "Expected 'voyage' (controlled by RERANKER_PROVIDER env var)."
        )
