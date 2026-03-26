"""
Analytics repository — query and ingestion trace summaries, retrieval events.

Three tables:
  - query_traces: one row per agent query with cost, citations, cache stats
  - retrieval_events: one row per retrieved chunk with pipeline position data
  - ingestion_traces: one row per document ingestion with per-stage cost/duration

The dashboard API queries these tables for aggregate views. Per-trace detail
is available via Langfuse deep-links (trace_id stored in all tables).
"""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import psycopg2
import psycopg2.extras

from shared.config import settings

if TYPE_CHECKING:
    from query.retriever import RetrievalDetail

logger = logging.getLogger(__name__)


@dataclass
class QueryTraceSummary:
    """Data needed to record a query_traces row after each agent query."""
    trace_id: str
    quality_tier: str
    program: str | None
    environment: str
    user_id: str | None
    account_id: str | None
    bundle_id: str | None
    document_id: str | None
    query_preview: str
    turns_used: int
    max_turns: int
    forced_synthesis: bool
    nudge_injected: bool
    total_cost_usd: float
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    chunks_retrieved: int
    chunks_cited: int
    citation_rate: float
    synthesis_model: str | None
    synthesis_condensed: bool
    answer_length: int
    answer_preview: str | None


@dataclass
class IngestionTraceSummary:
    """Data needed to record an ingestion_traces row after each document ingestion."""
    trace_id: str
    document_id: str
    filename: str
    file_type: str
    page_count: int | None
    chunk_count: int | None
    program: str | None
    bundle_id: str | None
    environment: str
    entity_extraction_enabled: bool
    # Aggregate cost and tokens
    total_cost_usd: float
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cache_read_tokens: int
    total_cache_write_tokens: int
    # Per-stage call counts
    toc_extraction_calls: int
    abbreviation_extraction_calls: int
    figure_extraction_calls: int
    table_extraction_calls: int
    entity_extraction_calls: int
    summary_generation_calls: int
    excel_layout_calls: int
    # Per-stage cost
    toc_extraction_cost: float
    abbreviation_extraction_cost: float
    figure_extraction_cost: float
    table_extraction_cost: float
    entity_extraction_cost: float
    summary_generation_cost: float
    excel_layout_cost: float
    # Pipeline results
    figure_chunk_count: int
    table_chunk_count: int
    entity_count: int | None
    # Timing (milliseconds)
    total_duration_ms: int | None
    parse_duration_ms: int | None
    chunk_duration_ms: int | None
    figure_duration_ms: int | None
    table_duration_ms: int | None
    entity_duration_ms: int | None
    embed_duration_ms: int | None
    store_duration_ms: int | None
    # Status
    status: str = "completed"


class AnalyticsStore:
    """
    Repository for retrieval analytics events.

    Uses psycopg2 with short-lived connections (same pattern as PGVectorStore)
    to avoid holding connections open during long agent runs.
    """

    def __init__(self, dsn: str | None = None) -> None:
        self._dsn = dsn or settings.database_url

    def _get_conn(self):
        """Open a short-lived connection for analytics writes."""
        return psycopg2.connect(self._dsn)

    def record_retrieval_events(
        self,
        trace_id: str,
        quality_tier: str,
        program: str | None,
        bundle_id: str | None,
        document_id: str | None,
        tool_query: str,
        call_index: int,
        details: "list[RetrievalDetail]",
        returned_chunk_ids: set[str],
        chunk_id_to_excerpt_num: dict[str, int],
    ) -> None:
        """
        Batch-insert retrieval events for one query_documents call.

        Called after each tool_query_documents execution with the full
        RetrievalDetail list from the retriever. Each detail becomes one
        row in retrieval_events.

        Args:
            trace_id:               Langfuse trace ID for linking to trace UI.
            quality_tier:           Quality tier string (deep/analytical/focused/quick).
            program:                Regulatory program (regional_haze/naaqs) or None.
            bundle_id:              Bundle scope, or None.
            document_id:            Document scope, or None.
            tool_query:             The search query string.
            call_index:             0-based index of this query_documents call.
            details:                RetrievalDetail list from retriever.last_retrieval_details.
            returned_chunk_ids:     Set of chunk_ids that were returned to the agent
                                    (post-deduplication).
            chunk_id_to_excerpt_num: Mapping from chunk_id to global excerpt number.
        """
        if not details:
            return

        rows = []
        for detail in details:
            rows.append((
                trace_id,
                quality_tier,
                program,
                bundle_id,
                document_id,
                tool_query[:500],  # truncate long queries
                call_index,
                detail.chunk_id,
                detail.document_name,
                detail.retrieval_source,
                detail.vector_rank,
                detail.fts_rank,
                detail.rrf_rank,
                detail.rrf_score,
                detail.rerank_position,
                detail.rerank_score,
                detail.chunk_id in returned_chunk_ids,
                False,  # cited_in_answer — updated after synthesis
                chunk_id_to_excerpt_num.get(detail.chunk_id),
            ))

        try:
            conn = self._get_conn()
            try:
                with conn.cursor() as cur:
                    psycopg2.extras.execute_values(
                        cur,
                        """
                        INSERT INTO retrieval_events (
                            trace_id, quality_tier, program, bundle_id, document_id,
                            tool_query, call_index, chunk_id, document_name,
                            retrieval_source, vector_rank, fts_rank, rrf_rank,
                            rrf_score, rerank_position, rerank_score,
                            returned_to_agent, cited_in_answer, global_excerpt_num
                        ) VALUES %s
                        """,
                        rows,
                        page_size=100,
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to record retrieval events: %s", exc)

    def mark_citations(
        self,
        trace_id: str,
        cited_chunk_ids: set[str],
    ) -> None:
        """
        Update cited_in_answer for chunks that were cited in the final answer.

        Called once after synthesis, when the agent has parsed [Excerpt N]
        citations and resolved them to chunk_ids.

        Args:
            trace_id:        Langfuse trace ID matching the retrieval events.
            cited_chunk_ids: Set of chunk_ids that were actually cited.
        """
        if not cited_chunk_ids:
            return

        try:
            conn = self._get_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE retrieval_events
                        SET cited_in_answer = true
                        WHERE trace_id = %s AND chunk_id = ANY(%s::text[])
                        """,
                        (trace_id, list(cited_chunk_ids)),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to mark citations: %s", exc)

    # ── Query trace recording ──────────────────────────────────────────────

    def record_query_trace(self, summary: QueryTraceSummary) -> None:
        """
        Insert a summary row for one agent query.

        Called by agent_service._finalize_trace() at the end of every query.
        """
        try:
            conn = self._get_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO query_traces (
                            trace_id, quality_tier, program, environment,
                            user_id, account_id, bundle_id, document_id,
                            query_preview, turns_used, max_turns,
                            forced_synthesis, nudge_injected,
                            total_cost_usd, prompt_tokens, completion_tokens,
                            cache_read_tokens, cache_write_tokens,
                            chunks_retrieved, chunks_cited, citation_rate,
                            synthesis_model, synthesis_condensed, answer_length,
                            answer_preview
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s,
                            %s
                        )
                        ON CONFLICT (trace_id) DO UPDATE SET
                            turns_used = EXCLUDED.turns_used,
                            forced_synthesis = EXCLUDED.forced_synthesis,
                            nudge_injected = EXCLUDED.nudge_injected,
                            total_cost_usd = EXCLUDED.total_cost_usd,
                            prompt_tokens = EXCLUDED.prompt_tokens,
                            completion_tokens = EXCLUDED.completion_tokens,
                            cache_read_tokens = EXCLUDED.cache_read_tokens,
                            cache_write_tokens = EXCLUDED.cache_write_tokens,
                            chunks_retrieved = EXCLUDED.chunks_retrieved,
                            chunks_cited = EXCLUDED.chunks_cited,
                            citation_rate = EXCLUDED.citation_rate,
                            synthesis_model = EXCLUDED.synthesis_model,
                            synthesis_condensed = EXCLUDED.synthesis_condensed,
                            answer_length = EXCLUDED.answer_length,
                            answer_preview = EXCLUDED.answer_preview
                        """,
                        (
                            summary.trace_id, summary.quality_tier, summary.program,
                            summary.environment, summary.user_id, summary.account_id,
                            summary.bundle_id, summary.document_id,
                            summary.query_preview[:200], summary.turns_used,
                            summary.max_turns, summary.forced_synthesis,
                            summary.nudge_injected, summary.total_cost_usd,
                            summary.prompt_tokens, summary.completion_tokens,
                            summary.cache_read_tokens, summary.cache_write_tokens,
                            summary.chunks_retrieved, summary.chunks_cited,
                            summary.citation_rate, summary.synthesis_model,
                            summary.synthesis_condensed, summary.answer_length,
                            summary.answer_preview[:500] if summary.answer_preview else None,
                        ),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to record query trace: %s", exc)

    # ── Dashboard queries ──────────────────────────────────────────────────

    def get_overview(self, days: int = 7, tier: str | None = None, environment: str | None = None) -> dict:
        """
        Aggregate overview metrics for the dashboard.

        Returns total queries, cost breakdown by tier, avg turns, etc.
        """
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE created_at > NOW() - INTERVAL '%s days'"
                    params: list = [days]
                    if tier:
                        where += " AND quality_tier = %s"
                        params.append(tier)
                    if environment:
                        where += " AND environment = %s"
                        params.append(environment)

                    cur.execute(f"""
                        SELECT
                            COUNT(*) as total_queries,
                            COALESCE(SUM(total_cost_usd), 0) as total_cost,
                            COALESCE(AVG(total_cost_usd), 0) as avg_cost_per_query,
                            COALESCE(AVG(turns_used), 0) as avg_turns,
                            COALESCE(AVG(citation_rate), 0) as avg_citation_rate,
                            COALESCE(SUM(CASE WHEN forced_synthesis THEN 1 ELSE 0 END), 0) as forced_synthesis_count,
                            COALESCE(AVG(chunks_retrieved), 0) as avg_chunks_retrieved,
                            COALESCE(AVG(chunks_cited), 0) as avg_chunks_cited
                        FROM query_traces
                        {where}
                    """, params)
                    totals = dict(cur.fetchone())

                    # Per-tier breakdown
                    cur.execute(f"""
                        SELECT
                            quality_tier,
                            COUNT(*) as query_count,
                            COALESCE(SUM(total_cost_usd), 0) as total_cost,
                            COALESCE(AVG(total_cost_usd), 0) as avg_cost,
                            COALESCE(AVG(turns_used), 0) as avg_turns,
                            COALESCE(AVG(citation_rate), 0) as avg_citation_rate
                        FROM query_traces
                        {where}
                        GROUP BY quality_tier
                        ORDER BY quality_tier
                    """, params)
                    by_tier = {row["quality_tier"]: dict(row) for row in cur.fetchall()}

                return {**totals, "by_tier": by_tier}
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get overview: %s", exc)
            return {"total_queries": 0, "total_cost": 0, "by_tier": {}}

    def get_retrieval_analytics(self, days: int = 7, tier: str | None = None, environment: str | None = None) -> dict:
        """
        Retrieval pipeline analytics: source breakdown, reranker effectiveness.
        """
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE re.created_at > NOW() - INTERVAL '%s days'"
                    params: list = [days]
                    if tier:
                        where += " AND re.quality_tier = %s"
                        params.append(tier)
                    # Join with query_traces for environment filter
                    join = ""
                    if environment:
                        join = " JOIN query_traces qt ON re.trace_id = qt.trace_id"
                        where += " AND qt.environment = %s"
                        params.append(environment)

                    cur.execute(f"""
                        SELECT
                            COUNT(*) as total_chunks,
                            SUM(CASE WHEN cited_in_answer THEN 1 ELSE 0 END) as total_cited,
                            SUM(CASE WHEN retrieval_source = 'vector' THEN 1 ELSE 0 END) as vector_only,
                            SUM(CASE WHEN retrieval_source = 'fts' THEN 1 ELSE 0 END) as fts_only,
                            SUM(CASE WHEN retrieval_source = 'both' THEN 1 ELSE 0 END) as both_sources,
                            SUM(CASE WHEN cited_in_answer AND retrieval_source = 'vector' THEN 1 ELSE 0 END) as cited_vector,
                            SUM(CASE WHEN cited_in_answer AND retrieval_source = 'fts' THEN 1 ELSE 0 END) as cited_fts,
                            SUM(CASE WHEN cited_in_answer AND retrieval_source = 'both' THEN 1 ELSE 0 END) as cited_both,
                            AVG(CASE WHEN cited_in_answer AND rerank_position IS NOT NULL THEN rerank_position END) as avg_rerank_cited,
                            AVG(CASE WHEN NOT cited_in_answer AND rerank_position IS NOT NULL THEN rerank_position END) as avg_rerank_uncited,
                            AVG(CASE WHEN cited_in_answer THEN vector_rank END) as avg_vector_rank_cited,
                            AVG(CASE WHEN cited_in_answer THEN fts_rank END) as avg_fts_rank_cited
                        FROM retrieval_events re
                        {join}
                        {where}
                    """, params)
                    row = cur.fetchone()
                    result = dict(row) if row else {}

                    total = result.get("total_chunks", 0) or 0
                    cited = result.get("total_cited", 0) or 0
                    result["citation_rate"] = round(cited / total, 3) if total > 0 else 0

                return result
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get retrieval analytics: %s", exc)
            return {}

    def get_cost_trend(
        self, days: int = 30, granularity: str = "day",
        tier: str | None = None, environment: str | None = None,
    ) -> list[dict]:
        """
        Cost and query volume over time, grouped by day or hour.
        """
        trunc = "day" if granularity == "day" else "hour"
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE created_at > NOW() - INTERVAL '%s days'"
                    params: list = [days]
                    if tier:
                        where += " AND quality_tier = %s"
                        params.append(tier)
                    if environment:
                        where += " AND environment = %s"
                        params.append(environment)

                    cur.execute(f"""
                        SELECT
                            DATE_TRUNC('{trunc}', created_at) as period,
                            COUNT(*) as query_count,
                            SUM(total_cost_usd) as total_cost,
                            AVG(total_cost_usd) as avg_cost
                        FROM query_traces
                        {where}
                        GROUP BY period
                        ORDER BY period
                    """, params)
                    rows = cur.fetchall()

                return [
                    {**dict(r), "period": r["period"].isoformat() if r["period"] else None}
                    for r in rows
                ]
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get cost trend: %s", exc)
            return []

    def get_trace_detail(self, trace_id: str) -> dict | None:
        """
        Get full detail for a single trace, including all retrieval events.
        """
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    # Query trace summary
                    cur.execute("SELECT * FROM query_traces WHERE trace_id = %s", (trace_id,))
                    trace = cur.fetchone()
                    if not trace:
                        return None

                    # Retrieval events for this trace
                    cur.execute("""
                        SELECT call_index, tool_query,
                               chunk_id, document_name, retrieval_source,
                               vector_rank, fts_rank, rrf_rank, rrf_score,
                               rerank_position, rerank_score,
                               returned_to_agent, cited_in_answer, global_excerpt_num
                        FROM retrieval_events
                        WHERE trace_id = %s
                        ORDER BY call_index, rrf_rank
                    """, (trace_id,))
                    events = [dict(r) for r in cur.fetchall()]

                result = dict(trace)
                result["retrieval_events"] = events
                # Convert datetime for JSON serialization
                if result.get("created_at"):
                    result["created_at"] = result["created_at"].isoformat()
                return result
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get trace detail: %s", exc)
            return None

    def get_cache_analytics(self, days: int = 7, tier: str | None = None, environment: str | None = None) -> dict:
        """
        Cache effectiveness metrics: hit rates, token savings.
        """
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE created_at > NOW() - INTERVAL '%s days'"
                    params: list = [days]
                    if tier:
                        where += " AND quality_tier = %s"
                        params.append(tier)
                    if environment:
                        where += " AND environment = %s"
                        params.append(environment)

                    cur.execute(f"""
                        SELECT
                            COALESCE(SUM(prompt_tokens), 0) as total_prompt_tokens,
                            COALESCE(SUM(cache_read_tokens), 0) as total_cache_read,
                            COALESCE(SUM(cache_write_tokens), 0) as total_cache_write,
                            COALESCE(SUM(total_cost_usd), 0) as total_cost
                        FROM query_traces
                        {where}
                    """, params)
                    row = dict(cur.fetchone())

                prompt = row["total_prompt_tokens"] or 0
                read = row["total_cache_read"] or 0
                row["cache_hit_rate"] = round(read / prompt, 3) if prompt > 0 else 0
                # Estimate savings: cache reads cost 0.1x vs full price
                # Savings = cache_read_tokens * 0.9 * per_token_price
                # Approximate with Haiku pricing ($0.80/1M input)
                row["estimated_savings_usd"] = round(read * 0.9 * 0.80 / 1_000_000, 4)

                return row
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get cache analytics: %s", exc)
            return {}

    def get_recent_traces(
        self, limit: int = 20, offset: int = 0,
        tier: str | None = None, environment: str | None = None,
        start_date: str | None = None, end_date: str | None = None,
        user_id: str | None = None,
    ) -> list[dict]:
        """
        Return the most recent query traces for the Query Inspector list.

        Args:
            start_date: ISO date string (inclusive). Filters created_at >= start_date.
            end_date:   ISO date string (inclusive). Filters created_at < end_date + 1 day.
            user_id:    Filter by user_id (exact match).
        """
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE 1=1"
                    params: list = []
                    if tier:
                        where += " AND quality_tier = %s"
                        params.append(tier)
                    if environment:
                        where += " AND environment = %s"
                        params.append(environment)
                    if start_date:
                        where += " AND created_at >= %s::timestamptz"
                        params.append(start_date)
                    if end_date:
                        where += " AND created_at < (%s::date + interval '1 day')"
                        params.append(end_date)
                    if user_id:
                        where += " AND user_id = %s"
                        params.append(user_id)
                    params.extend([limit, offset])

                    cur.execute(f"""
                        SELECT trace_id, created_at, quality_tier, query_preview,
                               turns_used, total_cost_usd, chunks_retrieved,
                               chunks_cited, citation_rate, forced_synthesis,
                               user_id
                        FROM query_traces
                        {where}
                        ORDER BY created_at DESC
                        LIMIT %s OFFSET %s
                    """, params)
                    return [
                        {**dict(r), "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                        for r in cur.fetchall()
                    ]
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get recent traces: %s", exc)
            return []

    # ── Ingestion trace recording ──────────────────────────────────────────

    def record_ingestion_trace(self, summary: IngestionTraceSummary) -> None:
        """Insert a summary row for one document ingestion job."""
        try:
            conn = self._get_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO ingestion_traces (
                            trace_id, document_id, filename, file_type,
                            page_count, chunk_count, program, bundle_id,
                            environment, entity_extraction_enabled,
                            total_cost_usd, total_prompt_tokens, total_completion_tokens,
                            total_cache_read_tokens, total_cache_write_tokens,
                            toc_extraction_calls, abbreviation_extraction_calls,
                            figure_extraction_calls, table_extraction_calls,
                            entity_extraction_calls, summary_generation_calls,
                            excel_layout_calls,
                            toc_extraction_cost, abbreviation_extraction_cost,
                            figure_extraction_cost, table_extraction_cost,
                            entity_extraction_cost, summary_generation_cost,
                            excel_layout_cost,
                            figure_chunk_count, table_chunk_count, entity_count,
                            total_duration_ms, parse_duration_ms, chunk_duration_ms,
                            figure_duration_ms, table_duration_ms, entity_duration_ms,
                            embed_duration_ms, store_duration_ms, status
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        ON CONFLICT (trace_id) DO NOTHING
                        """,
                        (
                            summary.trace_id, summary.document_id, summary.filename,
                            summary.file_type, summary.page_count, summary.chunk_count,
                            summary.program, summary.bundle_id, summary.environment,
                            summary.entity_extraction_enabled,
                            summary.total_cost_usd, summary.total_prompt_tokens,
                            summary.total_completion_tokens, summary.total_cache_read_tokens,
                            summary.total_cache_write_tokens,
                            summary.toc_extraction_calls, summary.abbreviation_extraction_calls,
                            summary.figure_extraction_calls, summary.table_extraction_calls,
                            summary.entity_extraction_calls, summary.summary_generation_calls,
                            summary.excel_layout_calls,
                            summary.toc_extraction_cost, summary.abbreviation_extraction_cost,
                            summary.figure_extraction_cost, summary.table_extraction_cost,
                            summary.entity_extraction_cost, summary.summary_generation_cost,
                            summary.excel_layout_cost,
                            summary.figure_chunk_count, summary.table_chunk_count,
                            summary.entity_count,
                            summary.total_duration_ms, summary.parse_duration_ms,
                            summary.chunk_duration_ms, summary.figure_duration_ms,
                            summary.table_duration_ms, summary.entity_duration_ms,
                            summary.embed_duration_ms, summary.store_duration_ms,
                            summary.status,
                        ),
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to record ingestion trace: %s", exc)

    # ── Ingestion dashboard queries ────────────────────────────────────────

    def get_ingestion_overview(self, days: int = 7, environment: str | None = None) -> dict:
        """Aggregate ingestion metrics: document counts, cost, avg cost/doc, avg cost/page."""
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE created_at > NOW() - INTERVAL '%s days'"
                    params: list = [days]
                    if environment:
                        where += " AND environment = %s"
                        params.append(environment)

                    cur.execute(f"""
                        SELECT
                            COUNT(*) as total_documents,
                            COALESCE(SUM(total_cost_usd), 0) as total_cost,
                            COALESCE(AVG(total_cost_usd), 0) as avg_cost_per_document,
                            COALESCE(SUM(page_count), 0) as total_pages,
                            COALESCE(SUM(chunk_count), 0) as total_chunks,
                            COALESCE(AVG(total_duration_ms), 0) as avg_duration_ms,
                            -- Per-stage aggregate cost
                            COALESCE(SUM(toc_extraction_cost), 0) as toc_cost,
                            COALESCE(SUM(abbreviation_extraction_cost), 0) as abbreviation_cost,
                            COALESCE(SUM(figure_extraction_cost), 0) as figure_cost,
                            COALESCE(SUM(table_extraction_cost), 0) as table_cost,
                            COALESCE(SUM(entity_extraction_cost), 0) as entity_cost,
                            COALESCE(SUM(summary_generation_cost), 0) as summary_cost,
                            COALESCE(SUM(excel_layout_cost), 0) as excel_layout_cost,
                            -- Per-stage aggregate call counts
                            COALESCE(SUM(toc_extraction_calls), 0) as toc_calls,
                            COALESCE(SUM(abbreviation_extraction_calls), 0) as abbreviation_calls,
                            COALESCE(SUM(figure_extraction_calls), 0) as figure_calls,
                            COALESCE(SUM(table_extraction_calls), 0) as table_calls,
                            COALESCE(SUM(entity_extraction_calls), 0) as entity_calls,
                            COALESCE(SUM(summary_generation_calls), 0) as summary_calls,
                            COALESCE(SUM(excel_layout_calls), 0) as excel_calls,
                            -- File type breakdown
                            SUM(CASE WHEN file_type = 'pdf' THEN 1 ELSE 0 END) as pdf_count,
                            SUM(CASE WHEN file_type = 'excel' THEN 1 ELSE 0 END) as excel_count
                        FROM ingestion_traces
                        {where}
                    """, params)
                    row = dict(cur.fetchone())

                total_pages = row.get("total_pages", 0) or 0
                total_cost = float(row.get("total_cost", 0) or 0)
                row["avg_cost_per_page"] = round(total_cost / total_pages, 6) if total_pages > 0 else 0

                return row
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get ingestion overview: %s", exc)
            return {"total_documents": 0, "total_cost": 0}

    def get_ingestion_cost_trend(
        self, days: int = 30, granularity: str = "day", environment: str | None = None,
    ) -> list[dict]:
        """Ingestion cost and document volume over time."""
        trunc = "day" if granularity == "day" else "hour"
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE created_at > NOW() - INTERVAL '%s days'"
                    params: list = [days]
                    if environment:
                        where += " AND environment = %s"
                        params.append(environment)

                    cur.execute(f"""
                        SELECT
                            DATE_TRUNC('{trunc}', created_at) as period,
                            COUNT(*) as document_count,
                            SUM(total_cost_usd) as total_cost,
                            AVG(total_cost_usd) as avg_cost
                        FROM ingestion_traces
                        {where}
                        GROUP BY period
                        ORDER BY period
                    """, params)
                    return [
                        {**dict(r), "period": r["period"].isoformat() if r["period"] else None}
                        for r in cur.fetchall()
                    ]
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get ingestion cost trend: %s", exc)
            return []

    def get_recent_ingestion_traces(
        self, limit: int = 20, environment: str | None = None,
    ) -> list[dict]:
        """Return the most recent ingestion traces for the inspector."""
        try:
            conn = self._get_conn()
            try:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    where = "WHERE 1=1"
                    params: list = []
                    if environment:
                        where += " AND environment = %s"
                        params.append(environment)
                    params.append(limit)

                    cur.execute(f"""
                        SELECT trace_id, created_at, document_id, filename,
                               file_type, page_count, chunk_count,
                               total_cost_usd, total_duration_ms,
                               entity_extraction_enabled, status,
                               figure_extraction_cost, table_extraction_cost,
                               entity_extraction_cost, toc_extraction_cost,
                               abbreviation_extraction_cost, summary_generation_cost,
                               excel_layout_cost
                        FROM ingestion_traces
                        {where}
                        ORDER BY created_at DESC
                        LIMIT %s
                    """, params)
                    return [
                        {**dict(r), "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                        for r in cur.fetchall()
                    ]
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("Failed to get recent ingestion traces: %s", exc)
            return []
