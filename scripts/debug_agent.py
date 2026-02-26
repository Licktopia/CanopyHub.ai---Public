"""
Debug script for investigating the agent tool-loop problem.

Runs a real query against the actual pipeline (real LLM, real ChromaDB, real reranker)
with DEBUG-level logging enabled on the agent, retriever, and LLM modules.

The output shows:
  - The role sequence sent to Claude before each turn (Point 3 check)
  - Every tool call Claude requests and which we execute ([:1] enforcement check)
  - The query log injected into each tool result (Point 2/4 check)
  - The final answer and sources cited

Usage:
    uv run python scripts/debug_agent.py

To test a different document or query, edit DOCUMENT_ID / QUERY below.
"""

import logging
import sys
import textwrap

# ── Logging setup (before any app imports) ─────────────────────────────────────
# Configure the root handler so all loggers below write to stdout.
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter(
    "%(asctime)s  %(levelname)-8s  %(name)-35s  %(message)s",
    datefmt="%H:%M:%S",
))

# App modules at DEBUG (this is what we want to see)
for name in ("app.query.agent_service", "app.query.retriever", "app.query.llm"):
    lg = logging.getLogger(name)
    lg.setLevel(logging.DEBUG)
    lg.addHandler(_handler)
    lg.propagate = False

# App modules at INFO (useful but not noisy)
for name in ("app.query.reranker", "app.db.vector_store", "app.db.bm25_index"):
    lg = logging.getLogger(name)
    lg.setLevel(logging.INFO)
    lg.addHandler(_handler)
    lg.propagate = False

# Silence third-party noise
for name in ("httpx", "httpcore", "chromadb", "sentence_transformers",
             "litellm", "voyageai", "LiteLLM"):
    logging.getLogger(name).setLevel(logging.WARNING)

# ── App imports (after logging is configured) ──────────────────────────────────
from app.config import settings
from app.db.bm25_index import BM25Index
from app.db.vector_store import ChromaVectorStore
from app.ingestion.embedder import get_embedder
from app.models.schemas import AgentRequest
from app.query.agent_service import AgentService
from app.query.llm import get_llm_client
from app.query.reranker import get_reranker
from app.query.retriever import HybridRetriever

# ── Test parameters ────────────────────────────────────────────────────────────
# The Hawaii doc that was causing the loop in production logs.
DOCUMENT_ID = "e2957cf5-942e-4260-a5eb-725b51be169b"
BUNDLE_ID = None  # set to bundle_id to query the whole bundle instead

QUERY = """\
For Puna, extract from the document:
1. Was a Four-Factor Analysis of potential emission reduction measures conducted? If so, by whom (facility owner, state agency, or both)?
2. What emission reduction measures were analyzed?
3. For each measure, what did the analysis determine regarding the four reasonable progress factors (cost of compliance, time necessary for compliance, energy and non-air quality environmental impacts, remaining useful life)?
4. Which measures, if any, were determined to be reasonable and necessary to make reasonable progress?
5. What emission limits or controls were ultimately proposed or required? Cite the exact page and passage for each finding.\
"""

# Cap turns low for a diagnostic run — we want to see the loop, not exhaust it.
MAX_TURNS = 6


def _separator(label: str, width: int = 70) -> str:
    pad = (width - len(label) - 2) // 2
    return f"\n{'=' * pad} {label} {'=' * pad}"


def main() -> None:
    print(_separator("AGENT DEBUG RUN"))
    print(f"\nDocument ID : {DOCUMENT_ID}")
    print(f"Max turns   : {MAX_TURNS}")
    print(f"\nQuery:\n{textwrap.indent(QUERY, '  ')}")

    # ── Build the real pipeline ────────────────────────────────────────────────
    print(_separator("PIPELINE INIT"))
    vector_store = ChromaVectorStore()
    bm25_index = BM25Index()
    embedder = get_embedder()
    reranker = get_reranker() if settings.reranker_enabled else None

    retriever = HybridRetriever(
        vector_store=vector_store,
        bm25_index=bm25_index,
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
        document_id=DOCUMENT_ID,
        bundle_id=BUNDLE_ID,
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
        print(f"       → {tc.result_summary}")

    # ── Print a summary ────────────────────────────────────────────────────────
    print(_separator("RESULT SUMMARY"))
    print(f"\n  Turns used      : {response.turns_used}")
    print(f"  Total sources   : {len(agent._all_sources)}")
    print(f"  Cited sources   : {len(response.sources)}")
    print(f"  Queries run     : {len(agent._queries_run)}")
    if agent._queries_run:
        for i, q in enumerate(agent._queries_run, 1):
            print(f"    {i}. \"{q}\"")

    print(_separator("FINAL ANSWER"))
    answer_preview = response.answer[:1500]
    if len(response.answer) > 1500:
        answer_preview += f"\n\n... [{len(response.answer) - 1500} more chars]"
    print(textwrap.indent(answer_preview, "  "))
    print()


if __name__ == "__main__":
    main()
