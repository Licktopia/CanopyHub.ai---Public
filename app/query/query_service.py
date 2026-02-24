"""
Query orchestration service.

Wires together the full RAG query pipeline:
  retrieve → prompt assembly → LLM call → QueryResponse

The service is the single point of truth for query business logic. Both the
REST API (app/api/queries_api.py) and the future MCP server (app/mcp/server.py)
call this service — neither duplicates the logic.

Pipeline (for each query):
  1. Retrieve the top-n chunks using HybridRetriever (vector + BM25 + RRF)
  2. Collect the unique document IDs from the retrieved chunks
  3. Fetch document-specific abbreviations from the registry for those IDs
  4. Build the system prompt (global glossary + document abbreviations)
  5. Render a template if template_key is provided; otherwise use the raw query
  6. Build the user message (formatted excerpts + question/template)
  7. Call the LLM — blocking (query) or streaming (stream_query)
  8. Return QueryResponse or yield SSE-formatted event strings

Why get abbreviations from retrieved chunks (step 2-3) rather than upfront?
  When document_id is None we're searching across all documents. Fetching
  abbreviations for every document would be wasteful. Restricting to the
  documents actually represented in the retrieval result is more precise —
  we only inject abbreviations that are relevant to the evidence Claude will read.
"""

import json
import logging
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from app.models.schemas import QueryRequest, QueryResponse, SourceChunk
from app.query.domain_context import format_document_abbreviations, format_glossary
from app.query.prompts import build_system_prompt, build_user_message
from app.query.templates import render_template

if TYPE_CHECKING:
    from app.db.vector_store import ChromaVectorStore
    from app.query.llm import BaseLLM
    from app.query.retriever import HybridRetriever

logger = logging.getLogger(__name__)

# Matches [Excerpt N] exactly as instructed in the system prompt.
# Case-insensitive and allows optional whitespace between "Excerpt" and the number.
_EXCERPT_CITATION_RE = re.compile(r'\[Excerpt\s+(\d+)\]', re.IGNORECASE)


def _parse_cited_excerpts(
    answer: str,
    sources: list[SourceChunk],
) -> list[SourceChunk]:
    """
    Return only the source chunks that Claude cited in its answer.

    Parses every [Excerpt N] marker from the answer text and maps the 1-indexed
    excerpt number back to the corresponding SourceChunk. Sources are returned
    in their original retrieval order (most-relevant first) so the UI ordering
    is stable.

    Safe fallback: if no citations are found — either because Claude didn't
    follow the format or the answer is a "no information found" reply — all
    sources are returned so the lawyer always has access to the full evidence set.
    """
    matches = _EXCERPT_CITATION_RE.findall(answer)
    if not matches:
        logger.warning(
            "_parse_cited_excerpts: no [Excerpt N] markers in answer; returning all %d sources",
            len(sources),
        )
        return sources

    # Convert 1-indexed excerpt numbers to 0-indexed positions; deduplicate.
    cited_indices = {int(n) - 1 for n in matches}

    used = [s for i, s in enumerate(sources) if i in cited_indices]

    if not used:
        logger.warning(
            "_parse_cited_excerpts: cited indices %s are all out of bounds (only %d sources); "
            "returning all sources",
            cited_indices,
            len(sources),
        )
        return sources

    logger.info(
        "_parse_cited_excerpts: %d/%d sources cited",
        len(used),
        len(sources),
    )
    return used


class QueryService:
    """
    Orchestrates the full RAG query pipeline.

    This service is stateless with respect to individual queries — it just
    wires together the injected retriever, LLM client, and vector store.
    Construct it once at startup and inject it into every request handler.
    """

    def __init__(
        self,
        retriever: "HybridRetriever",
        llm_client: "BaseLLM",
        vector_store: "ChromaVectorStore",
    ) -> None:
        self._retriever = retriever
        self._llm_client = llm_client
        self._vector_store = vector_store

    # ── Shared preparation ─────────────────────────────────────────────────────

    def _prepare(
        self,
        request: QueryRequest,
        sources: list[SourceChunk],
    ) -> tuple[str, str]:
        """
        Build the (system_prompt, user_message) pair for a query.

        Called by both query() and stream_query() after retrieval so the
        prompt assembly logic is not duplicated.

        Args:
            request: The incoming QueryRequest (query text, template, params).
            sources: Retrieved source chunks from HybridRetriever. Used to
                     determine which document abbreviations to inject and to
                     populate the "DOCUMENT EXCERPTS" block.

        Returns:
            (system_prompt, user_message) ready to pass to the LLM client.

        Raises:
            ValueError: If template_key is invalid or required params are missing.
        """
        # Collect abbreviations only from the documents represented in the results.
        # This is more precise than fetching all-document abbreviations and avoids
        # injecting unrelated acronyms when querying across a large document corpus.
        doc_ids = list({chunk.document_id for chunk in sources})
        abbreviations = self._vector_store.get_documents_abbreviations(doc_ids)

        glossary_text = format_glossary()
        abbrev_text = format_document_abbreviations(abbreviations)
        system_prompt = build_system_prompt(glossary_text, abbrev_text)

        # Render the template if one was requested. render_template() raises
        # ValueError for unknown template IDs or missing required params —
        # callers should let this propagate as a 422 response.
        template_text: str | None = None
        if request.template_key:
            template_text = render_template(
                request.template_key, **request.template_params
            )

        user_message = build_user_message(
            query=request.query,
            sources=sources,
            template_text=template_text,
        )
        return system_prompt, user_message

    # ── Non-streaming query ────────────────────────────────────────────────────

    def query(self, request: QueryRequest) -> QueryResponse:
        """
        Run the full RAG pipeline and return a complete QueryResponse.

        This is a blocking call — wrap in asyncio.to_thread() when calling
        from an async FastAPI handler to avoid blocking the event loop.

        Args:
            request: Incoming query from the user.

        Returns:
            QueryResponse with the LLM's answer and all retrieved source chunks.

        Raises:
            ValueError: If template_key is invalid or required params are missing.
            Any exception raised by the retriever or LLM client.
        """
        sources = self._retriever.retrieve(
            query=request.query,
            n_results=request.n_results,
            document_id=request.document_id,
        )

        system_prompt, user_message = self._prepare(request, sources)
        answer = self._llm_client.query(system_prompt, user_message)

        used_sources = _parse_cited_excerpts(answer, sources)

        logger.info(
            "QueryService.query: query=%r doc_id=%s → %d/%d sources cited, %d answer chars",
            request.query[:60],
            request.document_id,
            len(used_sources),
            len(sources),
            len(answer),
        )

        return QueryResponse(
            answer=answer,
            sources=used_sources,
            model=self._llm_client.get_model_name("heavy"),
            query=request.query,
            document_id=request.document_id,
        )

    # ── Streaming query ────────────────────────────────────────────────────────

    def stream_query(self, request: QueryRequest) -> Iterator[str]:
        """
        Run the RAG pipeline and stream the LLM response as SSE events.

        Retrieval and prompt assembly happen synchronously before the first
        token is yielded. The sources are emitted as the first SSE event so
        the UI can display them while the LLM answer is still being generated.

        SSE event format (each event ends with a blank line):
            data: {"type": "sources", "sources": [...]}   ← one event, first
            data: {"type": "token",   "content": "..."}   ← one per LLM chunk
            data: {"type": "done"}                        ← one event, last

        When used with FastAPI's StreamingResponse(media_type="text/event-stream"),
        Starlette calls next() on this sync generator via run_in_threadpool so
        the event loop is not blocked.

        Args:
            request: Incoming query from the user.

        Yields:
            SSE-formatted strings ready to send to the browser.

        Raises:
            ValueError: If template_key is invalid or required params are missing.
            Any exception raised by the retriever or LLM client.
        """
        sources = self._retriever.retrieve(
            query=request.query,
            n_results=request.n_results,
            document_id=request.document_id,
        )

        # Emit sources immediately — the UI can render the source panel before
        # the first answer token arrives.
        sources_data = [s.model_dump() for s in sources]
        yield f"data: {json.dumps({'type': 'sources', 'sources': sources_data})}\n\n"

        system_prompt, user_message = self._prepare(request, sources)

        # Accumulate tokens so we can parse [Excerpt N] citations after streaming.
        # The token strings themselves are yielded immediately — no buffering of
        # visible content, only a cheap string append per chunk.
        accumulated: list[str] = []
        try:
            for token in self._llm_client.stream_query(system_prompt, user_message):
                accumulated.append(token)
                yield f"data: {json.dumps({'type': 'token', 'content': token})}\n\n"
        except Exception as exc:
            # Emit an error event so the frontend can display a message rather than
            # leaving the UI in an infinite streaming state. Common causes: API
            # overload (transient — user should retry), auth failure, rate limit.
            logger.exception("LLM streaming failed: %s", exc)
            yield f"data: {json.dumps({'type': 'error', 'message': str(exc)})}\n\n"
            return

        # Parse which excerpts Claude actually cited and emit a filter event.
        # The frontend updates the source panel from the full list to just these.
        full_answer = "".join(accumulated)
        used_sources = _parse_cited_excerpts(full_answer, sources)
        used_data = [s.model_dump() for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        yield 'data: {"type": "done"}\n\n'

        logger.info(
            "QueryService.stream_query: query=%r doc_id=%s → %d/%d sources cited",
            request.query[:60],
            request.document_id,
            len(used_sources),
            len(sources),
        )
