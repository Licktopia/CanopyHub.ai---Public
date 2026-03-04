"""
Entity extraction migration script.

Builds entity indexes for documents that were ingested before entity extraction
was enabled (or when ENTITY_EXTRACTION_ENABLED was false). Safe to run at any
time — documents that already have an entity index are skipped by default.

The entity index is stored in the document registry JSON (not ChromaDB), so
no re-embedding or vector store rebuild is needed. Chunks already in ChromaDB
are annotated with entity_mentions only if entity extraction was enabled at
ingestion time; this script does NOT back-fill chunk-level metadata (that
would require touching every chunk record in ChromaDB, which is expensive and
not necessary for the list_entities tool to work).

Usage:
    # Extract entities for all documents that don't have an index yet
    uv run python ingestion/scripts/extract_entities.py

    # Re-extract even if an index already exists (useful after taxonomy updates)
    uv run python ingestion/scripts/extract_entities.py --force

    # Process a single document only
    uv run python ingestion/scripts/extract_entities.py --document-id <uuid>

    # Dry run — show what would be processed without making API calls
    uv run python ingestion/scripts/extract_entities.py --dry-run

Requires ANTHROPIC_API_KEY in .env (or already in your environment).
"""

import argparse
import sys
import time
from pathlib import Path

# Allow running from the repo root without installing the package
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
# Silence chatty third-party libraries
logging.getLogger("chromadb").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("litellm").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


def _hr(char: str = "-", width: int = 72) -> str:
    return char * width


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build entity indexes for documents that don't have one yet.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--document-id",
        metavar="UUID",
        help="Process only this document (skip all others).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-extract even if an entity index already exists.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be processed without making any API calls.",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()

    from shared.config import settings
    from shared.db.vector_store import ChromaVectorStore
    from ingestion.entity_extractor import EntityExtractor

    if not settings.entity_extraction_enabled and not args.force:
        print(
            "\nEntity extraction is disabled (ENTITY_EXTRACTION_ENABLED=false).\n"
            "Set ENTITY_EXTRACTION_ENABLED=true in .env, or pass --force to override.\n"
        )
        sys.exit(0)

    print(_hr())
    print("  Entity Extraction Migration Script")
    print(_hr())

    vector_store = ChromaVectorStore()
    all_docs = vector_store.list_documents()

    if not all_docs:
        print("\nNo documents registered. Nothing to do.\n")
        return

    # Filter to target documents
    if args.document_id:
        target_docs = [d for d in all_docs if d.document_id == args.document_id]
        if not target_docs:
            print(f"\nDocument {args.document_id!r} not found in registry.\n")
            sys.exit(1)
    else:
        target_docs = all_docs

    # Determine which documents need processing
    to_process = []
    skipped = []
    for doc in target_docs:
        existing_index = vector_store.get_entity_index(doc.document_id)
        if existing_index is not None and not args.force:
            skipped.append(doc)
        else:
            to_process.append(doc)

    print(f"\n  Total documents:   {len(all_docs)}")
    print(f"  Already indexed:   {len(skipped)}")
    print(f"  To process:        {len(to_process)}")
    if args.force and skipped:
        print(f"  (--force: will re-extract {len(to_process)} document(s))")
    if args.dry_run:
        print("\n  [DRY RUN — no API calls will be made]\n")

    if not to_process:
        print("\n  All documents already have entity indexes. Nothing to do.\n")
        print("  Use --force to re-extract all documents.\n")
        return

    if args.dry_run:
        print("\n  Documents that would be processed:")
        for doc in to_process:
            print(f"    • {doc.filename} ({doc.document_id})")
        print()
        return

    print()

    # Initialise extractor once — taxonomy loaded once, system prompt cached across all docs
    extractor = EntityExtractor()

    total_entries = 0
    errors = 0

    for doc_num, doc in enumerate(to_process, 1):
        print(_hr("."))
        print(f"  [{doc_num}/{len(to_process)}] {doc.filename}")
        print(f"         document_id: {doc.document_id}")
        print(f"         chunks:      {doc.chunk_count}")

        chunks = vector_store.get_document_chunks(doc.document_id)
        if not chunks:
            print("         WARNING: no chunks found in ChromaDB — skipping")
            errors += 1
            continue

        start_time = time.monotonic()

        def _progress(done: int, total: int) -> None:
            pct = int(100 * done / total) if total else 0
            # Overwrite the same line for compact output
            print(f"\r         extracting... {done}/{total} chunks ({pct}%)", end="", flush=True)

        try:
            _, index = extractor.extract(chunks, on_progress=_progress)
            elapsed = time.monotonic() - start_time
            print(f"\r         extracted {len(index.entities):,} entities in {elapsed:.1f}s     ")

            vector_store.store_entity_index(index)
            total_entries += len(index.entities)
            print(f"         stored entity index: {len(index.entities)} entries")

        except Exception as exc:
            elapsed = time.monotonic() - start_time
            print(f"\r         FAILED after {elapsed:.1f}s: {exc}     ")
            logger.exception("Entity extraction failed for document %s", doc.document_id)
            errors += 1

    print(_hr())
    print(f"  Done. Processed {len(to_process) - errors}/{len(to_process)} documents.")
    print(f"  Total entity index entries written: {total_entries:,}")
    if errors:
        print(f"  Errors: {errors} document(s) failed — check logs above.")
    print(_hr())
    print()


if __name__ == "__main__":
    main()
