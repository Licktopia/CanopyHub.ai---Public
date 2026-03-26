"""
Tool implementations for the agentic query loop.

Each public function corresponds to one tool that AgentService can call.
Dependencies (retriever, vector_store, mutable per-request state) are passed
as explicit parameters so the functions are testable in isolation without
instantiating AgentService.

Mutable state lists/sets (all_sources, queries_run, sections_retrieved) are
mutated in-place to keep the calling code in AgentService._execute_tool clean.
"""

from typing import TYPE_CHECKING, Any

from shared.models.schemas import ChunkType, SourceChunk

if TYPE_CHECKING:
    from shared.db.vector_store import PGVectorStore
    from shared.models.schemas import DocumentChunk
    from query.retriever import HybridRetriever


def _doc_chunk_to_source(chunk: "DocumentChunk") -> SourceChunk:
    """Convert a DocumentChunk (from vector store page lookup) to a SourceChunk."""
    m = chunk.metadata
    return SourceChunk(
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


def format_page_info(chunk: "SourceChunk") -> str:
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


def format_query_log(queries_run: list[str]) -> str:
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
    if not queries_run:
        return ""
    n = len(queries_run)
    lines = [
        f"\n[SESSION QUERY LOG — {n} query_documents call(s) completed. "
        "Do NOT repeat these searches or close variants:"
    ]
    for i, q in enumerate(queries_run):
        lines.append(f"  {i + 1}. \"{q}\"")
    lines.append(
        "If you have sufficient evidence to answer the question, "
        "write your final answer now without calling any more tools.]"
    )
    return "\n".join(lines)


def build_result_summary(tool_name: str, result_str: str, excerpt_count: int) -> str:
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
    elif tool_name == "query_section":
        noun = "excerpt" if excerpt_count == 1 else "excerpts"
        return f"Found {excerpt_count} {noun} in section"
    elif tool_name == "calculate":
        # Show the result directly — it's short and informative
        return result_str if "=" in result_str else "Calculated"
    elif tool_name in ("get_pages", "get_page"):
        return "Retrieved page text"
    elif tool_name == "get_surrounding_context":
        return "Retrieved surrounding context"
    return "Done"


def tool_query_documents(
    query: str,
    n_results: int,
    document_id: str | None,
    bundle_id: str | None,
    retriever: "HybridRetriever",
    all_sources: "list[SourceChunk]",
    queries_run: list[str],
    document_ids: list[str] | None = None,
    top_k_rerank: int | None = None,
    langfuse_parent: Any = None,
) -> tuple[str, int]:
    """
    Run hybrid retrieval and return globally-numbered excerpts.

    New chunks are appended to all_sources (deduped by chunk_id).
    Excerpt numbers are globally continuous across all query_documents calls
    in a single agent session, so Claude can cite any excerpt in its final answer.

    Args:
        query:        The search query.
        n_results:    Number of results to request (clamped to 1–15).
        document_id:  Optional document scope override.
        bundle_id:    Optional bundle scope override.
        retriever:    Hybrid retriever instance.
        all_sources:  Mutable list of accumulated SourceChunks — extended in-place.
        queries_run:  Mutable list of query strings — appended in-place.
        document_ids: Optional explicit list of document IDs (multi-doc scope).

    Returns:
        (formatted_excerpts_string, count_of_new_chunks)
    """
    n_results = max(1, min(n_results, 15))

    # Track the query immediately — before retrieval — so it appears in the
    # session log even when the result is empty or fully deduplicated.
    queries_run.append(query)
    query_log = format_query_log(queries_run)

    chunks = retriever.retrieve(
        query=query,
        n_results=n_results,
        document_id=document_id,
        bundle_id=bundle_id,
        document_ids=document_ids,
        top_k_rerank=top_k_rerank,
        langfuse_parent=langfuse_parent,
    )

    # Deduplicate: only add chunks not already in all_sources
    existing_ids = {s.chunk_id for s in all_sources}
    new_chunks = [c for c in chunks if c.chunk_id not in existing_ids]

    if not new_chunks:
        return (
            "No new excerpts found — all relevant results were already retrieved "
            f"in a previous query_documents call. Try a substantially different "
            f"search query if you need additional information.{query_log}",
            0,
        )

    # Assign globally continuous excerpt numbers
    start_num = len(all_sources) + 1
    all_sources.extend(new_chunks)
    end_num = len(all_sources)

    # Format with the same header style as the regular query pipeline
    parts: list[str] = []
    for i, chunk in enumerate(new_chunks, start=start_num):
        page_info = format_page_info(chunk)
        section = f" | Section: {chunk.section_title}" if chunk.section_title else ""
        header = f"[Excerpt {i} | Document: {chunk.document_name}{page_info}{section}]"
        parts.append(f"{header}\n{chunk.text}")

    count = len(new_chunks)
    range_label = f"{start_num}–{end_num}" if count > 1 else str(start_num)
    header_line = f"Found {count} new excerpt(s) (Excerpt{' ' + range_label}):\n\n"
    result_text = header_line + "\n\n---\n\n".join(parts) + query_log
    return result_text, count


def tool_query_section(
    query: str,
    document_id: str,
    start_page: int,
    end_page: int,
    n_results: int,
    retriever: "HybridRetriever",
    all_sources: "list[SourceChunk]",
    queries_run: list[str],
    top_k_rerank: int | None = None,
    langfuse_parent: Any = None,
) -> tuple[str, int]:
    """
    Search within a specific page range of a document.

    Runs the normal hybrid retrieval pipeline scoped to a single document,
    then post-filters to chunks whose pages overlap the specified range.
    This gives section-level precision without requiring a new DB query path.

    Args:
        query:        The search query.
        document_id:  Document to search within.
        start_page:   First PDF page of the section (inclusive).
        end_page:     Last PDF page of the section (inclusive).
        n_results:    Number of results to return (clamped to 1–15).
        retriever:    Hybrid retriever instance.
        all_sources:  Mutable list of accumulated SourceChunks — extended in-place.
        queries_run:  Mutable list of query strings — appended in-place.
        top_k_rerank: Override for reranker top-k.

    Returns:
        (formatted_excerpts_string, count_of_new_chunks)
    """
    n_results = max(1, min(n_results, 15))

    # Retrieve more than requested so post-filtering still yields enough results.
    # The retriever may return chunks from other sections that we'll discard.
    fetch_multiplier = 3
    raw_chunks = retriever.retrieve(
        query=query,
        n_results=n_results * fetch_multiplier,
        document_id=document_id,
        top_k_rerank=(top_k_rerank * fetch_multiplier) if top_k_rerank else None,
        langfuse_parent=langfuse_parent,
    )

    # Filter to chunks that overlap the section's page range.
    section_chunks = [
        c for c in raw_chunks
        if any(start_page <= p <= end_page for p in c.page_numbers)
    ][:n_results]

    queries_run.append(f"[section p.{start_page}–{end_page}] {query}")
    query_log = format_query_log(queries_run)

    # Deduplicate against existing all_sources
    existing_ids = {s.chunk_id for s in all_sources}
    new_chunks = [c for c in section_chunks if c.chunk_id not in existing_ids]

    if not new_chunks:
        return (
            f"No new excerpts found in pages {start_page}–{end_page} for this query. "
            f"The section may not contain relevant content, or all results were "
            f"already retrieved in a previous call.{query_log}",
            0,
        )

    start_num = len(all_sources) + 1
    all_sources.extend(new_chunks)
    end_num = len(all_sources)

    parts: list[str] = []
    for i, chunk in enumerate(new_chunks, start=start_num):
        page_info = format_page_info(chunk)
        section = f" | Section: {chunk.section_title}" if chunk.section_title else ""
        header = f"[Excerpt {i} | Document: {chunk.document_name}{page_info}{section}]"
        parts.append(f"{header}\n{chunk.text}")

    count = len(new_chunks)
    range_label = f"{start_num}–{end_num}" if count > 1 else str(start_num)
    header_line = (
        f"Found {count} excerpt(s) in section pages {start_page}–{end_page} "
        f"(Excerpt{' ' + range_label}):\n\n"
    )
    return header_line + "\n\n---\n\n".join(parts) + query_log, count


def tool_calculate(expression: str) -> str:
    """
    Safely evaluate a math expression and return the result.

    Uses Python's AST to restrict evaluation to arithmetic operations and
    a small set of safe builtins. Rejects anything that could execute
    arbitrary code (function calls other than whitelisted ones, attribute
    access, imports, etc.).

    Args:
        expression: A math expression string (e.g. "45.2 - 32.1").

    Returns:
        The result as a string, or an error message if evaluation fails.
    """
    import ast
    import operator
    import math

    SAFE_FUNCS = {
        "abs": abs,
        "round": round,
        "min": min,
        "max": max,
        "pow": pow,
        "sqrt": math.sqrt,
        "log": math.log,
        "log10": math.log10,
        "log2": math.log2,
        "exp": math.exp,
        "ceil": math.ceil,
        "floor": math.floor,
    }

    SAFE_OPS = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def _eval(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        elif isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        elif isinstance(node, ast.UnaryOp) and type(node.op) in SAFE_OPS:
            return SAFE_OPS[type(node.op)](_eval(node.operand))
        elif isinstance(node, ast.BinOp) and type(node.op) in SAFE_OPS:
            return SAFE_OPS[type(node.op)](_eval(node.left), _eval(node.right))
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in SAFE_FUNCS:
                args = [_eval(a) for a in node.args]
                return SAFE_FUNCS[node.func.id](*args)
            raise ValueError(f"Unsupported function: {ast.dump(node.func)}")
        raise ValueError(f"Unsupported expression: {ast.dump(node)}")

    try:
        tree = ast.parse(expression.strip(), mode="eval")
        result = _eval(tree)
        # Format: drop trailing .0 for clean integers
        if isinstance(result, float) and result == int(result) and abs(result) < 1e15:
            return f"{expression} = {int(result)}"
        return f"{expression} = {result}"
    except ZeroDivisionError:
        return f"Error: division by zero in '{expression}'"
    except (ValueError, TypeError, SyntaxError) as e:
        return f"Error evaluating '{expression}': {e}"


def tool_list_documents(
    document_id: str | None,
    bundle_id: str | None,
    vector_store: "PGVectorStore",
    document_ids: list[str] | None = None,
) -> str:
    """
    Return a formatted list of documents visible in the current scope.

    When scoped to a single document, returns only that document.
    When scoped to a bundle, returns only the bundle's member documents.
    When scoped to an explicit list (multi-doc scope), returns those documents.
    When unscoped (cross-corpus), returns all indexed documents.

    This mirrors the scope applied by query_documents so Claude only sees
    documents it can actually search in the current session.

    Args:
        document_id:  Request-level document scope, or None.
        bundle_id:    Request-level bundle scope, or None.
        vector_store: Repository for document metadata lookups.
        document_ids: Explicit list of document IDs (multi-doc scope), or None.

    Returns:
        Human-readable list, or a notice if no documents are in scope.
    """
    all_records = vector_store.list_documents()

    if document_id:
        records = [r for r in all_records if r.document_id == document_id]
    elif bundle_id:
        bundle_doc_ids = set(vector_store.get_bundle_document_ids(bundle_id))
        records = [r for r in all_records if r.document_id in bundle_doc_ids]
    elif document_ids:
        id_set = set(document_ids)
        records = [r for r in all_records if r.document_id in id_set]
    else:
        records = all_records

    if not records:
        return "No documents are currently indexed in this scope."

    # Single query for all bundle memberships rather than one per document.
    doc_ids = [r.document_id for r in records]
    bundle_map = vector_store.get_bundle_membership_for_documents(doc_ids)

    lines = ["Documents in scope:\n"]
    for rec in records:
        bundle_info = ""
        if rec.document_id in bundle_map:
            bid, bundle_role, role = bundle_map[rec.document_id]
            role_label = role or bundle_role or "unknown"
            bundle_info = f" [Bundle: {bid[:8]}…, Role: {role_label}]"
        lines.append(
            f"- {rec.filename} | ID: {rec.document_id} | "
            f"Pages: {rec.page_count} | "
            f"Chunks: {rec.chunk_count}{bundle_info}"
        )
    return "\n".join(lines)


def tool_get_document_sections(
    document_id: str,
    vector_store: "PGVectorStore",
    sections_retrieved: set[str],
) -> str:
    """
    Return a formatted section outline for a document.

    Args:
        document_id:        The document to retrieve sections for.
        vector_store:       Repository for section metadata lookups.
        sections_retrieved: Mutable set of already-fetched doc_ids — updated in-place.

    Returns:
        Markdown table of sections with page ranges, or a not-found notice.
    """
    _SECTION_CAP = 25  # keep context manageable; a 300-page SIP can have 50+ sections

    # Guard: return a reminder if this document's sections were already fetched.
    # Calling get_document_sections twice for the same document wastes a full turn.
    if document_id in sections_retrieved:
        return (
            f"Section outline for document {document_id} was already retrieved earlier "
            "in this session. Use query_documents to search within specific sections "
            "rather than calling get_document_sections again."
        )
    sections_retrieved.add(document_id)

    sections = vector_store.get_document_sections(document_id)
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
        lines.append(
            f"\n(Showing first {_SECTION_CAP} sections. "
            "Use query_documents to search within specific sections.)"
        )

    return "\n".join(lines)


def _chunks_to_text(chunks: list) -> str:
    """Deduplicate and concatenate chunk texts in order."""
    seen: set[str] = set()
    parts: list[str] = []
    for chunk in chunks:
        cid = chunk.metadata.chunk_id
        if cid not in seen:
            seen.add(cid)
            parts.append(chunk.text)
    return "\n\n".join(parts)


def tool_get_pages(
    document_id: str,
    start_page: int,
    end_page: int,
    vector_store: "PGVectorStore",
) -> tuple[str, list[SourceChunk]]:
    """
    Return text for a page range interpreted two ways: as PDF page indices and
    as the document's printed page numbers.

    Many documents have front matter (cover pages, TOC) that shifts printed page
    numbers away from PDF page indices. Both lookups are returned when they differ
    so the caller can choose the appropriate one.

    Args:
        document_id:  The document to retrieve pages from.
        start_page:   First page number (inclusive).
        end_page:     Last page number (inclusive). Same as start_page for single page.
        vector_store: Repository for chunk lookups.

    Returns:
        (text, source_chunks) — text for the LLM tool result, and SourceChunks
        to append to _all_sources for citation tracking.
    """
    if end_page < start_page:
        start_page, end_page = end_page, start_page
    max_range = 5
    if end_page - start_page >= max_range:
        return (
            f"Page range too large ({end_page - start_page + 1} pages). "
            f"Maximum is {max_range} pages per call. "
            "Use query_section with a targeted query for larger ranges — it returns "
            "relevant excerpts without dumping all page text into context.",
            [],
        )

    # Gather chunks across all pages in the range, deduplicating by chunk_id
    all_pdf_chunks: list = []
    all_doc_chunks_list: list = []
    seen_pdf: set[str] = set()
    seen_doc: set[str] = set()

    for page_num in range(start_page, end_page + 1):
        for c in vector_store.get_chunks_by_page(document_id, page_num):
            if c.metadata.chunk_id not in seen_pdf:
                seen_pdf.add(c.metadata.chunk_id)
                all_pdf_chunks.append(c)
        for c in vector_store.get_chunks_by_doc_page(document_id, str(page_num)):
            if c.metadata.chunk_id not in seen_doc:
                seen_doc.add(c.metadata.chunk_id)
                all_doc_chunks_list.append(c)

    if not all_pdf_chunks and not all_doc_chunks_list:
        page_label = str(start_page) if start_page == end_page else f"{start_page}–{end_page}"
        return (
            f"No content found for page(s) {page_label} of document {document_id!r}. "
            "The pages may not exist or the document may not be indexed.",
            [],
        )

    doc_name = (all_pdf_chunks or all_doc_chunks_list)[0].metadata.document_name
    is_single = start_page == end_page
    page_label = str(start_page) if is_single else f"{start_page}–{end_page}"
    page_word = "Page" if is_single else "Pages"
    sections: list[str] = []

    # Collect unique chunks for SourceChunk conversion
    unique_chunks: list = []
    seen_all: set[str] = set()

    if seen_pdf == seen_doc:
        header = f"[{page_word} {page_label} — {doc_name}]"
        sections.append(header + "\n" + _chunks_to_text(all_pdf_chunks))
        for c in all_pdf_chunks:
            if c.metadata.chunk_id not in seen_all:
                seen_all.add(c.metadata.chunk_id)
                unique_chunks.append(c)
    else:
        if all_pdf_chunks:
            header = f"[PDF {page_word} {page_label} — {doc_name}]"
            sections.append(header + "\n" + _chunks_to_text(all_pdf_chunks))
            for c in all_pdf_chunks:
                if c.metadata.chunk_id not in seen_all:
                    seen_all.add(c.metadata.chunk_id)
                    unique_chunks.append(c)
        if all_doc_chunks_list:
            if is_single:
                pdf_page = all_doc_chunks_list[0].metadata.page_numbers[0] if all_doc_chunks_list[0].metadata.page_numbers else "?"
                header = f"[Document Page {page_label} = PDF Page {pdf_page} — {doc_name}]"
            else:
                header = f"[Document {page_word} {page_label} — {doc_name}]"
            sections.append(header + "\n" + _chunks_to_text(all_doc_chunks_list))
            for c in all_doc_chunks_list:
                if c.metadata.chunk_id not in seen_all:
                    seen_all.add(c.metadata.chunk_id)
                    unique_chunks.append(c)

    source_chunks = [_doc_chunk_to_source(c) for c in unique_chunks]
    return "\n\n---\n\n".join(sections), source_chunks


def tool_get_surrounding_context(
    excerpt_number: int,
    all_sources: list[SourceChunk],
    vector_store: "PGVectorStore",
) -> tuple[str, list[SourceChunk]]:
    """
    Return the full context window surrounding a previously retrieved excerpt.

    Fetches three page zones from the same document, in reading order:
      1. All chunks on the page before the excerpt's first page
      2. All other chunks on the excerpt's own page(s), excluding the source chunk
      3. All chunks on the page after the excerpt's last page

    This gives Claude the complete local context around an excerpt that cut off
    mid-thought, including tables and figure descriptions on adjacent pages.
    Figure/table description chunks have a different chunk_id scheme from text
    chunks, but they carry page_numbers and are returned correctly by page lookup.

    Args:
        excerpt_number: The excerpt number from a previous query_documents call
                        (e.g. "Excerpt 3" → excerpt_number=3).
        all_sources:    The accumulated SourceChunks from this agent session.
        vector_store:   Repository for chunk lookups.

    Returns:
        (text, source_chunks) — text for the LLM tool result, and SourceChunks
        to append to _all_sources for citation tracking.
    """
    if excerpt_number < 1 or excerpt_number > len(all_sources):
        return (
            f"Excerpt {excerpt_number} does not exist. "
            f"Valid excerpt numbers are 1 to {len(all_sources)}.",
            [],
        )

    source = all_sources[excerpt_number - 1]
    document_id = source.document_id
    page_numbers = source.page_numbers

    if not page_numbers:
        return (
            f"Excerpt {excerpt_number} has no page number metadata — "
            "cannot retrieve surrounding context.",
            [],
        )

    min_page = min(page_numbers)
    max_page = max(page_numbers)
    source_chunk_id = source.chunk_id

    # Track all retrieved DocumentChunks for conversion to SourceChunks
    all_doc_chunks: list = []
    seen_ids: set[str] = set()

    def _collect(chunks: list) -> None:
        """Collect unique chunks for _all_sources tracking."""
        for c in chunks:
            cid = c.metadata.chunk_id
            if cid != source_chunk_id and cid not in seen_ids:
                seen_ids.add(cid)
                all_doc_chunks.append(c)

    # Zone 1: chunks on the page before the excerpt
    preceding_parts: list[str] = []
    if min_page > 1:
        prev_chunks = vector_store.get_chunks_by_page(document_id, min_page - 1)
        preceding_parts = [c.text for c in prev_chunks]
        _collect(prev_chunks)

    # Zone 2: other chunks on the excerpt's own page(s), excluding the source chunk
    same_page_parts: list[str] = []
    seen_same: set[str] = set()
    for page in range(min_page, max_page + 1):
        for c in vector_store.get_chunks_by_page(document_id, page):
            if c.metadata.chunk_id != source_chunk_id and c.metadata.chunk_id not in seen_same:
                seen_same.add(c.metadata.chunk_id)
                same_page_parts.append(c.text)
        # Collect all page chunks (including source chunk page — _collect dedupes)
        _collect(vector_store.get_chunks_by_page(document_id, page))

    # Zone 3: chunks on the page after the excerpt
    next_chunks = vector_store.get_chunks_by_page(document_id, max_page + 1)
    following_parts: list[str] = [c.text for c in next_chunks]
    _collect(next_chunks)

    if not preceding_parts and not same_page_parts and not following_parts:
        page_desc = f"page {min_page}" if min_page == max_page else f"pages {min_page}–{max_page}"
        return (
            f"No surrounding context found for Excerpt {excerpt_number} "
            f"({source.document_name}, PDF {page_desc}). "
            "It may be at the start or end of the document.",
            [],
        )

    page_desc = f"page {min_page}" if min_page == max_page else f"pages {min_page}–{max_page}"
    result_parts = [
        f"[Surrounding context for Excerpt {excerpt_number} — "
        f"{source.document_name}, PDF {page_desc}]"
    ]

    if preceding_parts:
        result_parts.append(f"\n[PDF page {min_page - 1} — preceding]")
        result_parts.append("\n\n".join(preceding_parts))

    if same_page_parts:
        same_page_desc = f"page {min_page}" if min_page == max_page else f"pages {min_page}–{max_page}"
        result_parts.append(f"\n[PDF {same_page_desc} — other chunks on same page]")
        result_parts.append("\n\n".join(same_page_parts))

    if following_parts:
        result_parts.append(f"\n[PDF page {max_page + 1} — following]")
        result_parts.append("\n\n".join(following_parts))

    source_chunks = [_doc_chunk_to_source(c) for c in all_doc_chunks]
    return "\n\n".join(result_parts), source_chunks


def tool_list_entities(
    entity_type: str | None,
    document_id: str | None,
    bundle_id: str | None,
    vector_store: "PGVectorStore",
) -> str:
    """
    Return a formatted list of named entities from the pre-built entity index.

    Reads the document registry directly — no LLM call, no vector search.
    Results are grouped by entity_type and sorted by mention count so the
    most prominent entities appear first within each category.

    Args:
        entity_type:  Optional filter to a single entity type (e.g. "facilities").
        document_id:  Optional document scope.
        bundle_id:    Optional bundle scope.
        vector_store: Repository for entity index lookups.

    Returns:
        Human-readable entity list, or a not-found / not-extracted notice.
    """
    entries = vector_store.list_entities(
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
