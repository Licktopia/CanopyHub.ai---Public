"""
Agentic query service for multi-step document analysis.

Unlike the single-shot QueryService, AgentService runs a tool-calling loop
where Claude decides which documents to search, in what order, and how many
times — then synthesises a final cited answer.

Four tools are available to Claude:
  - query_documents:        Run hybrid search and return globally-numbered excerpts
  - get_document_sections:  Return the section outline for a specific document
  - list_entities:          Return named entities from the pre-built entity index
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
from collections.abc import Iterator
from typing import TYPE_CHECKING

import litellm

from shared.config import settings
from shared.models.schemas import (
    AgentRequest,
    AgentResponse,
    AgentToolCall,
    SourceChunk,
    UsageInfo,
)
from query.llm import CallUsage
from query.domain_context import format_glossary
from query.prompts import build_agent_system_prompt
from query.query_service import _parse_cited_excerpts
from query.tools.definitions import TOOL_DEFINITIONS
from query.eval.retrieval_rank_log import log_retrieval_ranks
from query.tools.implementations import (
    build_result_summary,
    tool_get_document_sections,
    tool_get_page,
    tool_get_surrounding_context,
    tool_list_documents,
    tool_list_entities,
    tool_query_documents,
)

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
    ) -> None:
        """
        Args:
            retriever:    Hybrid retriever (vector + FTS + RRF + optional reranker).
            llm_client:   LLM client — must implement chat() for the tool-calling loop.
            vector_store: Repository layer for document/section metadata lookups.
            max_turns:    Maximum tool-call iterations before forcing a final answer.
                          Defaults to settings.agent_max_turns (AGENT_MAX_TURNS env var).
        """
        self._retriever = retriever
        self._llm_client = llm_client
        self._vector_store = vector_store
        self._max_turns = max_turns if max_turns is not None else settings.agent_max_turns
        # Per-call state — always reset at the start of query() / stream_query().
        self._all_sources: list[SourceChunk] = []
        self._queries_run: list[str] = []  # all query strings passed to query_documents
        self._sections_retrieved: set[str] = set()  # doc_ids already fetched via get_document_sections

    # ── Tool dispatch ─────────────────────────────────────────────────────────

    def _execute_tool(
        self,
        name: str,
        arguments: dict,
        request_document_id: str | None,
        request_bundle_id: str | None,
        request_document_ids: list[str] | None = None,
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
        if name == "query_documents":
            # Resolve scope: explicit tool arguments take priority over request-level
            # defaults, and document_id beats bundle_id beats document_ids.
            # Never pass more than one — the retriever enforces mutual exclusivity.
            tool_document_id: str | None = arguments.get("document_id")
            tool_bundle_id: str | None = arguments.get("bundle_id")
            if tool_document_id:
                resolved_document_id: str | None = tool_document_id
                resolved_bundle_id: str | None = None
                resolved_document_ids: list[str] | None = None
            elif tool_bundle_id:
                resolved_document_id = None
                resolved_bundle_id = tool_bundle_id
                resolved_document_ids = None
            else:
                # Neither specified — inherit the request-level scope.
                resolved_document_id = request_document_id
                resolved_bundle_id = request_bundle_id
                resolved_document_ids = request_document_ids
            n_requested = int(arguments.get("n_results", 10))
            pre_count = len(self._all_sources)
            result_str, excerpt_count = tool_query_documents(
                query=arguments["query"],
                n_results=n_requested,
                document_id=resolved_document_id,
                bundle_id=resolved_bundle_id,
                retriever=self._retriever,
                all_sources=self._all_sources,
                queries_run=self._queries_run,
                document_ids=resolved_document_ids,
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
            # Resolve scope: explicit tool args > request-level defaults.
            # document_id beats bundle_id beats document_ids (more specific scope).
            tool_document_id = arguments.get("document_id")
            tool_bundle_id = arguments.get("bundle_id")
            if tool_document_id:
                resolved_document_id = tool_document_id
                resolved_bundle_id = None
            elif tool_bundle_id:
                resolved_document_id = None
                resolved_bundle_id = tool_bundle_id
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
        elif name == "get_page":
            # Resolve document_id: explicit tool arg takes priority over request scope.
            tool_document_id = arguments.get("document_id") or request_document_id
            return tool_get_page(
                document_id=tool_document_id or "",
                page_number=int(arguments["page_number"]),
                vector_store=self._vector_store,
            ), 0
        elif name == "get_surrounding_context":
            return tool_get_surrounding_context(
                excerpt_number=int(arguments["excerpt_number"]),
                all_sources=self._all_sources,
                vector_store=self._vector_store,
            ), 0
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
    ) -> tuple[list[dict], list[dict]]:
        """
        Execute all tool calls in a ChatResult and collect conversation fragments.

        Appends to tool_call_log in-place (for the AgentResponse trace).

        Args:
            result:        ChatResult with tool_calls from the LLM.
            tool_call_log: Mutable list — AgentToolCall entries are appended here.
            request:       Original request (for default scope).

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
                role = f" [{doc.role}]" if doc.role else ""
                lines.append(f"  • {doc.filename}{role} (document_id: {doc.document_id})")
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
                    role = f" [{doc.role}]" if doc.role else ""
                    lines.append(f"  • {doc.filename}{role} (document_id: {doc.document_id})")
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

    # ── Non-streaming query ────────────────────────────────────────────────────

    def query(self, request: AgentRequest) -> AgentResponse:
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
        # Per-call reset — essential for server-stateless behaviour
        self._all_sources = []
        self._queries_run = []
        self._sections_retrieved: set[str] = set()  # doc_ids already fetched via get_document_sections
        self._query_tool_ranges: list[tuple[str, int, int, int]] = []  # (query, start, end, n_requested)
        self._total_usage = CallUsage()
        tool_call_log: list[AgentToolCall] = []

        glossary_text = format_glossary()
        system_prompt = build_agent_system_prompt(glossary_text)
        tools = TOOL_DEFINITIONS
        max_turns = request.max_turns if request.max_turns is not None else self._max_turns

        scope_context = self._build_scope_context(request)
        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        if request.conversation_history:
            messages.extend(self._trim_conversation_history(request.conversation_history))
        messages.append({"role": "user", "content": scope_context + request.query})

        turns_used = 0
        for _turn in range(max_turns):
            # Point-3 diagnostic: log the role sequence so we can verify every tool
            # result is present in context before the next chat() call.
            logger.debug(
                "AgentService.query turn %d: sending %d messages [%s]",
                _turn,
                len(messages),
                " → ".join(m["role"] for m in messages),
            )
            result = self._llm_client.chat(
                messages=messages,
                tools=tools,
                tool_choice="auto",
                model_tier="light",  # Haiku decides which tools to call; Sonnet only writes the final answer
            )
            self._total_usage += result.usage
            logger.debug(
                "AgentService.query turn %d response: tool_calls=%r content_len=%d",
                _turn,
                [tc.name for tc in result.tool_calls],
                len(result.content or ""),
            )

            if not result.tool_calls:
                # Haiku returned a final text answer without calling any more tools.
                # Use that answer directly. Attempting to forward to Sonnet here breaks
                # whenever turns_used > 0: the message history ends with a 'tool' role
                # entry, and Sonnet (prompted to call finish_research before answering)
                # cannot comply because tool_choice=none blocks tool calls — returning
                # 0 chars. Haiku's answer is already complete and correct. (BUG-014)
                answer = result.content or ""
                answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
                log_retrieval_ranks(
                    query_preview=request.query,
                    document_id=request.document_id,
                    bundle_id=request.bundle_id,
                    tool_call_ranges=self._query_tool_ranges,
                    all_sources=self._all_sources,
                    used_sources=used_sources,
                )
                logger.info(
                    "AgentService.query: no tool calls on turn %d — direct answer, %d/%d sources cited",
                    _turn, len(used_sources), len(self._all_sources),
                )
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
                    "AgentService.query: finish_research called after %d turns — synthesising",
                    turns_used,
                )
                final_result = self._llm_client.chat(
                    messages=messages,
                    tools=TOOL_DEFINITIONS,
                    tool_choice="none",
                    model_tier="heavy",
                    system_only_cache=True,
                )
                self._total_usage += final_result.usage
                answer = final_result.content or ""
                answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
                log_retrieval_ranks(
                    query_preview=request.query,
                    document_id=request.document_id,
                    bundle_id=request.bundle_id,
                    tool_call_ranges=self._query_tool_ranges,
                    all_sources=self._all_sources,
                    used_sources=used_sources,
                )
                logger.info(
                    "AgentService.query: %d/%d sources cited",
                    len(used_sources), len(self._all_sources),
                )
                return AgentResponse(
                    answer=answer,
                    sources=used_sources,
                    tool_calls=tool_call_log,
                    model=self._llm_client.get_model_name("heavy"),
                    query=request.query,
                    document_id=request.document_id,
                    bundle_id=request.bundle_id,
                    turns_used=turns_used,
                    usage=self._build_usage_info(),
                )

            # Process tool calls and advance the conversation
            raw_tc, tool_results = self._process_tool_calls(result, tool_call_log, request)
            self._append_tool_turn(messages, result, raw_tc, tool_results)
            turns_used += 1

        # max_turns exhausted — force a final answer with no tools.
        # Append an explicit instruction so Claude stops planning and composes the answer.
        # (Without this, it continues outputting "Status/Next step" planning text rather
        # than switching to answer mode — the same instruction finish_research uses.)
        logger.warning(
            "AgentService.query: max_turns=%d reached without final answer; forcing synthesis",
            max_turns,
        )
        messages.append({
            "role": "user",
            "content": (
                "You have reached the maximum number of research steps. "
                "Based on all the evidence gathered so far, write your complete final answer now "
                "with specific citations and page numbers. Do not continue planning. "
                "At the end of your answer, add a brief **Still needed** section listing any "
                "specific information you were still searching for that would make the answer "
                "more complete — phrased specifically enough that the user can ask a targeted "
                "follow-up question to retrieve it."
            ),
        })
        final_result = self._llm_client.chat(
            messages=messages,
            tools=TOOL_DEFINITIONS,
            tool_choice="none",
            model_tier="heavy",
            system_only_cache=True,
        )
        self._total_usage += final_result.usage
        answer = final_result.content or ""
        answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
        log_retrieval_ranks(
            query_preview=request.query,
            document_id=request.document_id,
            bundle_id=request.bundle_id,
            tool_call_ranges=self._query_tool_ranges,
            all_sources=self._all_sources,
            used_sources=used_sources,
        )
        logger.info(
            "AgentService.query: forced synthesis after max turns — %d/%d sources cited",
            len(used_sources), len(self._all_sources),
        )
        return AgentResponse(
            answer=answer,
            sources=used_sources,
            tool_calls=tool_call_log,
            model=self._llm_client.get_model_name("heavy"),
            query=request.query,
            document_id=request.document_id,
            bundle_id=request.bundle_id,
            turns_used=turns_used,
            usage=self._build_usage_info(),
        )

    # ── Streaming query ────────────────────────────────────────────────────────

    def stream_query(self, request: AgentRequest) -> Iterator[str]:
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
        # Per-call reset
        self._all_sources = []
        self._queries_run = []
        self._sections_retrieved: set[str] = set()
        self._query_tool_ranges: list[tuple[str, int, int, int]] = []  # (query, start, end, n_requested)
        self._total_usage = CallUsage()
        tool_call_log: list[AgentToolCall] = []

        glossary_text = format_glossary()
        system_prompt = build_agent_system_prompt(glossary_text)
        tools = TOOL_DEFINITIONS
        max_turns = request.max_turns if request.max_turns is not None else self._max_turns

        scope_context = self._build_scope_context(request)
        messages: list[dict] = [{"role": "system", "content": system_prompt}]
        if request.conversation_history:
            messages.extend(self._trim_conversation_history(request.conversation_history))
        messages.append({"role": "user", "content": scope_context + request.query})

        turns_used = 0
        try:
            for _turn in range(max_turns):
                logger.debug(
                    "AgentService.stream_query turn %d: sending %d messages [%s]",
                    _turn,
                    len(messages),
                    " → ".join(m["role"] for m in messages),
                )
                # After at least one tool call, emit a synthesizing signal before
                # the next LLM call. If Claude returns more tool_calls the frontend
                # will see tool_call events immediately after and can dismiss it.
                # If Claude returns a final answer, the indicator stays until the
                # first token arrives — bridging the silent synthesis wait.
                if turns_used > 0:
                    yield f"data: {json.dumps({'type': 'synthesizing'})}\n\n"
                result = self._llm_client.chat(
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    model_tier="light",  # Haiku decides which tools to call; Sonnet only writes the final answer
                )
                self._total_usage += result.usage
                logger.debug(
                    "AgentService.stream_query turn %d response: tool_calls=%r content_len=%d",
                    _turn,
                    [tc.name for tc in result.tool_calls],
                    len(result.content or ""),
                )

                if not result.tool_calls:
                    # Haiku returned a final text answer without calling any more tools.
                    # Use that answer directly. Attempting to forward to Sonnet here breaks
                    # whenever turns_used > 0: the message history ends with a 'tool' role
                    # entry, and Sonnet (prompted to call finish_research before answering)
                    # cannot comply because tool_choice=none blocks tool calls — returning
                    # 0 chars. Haiku's answer is already complete and correct. (BUG-014)
                    logger.info(
                        "AgentService.stream_query: no tool calls on turn %d — direct answer",
                        _turn,
                    )
                    yield from self._sse_final_answer(result.content or "", request)
                    return

                # finish_research signals Claude is done gathering evidence.
                # Append the call + acknowledgment to messages, then stream the synthesis.
                if any(tc.name == "finish_research" for tc in result.tool_calls):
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
                        "AgentService.stream_query: finish_research after %d turns — streaming synthesis",
                        turns_used,
                    )
                    yield from self._sse_stream_final_answer(messages, request)
                    return

                # Execute all tool calls and emit SSE events for each.
                assistant_tool_calls_raw = []
                tool_results_for_messages = []

                for tc in result.tool_calls:
                    # Emit tool_call event so the UI can show "Thinking…" progress
                    yield (
                        f"data: {json.dumps({'type': 'tool_call', 'tool_name': tc.name, 'tool_input': tc.arguments})}\n\n"
                    )

                    tool_result_str, excerpt_count = self._execute_tool(
                        tc.name, tc.arguments, request.document_id, request.bundle_id,
                        request.document_ids,
                    )
                    result_summary = build_result_summary(tc.name, tool_result_str, excerpt_count)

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

        # max_turns exhausted — warn and force streaming synthesis via Sonnet.
        # Append an explicit instruction so Claude stops planning and composes the answer.
        # (Without this, it continues outputting "Status/Next step" planning text rather
        # than switching to answer mode — the same instruction finish_research uses.)
        logger.warning(
            "AgentService.stream_query: max_turns=%d reached without final answer",
            max_turns,
        )
        messages.append({
            "role": "user",
            "content": (
                "You have reached the maximum number of research steps. "
                "Based on all the evidence gathered so far, write your complete final answer now "
                "with specific citations and page numbers. Do not continue planning. "
                "At the end of your answer, add a brief **Still needed** section listing any "
                "specific information you were still searching for that would make the answer "
                "more complete — phrased specifically enough that the user can ask a targeted "
                "follow-up question to retrieve it."
            ),
        })
        warning_msg = (
            "Agent reached the maximum number of reasoning steps — the answer below may be "
            "incomplete. Consider raising AGENT_MAX_TURNS."
        )
        yield f"data: {json.dumps({'type': 'warning', 'message': warning_msg})}\n\n"
        yield f"data: {json.dumps({'type': 'synthesizing'})}\n\n"
        yield from self._sse_stream_final_answer(messages, request)

    def _sse_stream_final_answer(
        self,
        messages: list[dict],
        request: "AgentRequest",
    ) -> Iterator[str]:
        """
        Stream the final synthesis via stream_chat() and yield SSE events.

        The normal termination path: called after finish_research is detected.
        Emits: sources → token events (streamed word-by-word) → sources_filter → done.

        Always emits done — even on error — so the frontend never hangs in
        isStreaming=true. If stream_chat raises mid-iteration, an error event is
        emitted before done so the UI can surface the failure.

        Args:
            messages: Full conversation history including the finish_research turn.
            request:  Original AgentRequest — used for retrieval rank logging scope.

        Yields:
            SSE-formatted event strings.
        """
        logger.info("AgentService._sse_stream_final_answer: starting synthesis stream")

        # All accumulated sources first — UI can render the source panel immediately
        sources_data = [s.model_dump() for s in self._all_sources]
        yield f"data: {json.dumps({'type': 'sources', 'sources': sources_data})}\n\n"

        # Stream the final answer token-by-token via stream_chat().
        # Wrap in try/except: if LiteLLM raises mid-stream (rate limit, network drop,
        # etc.) we cannot resume a partial stream, so we emit an error event and bail.
        # done is always sent so fetchEventSource sees a clean close and doesn't retry.
        answer_parts: list[str] = []
        try:
            for token in self._llm_client.stream_chat(
                messages=messages,
                model_tier="heavy",
                tools=TOOL_DEFINITIONS,
                tool_choice="none",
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
            )
            logger.info("DIAG retrieval_rank post-call: complete")
        except Exception as exc:
            logger.error("DIAG retrieval_rank CRASHED: %s", exc, exc_info=True)
        used_data = [s.model_dump() for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        if settings.show_cost_in_ui:
            u = self._total_usage
            yield f"data: {json.dumps({'type': 'usage', 'cost_usd': u.cost_usd, 'prompt_tokens': u.prompt_tokens, 'completion_tokens': u.completion_tokens, 'cache_read_tokens': u.cache_read_tokens, 'cache_write_1h_tokens': u.cache_write_1h_tokens, 'cache_write_5m_tokens': u.cache_write_5m_tokens})}\n\n"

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
        sources_data = [s.model_dump() for s in self._all_sources]
        yield f"data: {json.dumps({'type': 'sources', 'sources': sources_data})}\n\n"

        # Emit the full answer as a single token event
        if answer:
            yield f"data: {json.dumps({'type': 'token', 'content': answer})}\n\n"

        # Filter to only the excerpts Claude actually cited
        answer, used_sources = _parse_cited_excerpts(answer, self._all_sources)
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
        )
        logger.info("DIAG _sse_final_answer retrieval_rank post-call: complete")
        used_data = [s.model_dump() for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        if settings.show_cost_in_ui:
            u = self._total_usage
            yield f"data: {json.dumps({'type': 'usage', 'cost_usd': u.cost_usd, 'prompt_tokens': u.prompt_tokens, 'completion_tokens': u.completion_tokens, 'cache_read_tokens': u.cache_read_tokens, 'cache_write_1h_tokens': u.cache_write_1h_tokens, 'cache_write_5m_tokens': u.cache_write_5m_tokens})}\n\n"

        yield 'data: {"type": "done"}\n\n'
