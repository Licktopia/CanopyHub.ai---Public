"""
Agentic query service for multi-step document analysis.

Unlike the single-shot QueryService, AgentService runs a tool-calling loop
where Claude decides which documents to search, in what order, and how many
times — then synthesises a final cited answer.

Tools available to Claude:
  - query_documents:        Run hybrid search and return globally-numbered excerpts
  - query_section:          Search within a specific section (page range) of a document
  - get_document_sections:  Return the section outline for a specific document
  - list_entities:          Return named entities from the pre-built entity index
  - calculate:              Perform arithmetic (does not count against max_turns)
  - finish_research:        Signal research is done and trigger synthesis

Citation continuity: self._all_sources accumulates unique SourceChunks across all
query_documents calls within a single request. Excerpt numbering is globally
continuous (first call returns [Excerpt 1–10], second [Excerpt 11–20], etc.) so
Claude can cite any excerpt from any prior call in its final answer.

The /api/query endpoint is preserved unchanged — /api/agent is additive.
Both endpoints coexist permanently; frontend has a Query / Agent toggle.
"""

import json
import logging
import uuid
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

import litellm

from shared.config import settings
from shared.models.schemas import (
    AgentRequest,
    AgentResponse,
    AgentToolCall,
    QualityTier,
    SourceChunk,
    UsageInfo,
)
from query.llm import CallUsage
from query.domain_context import format_glossary, format_program_context
from query.guardrail import OFF_TOPIC_REPLY, is_query_relevant
from query.prompts import (
    build_agent_system_prompt,
    format_chunks_for_prompt,
    get_final_nudge_prompt,
    get_nudge_prompt,
    get_synthesis_condensed_instruction,
    strip_suggestions_block,
)
from query.prompts import _load_prompt, _parse_cited_excerpts
from query.tier_config import TierConfig, resolve_tier
from query.tools.definitions import TOOL_DEFINITIONS, get_tool_definitions
from query.eval.retrieval_rank_log import log_retrieval_ranks
from query.tools.implementations import (
    _doc_chunk_to_source,
    build_result_summary,
    tool_calculate,
    tool_get_document_sections,
    tool_get_pages,
    tool_get_surrounding_context,
    tool_list_documents,
    tool_list_entities,
    tool_query_documents,
    tool_query_section,
)
from shared.db.analytics import AnalyticsStore, QueryTraceSummary

if TYPE_CHECKING:
    from shared.db.vector_store import PGVectorStore
    from query.llm import BaseLLM, ChatResult
    from query.retriever import HybridRetriever

logger = logging.getLogger(__name__)


class AgentService:
    """
    Orchestrates the agentic RAG pipeline.

    Runs a tool-calling loop where Claude gathers evidence via tools before
    producing a cited answer. The service is stateless between requests —
    self._all_sources is reset at the start of every query() / stream_query() call.

    Construct once at startup and inject into request handlers (same pattern as
    QueryService). Do not create a new AgentService per request.
    """

    def __init__(
        self,
        retriever: "HybridRetriever",
        llm_client: "BaseLLM",
        vector_store: "PGVectorStore",
        max_turns: int | None = None,
        analytics_store: AnalyticsStore | None = None,
    ) -> None:
        """
        Args:
            retriever:       Hybrid retriever (vector + FTS + RRF + optional reranker).
            llm_client:      LLM client — must implement chat() for the tool-calling loop.
            vector_store:    Repository layer for document/section metadata lookups.
            max_turns:       Maximum tool-call iterations before forcing a final answer.
                             Defaults to settings.agent_max_turns (AGENT_MAX_TURNS env var).
            analytics_store: Optional analytics repository for recording retrieval events.
                             When None, retrieval analytics are not recorded.
        """
        self._retriever = retriever
        self._llm_client = llm_client
        self._vector_store = vector_store
        self._max_turns = max_turns if max_turns is not None else settings.agent_max_turns
        self._analytics_store = analytics_store
        # Per-call state — always reset at the start of query() / stream_query().
        self._all_sources: list[SourceChunk] = []
        self._queries_run: list[str] = []  # all query strings passed to query_documents
        self._sections_retrieved: set[str] = set()  # doc_ids already fetched via get_document_sections
        self._tier: TierConfig | None = None  # resolved per request
        self._langfuse_trace: Any = None  # Langfuse trace for current request
        self._trace_id: str = ""  # unique ID for this request (used by analytics even without Langfuse)
        self._call_index: int = 0  # counter for query_documents calls (retrieval analytics)
        self._nudge_injected: bool = False  # whether a nudge was injected this request
        self._forced_synthesis: bool = False  # whether synthesis was forced (max turns)
        self._user_id: str | None = None
        self._account_id: str | None = None
        self._quality_tier_value: str = "unknown"  # e.g. "quick", "focused", "analytical", "deep"

    # ── Langfuse tracing ─────────────────────────────────────────────────────

    def _start_trace(
        self,
        request: AgentRequest,
        tier: TierConfig,
        program: str | None,
        user_id: str | None = None,
        account_id: str | None = None,
    ) -> Any:
        """
        Create a Langfuse trace for this agent query, or return None if disabled.

        The trace is the top-level container for all spans and generations
        within a single query. It carries metadata (tier, program, scope)
        that enables filtering and aggregation in the Langfuse dashboard.

        On continuation requests, reuses the original trace_id so all research
        rounds appear as one unified trace in the dashboard.
        """
        from shared.observability import get_langfuse

        langfuse = get_langfuse()

        # Reuse the original trace_id on continuation so all rounds are unified.
        continuation_trace_id = (
            request.continuation_context.trace_id
            if request.continuation_context and request.continuation_context.trace_id
            else None
        )
        self._trace_id = continuation_trace_id or uuid.uuid4().hex

        if langfuse is None:
            return None

        obs_kwargs: dict = {
            "name": "agent_query_continuation" if continuation_trace_id else "agent_query",
            "as_type": "span",
            "input": {"query": request.query[:200]},
            "metadata": {
                "quality_tier": request.quality_tier.value,
                "program": program,
                "environment": settings.environment,
                "user_id": user_id,
                "account_id": account_id,
                "bundle_id": str(request.bundle_id) if request.bundle_id else None,
                "document_id": str(request.document_id) if request.document_id else None,
                "max_turns": tier.max_turns,
                "synthesis_model_tier": tier.synthesis_model_tier,
                "is_continuation": bool(continuation_trace_id),
            },
        }
        if continuation_trace_id:
            obs_kwargs["trace_context"] = {"trace_id": continuation_trace_id}
        trace = langfuse.start_observation(**obs_kwargs)
        # Update trace_id to match what Langfuse assigned (for first round)
        if not continuation_trace_id:
            self._trace_id = trace.trace_id
        return trace

    def _finalize_trace(
        self,
        used_sources: list[SourceChunk],
        turns_used: int,
        answer: str,
    ) -> None:
        """
        Add final scores and output to the Langfuse trace, mark cited
        chunks in the analytics store, and record the query trace summary.

        Called at every exit point after synthesis is complete.
        """
        # Detect the "no citations found" fallback: _parse_cited_excerpts returns
        # all sources when no citation markers are in the answer so the lawyer still
        # sees the evidence. For analytics, treat this as 0 cited — otherwise it
        # inflates citation rate to 100% on "information not found" answers.
        is_fallback = (
            len(used_sources) == len(self._all_sources)
            and len(used_sources) > 0
            and used_sources is self._all_sources
        )
        analytics_cited = [] if is_fallback else used_sources

        # Mark cited chunks in the retrieval_events table
        self._mark_cited_chunks(analytics_cited)

        total_retrieved = len(self._all_sources)
        total_cited = len(analytics_cited)
        citation_rate = total_cited / total_retrieved if total_retrieved > 0 else 0.0

        # Record query trace summary for dashboard aggregation — works even
        # without Langfuse, using self._trace_id as the correlation key.
        if self._analytics_store:
            try:
                tier = self._tier
                u = self._total_usage
                summary = QueryTraceSummary(
                    trace_id=self._trace_id,
                    quality_tier=self._quality_tier_value,
                    program=None,
                    environment=settings.environment,
                    user_id=self._user_id,
                    account_id=self._account_id,
                    bundle_id=None,
                    document_id=None,
                    query_preview=self._user_query[:200],
                    turns_used=turns_used,
                    max_turns=tier.max_turns if tier else 0,
                    forced_synthesis=self._forced_synthesis,
                    nudge_injected=self._nudge_injected,
                    total_cost_usd=u.cost_usd,
                    prompt_tokens=u.prompt_tokens,
                    completion_tokens=u.completion_tokens,
                    cache_read_tokens=u.cache_read_tokens,
                    cache_write_tokens=u.cache_write_1h_tokens + u.cache_write_5m_tokens,
                    chunks_retrieved=total_retrieved,
                    chunks_cited=total_cited,
                    citation_rate=round(citation_rate, 3),
                    synthesis_model=self._llm_client.get_model_name(
                        tier.synthesis_model_tier if tier else "heavy"
                    ),
                    synthesis_condensed=tier.synthesis_condensing if tier else False,
                    answer_length=len(answer),
                    answer_preview=answer[:500] if answer else None,
                )
                self._analytics_store.record_query_trace(summary)
            except Exception as exc:
                logger.warning("Failed to record query trace summary: %s", exc)

        # Update Langfuse trace with scores
        trace = self._langfuse_trace
        if trace is None:
            return

        try:
            trace.score(name="citations_retrieved", value=total_retrieved)
            trace.score(name="citations_cited", value=total_cited)
            trace.score(name="citation_rate", value=round(citation_rate, 3))

            trace.update(output={"answer_length": len(answer), "turns_used": turns_used}).end()
        except Exception as exc:
            logger.warning("Langfuse trace finalization failed: %s", exc)

    def _record_retrieval_analytics(
        self,
        tool_query: str,
        returned_chunk_ids: set[str],
        request: AgentRequest,
        program: str | None = None,
    ) -> None:
        """
        Record retrieval pipeline details to the analytics store.

        Called after each query_documents/query_section tool call. Captures
        the full retrieval pipeline metadata (vector rank, FTS rank, RRF rank,
        reranker position) from retriever.last_retrieval_details.
        """
        if not self._analytics_store:
            return

        details = self._retriever.last_retrieval_details
        if not details:
            return

        # Build chunk_id → global excerpt number mapping
        chunk_id_to_excerpt_num = {
            s.chunk_id: i + 1
            for i, s in enumerate(self._all_sources)
        }

        try:
            self._analytics_store.record_retrieval_events(
                trace_id=self._trace_id,
                quality_tier=self._quality_tier_value,
                program=program,
                bundle_id=str(request.bundle_id) if request.bundle_id else None,
                document_id=str(request.document_id) if request.document_id else None,
                tool_query=tool_query,
                call_index=self._call_index,
                details=details,
                returned_chunk_ids=returned_chunk_ids,
                chunk_id_to_excerpt_num=chunk_id_to_excerpt_num,
            )
            self._call_index += 1
        except Exception as exc:
            logger.warning("Failed to record retrieval analytics: %s", exc)

    def _mark_cited_chunks(self, used_sources: list[SourceChunk]) -> None:
        """Mark cited chunks in the analytics store after synthesis."""
        if not self._analytics_store or not used_sources:
            return

        try:
            cited_ids = {s.chunk_id for s in used_sources}
            self._analytics_store.mark_citations(self._trace_id, cited_ids)
        except Exception as exc:
            logger.warning("Failed to mark citations in analytics: %s", exc)

    # ── Tool dispatch ─────────────────────────────────────────────────────────

    def _execute_tool(
        self,
        name: str,
        arguments: dict,
        request_document_id: str | None,
        request_bundle_id: str | None,
        request_document_ids: list[str] | None = None,
        langfuse_parent: Any = None,
        request: AgentRequest | None = None,
        program: str | None = None,
    ) -> tuple[str, int]:
        """
        Dispatch a tool call to the appropriate implementation.

        The request_document_id, request_bundle_id, and request_document_ids act
        as defaults when the tool call arguments don't specify their own scope.
        This lets the agent inherit the query's scope while still being able to
        override it per tool call.

        Args:
            name:                  The tool function name from the LLM response.
            arguments:             Parsed JSON arguments from the ChatResult.
            request_document_id:   Request-level document scope (default scope).
            request_bundle_id:     Request-level bundle scope (default scope).
            request_document_ids:  Request-level multi-doc scope (default scope).

        Returns:
            (result_string, excerpt_count) — result_string is passed back to the
            LLM as the tool result; excerpt_count is 0 for non-search tools.
        """
        logger.debug(
            "AgentService._execute_tool: name=%r arguments=%r",
            name,
            arguments,
        )
        if name == "query_documents":
            # Resolve scope: document_id tool arg narrows to a single document;
            # omitting it inherits the request-level scope (bundle or document_ids).
            tool_document_id: str | None = arguments.get("document_id")
            if tool_document_id:
                resolved_document_id: str | None = tool_document_id
                resolved_bundle_id: str | None = None
                resolved_document_ids: list[str] | None = None
            else:
                resolved_document_id = request_document_id
                resolved_bundle_id = request_bundle_id
                resolved_document_ids = request_document_ids
            tier_default_n = self._tier.default_n_results if self._tier else 10
            n_requested = int(arguments.get("n_results", tier_default_n))
            pre_count = len(self._all_sources)
            tier_top_k_rerank = self._tier.top_k_rerank if self._tier else None
            result_str, excerpt_count = tool_query_documents(
                query=arguments["query"],
                n_results=n_requested,
                document_id=resolved_document_id,
                bundle_id=resolved_bundle_id,
                retriever=self._retriever,
                all_sources=self._all_sources,
                queries_run=self._queries_run,
                document_ids=resolved_document_ids,
                top_k_rerank=tier_top_k_rerank,
                langfuse_parent=langfuse_parent,
            )
            # Record retrieval analytics (vector/FTS/RRF/rerank positions)
            if request and excerpt_count > 0:
                returned_ids = {s.chunk_id for s in self._all_sources[pre_count:]}
                self._record_retrieval_analytics(
                    arguments["query"], returned_ids, request, program,
                )
            # Record range for retrieval rank logging — only when new chunks arrived.
            if excerpt_count > 0:
                self._query_tool_ranges.append((
                    arguments["query"],
                    pre_count + 1,          # start_num (1-based, inclusive)
                    len(self._all_sources), # end_num   (1-based, inclusive)
                    n_requested,
                ))
            return result_str, excerpt_count
        elif name == "query_section":
            tier_default_n = self._tier.default_n_results if self._tier else 8
            n_requested = int(arguments.get("n_results", tier_default_n))
            pre_count = len(self._all_sources)
            tier_top_k_rerank = self._tier.top_k_rerank if self._tier else None
            result_str, excerpt_count = tool_query_section(
                query=arguments["query"],
                document_id=arguments["document_id"],
                start_page=int(arguments["start_page"]),
                end_page=int(arguments["end_page"]),
                n_results=n_requested,
                retriever=self._retriever,
                all_sources=self._all_sources,
                queries_run=self._queries_run,
                top_k_rerank=tier_top_k_rerank,
                langfuse_parent=langfuse_parent,
            )
            if excerpt_count > 0:
                self._query_tool_ranges.append((
                    f"[section p.{arguments['start_page']}–{arguments['end_page']}] {arguments['query']}",
                    pre_count + 1,
                    len(self._all_sources),
                    n_requested,
                ))
            return result_str, excerpt_count
        elif name == "calculate":
            return tool_calculate(arguments["expression"]), 0
        elif name == "list_documents":
            return tool_list_documents(
                document_id=request_document_id,
                bundle_id=request_bundle_id,
                vector_store=self._vector_store,
                document_ids=request_document_ids,
            ), 0
        elif name == "get_document_sections":
            return tool_get_document_sections(
                document_id=arguments["document_id"],
                vector_store=self._vector_store,
                sections_retrieved=self._sections_retrieved,
            ), 0
        elif name == "list_entities":
            # Resolve scope: document_id tool arg narrows to a single document;
            # omitting it inherits the request-level scope.
            tool_document_id = arguments.get("document_id")
            if tool_document_id:
                resolved_document_id = tool_document_id
                resolved_bundle_id = None
            else:
                resolved_document_id = request_document_id
                resolved_bundle_id = request_bundle_id
            # list_entities doesn't support document_ids filtering directly —
            # it uses the vector store's entity index which is per-document.
            # When scoped to document_ids, iterate over each and merge results.
            return tool_list_entities(
                entity_type=arguments.get("entity_type"),
                document_id=resolved_document_id,
                bundle_id=resolved_bundle_id,
                vector_store=self._vector_store,
            ), 0
        elif name == "get_pages":
            # Resolve document_id: explicit tool arg takes priority over request scope.
            tool_document_id = arguments.get("document_id") or request_document_id
            start_page = int(arguments.get("start_page", arguments.get("page_number", 0)))
            page_count = int(arguments.get("page_count", arguments.get("end_page", start_page) - start_page + 1 if "end_page" in arguments else 1))
            result_str, page_chunks = tool_get_pages(
                document_id=tool_document_id or "",
                start_page=start_page,
                page_count=page_count,
                vector_store=self._vector_store,
            )
            # Append page chunks to _all_sources and label them with excerpt
            # numbers so the LLM can cite them using [Excerpt N] format.
            existing_ids = {s.chunk_id for s in self._all_sources}
            new_excerpt_nums: list[int] = []
            for chunk in page_chunks:
                if chunk.chunk_id not in existing_ids:
                    self._all_sources.append(chunk)
                    existing_ids.add(chunk.chunk_id)
                    new_excerpt_nums.append(len(self._all_sources))
            if new_excerpt_nums:
                nums = ", ".join(str(n) for n in new_excerpt_nums)
                result_str += (
                    f"\n\n[These page chunks are Excerpt {nums}. "
                    "Cite them using [Excerpt N] format in your answer.]"
                )
            return result_str, 0
        elif name == "get_surrounding_context":
            result_str, context_chunks = tool_get_surrounding_context(
                excerpt_number=int(arguments["excerpt_number"]),
                all_sources=self._all_sources,
                vector_store=self._vector_store,
            )
            # Append surrounding context chunks to _all_sources and label them
            # with excerpt numbers so the LLM can cite them using [Excerpt N].
            existing_ids = {s.chunk_id for s in self._all_sources}
            new_excerpt_nums = []
            for chunk in context_chunks:
                if chunk.chunk_id not in existing_ids:
                    self._all_sources.append(chunk)
                    existing_ids.add(chunk.chunk_id)
                    new_excerpt_nums.append(len(self._all_sources))
            if new_excerpt_nums:
                nums = ", ".join(str(n) for n in new_excerpt_nums)
                result_str += (
                    f"\n\n[These context chunks are Excerpt {nums}. "
                    "Cite them using [Excerpt N] format in your answer.]"
                )
            return result_str, 0
        elif name == "finish_research":
            # finish_research is intercepted by the caller before reaching here.
            # This branch is a safety net in case it's passed through unexpectedly.
            return "Research complete.", 0
        else:
            logger.warning("AgentService: unknown tool %r called", name)
            return (
                f"Error: Unknown tool '{name}'. "
                "Available tools: query_documents, list_entities, "
                "get_document_sections, finish_research.",
                0,
            )

    # ── Shared helpers ─────────────────────────────────────────────────────────

    def _process_tool_calls(
        self,
        result: "ChatResult",
        tool_call_log: list[AgentToolCall],
        request: AgentRequest,
        langfuse_parent: Any = None,
        program: str | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """
        Execute all tool calls in a ChatResult and collect conversation fragments.

        Appends to tool_call_log in-place (for the AgentResponse trace).

        Args:
            result:         ChatResult with tool_calls from the LLM.
            tool_call_log:  Mutable list — AgentToolCall entries are appended here.
            request:        Original request (for default scope).
            langfuse_parent: Optional Langfuse span for tracing.
            program:        Regulatory program for analytics.

        Returns:
            (assistant_tool_calls_raw, tool_results) ready to append to messages:
              - assistant_tool_calls_raw: OpenAI-format tool_call objects
              - tool_results: list of {tool_call_id, content} dicts
        """
        assistant_tool_calls_raw = []
        tool_results = []
        for tc in result.tool_calls:
            tool_result_str, excerpt_count = self._execute_tool(
                tc.name, tc.arguments, request.document_id, request.bundle_id,
                request.document_ids,
                langfuse_parent=langfuse_parent,
                request=request,
                program=program,
            )
            result_summary = build_result_summary(tc.name, tool_result_str, excerpt_count)

            tool_call_log.append(AgentToolCall(
                tool_name=tc.name,
                tool_input=tc.arguments,
                result_summary=result_summary,
            ))
            assistant_tool_calls_raw.append({
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
            })
            tool_results.append({"tool_call_id": tc.id, "content": tool_result_str})

        return assistant_tool_calls_raw, tool_results

    def _build_scope_context(self, request: AgentRequest) -> str:
        """
        Build a brief scope-context block prepended to the first user message.

        Tells Claude which document(s) it is operating on before it makes its
        first tool call, so it can plan sub-queries intelligently without
        burning a turn on list_documents just to orient itself.

        For a document scope: one line with the filename and document ID.
        For a bundle scope: the bundle title + one line per member document.
        For a documents scope: list of the explicitly selected documents.
        No scope (cross-corpus): empty string.

        If mentioned_document_ids is set, appends an explicit retrieval hint
        naming the documents the user @-mentioned in the query.

        Returns:
            A formatted string to prepend to the user query, or "" if no scope.
        """
        scope_str = ""

        if request.document_id:
            doc = next(
                (d for d in self._vector_store.list_documents()
                 if d.document_id == request.document_id),
                None,
            )
            if doc:
                scope_str = (
                    f"[Scope: single document — {doc.filename} "
                    f"(document_id: {doc.document_id})]\n\n"
                )

        elif request.bundle_id:
            bundle = self._vector_store.get_bundle(request.bundle_id)
            if bundle:
                lines = [
                    f"[Scope: bundle \"{bundle.title}\" "
                    f"(bundle_id: {bundle.bundle_id}) — {len(bundle.documents)} document(s):"
                ]
                for doc in bundle.documents:
                    role = f" [{doc.role}]" if doc.role else ""
                    lines.append(f"  • {doc.filename}{role} (document_id: {doc.document_id})")
                    if doc.description:
                        lines.append(f"    Summary: {doc.description}")
                lines.append("]")
                scope_str = "\n".join(lines) + "\n\n"

        elif request.document_ids:
            all_docs = self._vector_store.list_documents()
            id_set = set(request.document_ids)
            selected = [d for d in all_docs if d.document_id in id_set]
            lines = [f"[Scope: {len(selected)} selected document(s):"]
            for doc in selected:
                lines.append(f"  • {doc.filename} (document_id: {doc.document_id})")
                if doc.description:
                    lines.append(f"    Summary: {doc.description}")
            lines.append("]")
            scope_str = "\n".join(lines) + "\n\n"

        # Append mention hints when the user @-referenced specific documents.
        # This short-circuits document resolution ambiguity regardless of scope.
        if request.mentioned_document_ids:
            all_docs = self._vector_store.list_documents()
            id_set = set(request.mentioned_document_ids)
            mentioned = [d for d in all_docs if d.document_id in id_set]
            if mentioned:
                lines = [
                    "[Explicitly referenced documents — make targeted query_documents "
                    "calls to each of these first:"
                ]
                for doc in mentioned:
                    lines.append(f"  • {doc.filename} (document_id: {doc.document_id})")
                lines.append("]")
                scope_str += "\n".join(lines) + "\n\n"

        return scope_str

    def _append_tool_turn(
        self,
        messages: list[dict],
        result: "ChatResult",
        assistant_tool_calls_raw: list[dict],
        tool_results: list[dict],
    ) -> None:
        """
        Append an assistant-tool-call turn and its results to the message history.

        Order matters for OpenAI-format multi-turn conversations:
          1. assistant message (with tool_calls)
          2. one tool result message per tool call

        Args:
            messages:                Mutable message list — extended in-place.
            result:                  ChatResult from the LLM (for content field).
            assistant_tool_calls_raw: Serialised tool_calls for the assistant message.
            tool_results:            List of {tool_call_id, content} dicts.
        """
        messages.append({
            "role": "assistant",
            "content": result.content,
            "tool_calls": assistant_tool_calls_raw,
        })
        for tr in tool_results:
            messages.append({
                "role": "tool",
                "tool_call_id": tr["tool_call_id"],
                "content": tr["content"],
            })

    def _trim_conversation_history(self, history: list[dict]) -> list[dict]:
        """
        Trim conversation history to fit within settings.conversation_history_token_budget.

        Walks backwards through Q&A pairs (user + assistant), keeping the most
        recent pairs that fit within the budget. Always retains at least the most
        recent pair so the agent never loses immediate context.

        The frontend sends well-formed alternating pairs; if the list is
        odd-length for any reason, the leading unpaired message is dropped.

        Args:
            history: Alternating user/assistant messages from prior turns.

        Returns:
            Trimmed list, same format, most recent pairs preserved.
        """
        if not history:
            return history

        budget = settings.conversation_history_token_budget
        model = self._llm_client.get_model_name("light")
        n_pairs = len(history) // 2
        # If odd-length, skip the leading unpaired message so pairs are aligned.
        start = len(history) % 2
        kept: list[dict] = []
        total_tokens = 0

        for i in range(n_pairs - 1, -1, -1):
            pair = history[start + i * 2 : start + i * 2 + 2]
            pair_tokens = litellm.token_counter(model=model, messages=pair)
            if total_tokens + pair_tokens > budget and kept:
                logger.debug(
                    "_trim_conversation_history: dropped %d older pair(s), kept ~%d tokens",
                    i + 1,
                    total_tokens,
                )
                break
            kept = pair + kept
            total_tokens += pair_tokens

        return kept

    def _build_usage_info(self) -> UsageInfo | None:
        """
        Return a UsageInfo for the current request's accumulated token usage,
        or None when settings.show_cost_in_ui is False.

        Called at every AgentResponse construction point so each return path
        gets the correct totals without duplicating the flag check.
        """
        if not settings.show_cost_in_ui:
            return None
        u = self._total_usage
        return UsageInfo(
            cost_usd=u.cost_usd,
            prompt_tokens=u.prompt_tokens,
            completion_tokens=u.completion_tokens,
            cache_read_tokens=u.cache_read_tokens,
            cache_write_1h_tokens=u.cache_write_1h_tokens,
            cache_write_5m_tokens=u.cache_write_5m_tokens,
        )

    # ── Tier-aware helpers ────────────────────────────────────────────────────

    def _condense_older_tool_results(
        self,
        messages: list[dict],
        condense_after_turn: int,
    ) -> list[dict]:
        """
        Replace older tool result messages with compact excerpt summaries.

        After the agent has completed condense_after_turn turns, early tool
        result messages contain raw excerpt text that Haiku no longer needs
        to re-read verbatim — it only needs to know what was found and where.
        The full text remains in self._all_sources for Sonnet at synthesis.

        Walks the message list and replaces tool-role messages whose content
        starts with "Found " (query_documents results) with a one-line-per-
        excerpt summary. Non-query tool results (list_entities, sections, etc.)
        are left as-is since they're already compact.

        Only tool results from before the condense boundary are condensed.
        Recent results are kept verbatim so Haiku has full context for its
        current decision.

        Args:
            messages:            The mutable message list (modified in-place and returned).
            condense_after_turn: Number of completed tool turns before condensing starts.

        Returns:
            The same message list, with older tool results condensed.
        """
        # Count tool turns (assistant messages with tool_calls) to find the boundary.
        tool_turn_count = 0
        condense_boundary_idx = len(messages)  # default: don't condense anything
        for i, msg in enumerate(messages):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                tool_turn_count += 1
                if tool_turn_count == condense_after_turn:
                    condense_boundary_idx = i
                    break

        if condense_boundary_idx >= len(messages):
            return messages  # not enough turns yet

        for i in range(condense_boundary_idx):
            msg = messages[i]
            if msg.get("role") != "tool":
                continue
            content = msg.get("content", "")
            if not isinstance(content, str):
                continue

            # Condense query_documents results (start with "Found ")
            if content.startswith("Found "):
                summary_lines = ["[Previously retrieved excerpts — summaries only, full text available at synthesis]"]
                for source in self._all_sources:
                    page_info = ""
                    if source.doc_page_numbers:
                        page_info = f"Page {', '.join(source.doc_page_numbers)}"
                    elif source.page_numbers:
                        page_info = f"PDF p.{', '.join(str(p) for p in source.page_numbers)}"
                    section_info = f", Section: {source.section_title}" if source.section_title else ""
                    if source.text[:80] in content:
                        summary_lines.append(
                            f"  - {source.document_name} | {page_info}{section_info}"
                        )
                if len(summary_lines) > 1:
                    messages[i] = {**msg, "content": "\n".join(summary_lines)}
                continue

            # Condense get_page results (start with "[Page " or "[PDF Page " or "[Document Page ")
            if content.startswith("[Page ") or content.startswith("[Pages ") or content.startswith("[PDF Page ") or content.startswith("[PDF Pages ") or content.startswith("[Document Page ") or content.startswith("[Document Pages "):
                # Extract just the header line(s) — drop the full text body
                header_lines = [line for line in content.split("\n") if line.startswith("[")]
                summary = "[Previously retrieved page — summary only, full text available at synthesis]\n" + "\n".join(header_lines)
                messages[i] = {**msg, "content": summary}
                continue

            # Condense get_surrounding_context results
            if content.startswith("[Surrounding context for Excerpt "):
                header_line = content.split("\n")[0]
                summary = "[Previously retrieved context — summary only, full text available at synthesis]\n" + header_line
                messages[i] = {**msg, "content": summary}
                continue

        return messages

    @staticmethod
    def _dedup_and_reorder_sources(sources: list[SourceChunk]) -> list[SourceChunk]:
        """
        Deduplicate and reorder sources for synthesis.

        When the agent calls get_pages on overlapping page ranges (e.g. pages
        95-99 then 100-104), the same chunk may appear twice via the chunking
        overlap window. Adjacent chunks from the same document but retrieved in
        different tool calls are also interleaved with unrelated excerpts.

        This method:
          1. Deduplicates by chunk_id (keeps first occurrence).
          2. Sorts by (document_name, first page number) so Sonnet processes
             each document's content in page order — reducing attention decay
             on long source lists.

        Args:
            sources: Accumulated SourceChunk list (may contain duplicates).

        Returns:
            Deduplicated, page-ordered list. Excerpt numbering in
            format_chunks_for_prompt will be reassigned sequentially.
        """
        seen: set[str] = set()
        deduped: list[SourceChunk] = []
        for s in sources:
            if s.chunk_id not in seen:
                seen.add(s.chunk_id)
                deduped.append(s)

        # Sort by document name then first page number for coherent reading order.
        deduped.sort(key=lambda s: (s.document_name, s.page_numbers[0] if s.page_numbers else 0))
        return deduped

    def _build_condensed_synthesis_messages(
        self,
        system_prompt: str,
        original_query: str,
    ) -> list[dict]:
        """
        Build a clean [system, user] message pair for synthesis.

        Instead of forwarding the full multi-turn Haiku conversation to Sonnet,
        rebuilds the messages as:
          - System prompt (unchanged)
          - User message: all excerpts from _all_sources + the original question

        This strips Haiku's planning text, session query logs, dedup notices,
        entity lists, and section outlines — none of which Sonnet needs for
        citation-accurate synthesis.

        Before formatting, deduplicates overlapping chunks and reorders by
        document + page number so Sonnet processes content coherently.

        Args:
            system_prompt:  The full system prompt (with glossary, abbreviations).
            original_query: The user's original question text.

        Returns:
            Two-element message list: [system_message, user_message].
        """
        synthesis_sources = self._dedup_and_reorder_sources(self._all_sources)
        n_before = len(self._all_sources)
        if len(synthesis_sources) < n_before:
            logger.info(
                "Synthesis source dedup: %d → %d chunks (removed %d duplicates)",
                n_before, len(synthesis_sources), n_before - len(synthesis_sources),
            )
        # Update _all_sources so citation parsing uses the same deduped order.
        self._all_sources = synthesis_sources

        chunks_block = format_chunks_for_prompt(self._all_sources)
        instruction = get_synthesis_condensed_instruction()
        user_content = (
            f"DOCUMENT EXCERPTS:\n{chunks_block}\n\n"
            f"USER QUERY:\n{original_query}\n\n"
            f"{instruction}"
        )

        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

    @staticmethod
    def _build_nudge_message(turns_used: int, max_turns: int, final: bool = False, allow_continuation: bool = False) -> dict:
        """
        Build a system-role nudge message encouraging the agent to finish.

        Injected from nudge_turn onwards (every subsequent turn) to push the
        agent toward calling finish_research. Escalates to a stronger final
        warning on the penultimate turn (final=True).

        Args:
            turns_used: Number of tool turns completed so far.
            max_turns:  Maximum turns allowed for this tier.
            final:      If True, use the stronger final-warning nudge.

        Returns:
            A user-role message dict.
        """
        if final:
            content = get_final_nudge_prompt(turns_used, max_turns, allow_continuation=allow_continuation)
        else:
            content = get_nudge_prompt(turns_used, max_turns, allow_continuation=allow_continuation)
        return {
            "role": "user",
            "content": content,
        }

    def _check_research_completeness(
        self,
        query: str,
        agent_reasoning: str,
        trace: Any,
    ) -> tuple[bool, str]:
        """
        Quick Haiku reflection: does the agent's reasoning suggest thorough coverage?

        Called when the agent invokes finish_research on continuation-eligible tiers.
        Evaluates the agent's own summary of its research against the user's question
        to catch cases where the agent thinks it's done but has only shallow coverage
        for some items (e.g., table row summaries instead of full source text).

        Returns (is_complete, gaps_description). Fails open on any exception.
        """
        reflection_prompt = _load_prompt("reflection_check.txt")
        try:
            result = self._llm_client.chat(
                messages=[
                    {"role": "system", "content": reflection_prompt},
                    {"role": "user", "content": (
                        f"USER QUESTION:\n{query}\n\n"
                        f"ASSISTANT'S RESEARCH ASSESSMENT:\n{agent_reasoning or '(no reasoning provided)'}"
                    )},
                ],
                tools=[],
                tool_choice="none",
                model_tier="light",
                langfuse_parent=trace,
            )
            self._total_usage += result.usage
            verdict = (result.content or "").strip()
            logger.info("Reflection check verdict: %s", verdict[:200])
            if trace:
                trace.create_event(name="reflection_check", metadata={"verdict": verdict[:200]})
            if verdict.upper().startswith("COMPLETE"):
                return True, ""
            gaps = verdict.split(":", 1)[1].strip() if ":" in verdict else verdict
            return False, gaps
        except Exception:
            logger.warning("Reflection check failed (accepting finish_research)", exc_info=True)
            return True, ""

    # ── Non-streaming query ────────────────────────────────────────────────────

    def query(self, request: AgentRequest, user_id: str | None = None, account_id: str | None = None) -> AgentResponse:
        """
        Run the agentic pipeline and return a complete AgentResponse.

        Blocking — wrap in asyncio.to_thread() when calling from async handlers
        to avoid blocking the FastAPI event loop during LLM calls.

        Pipeline:
          1. Build system prompt + initial messages
          2. Loop up to max_turns: chat() → tool calls → execute → append results
          3. When Claude returns no tool_calls: parse citations, return AgentResponse
          4. If max_turns reached: log warning, force one final chat() with no tools

        Args:
            request: The incoming agent query request.

        Returns:
            AgentResponse with the answer, cited sources, and tool-call trace.
        """
        # Relevance guardrail — reject clearly off-topic queries before running
        # the full agent loop.  Returns a polite refusal as a normal response so
        # the frontend handles it identically to any other answer.
        # Skip when the user has already scoped to specific documents: the query
        # is by definition about uploaded content regardless of subject matter.
        _scoped = bool(request.document_id or request.bundle_id or request.document_ids)
        if not _scoped and not is_query_relevant(request.query):
            return AgentResponse(
                answer=OFF_TOPIC_REPLY,
                sources=[],
                tool_calls=[],
                model=self._llm_client.get_model_name("light"),
                query=request.query,
                document_id=request.document_id,
                bundle_id=request.bundle_id,
                turns_used=0,
                usage=None,
            )

        # Per-call reset — essential for server-stateless behaviour
        self._all_sources: list[SourceChunk] = []
        self._queries_run: list[str] = []
        self._sections_retrieved: set[str] = set()  # doc_ids already fetched via get_document_sections
        self._query_tool_ranges: list[tuple[str, int, int, int]] = []  # (query, start, end, n_requested)
        self._total_usage = CallUsage()
        self._call_index = 0
        self._nudge_injected = False
        self._forced_synthesis = False
        self._is_continuation = False
        self._user_query = request.query
        self._user_id = user_id
        self._account_id = account_id
        tool_call_log: list[AgentToolCall] = []

        tier = resolve_tier(request.quality_tier)
        self._tier = tier
        self._quality_tier_value = request.quality_tier.value
        program: str | None = None
        if request.bundle_id:
            bundle = self._vector_store.get_bundle(request.bundle_id)
            if bundle:
                program = bundle.program
        glossary_text = format_glossary(program)
        prog_context = format_program_context(program)
        system_prompt = build_agent_system_prompt(
            glossary_text, quality_tier=request.quality_tier, program_context=prog_context,
            program=program, suggested_followups=tier.suggested_followups,
        )
        tools = get_tool_definitions(thorough_finish=tier.allow_continuation)
        max_turns = request.max_turns if request.max_turns is not None else tier.max_turns

        # Langfuse trace for this request
        self._langfuse_trace = self._start_trace(request, tier, program, user_id=user_id, account_id=account_id)
        trace = self._langfuse_trace

        scope_context = self._build_scope_context(request)
        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        if tier.include_conversation_history and request.conversation_history:
            messages.extend(self._trim_conversation_history(request.conversation_history))
        messages.append({"role": "user", "content": scope_context + request.query})

        turns_used = 0
        _total_iterations = 0
        _max_iterations = max_turns * 3  # hard cap to prevent infinite utility-only loops
        while turns_used < max_turns and _total_iterations < _max_iterations:
            _total_iterations += 1

            # Apply history condensing for Analytical tier after the threshold turn.
            if tier.history_condensing and tier.condense_after_turn is not None:
                if turns_used >= tier.condense_after_turn:
                    self._condense_older_tool_results(messages, tier.condense_after_turn)
                    if trace:
                        trace.create_event(name="history_condensing", metadata={"turn": turns_used})

            # Inject nudge message on every turn from nudge_turn onwards,
            # escalating to a final warning on the penultimate turn.
            if tier.nudge_turn is not None and turns_used >= tier.nudge_turn:
                is_final = (turns_used == max_turns - 1)
                messages.append(self._build_nudge_message(turns_used, max_turns, final=is_final, allow_continuation=tier.allow_continuation))
                self._nudge_injected = True
                if trace:
                    trace.create_event(
                        name="nudge_injected",
                        metadata={"turn": turns_used, "final": is_final},
                    )

            logger.debug(
                "AgentService.query turn %d: sending %d messages [%s]",
                _total_iterations - 1,
                len(messages),
                " → ".join(m["role"] for m in messages),
            )
            # Create a Langfuse span for this agent turn
            turn_span = trace.start_observation(as_type="span",
                name=f"agent_turn_{turns_used}",
                metadata={"turn": turns_used, "message_count": len(messages)},
            ) if trace else None

            # Quick tier (1 turn): skip tool-result cache breakpoints — no second
            # turn to benefit from them, so the 1.25x write premium is pure overhead.
            _skip_tool_cache = tier.max_turns == 1
            result = self._llm_client.chat(
                messages=messages,
                tools=tools,
                tool_choice="auto",
                model_tier="light",
                system_only_cache=_skip_tool_cache,
                langfuse_parent=turn_span,
            )
            self._total_usage += result.usage
            logger.debug(
                "AgentService.query turn %d response: tool_calls=%r content_len=%d",
                _total_iterations - 1,
                [tc.name for tc in result.tool_calls],
                len(result.content or ""),
            )

            if not result.tool_calls:
                if turn_span:
                    turn_span.update(output={"path": "direct_answer"}).end()

                # If the agent has accumulated sources from prior tool calls,
                # Haiku answered directly instead of calling finish_research
                # (e.g. after reflection rejected it). Route through proper
                # synthesis for better quality and citation formatting.
                # Uses condensed synthesis when the tier supports it; otherwise
                # falls back to the full conversation history (Deep tier).
                if self._all_sources:
                    logger.warning(
                        "AgentService.query: Haiku direct answer on turn %d with %d sources — "
                        "rerouting through synthesis (condensed=%s)",
                        _total_iterations - 1, len(self._all_sources), tier.synthesis_condensing,
                    )
                    if trace:
                        trace.create_event(name="haiku_bypass_rerouted", metadata={
                            "turn": _total_iterations - 1,
                            "sources": len(self._all_sources),
                            "condensed": tier.synthesis_condensing,
                        })
                    if tier.synthesis_condensing:
                        synth_messages = self._build_condensed_synthesis_messages(
                            system_prompt, request.query,
                        )
                    else:
                        # Deep tier: use full conversation but append synthesis instruction
                        messages.append({"role": "user", "content": get_synthesis_condensed_instruction()})
                        synth_messages = messages
                    final_result = self._llm_client.chat(
                        messages=synth_messages,
                        tools=TOOL_DEFINITIONS,
                        tool_choice="none",
                        model_tier=tier.synthesis_model_tier,
                        system_only_cache=True,
                        langfuse_parent=trace,
                    )
                    self._total_usage += final_result.usage
                    answer = final_result.content or ""
                    answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
                    answer, suggestions = strip_suggestions_block(answer)
                    log_retrieval_ranks(
                        query_preview=request.query,
                        document_id=request.document_id,
                        bundle_id=request.bundle_id,
                        tool_call_ranges=self._query_tool_ranges,
                        all_sources=self._all_sources,
                        used_sources=used_sources,
                        quality_tier=request.quality_tier.value,
                    )
                    self._finalize_trace(used_sources, turns_used, answer)
                    return AgentResponse(
                        answer=answer,
                        sources=used_sources,
                        tool_calls=tool_call_log,
                        model=self._llm_client.get_model_name(tier.synthesis_model_tier),
                        query=request.query,
                        document_id=request.document_id,
                        bundle_id=request.bundle_id,
                        turns_used=turns_used,
                        usage=self._build_usage_info(),
                        suggested_followups=suggestions or None,
                    )

                answer = result.content or ""
                answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
                log_retrieval_ranks(
                    query_preview=request.query,
                    document_id=request.document_id,
                    bundle_id=request.bundle_id,
                    tool_call_ranges=self._query_tool_ranges,
                    all_sources=self._all_sources,
                    used_sources=used_sources,
                    quality_tier=request.quality_tier.value,
                )
                logger.info(
                    "AgentService.query: no tool calls on turn %d — direct answer, %d/%d sources cited",
                    _total_iterations - 1, len(used_sources), len(self._all_sources),
                )
                self._finalize_trace(used_sources, turns_used, answer)
                return AgentResponse(
                    answer=answer,
                    sources=used_sources,
                    tool_calls=tool_call_log,
                    model=self._llm_client.get_model_name("light"),
                    query=request.query,
                    document_id=request.document_id,
                    bundle_id=request.bundle_id,
                    turns_used=turns_used,
                    usage=self._build_usage_info(),
                )

            # finish_research signals Claude is done gathering evidence and ready
            # to synthesise. Append the call + acknowledgment to the message history,
            # then do one final chat() without tools to produce the answer.
            if any(tc.name == "finish_research" for tc in result.tool_calls):
                if turn_span:
                    turn_span.update(output={"path": "finish_research"}).end()
                finish_tc = next(tc for tc in result.tool_calls if tc.name == "finish_research")
                messages.append({
                    "role": "assistant",
                    "content": result.content,
                    "tool_calls": [{
                        "id": finish_tc.id,
                        "type": "function",
                        "function": {"name": "finish_research", "arguments": "{}"},
                    }],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": finish_tc.id,
                    "content": "Research complete. Compose your final cited answer now.",
                })
                logger.info(
                    "AgentService.query: finish_research called after %d turns — synthesising (tier=%s)",
                    turns_used, request.quality_tier.value,
                )
                # Build synthesis messages: condensed or full conversation.
                if tier.synthesis_condensing:
                    synth_messages = self._build_condensed_synthesis_messages(
                        system_prompt, request.query,
                    )
                    if trace:
                        trace.create_event(name="synthesis_condensing", metadata={"all_sources_count": len(self._all_sources)})
                else:
                    synth_messages = messages

                # Langfuse span for synthesis
                synth_span = trace.start_observation(as_type="span",name="synthesis", metadata={"condensed": tier.synthesis_condensing}) if trace else None
                final_result = self._llm_client.chat(
                    messages=synth_messages,
                    tools=TOOL_DEFINITIONS,
                    tool_choice="none",
                    model_tier=tier.synthesis_model_tier,
                    system_only_cache=True,
                    langfuse_parent=synth_span,
                )
                if synth_span:
                    synth_span.end()
                self._total_usage += final_result.usage
                answer = final_result.content or ""
                answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
                answer, suggestions = strip_suggestions_block(answer)
                log_retrieval_ranks(
                    query_preview=request.query,
                    document_id=request.document_id,
                    bundle_id=request.bundle_id,
                    tool_call_ranges=self._query_tool_ranges,
                    all_sources=self._all_sources,
                    used_sources=used_sources,
                    quality_tier=request.quality_tier.value,
                )
                logger.info(
                    "AgentService.query: %d/%d sources cited, %d suggestions",
                    len(used_sources), len(self._all_sources), len(suggestions),
                )
                self._finalize_trace(used_sources, turns_used, answer)
                return AgentResponse(
                    answer=answer,
                    sources=used_sources,
                    tool_calls=tool_call_log,
                    model=self._llm_client.get_model_name(tier.synthesis_model_tier),
                    query=request.query,
                    document_id=request.document_id,
                    bundle_id=request.bundle_id,
                    turns_used=turns_used,
                    usage=self._build_usage_info(),
                    suggested_followups=suggestions or None,
                )

            # Process tool calls and advance the conversation
            raw_tc, tool_results = self._process_tool_calls(
                result, tool_call_log, request,
                langfuse_parent=turn_span, program=program,
            )
            self._append_tool_turn(messages, result, raw_tc, tool_results)
            if turn_span:
                turn_span.update(output={
                    "tools_called": [tc.name for tc in result.tool_calls],
                    "total_sources": len(self._all_sources),
                }).end()
            # Utility-only turns don't count against max_turns — these are
            # metadata lookups or arithmetic, not research steps.
            _UTILITY_TOOLS = {"calculate", "get_document_sections", "list_entities", "list_documents"}
            tool_names = {tc.name for tc in result.tool_calls}
            if not tool_names.issubset(_UTILITY_TOOLS):
                turns_used += 1

        # max_turns exhausted — force synthesis.
        logger.warning(
            "AgentService.query: max_turns=%d reached — forcing synthesis",
            max_turns,
        )
        self._forced_synthesis = True
        if trace:
            trace.create_event(name="forced_synthesis", metadata={"turns_used": turns_used, "max_turns": max_turns})

        # Quick tier: skip the finish_research LLM call entirely — it costs ~11K
        # input tokens just to get the model to emit finish_research(). Go straight
        # to condensed synthesis instead.
        if tier.max_turns == 1:
            logger.info("AgentService.query: Quick tier — skipping finish_research call, direct synthesis")
            synth_messages = self._build_condensed_synthesis_messages(
                system_prompt, request.query,
            )
        else:
            messages.append({
                "role": "user",
                "content": "You have used all your research turns. Call finish_research now.",
            })
            fr_result = self._llm_client.chat(
                messages=messages,
                tools=TOOL_DEFINITIONS,
                tool_choice={"type": "function", "function": {"name": "finish_research"}},
                model_tier="light",
                langfuse_parent=trace,
            )
            self._total_usage += fr_result.usage

            if any(tc.name == "finish_research" for tc in fr_result.tool_calls):
                finish_tc = next(tc for tc in fr_result.tool_calls if tc.name == "finish_research")
                messages.append({
                    "role": "assistant",
                    "content": fr_result.content,
                    "tool_calls": [{
                        "id": finish_tc.id,
                        "type": "function",
                        "function": {"name": "finish_research", "arguments": "{}"},
                    }],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": finish_tc.id,
                    "content": "Research complete. Compose your final cited answer now.",
                })
            else:
                logger.error("AgentService.query: finish_research not called after forced turn — falling back")
                messages.append({"role": "user", "content": get_synthesis_condensed_instruction()})

            if tier.synthesis_condensing:
                synth_messages = self._build_condensed_synthesis_messages(
                    system_prompt, request.query,
                )
                if trace:
                    trace.create_event(name="synthesis_condensing", metadata={"all_sources_count": len(self._all_sources)})
            else:
                synth_messages = messages

        synth_span = trace.start_observation(as_type="span",name="forced_synthesis") if trace else None
        final_result = self._llm_client.chat(
            messages=synth_messages,
            tools=TOOL_DEFINITIONS,
            tool_choice="none",
            model_tier=tier.synthesis_model_tier,
            system_only_cache=True,
            langfuse_parent=synth_span,
        )
        if synth_span:
            synth_span.end()
        self._total_usage += final_result.usage
        answer = final_result.content or ""
        answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
        answer, suggestions = strip_suggestions_block(answer)

        log_retrieval_ranks(
            query_preview=request.query,
            document_id=request.document_id,
            bundle_id=request.bundle_id,
            tool_call_ranges=self._query_tool_ranges,
            all_sources=self._all_sources,
            used_sources=used_sources,
            quality_tier=request.quality_tier.value,
        )
        logger.info(
            "AgentService.query: forced synthesis after max turns — %d/%d sources cited, %d suggestions",
            len(used_sources), len(self._all_sources), len(suggestions),
        )
        self._finalize_trace(used_sources, turns_used, answer)
        return AgentResponse(
            answer=answer,
            sources=used_sources,
            tool_calls=tool_call_log,
            model=self._llm_client.get_model_name(tier.synthesis_model_tier),
            query=request.query,
            document_id=request.document_id,
            bundle_id=request.bundle_id,
            turns_used=turns_used,
            usage=self._build_usage_info(),
            suggested_followups=suggestions or None,
        )

    # ── Streaming query ────────────────────────────────────────────────────────

    def stream_query(self, request: AgentRequest, user_id: str | None = None, account_id: str | None = None) -> Iterator[str]:
        """
        Run the agentic pipeline and stream SSE events as they happen.

        SSE event sequence:
            data: {"type": "tool_call",   "tool_name": "...", "tool_input": {...}}
            data: {"type": "tool_result", "tool_name": "...", "excerpt_count": N, "result_summary": "..."}
            ... (one pair per tool call across all turns)
            data: {"type": "synthesizing"}                       ← emitted before each LLM call after turn 0
            data: {"type": "warning", "message": "..."}          ← only if max_turns hit
            data: {"type": "sources",        "sources": [...]}   ← all accumulated sources
            data: {"type": "token",          "content": "..."}   ← streamed word-by-word via stream_chat()
            data: {"type": "sources_filter", "sources": [...]}   ← only cited sources
            data: {"type": "done"}

        Args:
            request: The incoming agent query request.

        Yields:
            SSE-formatted strings ready to send to the browser.
        """
        # Relevance guardrail — emit the refusal as a normal token+done stream
        # so the frontend renders it identically to any other answer.
        # Skip when the user has already scoped to specific documents: the query
        # is by definition about uploaded content regardless of subject matter.
        _scoped = bool(request.document_id or request.bundle_id or request.document_ids)
        if not _scoped and not is_query_relevant(request.query):
            yield f"data: {json.dumps({'type': 'token', 'content': OFF_TOPIC_REPLY})}\n\n"
            yield 'data: {"type": "done"}\n\n'
            return

        # Per-call reset
        self._all_sources: list[SourceChunk] = []
        self._queries_run: list[str] = []
        self._sections_retrieved: set[str] = set()
        self._query_tool_ranges: list[tuple[str, int, int, int]] = []  # (query, start, end, n_requested)
        self._total_usage = CallUsage()
        self._call_index = 0
        self._nudge_injected = False
        self._forced_synthesis = False
        self._is_continuation = False
        self._prior_turns = 0  # Cumulative turns from prior continuation rounds
        self._reflection_rejected = False  # True after reflection rejects finish_research once
        self._user_query = request.query
        self._user_id = user_id
        self._account_id = account_id
        tool_call_log: list[AgentToolCall] = []

        tier = resolve_tier(request.quality_tier)
        self._tier = tier
        self._quality_tier_value = request.quality_tier.value
        program: str | None = None
        if request.bundle_id:
            bundle = self._vector_store.get_bundle(request.bundle_id)
            if bundle:
                program = bundle.program
        glossary_text = format_glossary(program)
        prog_context = format_program_context(program)
        system_prompt = build_agent_system_prompt(
            glossary_text, quality_tier=request.quality_tier, program_context=prog_context,
            program=program, suggested_followups=tier.suggested_followups,
        )
        tools = get_tool_definitions(thorough_finish=tier.allow_continuation)
        max_turns = request.max_turns if request.max_turns is not None else tier.max_turns

        # ── Continuation: restore prior research state ──────────────────────
        _full_state_continuation = False
        if request.continuation_context and tier.allow_continuation:
            ctx = request.continuation_context
            self._is_continuation = True

            if ctx.agent_messages and ctx.all_sources_json:
                # Full-state continuation: restore exact conversation and sources.
                _full_state_continuation = True
                self._all_sources = [SourceChunk(**s) for s in ctx.all_sources_json]
                self._queries_run.extend(ctx.queries_run)
                logger.info(
                    "AgentService.stream_query: full-state continuation — "
                    "restoring %d messages, %d sources, %d prior turns",
                    len(ctx.agent_messages), len(ctx.all_sources_json), ctx.turns_used_prior,
                )
                self._prior_turns = ctx.turns_used_prior
            else:
                # Synthesize-only path uses prior_source_chunk_ids to re-fetch.
                if ctx.prior_source_chunk_ids:
                    prior_chunks = self._vector_store.get_chunks_by_ids(ctx.prior_source_chunk_ids)
                    for chunk in prior_chunks:
                        self._all_sources.append(_doc_chunk_to_source(chunk))
                self._queries_run.extend(ctx.queries_run)

        # Langfuse trace for this streaming request
        self._langfuse_trace = self._start_trace(request, tier, program, user_id=user_id, account_id=account_id)
        trace = self._langfuse_trace

        # ── Synthesize-only path: skip research, go straight to synthesis ────
        # Triggered when the user clicks "Synthesize Now" after a max_turns_reached
        # event. Sources are already restored from continuation_context above.
        if request.synthesize_only and request.continuation_context:
            self._forced_synthesis = True
            logger.info(
                "AgentService.stream_query: synthesize_only — %d sources, skipping research loop",
                len(self._all_sources),
            )
            if trace:
                trace.create_event(name="synthesize_only", metadata={"sources": len(self._all_sources)})
            yield f"data: {json.dumps({'type': 'synthesizing'})}\n\n"
            synth_messages = self._build_condensed_synthesis_messages(system_prompt, request.query)
            yield from self._sse_stream_final_answer(synth_messages, request, tier)
            return

        # ── Safety cap: check cumulative turns across all continuation rounds ─
        if request.continuation_context and request.continuation_context.turns_used_prior >= settings.agent_max_continuation_turns:
            logger.warning(
                "AgentService.stream_query: cumulative turns %d >= safety cap %d — forcing synthesis",
                request.continuation_context.turns_used_prior, settings.agent_max_continuation_turns,
            )
            self._forced_synthesis = True
            warning_msg = (
                "Maximum total research steps reached — the answer below uses all evidence gathered so far."
            )
            yield f"data: {json.dumps({'type': 'warning', 'message': warning_msg})}\n\n"
            yield f"data: {json.dumps({'type': 'synthesizing'})}\n\n"
            synth_messages = self._build_condensed_synthesis_messages(system_prompt, request.query)
            yield from self._sse_stream_final_answer(synth_messages, request, tier)
            return

        # ── Build messages: either restore from full state or construct fresh ──
        if _full_state_continuation:
            messages: list[dict] = request.continuation_context.agent_messages
        else:
            scope_context = self._build_scope_context(request)
            messages: list[dict] = [{"role": "system", "content": system_prompt}]
            if tier.include_conversation_history and request.conversation_history:
                messages.extend(self._trim_conversation_history(request.conversation_history))
            messages.append({"role": "user", "content": scope_context + request.query})

        turns_used = 0
        _total_iterations = 0
        _max_iterations = max_turns * 3  # hard cap to prevent infinite utility-only loops
        try:
            while turns_used < max_turns and _total_iterations < _max_iterations:
                _total_iterations += 1

                # Apply history condensing after the threshold turn.
                if tier.history_condensing and tier.condense_after_turn is not None:
                    if turns_used >= tier.condense_after_turn:
                        self._condense_older_tool_results(messages, tier.condense_after_turn)
                        if trace:
                            trace.create_event(name="history_condensing", metadata={"turn": turns_used})

                # Inject nudge message on every turn from nudge_turn onwards,
                # escalating to a final warning on the penultimate turn.
                if tier.nudge_turn is not None and turns_used >= tier.nudge_turn:
                    is_final = (turns_used == max_turns - 1)
                    messages.append(self._build_nudge_message(turns_used, max_turns, final=is_final, allow_continuation=tier.allow_continuation))
                    self._nudge_injected = True
                    if trace:
                        trace.create_event(name="nudge_injected", metadata={"turn": turns_used, "final": is_final})

                logger.debug(
                    "AgentService.stream_query turn %d: sending %d messages [%s]",
                    _total_iterations - 1,
                    len(messages),
                    " → ".join(m["role"] for m in messages),
                )
                if turns_used > 0:
                    yield f"data: {json.dumps({'type': 'synthesizing'})}\n\n"

                turn_span = trace.start_observation(as_type="span",
                    name=f"agent_turn_{turns_used}",
                    metadata={"turn": turns_used, "message_count": len(messages)},
                ) if trace else None

                _skip_tool_cache = tier.max_turns == 1
                result = self._llm_client.chat(
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    model_tier="light",
                    system_only_cache=_skip_tool_cache,
                    langfuse_parent=turn_span,
                )
                self._total_usage += result.usage
                logger.debug(
                    "AgentService.stream_query turn %d response: tool_calls=%r content_len=%d",
                    _total_iterations - 1,
                    [tc.name for tc in result.tool_calls],
                    len(result.content or ""),
                )

                if not result.tool_calls:
                    if turn_span:
                        turn_span.update(output={"path": "direct_answer"}).end()

                    # If the agent has accumulated sources, Haiku answered directly
                    # instead of calling finish_research (e.g. after reflection
                    # rejected it). Route through proper synthesis for better quality.
                    if self._all_sources:
                        logger.warning(
                            "AgentService.stream_query: Haiku direct answer on turn %d with %d sources — "
                            "rerouting through synthesis (condensed=%s)",
                            _total_iterations - 1, len(self._all_sources), tier.synthesis_condensing,
                        )
                        if trace:
                            trace.create_event(name="haiku_bypass_rerouted", metadata={
                                "turn": _total_iterations - 1,
                                "sources": len(self._all_sources),
                                "condensed": tier.synthesis_condensing,
                            })
                        if tier.synthesis_condensing:
                            synth_messages = self._build_condensed_synthesis_messages(
                                system_prompt, request.query,
                            )
                        else:
                            # Deep tier: use full conversation but append synthesis instruction
                            messages.append({"role": "user", "content": get_synthesis_condensed_instruction()})
                            synth_messages = messages
                        yield f"data: {json.dumps({'type': 'synthesizing'})}\n\n"
                        yield from self._sse_stream_final_answer(synth_messages, request, tier)
                        return

                    logger.info(
                        "AgentService.stream_query: no tool calls on turn %d — direct answer",
                        _total_iterations - 1,
                    )
                    yield from self._sse_final_answer(result.content or "", request)
                    return

                # finish_research signals Claude is done gathering evidence.
                if any(tc.name == "finish_research" for tc in result.tool_calls):
                    if turn_span:
                        turn_span.update(output={"path": "finish_research"}).end()

                    # On continuation tiers, if the agent calls finish_research
                    # on the last turn, treat it as max_turns_reached so the user
                    # gets the "Continue Researching" option. The agent may be
                    # stopping because it ran out of turns, not because it's done.
                    if tier.allow_continuation and turns_used >= max_turns - 1:
                        logger.info(
                            "AgentService.stream_query: finish_research on last turn (%d/%d) — "
                            "treating as max_turns_reached for continuation (tier=%s)",
                            turns_used, max_turns, request.quality_tier.value,
                        )
                        break  # fall through to max_turns_reached handling below

                    # Reflection check: on continuation tiers, verify the agent's
                    # research is actually complete before accepting finish_research.
                    # Only reject once per round to prevent infinite loops.
                    if tier.allow_continuation and not self._reflection_rejected:
                        agent_reasoning = result.content or ""
                        is_complete, gaps = self._check_research_completeness(
                            request.query, agent_reasoning, trace,
                        )
                        if not is_complete:
                            self._reflection_rejected = True
                            finish_tc = next(tc for tc in result.tool_calls if tc.name == "finish_research")
                            messages.append({
                                "role": "assistant",
                                "content": result.content,
                                "tool_calls": [{
                                    "id": finish_tc.id,
                                    "type": "function",
                                    "function": {"name": "finish_research", "arguments": "{}"},
                                }],
                            })
                            messages.append({
                                "role": "tool",
                                "tool_call_id": finish_tc.id,
                                "content": f"Research is not yet complete. {gaps} Retrieve the missing detail before finishing.",
                            })
                            logger.info(
                                "AgentService.stream_query: reflection rejected finish_research — %s",
                                gaps,
                            )
                            yield f'data: {json.dumps({"type": "tool_result", "tool_name": "finish_research", "excerpt_count": 0, "result_summary": "Checking completeness..."})}\n\n'
                            continue  # back to the while loop for more research

                    finish_tc = next(tc for tc in result.tool_calls if tc.name == "finish_research")
                    messages.append({
                        "role": "assistant",
                        "content": result.content,
                        "tool_calls": [{
                            "id": finish_tc.id,
                            "type": "function",
                            "function": {"name": "finish_research", "arguments": "{}"},
                        }],
                    })
                    messages.append({
                        "role": "tool",
                        "tool_call_id": finish_tc.id,
                        "content": "Research complete. Compose your final cited answer now.",
                    })
                    logger.info(
                        "AgentService.stream_query: finish_research after %d turns — streaming synthesis (tier=%s)",
                        turns_used, request.quality_tier.value,
                    )
                    if tier.synthesis_condensing:
                        synth_messages = self._build_condensed_synthesis_messages(
                            system_prompt, request.query,
                        )
                    else:
                        synth_messages = messages
                    yield from self._sse_stream_final_answer(synth_messages, request, tier)
                    return

                # Execute all tool calls and emit SSE events for each.
                assistant_tool_calls_raw = []
                tool_results_for_messages = []

                for tc in result.tool_calls:
                    # Emit tool_call event so the UI can show "Thinking…" progress
                    yield (
                        f"data: {json.dumps({'type': 'tool_call', 'tool_name': tc.name, 'tool_input': tc.arguments})}\n\n"
                    )

                    # Langfuse span for this tool call
                    tool_span = turn_span.start_observation(as_type="span",name=f"tool_{tc.name}", input=tc.arguments) if turn_span else None

                    tool_result_str, excerpt_count = self._execute_tool(
                        tc.name, tc.arguments, request.document_id, request.bundle_id,
                        request.document_ids,
                        langfuse_parent=tool_span,
                        request=request,
                        program=program,
                    )
                    result_summary = build_result_summary(tc.name, tool_result_str, excerpt_count)

                    if tool_span:
                        tool_output: dict = {"excerpt_count": excerpt_count, "result_summary": result_summary}
                        # For non-retrieval tools, include the actual result text
                        # so the dashboard can display it.  query_documents results
                        # are large (full chunk text) and already shown in the
                        # retrieval pipeline table, so we skip them here.
                        if tc.name != "query_documents":
                            tool_output["result"] = tool_result_str[:2000] if tool_result_str else None
                        tool_span.update(output=tool_output).end()

                    # Emit tool_result event
                    yield (
                        f"data: {json.dumps({'type': 'tool_result', 'tool_name': tc.name, 'excerpt_count': excerpt_count, 'result_summary': result_summary})}\n\n"
                    )

                    tool_call_log.append(AgentToolCall(
                        tool_name=tc.name,
                        tool_input=tc.arguments,
                        result_summary=result_summary,
                    ))
                    assistant_tool_calls_raw.append({
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    })
                    tool_results_for_messages.append({"tool_call_id": tc.id, "content": tool_result_str})

                self._append_tool_turn(messages, result, assistant_tool_calls_raw, tool_results_for_messages)
                if turn_span:
                    turn_span.update(output={
                        "tools_called": [tc.name for tc in result.tool_calls],
                        "total_sources": len(self._all_sources),
                    }).end()
                # Utility-only turns (e.g. calculate) don't count against max_turns.
                tool_names = {tc.name for tc in result.tool_calls}
                if not tool_names.issubset({"calculate"}):
                    turns_used += 1

        except litellm.ContextWindowExceededError:
            logger.warning(
                "AgentService.stream_query: context window exceeded after %d turns",
                turns_used,
            )
            yield f"data: {json.dumps({'type': 'error', 'message': 'The conversation history has grown too long for this query. Please start a new conversation (click Clear Chat) and ask your question again.'})}\n\n"
            yield 'data: {"type": "done"}\n\n'
            return

        except Exception as exc:
            logger.error(
                "AgentService.stream_query: unexpected error after %d turns — %s",
                turns_used, exc, exc_info=True,
            )
            yield f"data: {json.dumps({'type': 'error', 'message': 'An unexpected error occurred. Please try again.'})}\n\n"
            yield 'data: {"type": "done"}\n\n'
            return

        # max_turns exhausted.
        self._forced_synthesis = True
        logger.warning(
            "AgentService.stream_query: max_turns=%d reached",
            max_turns,
        )
        if trace:
            trace.create_event(name="forced_synthesis", metadata={"turns_used": turns_used, "max_turns": max_turns})

        # ── Continuation-eligible tiers: pause and let the user choose ────────
        # Emit max_turns_reached with full agent state. The user can then either
        # click "Synthesize Now" (synthesize_only request) or "Continue Researching"
        # (full-state continuation that resumes the loop exactly where it left off).
        if tier.allow_continuation:
            cumulative_turns = turns_used
            if request.continuation_context:
                cumulative_turns += request.continuation_context.turns_used_prior

            # Safety cap: if cumulative turns hit the global limit, auto-synthesize
            # instead of offering continuation.
            if cumulative_turns >= settings.agent_max_continuation_turns:
                logger.warning(
                    "AgentService.stream_query: cumulative turns %d >= safety cap %d — auto-synthesizing",
                    cumulative_turns, settings.agent_max_continuation_turns,
                )
                warning_msg = (
                    "Maximum total research steps reached — the answer below uses all evidence gathered so far."
                )
                yield f"data: {json.dumps({'type': 'warning', 'message': warning_msg})}\n\n"
                # Fall through to non-continuation auto-synthesis below
            else:
                max_turns_event = {
                    "type": "max_turns_reached",
                    "prior_source_chunk_ids": [s.chunk_id for s in self._all_sources],
                    "queries_run": [q for q, *_ in self._query_tool_ranges],
                    "turns_used": cumulative_turns,
                    "agent_messages": messages,
                    "all_sources_json": [s.model_dump() for s in self._all_sources],
                    "trace_id": self._trace_id,
                }
                # Emit usage before done so cost is tracked for the research phase
                u = self._total_usage
                usage_event: dict = {
                    "type": "usage",
                    "cost_usd": u.cost_usd,
                    "prompt_tokens": u.prompt_tokens,
                    "completion_tokens": u.completion_tokens,
                    "cache_read_tokens": u.cache_read_tokens,
                    "cache_write_1h_tokens": u.cache_write_1h_tokens,
                    "cache_write_5m_tokens": u.cache_write_5m_tokens,
                    "model": self._llm_client.get_model_name(tier.synthesis_model_tier),
                }
                trace_id = trace.id if trace and hasattr(trace, "id") else None
                if trace_id:
                    usage_event["trace_id"] = trace_id

                yield f"data: {json.dumps(max_turns_event)}\n\n"
                yield f"data: {json.dumps(usage_event)}\n\n"

                # Record analytics trace for the research phase
                self._finalize_trace([], turns_used, "")
                try:
                    log_retrieval_ranks(
                        query_preview=request.query,
                        document_id=request.document_id,
                        bundle_id=request.bundle_id,
                        tool_call_ranges=self._query_tool_ranges,
                        all_sources=self._all_sources,
                        used_sources=[],
                        quality_tier=request.quality_tier.value,
                    )
                except Exception as exc:
                    logger.error("retrieval_rank logging failed: %s", exc, exc_info=True)

                logger.info(
                    "AgentService.stream_query: max_turns_reached emitted — %d sources, %d queries, awaiting user choice",
                    len(self._all_sources), len(self._query_tool_ranges),
                )
                yield 'data: {"type": "done"}\n\n'
                return

        # ── Non-continuation tiers: auto-synthesize ───────────────────────────
        # Quick tier always exhausts max_turns (1 turn by design) — no warning needed.
        if request.quality_tier != QualityTier.QUICK:
            warning_msg = (
                "Agent reached the maximum number of reasoning steps — the answer below may be "
                "incomplete. Consider switching to Deep mode for exhaustive research."
            )
            yield f"data: {json.dumps({'type': 'warning', 'message': warning_msg})}\n\n"

        yield f"data: {json.dumps({'type': 'synthesizing'})}\n\n"

        # Quick tier: skip the finish_research LLM call entirely — it costs ~11K
        # input tokens just to get the model to emit finish_research(). Go straight
        # to condensed synthesis instead.
        if tier.max_turns == 1:
            logger.info("AgentService.stream_query: Quick tier — skipping finish_research call, direct synthesis")
            synth_messages = self._build_condensed_synthesis_messages(
                system_prompt, request.query,
            )
            yield from self._sse_stream_final_answer(synth_messages, request, tier)
            return

        messages.append({
            "role": "user",
            "content": "You have used all your research turns. Call finish_research now.",
        })
        fr_result = self._llm_client.chat(
            messages=messages,
            tools=TOOL_DEFINITIONS,
            tool_choice={"type": "function", "function": {"name": "finish_research"}},
            model_tier="light",
            system_only_cache=False,
            langfuse_parent=trace,
        )
        self._total_usage += fr_result.usage

        if any(tc.name == "finish_research" for tc in fr_result.tool_calls):
            finish_tc = next(tc for tc in fr_result.tool_calls if tc.name == "finish_research")
            messages.append({
                "role": "assistant",
                "content": fr_result.content,
                "tool_calls": [{
                    "id": finish_tc.id,
                    "type": "function",
                    "function": {"name": "finish_research", "arguments": "{}"},
                }],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": finish_tc.id,
                "content": "Research complete. Compose your final cited answer now.",
            })
        else:
            logger.error("AgentService.stream_query: finish_research not called after forced turn — falling back")
            messages.append({"role": "user", "content": get_synthesis_condensed_instruction()})

        if tier.synthesis_condensing:
            synth_messages = self._build_condensed_synthesis_messages(
                system_prompt, request.query,
            )
            if trace:
                trace.create_event(name="synthesis_condensing", metadata={"all_sources_count": len(self._all_sources)})
        else:
            synth_messages = messages
        yield from self._sse_stream_final_answer(synth_messages, request, tier)

    def _sse_stream_final_answer(
        self,
        messages: list[dict],
        request: "AgentRequest",
        tier: TierConfig | None = None,
    ) -> Iterator[str]:
        """
        Stream the final synthesis via stream_chat() and yield SSE events.

        The normal termination path: called after finish_research is detected.
        Emits: sources → token events (streamed word-by-word) → sources_filter → done.

        Always emits done — even on error — so the frontend never hangs in
        isStreaming=true. If stream_chat raises mid-iteration, an error event is
        emitted before done so the UI can surface the failure.

        Args:
            messages: Conversation history or condensed synthesis messages.
            request:  Original AgentRequest — used for retrieval rank logging scope.
            tier:     TierConfig for model tier selection. Defaults to Deep if None
                      (backwards compatibility with _sse_final_answer path).

        Yields:
            SSE-formatted event strings.
        """
        synthesis_model_tier = tier.synthesis_model_tier if tier else "heavy"
        logger.info("AgentService._sse_stream_final_answer: starting synthesis stream (model_tier=%s)", synthesis_model_tier)

        trace = self._langfuse_trace
        synth_span = trace.start_observation(as_type="span",name="synthesis_stream", metadata={"model_tier": synthesis_model_tier}) if trace else None

        # All accumulated sources first — UI can render the source panel immediately
        sources_data = [s.model_dump(mode="json") for s in self._all_sources]
        yield f"data: {json.dumps({'type': 'sources', 'sources': sources_data})}\n\n"

        answer_parts: list[str] = []
        try:
            for token in self._llm_client.stream_chat(
                messages=messages,
                model_tier=synthesis_model_tier,
                tools=TOOL_DEFINITIONS,
                tool_choice="none",
                langfuse_parent=synth_span,
            ):
                answer_parts.append(token)
                yield f"data: {json.dumps({'type': 'token', 'content': token})}\n\n"
            logger.info(
                "AgentService._sse_stream_final_answer: stream_chat complete — %d chars",
                sum(len(p) for p in answer_parts),
            )
        except Exception as exc:
            logger.error(
                "AgentService._sse_stream_final_answer: stream_chat failed — %s",
                exc,
                exc_info=True,
            )
            yield f"data: {json.dumps({'type': 'error', 'message': 'Synthesis stream failed — please try again.'})}\n\n"
            yield 'data: {"type": "done"}\n\n'
            return

        # Capture synthesis stream usage (set at end of stream_chat generator)
        self._total_usage += self._llm_client.last_call_usage

        answer = "".join(answer_parts)

        # Filter to only the excerpts Claude actually cited
        answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
        answer, suggestions = strip_suggestions_block(answer)
        logger.info(
            "DIAG retrieval_rank pre-call: tool_call_ranges=%d all_sources=%d used_sources=%d enabled=%s sink=%s",
            len(self._query_tool_ranges),
            len(self._all_sources),
            len(used_sources),
            settings.retrieval_rank_log_enabled,
            settings.retrieval_rank_log_sink,
        )
        try:
            log_retrieval_ranks(
                query_preview=request.query,
                document_id=request.document_id,
                bundle_id=request.bundle_id,
                tool_call_ranges=self._query_tool_ranges,
                all_sources=self._all_sources,
                used_sources=used_sources,
                quality_tier=request.quality_tier.value,
            )
            logger.info("DIAG retrieval_rank post-call: complete")
        except Exception as exc:
            logger.error("DIAG retrieval_rank CRASHED: %s", exc, exc_info=True)
        if synth_span:
            synth_span.update(output={"answer_length": len(answer), "cited_sources": len(used_sources)}).end()

        # Finalize Langfuse trace with citation scores
        # Include prior continuation turns for accurate cumulative count in dashboard.
        self._finalize_trace(used_sources, len(self._query_tool_ranges) + self._prior_turns, answer)

        used_data = [s.model_dump(mode="json") for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        if suggestions:
            yield f"data: {json.dumps({'type': 'suggestions', 'items': suggestions})}\n\n"

        u = self._total_usage
        trace_id = trace.id if trace and hasattr(trace, "id") else None
        usage_event: dict = {'type': 'usage', 'cost_usd': u.cost_usd, 'prompt_tokens': u.prompt_tokens, 'completion_tokens': u.completion_tokens, 'cache_read_tokens': u.cache_read_tokens, 'cache_write_1h_tokens': u.cache_write_1h_tokens, 'cache_write_5m_tokens': u.cache_write_5m_tokens, 'model': self._llm_client.get_model_name(synthesis_model_tier)}
        if trace_id:
            usage_event['trace_id'] = trace_id
        yield f"data: {json.dumps(usage_event)}\n\n"

        logger.info("AgentService._sse_stream_final_answer: done event sent")
        yield 'data: {"type": "done"}\n\n'

    def _sse_final_answer(self, answer: str, request: "AgentRequest") -> Iterator[str]:
        """
        Yield SSE events for the final-answer phase.

        Fallback path: used when Claude returns no tool calls at all (i.e. skips
        finish_research and writes the answer directly). The full answer is emitted
        as a single token event since we already have the complete text.

        Normal path is _sse_stream_final_answer() (called after finish_research).

        Args:
            answer:  The complete final answer text from the LLM.
            request: Original AgentRequest — used for retrieval rank logging scope.

        Yields:
            SSE-formatted event strings.
        """
        # All accumulated sources first — UI can render the source panel
        sources_data = [s.model_dump(mode="json") for s in self._all_sources]
        yield f"data: {json.dumps({'type': 'sources', 'sources': sources_data})}\n\n"

        # Emit the full answer as a single token event
        if answer:
            yield f"data: {json.dumps({'type': 'token', 'content': answer})}\n\n"

        # Filter to only the excerpts Claude actually cited
        answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
        answer, suggestions = strip_suggestions_block(answer)
        logger.info(
            "DIAG _sse_final_answer retrieval_rank pre-call: tool_call_ranges=%d all_sources=%d used_sources=%d",
            len(self._query_tool_ranges),
            len(self._all_sources),
            len(used_sources),
        )
        log_retrieval_ranks(
            query_preview=request.query,
            document_id=request.document_id,
            bundle_id=request.bundle_id,
            tool_call_ranges=self._query_tool_ranges,
            all_sources=self._all_sources,
            used_sources=used_sources,
            quality_tier=request.quality_tier.value,
        )
        logger.info("DIAG _sse_final_answer retrieval_rank post-call: complete")

        # Finalize Langfuse trace
        self._finalize_trace(used_sources, len(self._query_tool_ranges), answer)

        used_data = [s.model_dump(mode="json") for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        if suggestions:
            yield f"data: {json.dumps({'type': 'suggestions', 'items': suggestions})}\n\n"

        u = self._total_usage
        trace = self._langfuse_trace
        trace_id = trace.id if trace and hasattr(trace, "id") else None
        usage_event: dict = {'type': 'usage', 'cost_usd': u.cost_usd, 'prompt_tokens': u.prompt_tokens, 'completion_tokens': u.completion_tokens, 'cache_read_tokens': u.cache_read_tokens, 'cache_write_1h_tokens': u.cache_write_1h_tokens, 'cache_write_5m_tokens': u.cache_write_5m_tokens, 'model': self._llm_client.get_model_name('light')}
        if trace_id:
            usage_event['trace_id'] = trace_id
        yield f"data: {json.dumps(usage_event)}\n\n"

        yield 'data: {"type": "done"}\n\n'
