"""
Hybrid retrieval module: vector similarity + PostgreSQL full-text search + Reciprocal Rank Fusion.

Why hybrid?
  Legal documents use precise terms of art (BART, Four-Factor Analysis, Section 169A).
  Pure semantic search can miss exact term matches when the query uses a different
  phrasing. Full-text search is strong at exact-match retrieval. Combining both
  with RRF gets the best of both: semantic understanding AND keyword precision.

Why PostgreSQL FTS instead of in-memory BM25?
  The previous BM25 implementation used rank_bm25 with a pickle file that was rebuilt
  from the database at query-service startup. This had two problems:
    1. Race condition: concurrent ingestion workers could overwrite each other's pickle saves.
    2. Stale index: documents ingested after startup were invisible to keyword search until restart.
  PostgreSQL FTS (tsvector + ts_rank_cd + GIN index) solves both: it lives in the same
  table as the chunks, so it is always in sync and scales with the database.

Reciprocal Rank Fusion (RRF):
  score(d) = Σ  1 / (k + rank_i)
  where k=60 is a damping constant that reduces the impact of very high ranks.
  If a chunk appears in both the vector and FTS result sets, its scores are summed,
  rewarding agreement between the two retrieval methods. Results are then sorted
  descending by RRF score and the top-n are returned.

Bundle scoping:
  When bundle_id is provided, both vector search and FTS are restricted to the
  documents belonging to that bundle. The bundle is resolved to a list of document IDs
  first, then both searches apply a document_id filter at the SQL level.
  document_id and bundle_id are mutually exclusive.
"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from shared.config import settings
from shared.models.schemas import ChunkType, SourceChunk

if TYPE_CHECKING:
    from shared.db.vector_store import PGVectorStore
    from shared.embedder.embedder import BaseEmbedder
    from query.reranker import BaseReranker

logger = logging.getLogger(__name__)

# RRF damping constant — exposed as a module-level name so tests can reference
# it directly rather than duplicating the magic number.
_RRF_K: int = settings.rrf_k


@dataclass
class RetrievalDetail:
    """
    Per-chunk retrieval metadata for observability and analytics.

    Captures where each chunk came from in the retrieval pipeline — vector
    search, FTS, or both — and its rank at each stage. This data feeds the
    citation analytics dashboard, enabling tuning of fetch counts, RRF k,
    reranker top_k, and per-tier retrieval parameters.
    """
    chunk_id: str
    document_name: str              # human-readable document name for analytics
    retrieval_source: str           # 'vector', 'fts', 'both'
    vector_rank: int | None         # 1-based rank in vector results (None if not from vector)
    fts_rank: int | None            # 1-based rank in FTS results (None if not from FTS)
    rrf_rank: int                   # 1-based rank after RRF fusion
    rrf_score: float                # RRF score (sum of reciprocal ranks)
    rerank_position: int | None     # 1-based position after reranker (None if reranker skipped or chunk dropped)
    rerank_score: float | None      # reranker relevance score (None if reranker skipped)


class HybridRetriever:
    """
    Combines vector similarity search and PostgreSQL full-text search via Reciprocal Rank Fusion.

    Initialization is cheap — the embedder and vector store are already loaded at startup
    and passed in. This class just wires them together for query time.
    """

    def __init__(
        self,
        vector_store: "PGVectorStore",
        embedder: "BaseEmbedder",
        reranker: "BaseReranker | None" = None,
    ) -> None:
        self._vector_store = vector_store
        self._embedder = embedder
        self._reranker = reranker
        # Per-call retrieval details — populated after each retrieve() call.
        # Access via last_retrieval_details property after retrieve() returns.
        self._last_retrieval_details: list[RetrievalDetail] = []

    @property
    def last_retrieval_details(self) -> list[RetrievalDetail]:
        """
        Retrieval metadata from the most recent retrieve() call.

        Each entry corresponds to a chunk that made it through RRF fusion
        (before reranking). Entries include vector_rank, fts_rank, rrf_rank,
        and rerank_position/score (populated after reranking).

        Read this after retrieve() returns to get per-chunk pipeline data
        for the citation analytics dashboard.
        """
        return self._last_retrieval_details

    def retrieve(
        self,
        query: str,
        n_results: int = 10,
        document_id: str | None = None,
        bundle_id: str | None = None,
        document_ids: list[str] | None = None,
        top_k_rerank: int | None = None,
        langfuse_parent: Any = None,
    ) -> list[SourceChunk]:
        """
        Run hybrid retrieval and return the top-n results as SourceChunk objects.

        The retrieval pipeline:
          1. Resolve scope: document_id → single doc; bundle_id → doc ID list;
             document_ids → explicit list; None → all
          2. Embed query → dense vector
          3. Vector search → ranked list of DocumentChunks
          4. FTS search → ranked list of DocumentChunks (PostgreSQL ts_rank_cd)
          5. Apply RRF to merge the two ranked lists
          6. Return top n_results SourceChunks, sorted by descending RRF score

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
            top_k_rerank: Override for settings.top_k_rerank. When set, the reranker
                          returns this many chunks instead of the global default.
                          Used by tier config to control retrieval breadth per tier.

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

        # FTS uses half the vector fetch count. With OR logic, FTS ranks 1–20
        # contain the high-quality term-dense matches; beyond that quality
        # degrades quickly (single-term matches on common words). Capping at
        # fetch_n // 2 keeps RRF from being flooded with low-signal candidates.
        fts_fetch_n = fetch_n // 2

        # Langfuse parent span for the entire retrieval pipeline
        retrieve_span = langfuse_parent.start_observation(as_type="span",
            name="hybrid_retrieve",
            input={"query": query[:120], "n_results": n_results},
        ) if langfuse_parent else None

        # ── 1. Vector search ──────────────────────────────────────────────────
        vector_span = retrieve_span.start_observation(as_type="span",name="vector_search") if retrieve_span else None
        query_embedding = self._embedder.embed_query(query)
        vector_chunks = self._vector_store.query(
            query_embedding=query_embedding,
            n_results=fetch_n,
            document_id=doc_id,
            document_ids=doc_ids,
        )
        if vector_span:
            vector_span.update(output={"count": len(vector_chunks)}).end()
        logger.debug("Vector search returned %d chunks", len(vector_chunks))

        # Build per-chunk rank lookup for vector results
        vector_ranks: dict[str, int] = {}
        for rank, chunk in enumerate(vector_chunks, start=1):
            cid = chunk.metadata.chunk_id
            if cid not in vector_ranks:  # keep first (best) rank for duplicates
                vector_ranks[cid] = rank

        # ── 2. Full-text search ───────────────────────────────────────────────
        fts_span = retrieve_span.start_observation(as_type="span",name="fts_search") if retrieve_span else None
        fts_chunks = self._vector_store.fts_search(
            query=query,
            n_results=fts_fetch_n,
            document_id=doc_id,
            document_ids=doc_ids,
        )
        if fts_span:
            fts_span.update(output={"count": len(fts_chunks)}).end()
        logger.debug("FTS search returned %d chunks", len(fts_chunks))

        # Build per-chunk rank lookup for FTS results
        fts_ranks: dict[str, int] = {}
        for rank, chunk in enumerate(fts_chunks, start=1):
            cid = chunk.metadata.chunk_id
            if cid not in fts_ranks:
                fts_ranks[cid] = rank

        # ── 3. Reciprocal Rank Fusion ──────────────────────────────────────────
        rrf_span = retrieve_span.start_observation(as_type="span",name="rrf_fusion") if retrieve_span else None
        rrf_scores: dict[str, float] = {}

        for rank, chunk in enumerate(vector_chunks, start=1):
            cid = chunk.metadata.chunk_id
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (_RRF_K + rank)

        for rank, chunk in enumerate(fts_chunks, start=1):
            cid = chunk.metadata.chunk_id
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (_RRF_K + rank)

        # ── 4. Build a lookup of all unique chunks ─────────────────────────────
        all_chunks = {chunk.metadata.chunk_id: chunk for chunk in vector_chunks}
        for chunk in fts_chunks:
            all_chunks.setdefault(chunk.metadata.chunk_id, chunk)

        # ── 5. Sort by RRF score, take broad_n candidates ────────────────────
        sorted_ids = sorted(rrf_scores, key=lambda cid: rrf_scores[cid], reverse=True)
        rrf_limit = broad_n if self._reranker else n_results
        top_ids = sorted_ids[:rrf_limit]
        logger.info(
            "RRF: %d vector + %d fts → %d unique chunk_ids → %d after rrf_limit=%d",
            len(vector_chunks), len(fts_chunks), len(sorted_ids), len(top_ids), rrf_limit,
        )

        # Build RetrievalDetail for each RRF candidate
        details: list[RetrievalDetail] = []
        rrf_sources: list[SourceChunk] = []
        for rrf_rank_idx, cid in enumerate(top_ids, start=1):
            chunk = all_chunks.get(cid)
            if chunk is None:
                continue
            m = chunk.metadata

            # Determine retrieval source
            in_vector = cid in vector_ranks
            in_fts = cid in fts_ranks
            if in_vector and in_fts:
                source = "both"
            elif in_vector:
                source = "vector"
            else:
                source = "fts"

            details.append(RetrievalDetail(
                chunk_id=cid,
                document_name=m.document_name,
                retrieval_source=source,
                vector_rank=vector_ranks.get(cid),
                fts_rank=fts_ranks.get(cid),
                rrf_rank=rrf_rank_idx,
                rrf_score=rrf_scores[cid],
                rerank_position=None,
                rerank_score=None,
            ))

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
                    file_format=m.file_format,
                    page_bboxes=m.page_bboxes,
                )
            )

        # Count source distribution for Langfuse
        both_count = sum(1 for d in details if d.retrieval_source == "both")
        vector_only = sum(1 for d in details if d.retrieval_source == "vector")
        fts_only = sum(1 for d in details if d.retrieval_source == "fts")
        if rrf_span:
            rrf_span.update(output={
                "candidates": len(rrf_sources),
                "source_breakdown": {"vector": vector_only, "fts": fts_only, "both": both_count},
            }).end()

        # ── 6. Optional reranking ──────────────────────────────────────────────
        if self._reranker:
            rerank_span = retrieve_span.start_observation(as_type="span",name="rerank") if retrieve_span else None
            effective_top_k_rerank = top_k_rerank if top_k_rerank is not None else settings.top_k_rerank
            rerank_top_k = min(n_results, effective_top_k_rerank)
            sources = self._reranker.rerank(
                query=query,
                chunks=rrf_sources,
                top_k=rerank_top_k,
            )

            # Map reranked results back to RetrievalDetail entries.
            # The reranker returns a reordered subset of rrf_sources.
            # Build a chunk_id → detail lookup for efficient matching.
            detail_by_id = {d.chunk_id: d for d in details}
            for rerank_pos, source_chunk in enumerate(sources, start=1):
                detail = detail_by_id.get(source_chunk.chunk_id)
                if detail:
                    detail.rerank_position = rerank_pos
                    # Rerank score not available from VoyageReranker's public interface
                    # (it returns SourceChunks, not raw scores). We log the position,
                    # which is the actionable metric for tuning top_k_rerank.

            if rerank_span:
                top_rerank = sources[0].chunk_id if sources else None
                rerank_span.update(output={
                    "input_count": len(rrf_sources),
                    "output_count": len(sources),
                    "top_result": top_rerank,
                }).end()
        else:
            sources = rrf_sources

        # Store details for the caller to access via last_retrieval_details
        self._last_retrieval_details = details

        if retrieve_span:
            retrieve_span.update(output={"final_count": len(sources)}).end()

        # ── 7. Attach citation_metadata to source chunks ─────────────────────
        # Batch-fetch citation_metadata for all unique document IDs to avoid N+1.
        unique_doc_ids = list({s.document_id for s in sources})
        if unique_doc_ids:
            cite_map = self._vector_store.get_citation_metadata_batch(unique_doc_ids)
            for s in sources:
                s.citation_metadata = cite_map.get(s.document_id)

        scope_desc = (
            f"doc_id={doc_id}" if doc_id
            else f"bundle_id={bundle_id}" if bundle_id
            else f"document_ids={len(doc_ids)}" if doc_ids
            else "all"
        )
        logger.info(
            "HybridRetriever: query=%r scope=%s → %d sources "
            "(from %d vector + %d FTS, reranker=%s)",
            query[:60],
            scope_desc,
            len(sources),
            len(vector_chunks),
            len(fts_chunks),
            "yes" if self._reranker else "no",
        )
        return sources
