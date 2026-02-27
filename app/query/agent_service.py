"""
Agentic query service for multi-step document analysis.

Unlike the single-shot QueryService, AgentService runs a tool-calling loop
where Claude decides which documents to search, in what order, and how many
times — then synthesises a final cited answer.

Three tools are available to Claude:
  - query_documents:        Run hybrid search and return globally-numbered excerpts
  - list_documents:         List all indexed documents with metadata
  - get_document_sections:  Return the section outline for a specific document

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

from app.config import settings
from app.models.schemas import (
    AgentRequest,
    AgentResponse,
    AgentToolCall,
    SourceChunk,
    UsageInfo,
)
from app.query.llm import CallUsage
from app.query.domain_context import format_glossary
from app.query.prompts import build_agent_system_prompt
from app.query.query_service import _parse_cited_excerpts
from app.query.tools.definitions import TOOL_DEFINITIONS

if TYPE_CHECKING:
    from app.db.vector_store import ChromaVectorStore
    from app.query.llm import BaseLLM, ChatResult
    from app.query.retriever import HybridRetriever

logger = logging.getLogger(__name__)


def _format_page_info(chunk: SourceChunk) -> str:
    """
    Build the page-info string for an excerpt header.

    Mirrors prompts._format_page_info() — kept here to avoid importing from
    prompts (which would be a circular-ish dependency) and so agent excerpts
    use the same format as regular query excerpts.
    """
    if chunk.doc_page_numbers:
        doc_pages = ", ".join(chunk.doc_page_numbers)
        pdf_pages = ", ".join(str(p) for p in chunk.page_numbers)
        return f" | Page {doc_pages} (PDF p.{pdf_pages})"
    if chunk.page_numbers:
        pdf_pages = ", ".join(str(p) for p in chunk.page_numbers)
        return f" | PDF Page {pdf_pages}"
    return ""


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
        vector_store: "ChromaVectorStore",
        max_turns: int | None = None,
    ) -> None:
        """
        Args:
            retriever:    Hybrid retriever (vector + BM25 + RRF + optional reranker).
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

    # ── Tool implementations ────────────────────────────────────────────────────

    def _execute_tool(
        self,
        name: str,
        arguments: dict,
        request_document_id: str | None,
        request_bundle_id: str | None,
    ) -> tuple[str, int]:
        """
        Dispatch a tool call to the appropriate implementation.

        The request_document_id and request_bundle_id act as defaults when the
        tool call arguments don't specify their own scope. This lets the agent
        inherit the query's scope while still being able to override it.

        Args:
            name:                The tool function name from the LLM response.
            arguments:           Parsed JSON arguments from the ChatResult.
            request_document_id: Request-level document scope (default scope).
            request_bundle_id:   Request-level bundle scope (default scope).

        Returns:
            (result_string, excerpt_count) — result_string is passed back to the
            LLM as the tool result; excerpt_count is 0 for non-search tools.
        """
        if name == "query_documents":
            # Resolve scope: explicit tool arguments take priority over request-level
            # defaults, and document_id beats bundle_id (more specific scope).
            # Never pass both — the retriever enforces mutual exclusivity.
            tool_document_id: str | None = arguments.get("document_id")
            tool_bundle_id: str | None = arguments.get("bundle_id")
            if tool_document_id:
                resolved_document_id: str | None = tool_document_id
                resolved_bundle_id: str | None = None
            elif tool_bundle_id:
                resolved_document_id = None
                resolved_bundle_id = tool_bundle_id
            else:
                # Neither specified — inherit the request-level scope.
                # document_id and bundle_id are mutually exclusive at the request
                # level too, so at most one of these will be non-None.
                resolved_document_id = request_document_id
                resolved_bundle_id = request_bundle_id
            return self._tool_query_documents(
                query=arguments["query"],
                n_results=int(arguments.get("n_results", 10)),
                document_id=resolved_document_id,
                bundle_id=resolved_bundle_id,
            )
        elif name == "list_documents":
            return self._tool_list_documents(
                document_id=request_document_id,
                bundle_id=request_bundle_id,
            ), 0
        elif name == "get_document_sections":
            return self._tool_get_document_sections(arguments["document_id"]), 0
        elif name == "list_entities":
            # Resolve scope: explicit tool args > request-level defaults.
            # document_id beats bundle_id (more specific scope).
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
            return self._tool_list_entities(
                entity_type=arguments.get("entity_type"),
                document_id=resolved_document_id,
                bundle_id=resolved_bundle_id,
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

    def _tool_query_documents(
        self,
        query: str,
        n_results: int = 10,
        document_id: str | None = None,
        bundle_id: str | None = None,
    ) -> tuple[str, int]:
        """
        Run hybrid retrieval and return globally-numbered excerpts.

        New chunks are appended to self._all_sources (deduped by chunk_id).
        Excerpt numbers are globally continuous across all query_documents calls
        in a single agent session, so Claude can cite any excerpt in its final answer.

        Args:
            query:       The search query.
            n_results:   Number of results to request (clamped to 1–50).
            document_id: Optional document scope override.
            bundle_id:   Optional bundle scope override.

        Returns:
            (formatted_excerpts_string, count_of_new_chunks)
        """
        n_results = max(1, min(n_results, 15))

        # Track the query immediately — before retrieval — so it appears in the
        # session log even when the result is empty or fully deduplicated.
        self._queries_run.append(query)
        query_log = self._format_query_log()

        chunks = self._retriever.retrieve(
            query=query,
            n_results=n_results,
            document_id=document_id,
            bundle_id=bundle_id,
        )

        # Deduplicate: only add chunks not already in _all_sources
        existing_ids = {s.chunk_id for s in self._all_sources}
        new_chunks = [c for c in chunks if c.chunk_id not in existing_ids]

        if not new_chunks:
            return (
                "No new excerpts found — all relevant results were already retrieved "
                f"in a previous query_documents call. Try a substantially different "
                f"search query if you need additional information.{query_log}",
                0,
            )

        # Assign globally continuous excerpt numbers
        start_num = len(self._all_sources) + 1
        self._all_sources.extend(new_chunks)
        end_num = len(self._all_sources)

        # Format with the same header style as the regular query pipeline
        parts: list[str] = []
        for i, chunk in enumerate(new_chunks, start=start_num):
            page_info = _format_page_info(chunk)
            section = f" | Section: {chunk.section_title}" if chunk.section_title else ""
            header = f"[Excerpt {i} | Document: {chunk.document_name}{page_info}{section}]"
            parts.append(f"{header}\n{chunk.text}")

        count = len(new_chunks)
        range_label = f"{start_num}–{end_num}" if count > 1 else str(start_num)
        header_line = f"Found {count} new excerpt(s) (Excerpt{' ' + range_label}):\n\n"
        result_text = header_line + "\n\n---\n\n".join(parts) + query_log
        return result_text, count

    def _tool_list_documents(
        self,
        document_id: str | None = None,
        bundle_id: str | None = None,
    ) -> str:
        """
        Return a formatted list of documents visible in the current scope.

        When scoped to a single document, returns only that document.
        When scoped to a bundle, returns only the bundle's member documents.
        When unscoped (cross-corpus), returns all indexed documents.

        This mirrors the scope applied by query_documents so Claude only sees
        documents it can actually search in the current session.

        Args:
            document_id: Request-level document scope, or None.
            bundle_id:   Request-level bundle scope, or None.

        Returns:
            Human-readable list, or a notice if no documents are in scope.
        """
        all_records = self._vector_store.list_documents()

        if document_id:
            records = [r for r in all_records if r.document_id == document_id]
        elif bundle_id:
            bundle_doc_ids = set(self._vector_store.get_bundle_document_ids(bundle_id))
            records = [r for r in all_records if r.document_id in bundle_doc_ids]
        else:
            records = all_records

        if not records:
            return "No documents are currently indexed in this scope."

        lines = ["Documents in scope:\n"]
        for rec in records:
            bundle_info = ""
            if rec.bundle_id:
                bundle_info = (
                    f" [Bundle: {rec.bundle_id[:8]}…, Role: {rec.bundle_role or 'unknown'}]"
                )
            lines.append(
                f"- {rec.filename} | ID: {rec.document_id} | "
                f"Type: {rec.document_type} | Pages: {rec.page_count} | "
                f"Chunks: {rec.chunk_count}{bundle_info}"
            )
        return "\n".join(lines)

    def _tool_get_document_sections(self, document_id: str) -> str:
        """
        Return a formatted section outline for a document.

        Args:
            document_id: The document to retrieve sections for.

        Returns:
            Markdown table of sections with page ranges, or a not-found notice.
        """
        _SECTION_CAP = 25  # keep context manageable; a 300-page SIP can have 50+ sections

        # Guard: return a reminder if this document's sections were already fetched.
        # Calling get_document_sections twice for the same document wastes a full turn.
        if document_id in self._sections_retrieved:
            return (
                f"Section outline for document {document_id} was already retrieved earlier "
                "in this session. Use query_documents to search within specific sections "
                "rather than calling get_document_sections again."
            )
        self._sections_retrieved.add(document_id)

        sections = self._vector_store.get_document_sections(document_id)
        if not sections:
            return (
                f"No sections found for document {document_id!r}. "
                "The document may not be indexed, or may have no section headers."
            )

        truncated = len(sections) > _SECTION_CAP
        sections = sections[:_SECTION_CAP]

        lines = [f"Section outline for document {document_id}:\n"]
        lines.append("| Section | PDF Pages | Doc Pages |")
        lines.append("|---------|-----------|-----------|")
        for sec in sections:
            pdf_range = (
                f"{sec['start_page']}–{sec['end_page']}"
                if sec["start_page"] != sec["end_page"]
                else str(sec["start_page"])
            )
            doc_range = ""
            if sec.get("start_doc_page") is not None:
                if sec["start_doc_page"] != sec.get("end_doc_page"):
                    doc_range = f"{sec['start_doc_page']}–{sec.get('end_doc_page', '')}"
                else:
                    doc_range = str(sec["start_doc_page"])
            lines.append(f"| {sec['section_title']} | {pdf_range} | {doc_range} |")

        if truncated:
            lines.append(f"\n(Showing first {_SECTION_CAP} sections. Use query_documents to search within specific sections.)")

        return "\n".join(lines)

    def _tool_list_entities(
        self,
        entity_type: str | None = None,
        document_id: str | None = None,
        bundle_id: str | None = None,
    ) -> str:
        """
        Return a formatted list of named entities from the pre-built entity index.

        Reads the document registry directly — no LLM call, no vector search.
        Results are grouped by entity_type and sorted by mention count so the
        most prominent entities appear first within each category.

        Args:
            entity_type: Optional filter to a single entity type (e.g. "facilities").
            document_id: Optional document scope.
            bundle_id:   Optional bundle scope.

        Returns:
            Human-readable entity list, or a not-found / not-extracted notice.
        """
        entries = self._vector_store.list_entities(
            document_id=document_id,
            bundle_id=bundle_id,
            entity_type=entity_type,
        )

        if not entries:
            scope_parts = []
            if document_id:
                scope_parts.append(f"document {document_id}")
            elif bundle_id:
                scope_parts.append(f"bundle {bundle_id}")
            scope_desc = f" in {scope_parts[0]}" if scope_parts else ""
            type_desc = f" of type '{entity_type}'" if entity_type else ""
            return (
                f"No entities{type_desc} found{scope_desc}. "
                "Entity extraction may not have run for this document, or the "
                "document was ingested before entity extraction was enabled. "
                "Use query_documents to search for entities by name instead."
            )

        # Group entries by entity_type for readable output
        type_header = f" (type: {entity_type})" if entity_type else ""
        lines = [f"Named entities{type_header}:\n"]

        current_type: str | None = None
        for entry in entries:
            if not entity_type and entry.entity_type != current_type:
                current_type = entry.entity_type
                lines.append(f"\n**{current_type}:**")
            # Show up to 5 page refs to keep the output concise
            pages_shown = entry.pages[:5]
            pages_str = ", ".join(pages_shown)
            if len(entry.pages) > 5:
                pages_str += f" (+{len(entry.pages) - 5} more)"
            lines.append(
                f"  • {entry.name} "
                f"(mentioned {entry.mention_count}×, pages: {pages_str})"
            )

        return "\n".join(lines)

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
                tc.name, tc.arguments, request.document_id, request.bundle_id
            )
            result_summary = self._build_result_summary(tc.name, tool_result_str, excerpt_count)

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

        Tells Claude which document or bundle it is operating on before it makes
        its first tool call, so it can plan sub-queries intelligently without
        burning a turn on list_documents just to orient itself.

        For a document scope: one line with the filename and document ID.
        For a bundle scope: the bundle title + one line per member document.
        No scope (cross-corpus): empty string — Claude will see all documents
        equally and can call list_documents if it wants to orient itself.

        Returns:
            A formatted string to prepend to the user query, or "" if no scope.
        """
        if request.document_id:
            doc = next(
                (d for d in self._vector_store.list_documents()
                 if d.document_id == request.document_id),
                None,
            )
            if doc:
                return (
                    f"[Scope: single document — {doc.filename} "
                    f"(document_id: {doc.document_id})]\n\n"
                )

        if request.bundle_id:
            bundle = self._vector_store.get_bundle(request.bundle_id)
            if bundle:
                lines = [
                    f"[Scope: bundle \"{bundle.title}\" "
                    f"(bundle_id: {bundle.bundle_id}) — {len(bundle.documents)} document(s):"
                ]
                for doc in bundle.documents:
                    role = f" [{doc.role}]" if doc.role else ""
                    lines.append(f"  • {doc.filename}{role} (document_id: {doc.document_id})")
                lines.append("]")
                return "\n".join(lines) + "\n\n"

        return ""

    def _build_result_summary(
        self,
        tool_name: str,
        result_str: str,
        excerpt_count: int,
    ) -> str:
        """
        Build a brief, human-readable summary for the SSE tool_result event.

        The summary is displayed in the frontend's "Thinking" section so the
        lawyer can see at a glance what each tool call found.
        """
        if tool_name == "query_documents":
            noun = "excerpt" if excerpt_count == 1 else "excerpts"
            return f"Found {excerpt_count} {noun}"
        elif tool_name == "list_documents":
            doc_count = result_str.count("\n- ")
            noun = "document" if doc_count == 1 else "documents"
            return f"Listed {doc_count} {noun}"
        elif tool_name == "get_document_sections":
            # Count table data rows (exclude header + separator rows)
            section_count = max(0, result_str.count("\n|") - 2)
            noun = "section" if section_count == 1 else "sections"
            return f"Found {section_count} {noun}"
        elif tool_name == "list_entities":
            entity_count = result_str.count("  • ")
            noun = "entity" if entity_count == 1 else "entities"
            return f"Found {entity_count} {noun}"
        return "Done"

    def _format_query_log(self) -> str:
        """
        Build a compact log of all query_documents calls made so far this session.

        Injected into every query_documents tool result so Claude always has an
        explicit, unavoidable record of what it has already searched. This prevents
        the loop pathology where Claude repeats identical or near-identical queries
        across turns — a failure mode that prompt rules alone cannot reliably stop
        because older turns are far from Claude's attention in a long conversation.

        Returns:
            A formatted block listing all queries run, or "" if none yet.
        """
        if not self._queries_run:
            return ""
        n = len(self._queries_run)
        lines = [
            f"\n[SESSION QUERY LOG — {n} query_documents call(s) completed. "
            "Do NOT repeat these searches or close variants:"
        ]
        for i, q in enumerate(self._queries_run):
            lines.append(f"  {i + 1}. \"{q}\"")
        lines.append(
            "If you have sufficient evidence to answer the question, "
            "write your final answer now without calling any more tools.]"
        )
        return "\n".join(lines)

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
            cache_write_tokens=u.cache_write_tokens,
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
        self._total_usage = CallUsage()
        tool_call_log: list[AgentToolCall] = []

        glossary_text = format_glossary()
        system_prompt = build_agent_system_prompt(glossary_text)
        tools = TOOL_DEFINITIONS
        max_turns = request.max_turns if request.max_turns is not None else self._max_turns

        scope_context = self._build_scope_context(request)
        messages: list[dict] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": scope_context + request.query},
        ]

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
                used_sources = _parse_cited_excerpts(answer, self._all_sources)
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
                )
                self._total_usage += final_result.usage
                answer = final_result.content or ""
                used_sources = _parse_cited_excerpts(answer, self._all_sources)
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

        # max_turns exhausted — force a final answer with no tools
        logger.warning(
            "AgentService.query: max_turns=%d reached without final answer; forcing synthesis",
            max_turns,
        )
        final_result = self._llm_client.chat(
            messages=messages,
            tools=TOOL_DEFINITIONS,
            tool_choice="none",
            model_tier="heavy",
        )
        self._total_usage += final_result.usage
        answer = final_result.content or ""
        used_sources = _parse_cited_excerpts(answer, self._all_sources)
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
        self._total_usage = CallUsage()
        tool_call_log: list[AgentToolCall] = []

        glossary_text = format_glossary()
        system_prompt = build_agent_system_prompt(glossary_text)
        tools = TOOL_DEFINITIONS
        max_turns = request.max_turns if request.max_turns is not None else self._max_turns

        scope_context = self._build_scope_context(request)
        messages: list[dict] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": scope_context + request.query},
        ]

        turns_used = 0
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
                yield from self._sse_final_answer(result.content or "")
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
                yield from self._sse_stream_final_answer(messages)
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
                    tc.name, tc.arguments, request.document_id, request.bundle_id
                )
                result_summary = self._build_result_summary(tc.name, tool_result_str, excerpt_count)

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

        # max_turns exhausted — warn and force synthesis
        logger.warning(
            "AgentService.stream_query: max_turns=%d reached without final answer",
            max_turns,
        )
        warning_msg = (
            "Agent reached the maximum number of reasoning steps — the answer below may be "
            "incomplete. Consider raising AGENT_MAX_TURNS."
        )
        yield f"data: {json.dumps({'type': 'warning', 'message': warning_msg})}\n\n"

        final_result = self._llm_client.chat(
            messages=messages,
            tools=TOOL_DEFINITIONS,
            tool_choice="none",
            model_tier="heavy",
        )
        self._total_usage += final_result.usage
        yield from self._sse_final_answer(final_result.content or "")

    def _sse_stream_final_answer(self, messages: list[dict]) -> Iterator[str]:
        """
        Stream the final synthesis via stream_chat() and yield SSE events.

        The normal termination path: called after finish_research is detected.
        Emits: sources → token events (streamed word-by-word) → sources_filter → done.

        Always emits done — even on error — so the frontend never hangs in
        isStreaming=true. If stream_chat raises mid-iteration, an error event is
        emitted before done so the UI can surface the failure.

        Args:
            messages: Full conversation history including the finish_research turn.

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
        used_sources = _parse_cited_excerpts(answer, self._all_sources)
        used_data = [s.model_dump() for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        if settings.show_cost_in_ui:
            u = self._total_usage
            yield f"data: {json.dumps({'type': 'usage', 'cost_usd': u.cost_usd, 'prompt_tokens': u.prompt_tokens, 'completion_tokens': u.completion_tokens, 'cache_read_tokens': u.cache_read_tokens, 'cache_write_tokens': u.cache_write_tokens})}\n\n"

        logger.info("AgentService._sse_stream_final_answer: done event sent")
        yield 'data: {"type": "done"}\n\n'

    def _sse_final_answer(self, answer: str) -> Iterator[str]:
        """
        Yield SSE events for the final-answer phase.

        Fallback path: used when Claude returns no tool calls at all (i.e. skips
        finish_research and writes the answer directly). The full answer is emitted
        as a single token event since we already have the complete text.

        Normal path is _sse_stream_final_answer() (called after finish_research).

        Args:
            answer: The complete final answer text from the LLM.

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
        used_sources = _parse_cited_excerpts(answer, self._all_sources)
        used_data = [s.model_dump() for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        if settings.show_cost_in_ui:
            u = self._total_usage
            yield f"data: {json.dumps({'type': 'usage', 'cost_usd': u.cost_usd, 'prompt_tokens': u.prompt_tokens, 'completion_tokens': u.completion_tokens, 'cache_read_tokens': u.cache_read_tokens, 'cache_write_tokens': u.cache_write_tokens})}\n\n"

        yield 'data: {"type": "done"}\n\n'
