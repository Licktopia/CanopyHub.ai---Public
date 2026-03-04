"""
Temporary interactive retrieval tester.

Initializes the same stores as the server lifespan, then prompts for a query
and prints the top results from HybridRetriever in a human-readable format.

Usage:
    uv run python scripts/query_test.py

Press Ctrl+C or type "quit" / "exit" to stop.
"""

import sys
import textwrap
from pathlib import Path

# Allow running from the project root without installing the package
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.shared.db.bm25_index import BM25Index
from packages.shared.db.vector_store import ChromaVectorStore
from packages.shared.embedder.embedder import get_embedder
from services.query.retriever import HybridRetriever


def _hr(char: str = "─", width: int = 72) -> str:
    return char * width


def _print_source(index: int, source) -> None:
    pages = ", ".join(str(p) for p in source.page_numbers)
    doc_pages = (
        ", ".join(source.doc_page_numbers) if source.doc_page_numbers else "—"
    )
    section = source.section_title or "—"

    print(f"\n  [{index}] {source.document_name}")
    print(f"      PDF pages : {pages}")
    print(f"      Doc pages : {doc_pages}")
    print(f"      Section   : {section}")
    print(f"      Chunk ID  : {source.chunk_id}")
    print(f"      Type      : {source.chunk_type}")
    print()
    # Wrap text to 68 chars, indented 6 spaces
    wrapped = textwrap.fill(source.text, width=68, initial_indent="      ",
                            subsequent_indent="      ")
    print(wrapped)


def main() -> None:
    print(_hr("═"))
    print("  SIP Retrieval Tester")
    print(_hr("═"))

    # ── Boot the same stack as the server lifespan ─────────────────────────
    print("\nLoading stores...")
    vector_store = ChromaVectorStore()
    bm25_index = BM25Index()

    docs = vector_store.list_documents()
    if not docs:
        print("\n  ⚠  No documents ingested yet.")
        print("     Upload a PDF via POST /api/documents/upload first.\n")
    else:
        print(f"\n  {len(docs)} document(s) in store:")
        for doc in docs:
            print(f"    • [{doc.document_id}]  {doc.filename}  ({doc.chunk_count} chunks)")

    print("\nLoading embedder (may take a few seconds on first run)...")
    embedder = get_embedder()

    retriever = HybridRetriever(
        vector_store=vector_store,
        bm25_index=bm25_index,
        embedder=embedder,
    )

    # ── Optional document filter ───────────────────────────────────────────
    document_id: str | None = None
    if docs:
        print("\nEnter a document ID to restrict search, or press Enter to search all:")
        raw = input("  document_id> ").strip()
        if raw:
            # Accept a prefix — match against known IDs
            matches = [d for d in docs if d.document_id.startswith(raw)]
            if len(matches) == 1:
                document_id = matches[0].document_id
                print(f"  → Filtering to: {matches[0].filename}")
            elif len(matches) > 1:
                print(f"  Ambiguous prefix — {len(matches)} matches. Searching all docs.")
            else:
                print("  ID not found. Searching all docs.")

    # ── Query loop ─────────────────────────────────────────────────────────
    print(f"\n{_hr()}")
    print('Type a query and press Enter. Type "quit" to exit.')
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

        print(f"\n{_hr()}")
        print(f"  Query      : {query}")
        print(f"  Doc filter : {document_id or '(all)'}")
        print(f"  n_results  : {n_results}")
        print(_hr())

        sources = retriever.retrieve(query, n_results=n_results, document_id=document_id)

        if not sources:
            print("\n  No results returned.\n")
        else:
            print(f"\n  {len(sources)} result(s):")
            for i, src in enumerate(sources, start=1):
                print(_hr("·"))
                _print_source(i, src)

        print(_hr())


if __name__ == "__main__":
    main()
