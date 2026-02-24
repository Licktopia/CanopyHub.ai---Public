"""
Hybrid retrieval module: vector similarity + BM25 keyword search + Reciprocal Rank Fusion.

Why hybrid?
  Legal documents use precise terms of art (BART, Four-Factor Analysis, Section 169A).
  Pure semantic search can miss exact term matches when the query uses a different
  phrasing. BM25 keyword search is strong at exact-match retrieval. Combining both
  with RRF gets the best of both: semantic understanding AND keyword precision.

Reciprocal Rank Fusion (RRF):
  score(d) = Σ  1 / (k + rank_i)
  where k=60 is a damping constant that reduces the impact of very high ranks.
  If a chunk appears in both the vector and BM25 result sets, its scores are summed,
  rewarding agreement between the two retrieval methods. Results are then sorted
  descending by RRF score and the top-n are returned.
"""

import logging
from typing import TYPE_CHECKING

from app.config import settings
from app.models.schemas import ChunkType, SourceChunk

if TYPE_CHECKING:
    from app.db.bm25_index import BM25Index
    from app.db.vector_store import ChromaVectorStore
    from app.ingestion.embedder import BaseEmbedder

logger = logging.getLogger(__name__)

# RRF damping constant — exposed as a module-level name so tests can reference
# it directly rather than duplicating the magic number.
_RRF_K: int = settings.rrf_k


class HybridRetriever:
    """
    Combines vector similarity search and BM25 keyword search via Reciprocal Rank Fusion.

    Initialization is cheap — the embedder, vector store, and BM25 index are already
    loaded at startup and passed in. This class just wires them together for query time.
    """

    def __init__(
        self,
        vector_store: "ChromaVectorStore",
        bm25_index: "BM25Index",
        embedder: "BaseEmbedder",
    ) -> None:
        self._vector_store = vector_store
        self._bm25_index = bm25_index
        self._embedder = embedder

    def retrieve(
        self,
        query: str,
        n_results: int = 10,
        document_id: str | None = None,
    ) -> list[SourceChunk]:
        """
        Run hybrid retrieval and return the top-n results as SourceChunk objects.

        The retrieval pipeline:
          1. Embed query → dense vector
          2. Vector search → ranked list of DocumentChunks
          3. BM25 search → ranked list of (chunk_id, score) tuples
          4. Hydrate BM25 results into DocumentChunks (fetch from vector store by ID)
          5. Apply RRF to merge the two ranked lists
          6. Return top n_results SourceChunks, sorted by descending RRF score

        Args:
            query:       The user's natural language question.
            n_results:   Number of chunks to return after merging.
            document_id: If provided, restrict both searches to this document.
                         If None, search across all indexed documents.

        Returns:
            List of SourceChunk objects, most relevant first.
        """
        # Cast to str in case the caller passes a UUID object
        doc_id = str(document_id) if document_id is not None else None

        # How many to fetch from each source before merging.
        # Fetching 2× gives RRF more candidates to work with, improving final quality.
        fetch_n = n_results * 2

        # ── 1. Vector search ──────────────────────────────────────────────────
        query_embedding = self._embedder.embed_query(query)
        vector_chunks = self._vector_store.query(
            query_embedding=query_embedding,
            n_results=fetch_n,
            document_id=doc_id,
        )
        logger.debug("Vector search returned %d chunks", len(vector_chunks))

        # ── 2. BM25 search ────────────────────────────────────────────────────
        bm25_results = self._bm25_index.search(
            query=query,
            n_results=fetch_n,
            document_id=doc_id,
        )
        bm25_chunk_ids = [chunk_id for chunk_id, _score in bm25_results]
        logger.debug("BM25 search returned %d results", len(bm25_results))

        # ── 3. Hydrate BM25 IDs into DocumentChunks ───────────────────────────
        # BM25 returns only IDs; fetch the full text + metadata from the vector store.
        bm25_chunks_by_id = {
            chunk.metadata.chunk_id: chunk
            for chunk in self._vector_store.get_chunks_by_ids(bm25_chunk_ids)
        }
        # Preserve BM25 rank order
        bm25_chunks = [
            bm25_chunks_by_id[cid]
            for cid in bm25_chunk_ids
            if cid in bm25_chunks_by_id
        ]

        # ── 4. Reciprocal Rank Fusion ──────────────────────────────────────────
        rrf_scores: dict[str, float] = {}

        for rank, chunk in enumerate(vector_chunks, start=1):
            cid = chunk.metadata.chunk_id
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (_RRF_K + rank)

        for rank, chunk in enumerate(bm25_chunks, start=1):
            cid = chunk.metadata.chunk_id
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (_RRF_K + rank)

        # ── 5. Build a lookup of all unique chunks ─────────────────────────────
        all_chunks = {chunk.metadata.chunk_id: chunk for chunk in vector_chunks}
        for chunk in bm25_chunks:
            all_chunks.setdefault(chunk.metadata.chunk_id, chunk)

        # ── 6. Sort by RRF score, take top n_results ──────────────────────────
        sorted_ids = sorted(rrf_scores, key=lambda cid: rrf_scores[cid], reverse=True)
        top_ids = sorted_ids[:n_results]

        sources: list[SourceChunk] = []
        for cid in top_ids:
            chunk = all_chunks.get(cid)
            if chunk is None:
                continue
            m = chunk.metadata
            sources.append(
                SourceChunk(
                    chunk_id=m.chunk_id,
                    document_id=m.document_id,
                    document_name=m.document_name,
                    page_numbers=m.page_numbers,
                    doc_page_numbers=m.doc_page_numbers,
                    section_title=m.section_title,
                    text=chunk.text,
                    chunk_type=ChunkType(m.chunk_type),
                )
            )

        logger.info(
            "HybridRetriever: query=%r doc_id=%s → %d sources (from %d vector + %d BM25)",
            query[:60],
            doc_id,
            len(sources),
            len(vector_chunks),
            len(bm25_chunks),
        )
        return sources
