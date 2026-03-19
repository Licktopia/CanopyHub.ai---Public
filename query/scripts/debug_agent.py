"""
Debug script for investigating the agent tool-loop problem.

Runs a real query against the actual pipeline (real LLM, real ChromaDB, real reranker)
with DEBUG-level logging enabled on the agent, retriever, and LLM modules.

The output shows:
  - The role sequence sent to Claude before each turn (tool_call history check)
  - Every tool call Claude requests and the results returned
  - The query log injected into each tool result (loop-prevention check)
  - Whether the synthesis call to Sonnet returns tool_calls (the loop root cause)
  - The final answer and sources cited

Usage:
    uv run python query/scripts/debug_agent.py

To test a different document or query, edit DOCUMENT_NAME_HINT / QUERY below.
To target a specific document ID directly, set DOCUMENT_ID (overrides DOCUMENT_NAME_HINT).
"""

import io
import logging
import sys
import textwrap

# ── Force UTF-8 on Windows (prevents UnicodeEncodeError for arrow chars) ──────
if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

# ── Logging setup (before any app imports) ─────────────────────────────────────
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter(
    "%(asctime)s  %(levelname)-8s  %(name)-35s  %(message)s",
    datefmt="%H:%M:%S",
))

# App modules at DEBUG (this is what we want to see)
for name in ("query.agent_service", "query.retriever", "query.llm"):
    lg = logging.getLogger(name)
    lg.setLevel(logging.DEBUG)
    lg.addHandler(_handler)
    lg.propagate = False

# App modules at INFO (useful but not noisy)
for name in ("query.reranker", "shared.db.vector_store", "query.prompts"):
    lg = logging.getLogger(name)
    lg.setLevel(logging.INFO)
    lg.addHandler(_handler)
    lg.propagate = False

# Silence third-party noise
for name in ("httpx", "httpcore", "chromadb", "sentence_transformers",
             "litellm", "voyageai", "LiteLLM"):
    logging.getLogger(name).setLevel(logging.WARNING)

# ── App imports (after logging is configured) ──────────────────────────────────
from shared.config import settings
from shared.db.vector_store import PGVectorStore
from shared.embedder.embedder import get_embedder
from shared.models.schemas import AgentRequest, QualityTier
from query.agent_service import AgentService
from query.llm import get_llm_client
from query.reranker import get_reranker
from query.retriever import HybridRetriever

# ── Test parameters ────────────────────────────────────────────────────────────
# Set DOCUMENT_ID directly, or leave None to auto-discover by name hint.
DOCUMENT_ID: str | None = None

# Substring of the filename to auto-select (case-insensitive). The script will
# pick the first indexed document whose filename contains this hint.
DOCUMENT_NAME_HINT = "hawaii"

BUNDLE_ID: str | None = None  # set to bundle_id to query the whole bundle

QUALITY_TIER: QualityTier = QualityTier.ANALYTICAL

QUERY = """\
Can you describe how Hawaii addressed volcanic emissions in its calculation \
of baseline, natural, and current conditions and calculation of the URP?\
"""

# Cap turns low for a diagnostic run — we want to see the loop, not exhaust it.
MAX_TURNS = 8


def _separator(label: str, width: int = 70) -> str:
    pad = (width - len(label) - 2) // 2
    return f"\n{'=' * pad} {label} {'=' * pad}"


def _resolve_document_id(vector_store: PGVectorStore) -> str | None:
    """
    Return DOCUMENT_ID if set directly, otherwise search by DOCUMENT_NAME_HINT.
    Prints available documents so the user can adjust the hint if needed.
    """
    docs = vector_store.list_documents()
    if not docs:
        print("  [!] No documents are indexed. Run ingestion first.")
        return None

    print("\nIndexed documents:")
    for doc in docs:
        print(f"  {doc.document_id}  {doc.filename}  ({doc.chunk_count} chunks)")

    if DOCUMENT_ID:
        match = next((d for d in docs if d.document_id == DOCUMENT_ID), None)
        if not match:
            print(f"\n  [!] DOCUMENT_ID {DOCUMENT_ID!r} not found. Picking first available.")
            return docs[0].document_id
        return DOCUMENT_ID

    # Auto-select by name hint
    hint_lower = DOCUMENT_NAME_HINT.lower()
    match = next((d for d in docs if hint_lower in d.filename.lower()), None)
    if match:
        print(f"\n  Auto-selected: {match.filename} (hint={DOCUMENT_NAME_HINT!r})")
        return match.document_id

    print(f"\n  [!] No document matched hint {DOCUMENT_NAME_HINT!r}. Picking largest.")
    return max(docs, key=lambda d: d.chunk_count).document_id


def main() -> None:
    print(_separator("AGENT DEBUG RUN"))
    print(f"\nTier        : {QUALITY_TIER.value}")
    print(f"Max turns   : {MAX_TURNS}")
    print(f"\nQuery:\n{textwrap.indent(QUERY, '  ')}")

    # ── Build the real pipeline ────────────────────────────────────────────────
    print(_separator("PIPELINE INIT"))
    vector_store = PGVectorStore()
    embedder = get_embedder()
    reranker = get_reranker() if settings.reranker_enabled else None

    # Resolve document ID (auto-discover if needed)
    document_id = _resolve_document_id(vector_store)
    if not document_id:
        print("Aborting — no document to query.")
        return

    print(f"\nDocument ID : {document_id}")

    retriever = HybridRetriever(
        vector_store=vector_store,
        embedder=embedder,
        reranker=reranker,
    )
    llm_client = get_llm_client()
    agent = AgentService(
        retriever=retriever,
        llm_client=llm_client,
        vector_store=vector_store,
        max_turns=MAX_TURNS,
    )
    print("Pipeline ready.\n")

    # ── Run the query ──────────────────────────────────────────────────────────
    print(_separator("AGENT LOOP  (live DEBUG output below)"))
    print()

    request = AgentRequest(
        query=QUERY,
        document_id=document_id,
        bundle_id=BUNDLE_ID,
        quality_tier=QUALITY_TIER,
    )
    response = agent.query(request)

    # ── Print the structured tool-call trace ───────────────────────────────────
    print(_separator("TOOL CALL TRACE"))
    for i, tc in enumerate(response.tool_calls, 1):
        print(f"\n  [{i}] {tc.tool_name}")
        for k, v in tc.tool_input.items():
            v_str = str(v)
            if len(v_str) > 80:
                v_str = v_str[:77] + "..."
            print(f"       {k}: {v_str}")
        print(f"       -> {tc.result_summary}")

    # ── Print a summary ────────────────────────────────────────────────────────
    print(_separator("RESULT SUMMARY"))
    print(f"\n  Turns used      : {response.turns_used}")
    print(f"  Total sources   : {len(agent._all_sources)}")
    print(f"  Cited sources   : {len(response.sources)}")
    print(f"  Queries run     : {len(agent._queries_run)}")
    if agent._queries_run:
        for i, q in enumerate(agent._queries_run, 1):
            print(f"    {i}. \"{q}\"")

    # ── Synthesis health check ─────────────────────────────────────────────────
    # If the answer looks like tool-call preamble instead of a real answer,
    # that's a sign the synthesis Sonnet call is still calling tools.
    print(_separator("SYNTHESIS HEALTH CHECK"))
    answer_len = len(response.answer)
    is_empty = answer_len == 0
    looks_like_preamble = any(kw in response.answer[:200].lower() for kw in
                              ("let me search", "i'll search", "i need to", "let me look"))
    if is_empty:
        print("\n  [FAIL] answer is empty — synthesis likely yielded no tokens")
        print("         Root cause: Sonnet called a tool during synthesis instead of writing the answer.")
        print("         Fix: ensure tool_choice='none' is passed for all synthesis chat() calls.")
    elif looks_like_preamble:
        print("\n  [WARN] answer starts with tool-call preamble — synthesis may have called a tool")
        print(f"         First 200 chars: {response.answer[:200]!r}")
    else:
        print(f"\n  [OK] answer is {answer_len} chars with no preamble detected")

    print(_separator("FINAL ANSWER"))
    print(textwrap.indent(response.answer or "(empty)", "  "))

    # ── Suggested follow-ups ──────────────────────────────────────────────────
    print("\n")
    print("=" * 70)
    print("  *** SUGGESTED FOLLOW-UPS ***")
    print("=" * 70)
    if response.suggested_followups:
        for i, suggestion in enumerate(response.suggested_followups, 1):
            wrapped = textwrap.fill(suggestion, width=64, initial_indent=f"  [{i}] ",
                                    subsequent_indent="      ")
            print(f"\n{wrapped}")
    else:
        print("\n  (none generated)")
    print("=" * 70)
    print()


if __name__ == "__main__":
    main()
