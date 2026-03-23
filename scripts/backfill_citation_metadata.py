"""
Backfill Bluebook citation metadata for documents that don't have it yet.

Usage:
    uv run python scripts/backfill_citation_metadata.py [--dry-run] [--document-id ID] [--bundle-id ID]

Options:
    --dry-run        Print what would be done without making any changes.
    --document-id    Process a single document by ID.
    --bundle-id      Process all documents in a bundle.

For each qualifying document, reads the first 3 pages of text from stored chunks
and runs CitationExtractor (Haiku) to classify the document type and extract
citation fields. Cost: ~$0.001–$0.002 per document.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

# Add project root to path so shared/ingestion imports resolve.
sys.path.insert(0, str(Path(__file__).parent.parent))

from shared.config import settings
from shared.db.vector_store import PGVectorStore
from ingestion.citation_extractor import CitationExtractor

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("backfill_citation_metadata")


def get_first_pages_text(store: PGVectorStore, document_id: str) -> str:
    """Fetch text from the earliest pages of a document via stored chunks.

    Uses the 3 lowest page numbers that have chunks, rather than hardcoding
    pages 1-3 — some documents (appendices) start at page 4+ because cover
    pages produce no text blocks during parsing.
    """
    with store._cur() as cur:
        # Find the 3 lowest distinct page numbers that have chunks
        cur.execute(
            """
            SELECT DISTINCT unnest(page_numbers) AS p
            FROM chunks
            WHERE document_id = %s
            ORDER BY p
            LIMIT 3
            """,
            (document_id,),
        )
        first_pages = [row["p"] for row in cur.fetchall()]
        if not first_pages:
            return ""

        cur.execute(
            """
            SELECT text, page_numbers
            FROM chunks
            WHERE document_id = %s
              AND page_numbers && %s::int[]
            ORDER BY page_numbers[1], chunk_id
            """,
            (document_id, first_pages),
        )
        rows = cur.fetchall()
    return "\n".join(row["text"] for row in rows)


def compute_page_offset(store: PGVectorStore, document_id: str) -> int | None:
    """Derive page_offset from the first chunk that has a numeric doc_page_number.

    Returns pdf_page - printed_page, or None if no numeric doc_page_numbers exist.
    """
    with store._cur() as cur:
        cur.execute(
            """
            SELECT page_numbers, doc_page_numbers
            FROM chunks
            WHERE document_id = %s
              AND doc_page_numbers IS NOT NULL
            ORDER BY page_numbers[1]
            LIMIT 10
            """,
            (document_id,),
        )
        rows = cur.fetchall()
    for row in rows:
        pages = row["page_numbers"]
        doc_pages = row["doc_page_numbers"]
        if pages and doc_pages:
            for pdf_page, doc_page in zip(pages, doc_pages):
                try:
                    candidate = pdf_page - int(doc_page)
                    # Sanity check: offset should be small and non-negative.
                    # Reject values > 100 or negative — they indicate the
                    # "page number" is actually a year or other non-page number.
                    if 0 <= candidate <= 100:
                        return candidate
                except (ValueError, TypeError):
                    continue
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill citation metadata")
    parser.add_argument("--dry-run", action="store_true", help="Print without changes")
    parser.add_argument("--document-id", help="Process a single document")
    parser.add_argument("--bundle-id", help="Process all documents in a bundle")
    args = parser.parse_args()

    # Ensure API key is available for LiteLLM
    if settings.anthropic_api_key:
        os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

    store = PGVectorStore()
    extractor = CitationExtractor()

    # Determine which documents to process
    if args.document_id:
        doc_ids = [args.document_id]
    elif args.bundle_id:
        bundle = store.get_bundle(args.bundle_id)
        if not bundle:
            logger.error("Bundle %s not found", args.bundle_id)
            sys.exit(1)
        doc_ids = [d.document_id for d in bundle.documents]
    else:
        # All documents without citation_metadata
        with store._cur() as cur:
            cur.execute(
                "SELECT document_id FROM documents WHERE citation_metadata IS NULL ORDER BY document_id"
            )
            doc_ids = [row["document_id"] for row in cur.fetchall()]

    logger.info("Found %d documents to process", len(doc_ids))

    # Also fetch document names for logging
    documents = {doc.document_id: doc for doc in store.list_documents()}

    success = 0
    skipped = 0
    failed = 0

    for doc_id in doc_ids:
        doc = documents.get(doc_id)
        if not doc:
            logger.warning("Document %s not found in registry, skipping", doc_id)
            skipped += 1
            continue

        if doc.citation_metadata is not None and not args.document_id:
            logger.info("Skipping %s (%s) — already has citation_metadata", doc_id, doc.document_name)
            skipped += 1
            continue

        text = get_first_pages_text(store, doc_id)
        if not text.strip():
            logger.warning("No text found for %s (%s), skipping", doc_id, doc.document_name)
            skipped += 1
            continue

        if args.dry_run:
            logger.info("[DRY RUN] Would extract citation metadata for %s (%s)", doc_id, doc.document_name)
            continue

        try:
            metadata = extractor.extract(text, doc.document_name)
            if metadata:
                metadata.page_offset = compute_page_offset(store, doc_id)
                store.update_citation_metadata(doc_id, metadata)
                logger.info(
                    "Updated %s (%s): type=%s, page_offset=%s",
                    doc_id, doc.document_name, metadata.citation_type.value, metadata.page_offset,
                )
                success += 1
            else:
                logger.warning("Extraction returned None for %s (%s)", doc_id, doc.document_name)
                failed += 1
        except Exception:
            logger.exception("Failed to extract for %s (%s)", doc_id, doc.document_name)
            failed += 1

    logger.info("Done: %d success, %d skipped, %d failed", success, skipped, failed)


if __name__ == "__main__":
    main()
