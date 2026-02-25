"""
Prompt assembly for SIP document analysis queries.

The full prompt sent to the LLM is assembled from three layers:

  1. Role + citation rules (loaded from data/domain/system_prompt.txt) — Claude's
     expertise, what it is allowed to say, and the citation format it must follow.
     This file is the primary place for the lawyer to tune Claude's behaviour.

  2. Domain context (injected at query time) — the global regulatory glossary
     (BART, Four-Factor Analysis, etc.) from domain_context.py, plus any
     document-specific abbreviations fetched from the registry. Both are
     embedded in the system prompt so Claude has vocabulary before reading
     the excerpts.

  3. User message (dynamic per query) — retrieved document excerpts formatted
     with source markers, followed by the user's question (or a rendered
     template from templates.py).

Keeping prompt assembly here means:
  - The LLM client (llm.py) stays thin — it only handles API calls.
  - The query service can unit-test prompt construction without hitting the API.
  - Prompt tweaks don't require touching multiple files.

Citation format enforced by the rules:
  [Page X] "quoted text"
  where X is the printed document page number (doc_page_number), not PDF page.
"""

import logging
from pathlib import Path

from app.models.schemas import SourceChunk

logger = logging.getLogger(__name__)

# ── System prompt base ─────────────────────────────────────────────────────────

# The lawyer-editable role description and rules live here.
# Edit this file to change how Claude approaches SIP document analysis.
# Restart the server to pick up changes.
_SYSTEM_PROMPT_PATH = Path(__file__).parent.parent.parent / "data" / "prompts" / "system_prompt.txt"

# Module-level cache — loaded once at first call, reused on every query.
_system_prompt_base: str | None = None


def _load_system_prompt() -> str:
    """
    Load the system prompt base text from data/prompts/system_prompt.txt.

    Cached at module level after first load so file I/O happens once per
    server process (same pattern as domain_context._load_glossary).

    Raises:
        RuntimeError: If the file is missing or unreadable. The server will
                      not start cleanly without a valid system prompt.
    """
    global _system_prompt_base
    if _system_prompt_base is not None:
        return _system_prompt_base

    if not _SYSTEM_PROMPT_PATH.exists():
        raise RuntimeError(
            f"System prompt file not found: {_SYSTEM_PROMPT_PATH}\n"
            "Expected at data/prompts/system_prompt.txt relative to the project root."
        )

    _system_prompt_base = _SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").strip()
    logger.info("Loaded system prompt from %s", _SYSTEM_PROMPT_PATH)
    return _system_prompt_base


# Dynamic sections appended in Python — these are plumbing, not lawyer content.
_DOMAIN_REFERENCE_SECTION = "\n\nDOMAIN REFERENCE:\n{domain_glossary}"
_ABBREVIATIONS_SECTION = "\n\nDOCUMENT-SPECIFIC ABBREVIATIONS:\n{document_abbreviations}"
_BUNDLE_CONTEXT_SECTION = "\n\nRELATED DOCUMENTS IN THIS FILING:\nThe following documents are part of the same SIP proceeding and may be cited in the excerpts below:\n{bundle_context}"


def build_system_prompt(
    domain_glossary: str,
    document_abbreviations: str = "",
    bundle_context: str | None = None,
) -> str:
    """
    Assemble the system prompt from the role/rules file plus dynamic context.

    The base text (role description + RULES) is loaded from
    data/domain/system_prompt.txt. The domain glossary, document abbreviations,
    and optional bundle context are appended as separate sections so the lawyer
    can edit the base text without touching Python code.

    The domain_glossary and document_abbreviations strings come from
    domain_context.format_glossary() and domain_context.format_document_abbreviations()
    respectively. Keeping them as strings (not raw dicts) means this function
    is easy to test without loading files.

    Args:
        domain_glossary:        Formatted global glossary text. Pass an empty
                                string if the glossary is unavailable.
        document_abbreviations: Formatted per-document abbreviation text. Pass
                                an empty string if there are no document-specific
                                abbreviations (e.g. standalone query with no
                                registered abbreviations).
        bundle_context:         Optional pre-formatted block describing each
                                supporting document's role and description.
                                Injected so Claude knows the provenance of
                                each cited document. Pass None for non-bundle queries.

    Returns:
        Complete system prompt string ready to pass as the "system" role message.
    """
    base = _load_system_prompt()

    domain_section = _DOMAIN_REFERENCE_SECTION.format(
        domain_glossary=domain_glossary or "(none)"
    )

    abbrev_section = ""
    if document_abbreviations:
        abbrev_section = _ABBREVIATIONS_SECTION.format(
            document_abbreviations=document_abbreviations
        )

    bundle_section = ""
    if bundle_context:
        bundle_section = _BUNDLE_CONTEXT_SECTION.format(bundle_context=bundle_context)

    return base + domain_section + abbrev_section + bundle_section


# ── Chunk formatting ───────────────────────────────────────────────────────────

def format_chunks_for_prompt(sources: list[SourceChunk]) -> str:
    """
    Format retrieved source chunks into the document excerpts block.

    Each chunk gets a source marker header so Claude knows exactly which
    document and page each passage came from when writing citations:

        [Excerpt 1 | Document: Hawaii SIP | Page 8 (PDF p.23) | Section: Chapter 2]
        <chunk text>

    Why in the user message, not the system prompt?
    The retrieved context changes with every query, so it belongs in the user
    turn. This also keeps token counting straightforward — the system prompt
    size is stable and the variable cost comes from the user message.

    Args:
        sources: SourceChunk objects from HybridRetriever, most relevant first.
                 The ordering is preserved — Claude sees the most relevant
                 excerpts first.

    Returns:
        Multi-chunk formatted string separated by "---" dividers, or a
        "no excerpts" notice if the list is empty (so Claude can say it lacks
        sufficient context rather than hallucinating).
    """
    if not sources:
        return "No document excerpts were retrieved for this query."

    parts: list[str] = []
    for i, chunk in enumerate(sources, start=1):
        page_info = _format_page_info(chunk)
        section = f" | Section: {chunk.section_title}" if chunk.section_title else ""
        # Annotate AI-generated content types so Claude knows the provenance.
        # table_description and figure_description are Claude Vision outputs, not
        # verbatim document text — worth flagging so the LLM treats them accordingly.
        type_label = ""
        if chunk.chunk_type == "table_description":
            type_label = " | Type: Table (AI-generated description)"
        elif chunk.chunk_type == "figure_description":
            type_label = " | Type: Figure (AI-generated description)"
        header = f"[Excerpt {i} | Document: {chunk.document_name}{page_info}{section}{type_label}]"
        parts.append(f"{header}\n{chunk.text}")

    return "\n\n---\n\n".join(parts)


def _format_page_info(chunk: SourceChunk) -> str:
    """
    Build the page info string for a chunk's citation header.

    Prefer doc_page_numbers (the printed page numbers the lawyer cites) and
    include the PDF page numbers in parentheses for PDF.js navigation. Fall
    back to PDF-only pages when doc pages are unavailable.
    """
    if chunk.doc_page_numbers:
        doc_pages = ", ".join(chunk.doc_page_numbers)
        pdf_pages = ", ".join(str(p) for p in chunk.page_numbers)
        return f" | Page {doc_pages} (PDF p.{pdf_pages})"
    if chunk.page_numbers:
        pdf_pages = ", ".join(str(p) for p in chunk.page_numbers)
        return f" | PDF Page {pdf_pages}"
    return ""


# ── User message ───────────────────────────────────────────────────────────────

def build_user_message(
    query: str,
    sources: list[SourceChunk],
    template_text: str | None = None,
) -> str:
    """
    Assemble the user-turn message: document excerpts followed by the question.

    The question is either the raw user query or a rendered template string
    (from templates.py). Templates expand a short user request ("summarize
    BART for facility X") into a structured multi-part extraction task. Either
    way, the excerpts block comes first so Claude reads the evidence before
    the question.

    Args:
        query:         The user's raw question. Used as-is when template_text
                       is None; preserved as the original intent label otherwise.
        sources:       Retrieved SourceChunk objects from HybridRetriever.
        template_text: Optional fully-rendered template string from templates.py.
                       When provided, replaces the raw query as the question sent
                       to Claude.

    Returns:
        Complete user message string.
    """
    chunks_block = format_chunks_for_prompt(sources)
    question = template_text if template_text else query

    return f"DOCUMENT EXCERPTS:\n{chunks_block}\n\nUSER QUERY:\n{question}"
