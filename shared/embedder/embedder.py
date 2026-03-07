"""
Embedding module — converts document chunks into dense vector representations.

The embedder is designed as a swappable interface so the underlying model can be
changed by config without touching any other code:

  - Phase 1-3: LocalEmbedder  — BAAI/bge-m3 running on local GPU (free, 8192-token context)
  - Phase 4+:  VoyageEmbedder — voyage-law-2 via Voyage AI API (legal-specific, 16K context)

Controlled by EMBEDDING_PROVIDER env var ("local" or "voyage").

Why swappable? The embedding model is the single most impactful component in a RAG
pipeline — it determines whether the right chunks are retrieved. Making it swappable
lets us benchmark alternatives (bge-m3 vs voyage-law-2 vs others) on the same data
without any code changes. See PROJECT_PLAN.md "Embedding Model Strategy" for details.
"""

import logging
import math
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable

import numpy as np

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

        # Serializes concurrent encode() calls from different threads.
        # PyTorch CUDA is not thread-safe when multiple threads call into the
        # same model simultaneously — concurrent ingestion + query would cause
        # hangs or silent data corruption. The lock ensures each encode() call
        # completes its current batch before the next one starts.
        # Queries wait at most one batch duration (~2-5s for 32 chunks on RTX 4090).
        self._lock = threading.Lock()

        logger.info("Loading embedding model %s on device=%s", model_name, device)
        self._model = SentenceTransformer(model_name, device=device)

        # Cap max sequence length to avoid extreme padding overhead when a
        # large table chunk (e.g. 6000+ tokens) lands in a batch of 32 normal
        # chunks — SentenceTransformer pads the entire batch to the longest
        # sequence, making that batch 10-12x slower. Controlled by
        # EMBEDDING_MAX_SEQ_LENGTH in .env (default 4096).
        self._model.max_seq_length = settings.embedding_max_seq_length
        logger.info(
            "Embedding model loaded (dim=%d, device=%s, max_seq_length=%d)",
            self._EMBEDDING_DIM, device, self._model.max_seq_length,
        )

    @property
    def embedding_dim(self) -> int:
        return self._EMBEDDING_DIM

    def embed_chunks(
        self,
        chunks: list[DocumentChunk],
        on_batch_progress: Callable[[int, int], None] | None = None,
    ) -> list[EmbeddedChunk]:
        """
        Embed a list of document chunks in batches.

        normalize_embeddings=True applies L2 normalization so all vectors lie on
        the unit hypersphere. This means cosine similarity == dot product, which is
        what ChromaDB's cosine distance metric computes.

        Args:
            chunks:             Chunks from the Chunker.
            on_batch_progress:  Optional callback invoked after each batch with
                                (batch_num, total_batches). Used by the API layer
                                to update the ingestion progress job entry.

        Returns:
            EmbeddedChunk list in the same order as the input.
        """
        if not chunks:
            return []

        texts = [chunk.text for chunk in chunks]
        total_batches = (len(texts) + self._batch_size - 1) // self._batch_size
        logger.info(
            "Embedding %d chunks in %d batches (batch_size=%d, device=%s)",
            len(texts), total_batches, self._batch_size, self._device,
        )
        if self._device == "cuda":
            import torch
            free, total_vram = torch.cuda.mem_get_info()
            logger.info(
                "  CUDA VRAM: %.1f GB free / %.1f GB total",
                free / 1e9, total_vram / 1e9,
            )

        # Process one batch at a time so we can log progress and release the
        # lock between batches, giving concurrent query embeddings a chance to
        # run between batches rather than waiting for the entire document.
        #
        # CUDA memory management: after many batches PyTorch's CUDA allocator
        # accumulates fragmented free blocks. When it can't find a contiguous
        # block for the next batch tensor, it triggers a compaction/GC cycle
        # that can stall for tens of seconds. Calling empty_cache() every
        # _CACHE_CLEAR_INTERVAL batches releases the allocator's cache back
        # to the CUDA driver, preventing fragmentation buildup.
        _CACHE_CLEAR_INTERVAL = 50  # tune down if OOM still occurs
        batch_vectors: list[np.ndarray] = []
        for batch_idx in range(0, len(texts), self._batch_size):
            batch_num = batch_idx // self._batch_size + 1
            batch = texts[batch_idx: batch_idx + self._batch_size]
            batch_lengths = [len(t) for t in batch]
            max_chars = max(batch_lengths)
            avg_chars = sum(batch_lengths) // len(batch_lengths)
            # Flag batches with outlier-length chunks — these dominate batch time
            # due to SentenceTransformer padding everything to the longest sequence.
            length_note = f"  *** LONG BATCH — max {max_chars:,} chars" if max_chars > 8000 else ""
            logger.info(
                "  batch %d/%d — chunks %d–%d  [avg %d chars, max %d chars]%s",
                batch_num, total_batches,
                batch_idx + 1, min(batch_idx + len(batch), len(texts)),
                avg_chars, max_chars, length_note,
            )

            # Proactively clear the CUDA allocator cache to prevent
            # fragmentation stalls on long-running ingestion jobs.
            if self._device == "cuda" and batch_num % _CACHE_CLEAR_INTERVAL == 0:
                import torch
                torch.cuda.empty_cache()
                logger.debug("  CUDA cache cleared at batch %d", batch_num)

            with self._lock:
                vecs = self._model.encode(batch, normalize_embeddings=True)
            batch_vectors.append(vecs)
            if on_batch_progress:
                on_batch_progress(batch_num, total_batches)

        vectors = np.vstack(batch_vectors)
        logger.info("Embedding complete: %d chunks", len(texts))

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
        with self._lock:
            vector = self._model.encode(
                query,
                normalize_embeddings=True,
            )
        return vector.tolist()


# ── Voyage Embedder (Phase 4+) ─────────────────────────────────────────────────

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
                "VOYAGE_API_KEY is not set. Add it to your .env file "
                "or set EMBEDDING_PROVIDER=local to use the local bge-m3 embedder."
            )
        self._client = voyageai.Client(api_key=settings.voyage_api_key)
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
      "local"  — LocalEmbedder (BAAI/bge-m3 on GPU, Phase 1-3)
      "voyage" — VoyageEmbedder (voyage-law-2 API, Phase 4+)

    Returns:
        Configured BaseEmbedder implementation.

    Raises:
        ValueError: If EMBEDDING_PROVIDER is set to an unknown value.
    """
    provider = settings.embedding_provider.lower()

    if provider == "local":
        return LocalEmbedder()
    elif provider == "voyage":
        return VoyageEmbedder()
    else:
        raise ValueError(
            f"Unknown embedding provider: {provider!r}. "
            "Expected 'local' or 'voyage' (controlled by EMBEDDING_PROVIDER env var)."
        )
