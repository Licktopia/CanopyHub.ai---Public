"""
Tool definitions for the agentic query loop.

Each entry is an OpenAI-format function schema. LiteLLM translates these to
Anthropic's native tool format automatically, so the same definitions work for
any provider configured via MODEL_HEAVY / MODEL_LIGHT.

Add new tools here and wire their implementations into AgentService._execute_tool().

Note: list_documents is intentionally omitted. Every agent query is scoped to a
document or bundle, and the scope context block injected into the first user message
already provides the full document list with IDs. Exposing list_documents would just
give Claude an extra tool call to waste a turn on information it already has.
If unscoped (cross-corpus) agent mode is added in the future, list_documents
should be re-added to this list for that path only.
"""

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
                        "description": "Number of excerpts to return (default: 5, max: 15). Use the default for targeted queries. Increase only when you need broader coverage of a topic.",
                        "default": 5,
                    },
                    "document_id": {
                        "type": "string",
                        "description": (
                            "Optional. Restrict search to a single document by its ID. "
                            "Document IDs are provided in the scope context at the top of this session."
                        ),
                    },
                    "bundle_id": {
                        "type": "string",
                        "description": (
                            "Optional. Restrict search to all documents in a bundle. "
                            "Mutually exclusive with document_id."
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
                "query_documents. Call at most once per document per session."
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
        # Tool definitions are identical on every agent turn, so this saves ~1500–3000
        # tokens per turn at 10% of the input rate after the first call.
        "cache_control": {"type": "ephemeral", "ttl": 3600},
    },
]
