"""
Prompt assembly for SIP document analysis queries.

The full prompt sent to the LLM is assembled from two layers:

  1. Domain context (injected at query time) — the global regulatory glossary
     (BART, Four-Factor Analysis, etc.) from domain_context.py, plus any
     document-specific abbreviations fetched from the registry. Both are
     embedded in the system prompt so Claude has vocabulary before reading
     the excerpts.

  2. User message (dynamic per query) — retrieved document excerpts formatted
     with source markers, followed by the user's question.

Keeping prompt assembly here means:
  - The LLM client (llm.py) stays thin — it only handles API calls.
  - The query service can unit-test prompt construction without hitting the API.
  - Prompt tweaks don't require touching multiple files.

Citation format enforced by the rules:
  [Page X] "quoted text"
  where X is the printed document page number (doc_page_number), not PDF page.
"""

import logging
import re
from pathlib import Path

import yaml

from shared.models.schemas import QualityTier, SourceChunk

logger = logging.getLogger(__name__)


# ── Prompt sections ────────────────────────────────────────────────────────────

# Dynamic sections appended to both the query and agent system prompts.
# Wording lives in data/prompts/prompt_sections.yaml so it can be edited
# without touching Python code. Restart the server to pick up changes.
_PROMPT_SECTIONS_PATH = Path(__file__).parent / "domain" / "programs" / "global" / "prompt_sections.yaml"
_prompt_sections: dict | None = None


def _load_prompt_sections() -> dict:
    """
    Load prompt section templates from data/prompts/prompt_sections.yaml.

    Cached at module level after first load. Each section is a Python
    str.format() template string with named placeholders.

    Raises:
        RuntimeError: If the file is missing or cannot be parsed.
    """
    global _prompt_sections
    if _prompt_sections is not None:
        return _prompt_sections

    if not _PROMPT_SECTIONS_PATH.exists():
        raise RuntimeError(
            f"Prompt sections file not found: {_PROMPT_SECTIONS_PATH}\n"
            "Expected at data/prompts/prompt_sections.yaml relative to the project root."
        )

    with _PROMPT_SECTIONS_PATH.open(encoding="utf-8") as f:
        _prompt_sections = yaml.safe_load(f)

    logger.info("Loaded prompt sections from %s", _PROMPT_SECTIONS_PATH)
    return _prompt_sections



# ── Agent system prompt ────────────────────────────────────────────────────────

# Each quality tier has its own agent system prompt file with tailored procedure,
# efficiency rules, and tool guidance. The role/expertise block at the top is
# program-specific; the research strategy and citation rules are tier-specific.
#
# Resolution order for a given (tier, program) pair:
#   1. query/domain/programs/{program}/agent_system_prompt_{tier}.txt
#   2. query/domain/programs/global/agent_system_prompt_{tier}.txt  (global fallback)
_AGENT_PROGRAMS_DIR = Path(__file__).parent / "domain" / "programs"
_AGENT_PROMPT_FILES: dict[QualityTier, str] = {
    QualityTier.DEEP: "agent_system_prompt_deep.txt",
    QualityTier.ANALYTICAL: "agent_system_prompt_analytical.txt",
    QualityTier.FOCUSED: "agent_system_prompt_focused.txt",
    QualityTier.QUICK: "agent_system_prompt_quick.txt",
}
# Cache keyed by "{tier.value}:{program_slug}" — "" for no program.
_agent_system_prompts: dict[str, str] = {}


def _load_agent_system_prompt(tier: QualityTier, program: str | None = None) -> str:
    """
    Load the agent system prompt for the given quality tier and regulatory program.

    Resolution order:
      1. query/domain/programs/{program}/agent_system_prompt_{tier}.txt
         (program-specific expertise header + shared tier research strategy)
      2. query/prompts/agent_system_prompt_{tier}.txt
         (shared fallback, used when no program is set or file is absent)

    Each tier has its own prompt file with tailored research strategy:
      - deep:       exhaustive multi-turn research, full tool access
      - analytical: efficient targeted research, 3–5 tool calls, Sonnet synthesis
      - focused:    brief multi-turn research, 2–3 tool calls, Haiku synthesis
      - quick:      single search + immediate answer

    Cached at module level after first load per (tier, program) pair.

    Raises:
        RuntimeError: If neither the program-specific nor the shared prompt file exists.
    """
    cache_key = f"{tier.value}:{program or ''}"
    if cache_key in _agent_system_prompts:
        return _agent_system_prompts[cache_key]

    filename = _AGENT_PROMPT_FILES[tier]

    if program:
        program_slug = program.value if hasattr(program, 'value') else program
        program_path = _AGENT_PROGRAMS_DIR / program_slug / filename
        if program_path.exists():
            _agent_system_prompts[cache_key] = program_path.read_text(encoding="utf-8").strip()
            logger.info(
                "Loaded agent system prompt for %s tier / program %r from %s",
                tier.value, program, program_path,
            )
            return _agent_system_prompts[cache_key]

    global_path = _AGENT_PROGRAMS_DIR / "global" / filename
    if not global_path.exists():
        raise RuntimeError(
            f"Agent system prompt file not found: {global_path}\n"
            f"Expected at domain/programs/global/{filename} relative to the query package."
        )

    _agent_system_prompts[cache_key] = global_path.read_text(encoding="utf-8").strip()
    logger.info(
        "Loaded agent system prompt for %s tier (global fallback) from %s",
        tier.value, global_path,
    )
    return _agent_system_prompts[cache_key]


def build_agent_system_prompt(
    domain_glossary: str,
    document_abbreviations: str = "",
    bundle_context: str | None = None,
    quality_tier: QualityTier = QualityTier.FOCUSED,
    program_context: str = "",
    program: str | None = None,
    suggested_followups: bool = False,
) -> str:
    """
    Assemble the agent system prompt with domain context for the given tier.

    Each tier has its own base prompt file with tailored research strategy.
    When a regulatory program is specified, the program-specific prompt file
    (with program-appropriate expertise header) is loaded in preference to
    the shared fallback. The domain glossary, document abbreviations, optional
    bundle context, and optional program context are appended as dynamic sections.

    Args:
        domain_glossary:        Formatted global glossary text from format_glossary().
        document_abbreviations: Formatted per-document abbreviation text. Pass ""
                                if no document scope is set for the query.
        bundle_context:         Optional supporting-document context block. Injected
                                when the agent is scoped to a bundle.
        quality_tier:           The quality tier for this request. Determines which
                                base prompt file is loaded.
        program_context:        Optional program-specific framing paragraph from
                                domain_context.format_program_context(). Pass ""
                                for standalone queries.
        program:                Regulatory program slug (e.g. "regional_haze", "naaqs").
                                Selects the program-specific agent prompt file.
                                Falls back to the shared prompt when None or unknown.

    Returns:
        Complete agent system prompt ready to pass as the first message.
    """
    sections = _load_prompt_sections()
    base = _load_agent_system_prompt(quality_tier, program=program)

    domain_section = sections["domain_reference"].format(
        domain_glossary=domain_glossary or "(none)"
    )

    abbrev_section = ""
    if document_abbreviations:
        abbrev_section = sections["document_abbreviations"].format(
            document_abbreviations=document_abbreviations
        )

    bundle_section = ""
    if bundle_context:
        bundle_section = sections["bundle_context"].format(bundle_context=bundle_context)

    prog_section = ""
    if program_context:
        prog_section = sections["program_context"].format(program_context=program_context)

    followups_section = ""
    if suggested_followups:
        followups_section = "\n\n" + get_suggested_followups_instruction()

    return base + domain_section + abbrev_section + bundle_section + prog_section + followups_section


# ── Agent tier prompts ────────────────────────────────────────────────────────

_RUNTIME_PROMPTS_DIR = Path(__file__).parent / "runtime_prompts"
_prompt_cache: dict[str, str] = {}


def _load_prompt(filename: str) -> str:
    """Load and cache a prompt text file from the prompts directory."""
    if filename not in _prompt_cache:
        path = _RUNTIME_PROMPTS_DIR / filename
        _prompt_cache[filename] = path.read_text(encoding="utf-8").strip()
    return _prompt_cache[filename]


def get_nudge_prompt(turns_used: int, max_turns: int, *, allow_continuation: bool = False) -> str:
    """Return the finish-research nudge with turn counts filled in.

    When allow_continuation is True (Deep/Analytical), uses a softer variant
    that doesn't forbid get_page — the agent may still be filling gaps from
    its query assessment plan.
    """
    template = "nudge_continuation.txt" if allow_continuation else "nudge.txt"
    return _load_prompt(template).format(turns_used=turns_used, max_turns=max_turns)


def get_final_nudge_prompt(turns_used: int, max_turns: int, *, allow_continuation: bool = False) -> str:
    """Return the stronger final-warning nudge for the penultimate turn.

    When allow_continuation is True, softens the warning — the agent should
    focus on a clean partial answer since the user can continue researching.
    """
    template = "final_nudge_continuation.txt" if allow_continuation else "final_nudge.txt"
    return _load_prompt(template).format(turns_used=turns_used, max_turns=max_turns)


def get_synthesis_condensed_instruction() -> str:
    """Return the instruction appended to condensed synthesis messages."""
    return _load_prompt("synthesis_condensed_instruction.txt")


def get_forced_synthesis_instruction() -> str:
    """Return the instruction used when max_turns is exhausted."""
    return _load_prompt("forced_synthesis.txt")


def get_suggested_followups_instruction() -> str:
    """Return the follow-up suggestion instruction appended to system prompts."""
    return _load_prompt("suggested_followups.txt")


def get_synthesis_condensed_forced_instruction() -> str:
    """Return the condensed synthesis instruction variant for forced synthesis.

    Includes the <research_status> block instruction so the model reports what
    it would still investigate, enabling the "Continue Researching?" feature.
    """
    return _load_prompt("synthesis_condensed_forced.txt")


# ── Research status parsing (for continuation feature) ─────────────────────────

_RESEARCH_STATUS_BLOCK_RE = re.compile(
    r'\s*<research_status>\s*(.*?)\s*</research_status>\s*',
    re.DOTALL | re.IGNORECASE,
)
_RESEARCH_GAP_LINE_RE = re.compile(r'^\s*[-•]\s*(.+)', re.MULTILINE)


def parse_research_status(answer: str) -> tuple[str, list[str]]:
    """Strip the <research_status> block from the answer and extract gap items.

    Returns (clean_answer, research_gaps) where research_gaps is a list of
    bullet-point strings. Returns (answer, []) if the block says "none",
    is empty, or is missing entirely.
    """
    m = _RESEARCH_STATUS_BLOCK_RE.search(answer)
    if not m:
        return answer, []
    clean = answer[:m.start()] + answer[m.end():]
    raw_block = m.group(1).strip()
    if raw_block.lower() == "none":
        return clean.rstrip(), []
    gaps = [line_m.group(1).strip() for line_m in _RESEARCH_GAP_LINE_RE.finditer(raw_block)]
    gaps = [g for g in gaps if g]  # drop empties
    logger.info("parse_research_status: extracted %d research gaps", len(gaps))
    return clean.rstrip(), gaps


def get_continuation_preamble(
    turns_used_prior: int,
    queries_run: list[str],
    research_gaps: list[str],
    n_prior_sources: int,
) -> str:
    """Return the formatted continuation preamble injected into the user message.

    Tells the agent what was already done and what gaps to focus on.
    """
    queries_list = "\n".join(f"- {q}" for q in queries_run) if queries_run else "- (none)"
    gaps_list = "\n".join(f"- {g}" for g in research_gaps) if research_gaps else "- (none identified)"
    return _load_prompt("continuation_preamble.txt").format(
        turns_used_prior=turns_used_prior,
        n_prior_sources=n_prior_sources,
        queries_run_list=queries_list,
        research_gaps=gaps_list,
    )


# ── Citation parsing ───────────────────────────────────────────────────────────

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

# Matches the <suggestions>...</suggestions> block emitted after the <citations> block.
_SUGGESTIONS_BLOCK_RE = re.compile(
    r'\s*<suggestions>\s*(.*?)\s*</suggestions>\s*',
    re.DOTALL | re.IGNORECASE,
)
# Matches a single "- ..." bullet line inside the <suggestions> block.
_SUGGESTION_LINE_RE = re.compile(r'^\s*[-•]\s*(.+)', re.MULTILINE)

# Matches the <citations>...</citations> block emitted after the answer.
_CITATIONS_BLOCK_RE = re.compile(
    r'\s*<citations>\s*(.*?)\s*</citations>\s*',
    re.DOTALL | re.IGNORECASE,
)
# Matches a single line inside the <citations> block.
# The prompt instructs Claude to use double quotes, but it sometimes omits them.
# Two alternatives handle both cases:
#   "([^"]+)"  — text wrapped in double quotes (preferred format)
#   (.+)       — bare text to end of line (fallback when quotes are absent)
_CITATION_LINE_RE = re.compile(
    r'\[Excerpt\s+(\d+)\]\s*:\s*(?:"([^"]+)"|(.+))',
    re.IGNORECASE | re.MULTILINE,
)


def strip_suggestions_block(answer: str) -> tuple[str, list[str]]:
    """
    Strip the <suggestions> block from the answer text and extract individual items.

    Returns (clean_answer, suggestions) where suggestions is a list of follow-up
    question strings. Returns an empty list if no block is found or the block is
    empty — the feature is opt-in and the model may omit it.
    """
    m = _SUGGESTIONS_BLOCK_RE.search(answer)
    if not m:
        return answer, []
    clean = answer[:m.start()] + answer[m.end():]
    raw_block = m.group(1)
    items = [line_m.group(1).strip() for line_m in _SUGGESTION_LINE_RE.finditer(raw_block)]
    items = [item for item in items if item]  # drop empties
    logger.info("strip_suggestions_block: extracted %d suggestions", len(items))
    return clean.rstrip(), items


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
        # group(2) = quoted form "text"; group(3) = bare form (no quotes)
        quoted_text = (line_match.group(2) or line_match.group(3) or '').strip()
        if not quoted_text:
            continue
        idx = excerpt_num - 1  # Convert 1-indexed to 0-indexed

        if idx < 0 or idx >= len(sources):
            logger.debug(
                "_parse_citation_quotes: excerpt %d out of bounds (have %d sources), skipping",
                excerpt_num, len(sources),
            )
            continue

        # Validate: at least 60% of the quote's words must appear in the chunk.
        # 60% (down from 75%) tolerates minor paraphrasing, number formatting
        # differences, and ligature/encoding variations while still rejecting
        # clearly hallucinated quotes.
        chunk_words = set(re.findall(r'\w+', sources[idx].text.lower()))
        quote_words = re.findall(r'\w+', quoted_text.lower())
        if not quote_words:
            continue
        overlap = sum(1 for w in quote_words if w in chunk_words)
        ratio = overlap / len(quote_words)
        if ratio < 0.60:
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
    clean_answer, raw_block = _strip_citations_block(answer)
    quotes = _parse_citation_quotes(raw_block, sources)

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
    if sources:
        page_index: dict[int, list[int]] = {}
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
) -> str:
    """
    Assemble the user-turn message: document excerpts followed by the question.

    The excerpts block comes first so Claude reads the evidence before the
    question.

    Args:
        query:   The user's raw question.
        sources: Retrieved SourceChunk objects from HybridRetriever.

    Returns:
        Complete user message string.
    """
    chunks_block = format_chunks_for_prompt(sources)

    return f"DOCUMENT EXCERPTS:\n{chunks_block}\n\nUSER QUERY:\n{query}"
