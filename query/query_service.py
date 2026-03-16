"""
Query orchestration service.

Wires together the full RAG query pipeline:
  retrieve → prompt assembly → LLM call → QueryResponse

The service is the single point of truth for query business logic. Both the
REST API (app/api/queries_api.py) and the future MCP server (app/mcp/server.py)
call this service — neither duplicates the logic.

Pipeline (for each query):
  1. Retrieve the top-n chunks using HybridRetriever (vector + FTS + RRF)
  2. Resolve which document to use as the abbreviation source:
       a. bundle_id in request → use that bundle's master document's abbreviations
       b. document_id in request + doc is in a bundle → use bundle master's abbreviations
       c. document_id in request + doc is standalone → use that doc's abbreviations
       d. Neither set → merge abbreviations from the retrieved chunks' doc IDs
  3. Build the system prompt (global glossary + document abbreviations + optional bundle context)
  4. Render a template if template_key is provided; otherwise use the raw query
  5. Build the user message (formatted excerpts + question/template)
  6. Call the LLM — blocking (query) or streaming (stream_query)
  7. Return QueryResponse or yield SSE-formatted event strings

Bundle context (step 3):
  When a bundle query is made, the system prompt includes a "BUNDLE SUPPORTING DOCUMENTS"
  section that lists each supporting document's role + description. This gives Claude
  the provenance context it needs to interpret citations from supporting documents correctly.

Why get abbreviations from the master doc only for bundle queries?
  SIP filings have one shared abbreviation section in the master document that applies
  to all appendices and supporting documents. Merging abbreviations from multiple docs
  can cause conflicts. Always using the master doc prevents that.
"""

import json
import logging
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from shared.config import settings
from shared.models.schemas import QueryRequest, QueryResponse, SourceChunk, UsageInfo
from query.domain_context import format_document_abbreviations, format_glossary, format_program_context
from query.prompts import build_system_prompt, build_user_message
from query.templates import render_template

if TYPE_CHECKING:
    from shared.db.vector_store import PGVectorStore
    from query.llm import BaseLLM
    from query.retriever import HybridRetriever

logger = logging.getLogger(__name__)

# Multi-stage citation extraction:
#   Stage A: match [Excerpt(s) ...] bracket and capture everything inside it so
#            multi-number forms ("12, 13", "12 and 13", "12/13") are handled by
#            extracting every \d+ from the captured bracket content.
#   Stage B: match bare (#source-N) anchors the model occasionally emits.
#   Stage C: match ]](#source-N) — markdown link variant where the model wraps
#            a citation in [text](#source-N).
#   Stage D: match bare "p. X" or "p. X–Y" page references the model emits
#            without any #source-N anchor, and resolve them to source indices
#            using a page-number reverse index.
_EXCERPT_BRACKET_RE = re.compile(r'\[Excerpts?\s+([^\]]+)\]', re.IGNORECASE)
_SOURCE_ANCHOR_RE = re.compile(r'\(#source-(\d+)\)', re.IGNORECASE)
_MARKDOWN_SOURCE_RE = re.compile(r'\]\(#source-(\d+)\)', re.IGNORECASE)
_BARE_PAGE_RE = re.compile(r'(?<!\[)(?<!\()p{1,2}\.\s+(\d+)(?:[–\-](\d+))?', re.IGNORECASE)

# Matches the <citations>...</citations> block emitted after the answer.
_CITATIONS_BLOCK_RE = re.compile(
    r'\s*<citations>\s*(.*?)\s*</citations>\s*',
    re.DOTALL | re.IGNORECASE,
)
# Matches a single line inside the <citations> block: [Excerpt N]: "quoted text"
_CITATION_LINE_RE = re.compile(
    r'\[Excerpt\s+(\d+)\]\s*:\s*"(.+?)"',
    re.IGNORECASE,
)


def _strip_citations_block(answer: str) -> tuple[str, str | None]:
    """Strip the <citations> block from the answer, returning (clean_answer, raw_block)."""
    m = _CITATIONS_BLOCK_RE.search(answer)
    if not m:
        return answer, None
    clean = answer[:m.start()] + answer[m.end():]
    return clean.rstrip(), m.group(1)


def _parse_citation_quotes(
    raw_block: str | None,
    sources: list[SourceChunk],
) -> dict[int, str]:
    """
    Parse the <citations> block content into {0-indexed source index: quoted_text}.

    Validates each quote against the chunk's text using word overlap. At least 75%
    of the quote's words must appear in the chunk to pass validation. This catches
    hallucinated quotes while tolerating minor rephrasing, punctuation differences,
    or word order changes that Claude sometimes introduces even when instructed to
    copy verbatim.
    """
    if not raw_block:
        return {}

    quotes: dict[int, str] = {}
    for line_match in _CITATION_LINE_RE.finditer(raw_block):
        excerpt_num = int(line_match.group(1))
        quoted_text = line_match.group(2).strip()
        idx = excerpt_num - 1  # Convert 1-indexed to 0-indexed

        if idx < 0 or idx >= len(sources):
            logger.debug(
                "_parse_citation_quotes: excerpt %d out of bounds (have %d sources), skipping",
                excerpt_num, len(sources),
            )
            continue

        # Validate: at least 75% of the quote's words must appear in the chunk.
        chunk_words = set(re.findall(r'\w+', sources[idx].text.lower()))
        quote_words = re.findall(r'\w+', quoted_text.lower())
        if not quote_words:
            continue
        overlap = sum(1 for w in quote_words if w in chunk_words)
        ratio = overlap / len(quote_words)
        if ratio < 0.75:
            logger.debug(
                "_parse_citation_quotes: quote for excerpt %d has only %.0f%% word overlap, discarding",
                excerpt_num, ratio * 100,
            )
            continue

        quotes[idx] = quoted_text

    logger.info("_parse_citation_quotes: validated %d/%d quotes",
                len(quotes), len(list(_CITATION_LINE_RE.finditer(raw_block))))
    return quotes


def _parse_cited_excerpts(
    answer: str,
    sources: list[SourceChunk],
) -> tuple[str, list[SourceChunk]]:
    """
    Parse citations from the answer: strip the <citations> block, extract
    verbatim quotes, filter to only cited sources, and attach quoted_text.

    Returns (clean_answer, used_sources) where clean_answer has the <citations>
    block removed and each used source has quoted_text populated when available.

    Safe fallback: if no citations are found — either because Claude didn't
    follow the format or the answer is a "no information found" reply — all
    sources are returned so the lawyer always has access to the full evidence set.
    """
    # Strip and parse the <citations> block.
    clean_answer, raw_block = _strip_citations_block(answer)
    quotes = _parse_citation_quotes(raw_block, sources)

    # Extract cited excerpt numbers from the answer text.
    matches: list[str] = []

    # Stage A: extract all digit sequences from every [Excerpt(s) ...] bracket.
    for bracket_match in _EXCERPT_BRACKET_RE.finditer(clean_answer):
        matches.extend(re.findall(r'\d+', bracket_match.group(1)))

    # Stage B: bare (#source-N) anchors.
    for anchor_match in _SOURCE_ANCHOR_RE.finditer(clean_answer):
        matches.append(anchor_match.group(1))

    # Stage C: markdown link variant ]](#source-N).
    for md_match in _MARKDOWN_SOURCE_RE.finditer(clean_answer):
        matches.append(md_match.group(1))

    # Stage D: bare "p. X" or "p. X–Y" page references without #source-N.
    # Build a page→source reverse index and resolve each bare page reference.
    if sources:
        page_index: dict[int, list[int]] = {}  # page_number → [1-based excerpt indices]
        for i, src in enumerate(sources):
            for pg in src.page_numbers:
                page_index.setdefault(pg, []).append(i + 1)

        for page_match in _BARE_PAGE_RE.finditer(clean_answer):
            start_pg = int(page_match.group(1))
            end_pg = int(page_match.group(2)) if page_match.group(2) else None

            candidates = page_index.get(start_pg, [])
            if len(candidates) == 1:
                matches.append(str(candidates[0]))
            elif len(candidates) > 1 and end_pg is not None:
                # Disambiguate with end page
                filtered = [
                    idx for idx in candidates
                    if end_pg in sources[idx - 1].page_numbers
                ]
                if len(filtered) == 1:
                    matches.append(str(filtered[0]))

    if not matches:
        logger.warning(
            "_parse_cited_excerpts: no citation markers in answer; returning all %d sources",
            len(sources),
        )
        return clean_answer, sources

    # Convert 1-indexed excerpt numbers to 0-indexed positions; deduplicate.
    cited_indices = {int(n) - 1 for n in matches}

    used: list[SourceChunk] = []
    for i, s in enumerate(sources):
        if i in cited_indices:
            if i in quotes:
                s = s.model_copy(update={"quoted_text": quotes[i]})
            used.append(s)

    if not used:
        logger.warning(
            "_parse_cited_excerpts: cited indices %s are all out of bounds (only %d sources); "
            "returning all sources",
            cited_indices,
            len(sources),
        )
        return clean_answer, sources

    logger.info(
        "_parse_cited_excerpts: %d/%d sources cited, %d with quotes",
        len(used),
        len(sources),
        sum(1 for s in used if s.quoted_text),
    )
    return clean_answer, used


def _build_bundle_context(
    bundle_id: str,
    vector_store: "PGVectorStore",
) -> str | None:
    """
    Build the 'BUNDLE SUPPORTING DOCUMENTS' block for the system prompt.

    Iterates over supporting documents in the bundle and formats their
    role + description so Claude understands the provenance of each document.

    Args:
        bundle_id:    The bundle being queried.
        vector_store: Used to look up bundle document metadata.

    Returns:
        Formatted multi-line string listing each supporting document's context,
        or None if the bundle has no supporting documents with descriptions.
    """
    bundle = vector_store.get_bundle(bundle_id)
    if bundle is None:
        return None

    lines: list[str] = []
    for entry in bundle.documents:
        # Include any document with a role or description (supporting + appendices)
        if entry.role or entry.description:
            role_label = entry.role or entry.filename
            if entry.description:
                lines.append(f"- {role_label}: {entry.description}")
            else:
                lines.append(f"- {role_label}")

    return "\n".join(lines) if lines else None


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
        vector_store: "PGVectorStore",
    ) -> None:
        self._retriever = retriever
        self._llm_client = llm_client
        self._vector_store = vector_store

    # ── Abbreviation resolution ────────────────────────────────────────────────

    def _resolve_abbreviations(
        self,
        request: QueryRequest,
        sources: list[SourceChunk],
    ) -> dict[str, str]:
        """
        Determine which abbreviations to inject into the system prompt.

        Resolution order:
          1. bundle_id in request → use the bundle's master document's abbreviations
          2. document_id in request → if the doc is in a bundle, use that bundle's
             master's abbreviations; otherwise use the doc's own abbreviations
          3. Neither → merge abbreviations from the documents represented in results
          4. In a bundle but no master designated → no abbreviations (logs warning)

        Args:
            request: The incoming query request.
            sources: Retrieved chunks (used as fallback when no explicit scope).

        Returns:
            Dict of abbreviation → definition.
        """
        if request.bundle_id:
            master_id = self._vector_store.get_bundle_master_document_id(request.bundle_id)
            if master_id is None:
                logger.warning(
                    "_resolve_abbreviations: bundle %r has no master document — "
                    "no abbreviations will be injected",
                    request.bundle_id,
                )
                return {}
            return self._vector_store.get_document_abbreviations(master_id)

        if request.document_id:
            bundle_id = self._vector_store.get_document_bundle_id(request.document_id)
            if bundle_id:
                master_id = self._vector_store.get_bundle_master_document_id(bundle_id)
                if master_id:
                    return self._vector_store.get_document_abbreviations(master_id)
                # Bundle exists but no master — fall through to doc's own abbreviations
            return self._vector_store.get_document_abbreviations(request.document_id)

        # Cross-document query: merge from retrieved docs for relevance
        doc_ids = list({chunk.document_id for chunk in sources})
        return self._vector_store.get_documents_abbreviations(doc_ids)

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
        abbreviations = self._resolve_abbreviations(request, sources)

        # Resolve bundle program for program-aware glossary and context injection.
        program: str | None = None
        if request.bundle_id:
            bundle = self._vector_store.get_bundle(request.bundle_id)
            if bundle:
                program = bundle.program

        glossary_text = format_glossary(program)
        abbrev_text = format_document_abbreviations(abbreviations)
        prog_context = format_program_context(program)

        # Build the bundle context block for supporting documents (bundle queries only)
        bundle_context: str | None = None
        if request.bundle_id:
            bundle_context = _build_bundle_context(request.bundle_id, self._vector_store)

        system_prompt = build_system_prompt(
            glossary_text, abbrev_text, bundle_context, program_context=prog_context
        )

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
            bundle_id=request.bundle_id,
        )

        system_prompt, user_message = self._prepare(request, sources)
        answer = self._llm_client.query(system_prompt, user_message)

        answer, used_sources = _parse_cited_excerpts(answer, sources)

        usage_info: UsageInfo | None = None
        if settings.show_cost_in_ui:
            u = self._llm_client.last_call_usage
            usage_info = UsageInfo(
                cost_usd=u.cost_usd,
                prompt_tokens=u.prompt_tokens,
                completion_tokens=u.completion_tokens,
                cache_read_tokens=u.cache_read_tokens,
                cache_write_1h_tokens=u.cache_write_1h_tokens,
                cache_write_5m_tokens=u.cache_write_5m_tokens,
            )

        logger.info(
            "QueryService.query: query=%r doc_id=%s bundle_id=%s → %d/%d sources cited, %d answer chars",
            request.query[:60],
            request.document_id,
            request.bundle_id,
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
            bundle_id=request.bundle_id,
            usage=usage_info,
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
            bundle_id=request.bundle_id,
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
        full_answer, used_sources = _parse_cited_excerpts(full_answer, sources)
        used_data = [s.model_dump() for s in used_sources]
        yield f"data: {json.dumps({'type': 'sources_filter', 'sources': used_data})}\n\n"

        if settings.show_cost_in_ui:
            u = self._llm_client.last_call_usage
            yield f"data: {json.dumps({'type': 'usage', 'cost_usd': u.cost_usd, 'prompt_tokens': u.prompt_tokens, 'completion_tokens': u.completion_tokens, 'cache_read_tokens': u.cache_read_tokens, 'cache_write_1h_tokens': u.cache_write_1h_tokens, 'cache_write_5m_tokens': u.cache_write_5m_tokens})}\n\n"

        yield 'data: {"type": "done"}\n\n'

        logger.info(
            "QueryService.stream_query: query=%r doc_id=%s bundle_id=%s → %d/%d sources cited",
            request.query[:60],
            request.document_id,
            request.bundle_id,
            len(used_sources),
            len(sources),
        )
