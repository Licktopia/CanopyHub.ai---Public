"""
Tool definitions for the agentic query loop.

Each entry is an OpenAI-format function schema. LiteLLM translates these to
Anthropic's native tool format automatically, so the same definitions work for
any provider configured via MODEL_HEAVY / MODEL_LIGHT.

Add new tools here, implement them in implementations.py, and wire them into AgentService._execute_tool().

Note: list_documents is intentionally omitted. Every agent query is scoped to a
document or bundle, and the scope context block injected into the first user message
already provides the full document list with IDs. Exposing list_documents would just
give Claude an extra tool call to waste a turn on information it already has.
If unscoped (cross-corpus) agent mode is added in the future, list_documents
should be re-added to this list for that path only.

Cache note: the cache_control breakpoint must always remain on the LAST tool in the
list (finish_research). This caches all tool definitions together for 1 hour, saving
~1350 input tokens per turn after the first call in a session (8 tools, measured
via tiktoken cl100k_base on the serialised definitions JSON).
"""

_FINISH_RESEARCH_DESC_THOROUGH = (
    "Signal that research is complete and you are ready to write your final "
    "cited answer. Only call this when every part of the user's question has "
    "been thoroughly investigated — if items remain unexamined, keep "
    "researching instead. "
    "Do NOT call any other tools in the same turn as this one."
)


def get_tool_definitions(thorough_finish: bool = False) -> list[dict]:
    """Return tool definitions, optionally with a stricter finish_research description.

    Args:
        thorough_finish: When True (Deep/Analytical), the finish_research
            description discourages early stopping. When False (Focused/Quick),
            uses the standard description that allows finishing when evidence
            is sufficient.
    """
    if not thorough_finish:
        return TOOL_DEFINITIONS
    # Swap only the finish_research description; keep cache_control and everything else.
    return [
        {**t, "function": {**t["function"], "description": _FINISH_RESEARCH_DESC_THOROUGH}}
        if t.get("function", {}).get("name") == "finish_research"
        else t
        for t in TOOL_DEFINITIONS
    ]


TOOL_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "query_documents",
            "description": (
                "Search indexed documents for passages relevant to a query. "
                "Returns globally-numbered excerpts you can cite in your final answer. "
                "Call multiple times with different targeted queries to cover complex "
                "multi-part questions (e.g. one query per facility, one per requirement)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query to run against the document corpus.",
                    },
                    "n_results": {
                        "type": "integer",
                        "description": "Number of excerpts to return (max: 15). Omit to use the system default for your quality tier. Increase only when you need broader coverage of a topic.",
                    },
                    "document_id": {
                        "type": "string",
                        "description": (
                            "Optional. Restrict search to a single document by its ID. "
                            "Document IDs are provided in the scope context at the top of this session. "
                            "Omit to search across all documents in the current session scope."
                        ),
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_document_sections",
            "description": (
                "Return the section outline for a specific document — section titles "
                "with their PDF and document page ranges. Useful when the query is "
                "structural (e.g. 'summarise the reasonable progress section') or when "
                "you need to identify which part of the document to search before running "
                "query_documents. Call at most once per document per session. "
                "This is a free utility call — it does NOT count against your research turn limit."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "The document ID to retrieve sections for. Document IDs are provided in the scope context at the top of this session.",
                    },
                },
                "required": ["document_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_entities",
            "description": (
                "Return named entities extracted from documents at ingestion time. "
                "Use this to answer exhaustive enumeration questions such as "
                "'list all facilities', 'which Class I areas are analyzed?', or "
                "'what pollutants are regulated?'. "
                "This reads a pre-built index and is more reliable than query_documents "
                "for exhaustive entity lists — vector search finds the most relevant "
                "chunks but does not guarantee it finds every mention of an entity. "
                "Filter by entity_type to focus the response. "
                "Available entity types: facilities, class_i_areas, pollutants, agencies, "
                "source_categories, locations, air_quality_regions, regulatory_programs, "
                "visibility_metrics, implementation_periods, monitoring_networks, control_technologies. "
                "This is a free utility call — it does NOT count against your research turn limit."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_type": {
                        "type": "string",
                        "description": (
                            "Optional. Restrict to one entity type "
                            "(e.g. 'facilities', 'class_i_areas', 'pollutants'). "
                            "Omit to list all entity types."
                        ),
                    },
                    "document_id": {
                        "type": "string",
                        "description": (
                            "Optional. Restrict to a single document by its ID. "
                            "Omit to list entities across all documents in the current session scope."
                        ),
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_section",
            "description": (
                "Search within a specific page range of a document. Use this after "
                "get_document_sections reveals the section you need — it combines "
                "page-range targeting with semantic search, returning only excerpts "
                "from the specified pages. More precise than query_documents when "
                "you know which section contains the information. "
                "Also useful with any known page range, even without formal sections."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query to run within the section.",
                    },
                    "document_id": {
                        "type": "string",
                        "description": "The document containing the section.",
                    },
                    "start_page": {
                        "type": "integer",
                        "description": "First PDF page of the section (from get_document_sections).",
                    },
                    "end_page": {
                        "type": "integer",
                        "description": "Last PDF page of the section (from get_document_sections).",
                    },
                    "n_results": {
                        "type": "integer",
                        "description": "Number of excerpts to return (max: 15). Omit to use the system default for your quality tier.",
                    },
                },
                "required": ["query", "document_id", "start_page", "end_page"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate",
            "description": (
                "Perform arithmetic calculations. Use this instead of computing in your "
                "head — it guarantees exact results for differences, percentages, ratios, "
                "and comparisons between values found in documents. "
                "This is a free utility call — it does NOT count against your research turn limit. "
                "Supports: +, -, *, /, parentheses, and functions abs(), round(), min(), max(), pow(), "
                "sqrt(), log(), log10(), log2(), exp(), ceil(), floor(). "
                "log() accepts an optional second argument for the base: log(x, base)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": (
                            "A math expression to evaluate. Examples: "
                            "'45.2 - 32.1', '(150 - 120) / 150 * 100', 'round(45.2 / 3, 2)', "
                            "'max(12.5, 15.3, 8.7)', '10 * log(1.52 / 0.84)', "
                            "'round(10 * log(bext_current / bext_natural), 2)'"
                        ),
                    },
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_pages",
            "description": (
                "Retrieve the full text of one or more consecutive pages from a document. "
                "Use this for small targeted reads (1–5 pages) such as a specific table, "
                "a short letter, or a signature block.\n\n"
                "Maximum range: 5 pages. For reading content across larger sections "
                "(e.g. a multi-page letter with attachments), prefer query_section with "
                "a targeted query — it returns relevant excerpts with citations at much "
                "lower token cost than fetching every page.\n\n"
                "IMPORTANT — page number ambiguity: documents have two page numbering "
                "systems. The PDF page index starts at 1 for the first physical page. "
                "The printed document page number is what appears in the document's "
                "footer and is what lawyers and cross-references (e.g. 'see page 43') "
                "mean. These differ when a document has front matter (cover pages, TOC).\n\n"
                "This tool fetches both interpretations and returns up to two labeled "
                "blocks. Use context to pick the right one:\n"
                "- If the user explicitly said 'PDF page 43', use the PDF Page block.\n"
                "- If the document text says 'see page 43', or the user just says "
                "'page 43' without qualification, prefer the Document Page block.\n"
                "- If only one block is returned, use it.\n"
                "Do not present both blocks to the user — pick the appropriate one "
                "and cite it clearly."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": (
                            "The document to retrieve pages from. "
                            "Document IDs are provided in the scope context at the top of this session. "
                            "Required when multiple documents are in scope."
                        ),
                    },
                    "start_page": {
                        "type": "integer",
                        "description": "First page number to retrieve.",
                    },
                    "page_count": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5,
                        "description": "Number of consecutive pages to retrieve (1–5).",
                    },
                },
                "required": ["document_id", "start_page", "page_count"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_surrounding_context",
            "description": (
                "Retrieve the full context window surrounding a previously retrieved excerpt. "
                "Use this when an excerpt cuts off mid-sentence or mid-analysis and you need "
                "more text to understand it fully. "
                "Returns three zones in reading order: all chunks on the page before the excerpt, "
                "any other chunks on the excerpt's own page, and all chunks on the page after. "
                "Includes tables and figure descriptions if they fall on those pages. "
                "Pass the excerpt number shown in the query_documents result (e.g. 'Excerpt 3' → 3)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "excerpt_number": {
                        "type": "integer",
                        "description": (
                            "The excerpt number from a previous query_documents call "
                            "(e.g. if the result showed 'Excerpt 3', pass 3)."
                        ),
                    },
                },
                "required": ["excerpt_number"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish_research",
            "description": (
                "Signal that you have gathered sufficient evidence and are ready to "
                "write your final cited answer. Call this tool when you no longer need "
                "to search for more information — it triggers the system to stream your "
                "final answer directly to the user. "
                "Do NOT call any other tools in the same turn as this one."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
        # cache_control on the last tool caches all tool definitions together for
        # 1 hour. LiteLLM passes this through to Anthropic's native tool format.
        # Tool definitions are identical on every agent turn, so this saves ~1350
        # tokens per turn at 10% of the input rate after the first call.
        "cache_control": {"type": "ephemeral", "ttl": "1h"},
    },
]
