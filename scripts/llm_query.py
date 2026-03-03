"""
Interactive full-pipeline query tester.

Boots the same stack as the server (stores, embedder, retriever, LLM client)
and runs queries through the complete RAG pipeline: retrieve → prompt → Claude
→ cited answer. Useful for testing the query pipeline without starting the server.

Usage:
    uv run python scripts/llm_query.py

Requires ANTHROPIC_API_KEY in .env (or already in your environment).
Press Ctrl+C or type "quit" to exit.
"""

import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.shared.db.bm25_index import BM25Index
from packages.shared.db.vector_store import ChromaVectorStore
from packages.shared.embedder.embedder import get_embedder
from packages.shared.models.schemas import QueryRequest
from services.query.llm import get_llm_client
from services.query.query_service import QueryService
from services.query.retriever import HybridRetriever
from services.query.templates import list_templates


def _hr(char: str = "─", width: int = 72) -> str:
    return char * width


def _print_sources(sources) -> None:
    print(f"\n  {len(sources)} source(s) retrieved:")
    for i, s in enumerate(sources, 1):
        doc_pages = ", ".join(s.doc_page_numbers) if s.doc_page_numbers else "—"
        section = f"  §{s.section_title}" if s.section_title else ""
        print(f"\n  [{i}] {s.document_name}  |  Page {doc_pages}{section}")
        snippet = s.text[:200].replace("\n", " ")
        if len(s.text) > 200:
            snippet += "…"
        print(f"      {snippet}")


def _pick_template() -> tuple[str | None, dict[str, str]]:
    """Prompt the user to optionally select a query template."""
    templates = list_templates()
    print("\n  Templates (press Enter to skip, or enter number):")
    for i, t in enumerate(templates, 1):
        print(f"    {i}. {t.name} — {t.description}")

    choice = input("  template> ").strip()
    if not choice:
        return None, {}

    if not choice.isdigit() or not (1 <= int(choice) <= len(templates)):
        print("  Invalid choice — running free-form query.")
        return None, {}

    template = templates[int(choice) - 1]
    params: dict[str, str] = {}
    for param in template.params:
        value = input(f"  {param}> ").strip()
        params[param] = value

    return template.template_id, params


def main() -> None:
    print(_hr("═"))
    print("  SIP Document Analyzer — Full Pipeline Query Tester")
    print(_hr("═"))

    # ── Boot the stack ────────────────────────────────────────────────────────
    print("\nLoading stores...")
    vector_store = ChromaVectorStore()
    bm25_index = BM25Index()

    docs = vector_store.list_documents()
    if not docs:
        print("\n  ⚠  No documents ingested yet.")
        print("     Upload a PDF via:  POST /api/documents/upload\n")
        return

    print(f"\n  {len(docs)} document(s) in store:")
    for doc in docs:
        print(f"    • [{doc.document_id[:8]}…]  {doc.filename}  ({doc.chunk_count} chunks)")

    print("\nLoading embedder (may take a few seconds on first run)...")
    embedder = get_embedder()

    print("Loading LLM client...")
    llm_client = get_llm_client()
    from packages.shared.config import settings
    print(f"  Heavy model : {settings.model_heavy}")
    print(f"  Light model : {settings.model_light}")

    retriever = HybridRetriever(
        vector_store=vector_store,
        bm25_index=bm25_index,
        embedder=embedder,
    )
    service = QueryService(
        retriever=retriever,
        llm_client=llm_client,
        vector_store=vector_store,
    )

    # ── Optional document filter ──────────────────────────────────────────────
    document_id: str | None = None
    if len(docs) > 1:
        print("\nEnter a document ID prefix to restrict search, or press Enter for all:")
        raw = input("  document_id> ").strip()
        if raw:
            matches = [d for d in docs if d.document_id.startswith(raw)]
            if len(matches) == 1:
                document_id = matches[0].document_id
                print(f"  → Filtering to: {matches[0].filename}")
            elif len(matches) > 1:
                print(f"  Ambiguous — {len(matches)} matches. Searching all docs.")
            else:
                print("  ID not found. Searching all docs.")
    else:
        document_id = docs[0].document_id
        print(f"\n  Auto-selecting only document: {docs[0].filename}")

    # ── Query loop ────────────────────────────────────────────────────────────
    print(f"\n{_hr()}")
    print('Enter a query. Type "quit" to exit.')
    print(_hr())

    while True:
        try:
            query = input("\nquery> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye.")
            break

        if not query or query.lower() in {"quit", "exit", "q"}:
            print("Bye.")
            break

        n_str = input("  n_results [10]> ").strip()
        n_results = int(n_str) if n_str.isdigit() else 10

        template_key, template_params = _pick_template()

        print(f"\n{_hr()}")
        print(f"  Query      : {query}")
        print(f"  Doc filter : {document_id[:8] + '…' if document_id else '(all)'}")
        print(f"  n_results  : {n_results}")
        if template_key:
            print(f"  Template   : {template_key}  params={template_params}")
        print(_hr())
        print("  Retrieving + querying Claude… (this may take a few seconds)")
        print(_hr())

        try:
            request = QueryRequest(
                query=query,
                document_id=document_id,
                n_results=n_results,
                template_key=template_key,
                template_params=template_params,
            )
            response = service.query(request)
        except ValueError as exc:
            print(f"\n  ✗ Bad request: {exc}\n")
            continue
        except Exception as exc:
            print(f"\n  ✗ Error: {exc}\n")
            continue

        _print_sources(response.sources)

        print(f"\n{_hr()}")
        print(f"  ANSWER  (model: {response.model})")
        print(_hr())
        print()
        # Word-wrap the answer for readability
        for para in response.answer.split("\n"):
            if para.strip():
                print(textwrap.fill(para, width=72))
            else:
                print()
        print()
        print(_hr())


if __name__ == "__main__":
    main()
