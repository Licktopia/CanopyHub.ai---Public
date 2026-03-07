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

Bundle scoping:
  When bundle_id is provided, both vector search and BM25 are restricted to the
  documents belonging to that bundle. The bundle is resolved to a list of document IDs
  first, then:
    - ChromaDB uses a `$in` filter on document_id (native metadata filtering).
    - BM25 post-filters scored results by the same doc_id set.
  document_id and bundle_id are mutually exclusive.
"""

import logging
from typing import TYPE_CHECKING

from shared.config import settings
from shared.models.schemas import ChunkType, SourceChunk

if TYPE_CHECKING:
    from shared.db.bm25_index import BM25Index
    from shared.db.vector_store import PGVectorStore
    from shared.embedder.embedder import BaseEmbedder
    from query.reranker import BaseReranker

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
        vector_store: "PGVectorStore",
        bm25_index: "BM25Index",
        embedder: "BaseEmbedder",
        reranker: "BaseReranker | None" = None,
    ) -> None:
        self._vector_store = vector_store
        self._bm25_index = bm25_index
        self._embedder = embedder
        self._reranker = reranker

    def retrieve(
        self,
        query: str,
        n_results: int = 10,
        document_id: str | None = None,
        bundle_id: str | None = None,
        document_ids: list[str] | None = None,
    ) -> list[SourceChunk]:
        """
        Run hybrid retrieval and return the top-n results as SourceChunk objects.

        The retrieval pipeline:
          1. Resolve scope: document_id → single doc; bundle_id → doc ID list;
             document_ids → explicit list; None → all
          2. Embed query → dense vector
          3. Vector search → ranked list of DocumentChunks
          4. BM25 search → ranked list of (chunk_id, score) tuples
          5. Hydrate BM25 results into DocumentChunks (fetch from vector store by ID)
          6. Apply RRF to merge the two ranked lists
          7. Return top n_results SourceChunks, sorted by descending RRF score

        Args:
            query:        The user's natural language question.
            n_results:    Number of chunks to return after merging.
            document_id:  Restrict both searches to this single document.
                          Mutually exclusive with bundle_id and document_ids.
            bundle_id:    Restrict both searches to all documents in this bundle.
                          Mutually exclusive with document_id and document_ids.
            document_ids: Restrict both searches to this explicit list of document IDs.
                          Used for multi-doc scope selections. Mutually exclusive
                          with document_id and bundle_id.

        Returns:
            List of SourceChunk objects, most relevant first.

        Raises:
            ValueError: If more than one of document_id, bundle_id, document_ids is provided.
        """
        scope_args = sum(x is not None for x in (document_id, bundle_id, document_ids))
        if scope_args > 1:
            raise ValueError(
                "document_id, bundle_id, and document_ids are mutually exclusive — "
                "pass at most one."
            )

        # Cast to str in case the caller passes a UUID object
        doc_id = str(document_id) if document_id is not None else None

        # Resolve scope to a list of document IDs for filtering both stores.
        doc_ids: list[str] | None = None
        if bundle_id is not None:
            doc_ids = self._vector_store.get_bundle_document_ids(bundle_id)
            if not doc_ids:
                logger.info(
                    "HybridRetriever: bundle %r has no member documents — returning empty",
                    bundle_id,
                )
                return []
        elif document_ids is not None:
            doc_ids = document_ids
            if not doc_ids:
                logger.info("HybridRetriever: document_ids list is empty — returning empty")
                return []

        # How many to fetch from each source before merging.
        # When reranking is active, use top_k_retrieval as the broad fetch count
        # (typically 50) so RRF has many candidates before the cross-encoder trims to
        # top_k_rerank. Without a reranker, fall back to n_results * 2 (legacy behavior).
        broad_n = settings.top_k_retrieval if self._reranker else n_results
        fetch_n = broad_n * 2

        # ── 1. Vector search ──────────────────────────────────────────────────
        query_embedding = self._embedder.embed_query(query)
        vector_chunks = self._vector_store.query(
            query_embedding=query_embedding,
            n_results=fetch_n,
            document_id=doc_id,
            document_ids=doc_ids,
        )
        logger.debug("Vector search returned %d chunks", len(vector_chunks))

        # ── 2. BM25 search ────────────────────────────────────────────────────
        # BM25 has no native metadata filter; for bundle queries we score all docs
        # then post-filter to the bundle's doc IDs. For single-doc queries the
        # BM25Index already supports document_id filtering natively.
        bm25_results = self._bm25_index.search(
            query=query,
            n_results=fetch_n,
            document_id=doc_id,
        )

        # Post-filter BM25 results to the bundle's doc IDs when needed
        if doc_ids is not None:
            doc_id_set = set(doc_ids)
            bm25_results = [
                (chunk_id, score)
                for chunk_id, score in bm25_results
                # We can't filter by doc_id without fetching the chunks, so we
                # over-fetch and filter after hydration below.
            ]
            # We'll filter after hydration (BM25 returns chunk_ids, not doc_ids)

        bm25_chunk_ids = [chunk_id for chunk_id, _score in bm25_results]
        logger.debug("BM25 search returned %d results", len(bm25_results))

        # ── 3. Hydrate BM25 IDs into DocumentChunks ───────────────────────────
        # BM25 returns only IDs; fetch the full text + metadata from the vector store.
        bm25_chunks_by_id = {
            chunk.metadata.chunk_id: chunk
            for chunk in self._vector_store.get_chunks_by_ids(bm25_chunk_ids)
        }
        # Preserve BM25 rank order; post-filter to bundle scope if needed
        bm25_chunks = []
        for cid in bm25_chunk_ids:
            chunk = bm25_chunks_by_id.get(cid)
            if chunk is None:
                continue
            if doc_ids is not None and chunk.metadata.document_id not in set(doc_ids):
                continue  # chunk is outside the bundle scope — skip
            bm25_chunks.append(chunk)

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

        # ── 6. Sort by RRF score, take broad_n candidates ────────────────────
        sorted_ids = sorted(rrf_scores, key=lambda cid: rrf_scores[cid], reverse=True)
        # Without reranker: take n_results directly.
        # With reranker:    take broad_n (= top_k_retrieval) for the cross-encoder to trim.
        rrf_limit = broad_n if self._reranker else n_results
        top_ids = sorted_ids[:rrf_limit]

        rrf_sources: list[SourceChunk] = []
        for cid in top_ids:
            chunk = all_chunks.get(cid)
            if chunk is None:
                continue
            m = chunk.metadata
            rrf_sources.append(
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

        # ── 7. Optional reranking ──────────────────────────────────────────────
        # Cross-encoder sees query + document together — far more precise than
        # independent bi-encoder scores. Trim from top_k_retrieval → top_k_rerank.
        if self._reranker:
            # Respect the caller's n_results but never exceed the configured cap.
            # Without this, the agent's n_results argument was silently ignored
            # and every query_documents call returned top_k_rerank chunks regardless.
            rerank_top_k = min(n_results, settings.top_k_rerank)
            sources = self._reranker.rerank(
                query=query,
                chunks=rrf_sources,
                top_k=rerank_top_k,
            )
        else:
            sources = rrf_sources

        scope_desc = (
            f"doc_id={doc_id}" if doc_id
            else f"bundle_id={bundle_id}" if bundle_id
            else f"document_ids={len(doc_ids)}" if doc_ids
            else "all"
        )
        logger.info(
            "HybridRetriever: query=%r scope=%s → %d sources "
            "(from %d vector + %d BM25, reranker=%s)",
            query[:60],
            scope_desc,
            len(sources),
            len(vector_chunks),
            len(bm25_chunks),
            "yes" if self._reranker else "no",
        )
        return sources
