"""
Retrieval rank citation logger.

After every agent query, records one JSONL entry per retrieved excerpt that
captures:
  - which query_documents call produced it
  - its retrieval rank within that call (1 = top result)
  - whether it was ultimately cited in the final answer

Accumulate 20–30 varied queries to get meaningful signal on which retrieval
ranks actually contribute to answers. A rank-8 excerpt that is never cited
across 30 queries is a strong signal to reduce n_results to 7 — shrinking the
accumulating Haiku context and cutting per-turn cost.

Log format (one JSON object per line):
  {
    "timestamp":       ISO-8601 UTC when the query completed,
    "quality_tier":    "deep", "focused", or "quick",
    "query_preview":   first 80 chars of the user's question,
    "document_id":     scope — null for bundle/cross-corpus queries,
    "bundle_id":       scope — null for single-doc queries,
    "tool_query":      the search string passed to query_documents,
    "call_index":      0-based index of this query_documents call in the session,
    "n_results_requested": n_results arg used for this call,
    "n_results_returned":  how many new (non-duplicate) chunks were returned,
    "retrieval_rank":  1-based rank within this call's results,
    "global_excerpt_num": 1-based excerpt number assigned to this chunk,
    "chunk_id":        chunk identifier (for joining with other logs),
    "document_name":   source document filename,
    "cited":           true if this excerpt appeared in [Excerpt N] citations
  }

Usage:
    from query.eval.retrieval_rank_log import log_retrieval_ranks

    log_retrieval_ranks(
        query_preview=request.query,
        document_id=request.document_id,
        bundle_id=request.bundle_id,
        tool_call_ranges=self._query_tool_ranges,
        all_sources=self._all_sources,
        used_sources=used_sources,
    )
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from shared.config import settings

logger = logging.getLogger(__name__)


def log_retrieval_ranks(
    query_preview: str,
    document_id: str | None,
    bundle_id: str | None,
    tool_call_ranges: list[tuple[str, int, int, int]],
    all_sources: list,
    used_sources: list,
    quality_tier: str | None = None,
) -> None:
    """
    Append one JSONL record per retrieved excerpt to the retrieval rank log.

    Should be called once per agent query, after _parse_cited_excerpts returns
    the final used_sources list.

    Args:
        query_preview:    The user's question (truncated to 80 chars in log).
        document_id:      Request-level document scope, or None.
        bundle_id:        Request-level bundle scope, or None.
        tool_call_ranges: List of (tool_query, start_num, end_num, n_requested)
                          tuples, one per query_documents call that returned new
                          results. start_num and end_num are 1-based global
                          excerpt numbers (inclusive).
        all_sources:      All SourceChunks accumulated during the session, in
                          global excerpt order (index 0 = Excerpt 1).
        used_sources:     SourceChunks that were cited in the final answer,
                          as returned by _parse_cited_excerpts.
        quality_tier:     The quality tier used for this query (deep/analytical/focused/quick).
    """
    if not settings.retrieval_rank_log_enabled:
        return

    if not tool_call_ranges:
        return

    cited_chunk_ids = {s.chunk_id for s in used_sources}
    timestamp = datetime.now(timezone.utc).isoformat()
    preview = query_preview[:80] if query_preview else None

    records: list[dict] = []
    for call_index, (tool_query, start_num, end_num, n_requested) in enumerate(tool_call_ranges):
        n_returned = end_num - start_num + 1
        for rank, global_num in enumerate(range(start_num, end_num + 1), start=1):
            chunk = all_sources[global_num - 1]
            records.append({
                "event": "retrieval_rank",
                "timestamp": timestamp,
                "quality_tier": quality_tier,
                "query_preview": preview,
                "document_id": document_id,
                "bundle_id": bundle_id,
                "tool_query": tool_query[:120] if tool_query else None,
                "call_index": call_index,
                "n_results_requested": n_requested,
                "n_results_returned": n_returned,
                "retrieval_rank": rank,
                "global_excerpt_num": global_num,
                "chunk_id": chunk.chunk_id,
                "document_name": chunk.document_name,
                "cited": chunk.chunk_id in cited_chunk_ids,
            })

    sink = settings.retrieval_rank_log_sink
    if sink == "stdout":
        _emit_to_stdout(records)
    else:
        _emit_to_file(records)


def _emit_to_stdout(records: list[dict]) -> None:
    """Emit each record as a structured JSON log line via the logging module.

    CloudWatch captures stdout and Logs Insights can query records directly:
        fields @message
        | filter event = "retrieval_rank"
        | stats avg(cited) by retrieval_rank
    """
    for record in records:
        logger.info(json.dumps(record))
    logger.debug(
        "retrieval_rank_log: emitted %d excerpt records to stdout",
        len(records),
    )


def _emit_to_file(records: list[dict]) -> None:
    """Append records as JSONL to the configured file path (local dev)."""
    log_path = Path(settings.retrieval_rank_log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log_path.open("a", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(r) for r in records) + "\n")
        logger.debug(
            "retrieval_rank_log: wrote %d excerpt records to file",
            len(records),
        )
    except OSError as exc:
        logger.error("retrieval_rank_log: failed to write — %s", exc)
