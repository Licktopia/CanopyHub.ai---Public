"""
Backfill doc_page_numbers on chunks by re-parsing PDF footers.

Re-runs the PDF parser's _extract_doc_page_number logic (with the updated
regex) against the original PDF files and updates chunk rows that are missing
doc_page_numbers or have incorrect values.

Does NOT re-embed, re-chunk, or re-ingest — only updates the doc_page_numbers
column on existing chunk rows. Requires the original PDFs to be on disk.

Usage:
    uv run python scripts/backfill_doc_page_numbers.py [--dry-run] [--document-id ID]

Options:
    --dry-run        Print what would be updated without writing.
    --document-id    Process a single document by ID.
"""

import argparse
import logging
import sys
from pathlib import Path

# Add project root to path so shared/ingestion imports resolve.
sys.path.insert(0, str(Path(__file__).parent.parent))

import fitz

from shared.db.vector_store import PGVectorStore
from ingestion.pdf_parser import PDFParser

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("backfill_doc_page_numbers")

# Where PDFs are stored on disk.
PDF_DIRS = [
    Path("data/documents"),
    Path("uploads"),
]


def find_pdf(filename: str) -> Path | None:
    """Locate a PDF by filename across known directories."""
    for d in PDF_DIRS:
        candidate = d / filename
        if candidate.exists():
            return candidate
        # Also check subdirectories
        for match in d.rglob(filename):
            return match
    return None


def extract_page_numbers(pdf_path: Path) -> dict[int, str]:
    """
    Re-run footer page number extraction on every page of a PDF.

    Returns a dict mapping 1-based PDF page number → printed page string.
    Pages with no detected page number are omitted.
    """
    doc = fitz.open(str(pdf_path))
    result: dict[int, str] = {}

    for pg_idx in range(len(doc)):
        page = doc[pg_idx]
        raw_blocks = page.get_text("dict")["blocks"]
        page_height = page.rect.height

        dpn = PDFParser._extract_doc_page_number(raw_blocks, page_height)
        if dpn is not None:
            result[pg_idx + 1] = dpn  # 1-based

    doc.close()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill doc_page_numbers on chunks")
    parser.add_argument("--dry-run", action="store_true", help="Print without writing")
    parser.add_argument("--document-id", help="Process a single document")
    args = parser.parse_args()

    store = PGVectorStore()
    documents = store.list_documents()

    if args.document_id:
        documents = [d for d in documents if d.document_id == args.document_id]
        if not documents:
            logger.error("Document %s not found", args.document_id)
            sys.exit(1)

    total_updated = 0
    total_skipped = 0
    total_errors = 0

    for doc in documents:
        # Skip Excel documents — they don't have PDF page numbers
        if doc.filename.endswith(".xlsx"):
            logger.info("Skipping Excel document: %s", doc.document_name)
            total_skipped += 1
            continue

        pdf_path = find_pdf(doc.filename)
        if pdf_path is None:
            logger.warning("PDF not found for %s (%s), skipping", doc.document_id, doc.filename)
            total_skipped += 1
            continue

        try:
            page_map = extract_page_numbers(pdf_path)
        except Exception:
            logger.exception("Failed to parse %s", pdf_path)
            total_errors += 1
            continue

        if not page_map:
            logger.info("No page numbers found in %s", doc.document_name)
            total_skipped += 1
            continue

        # Fetch all chunks for this document
        with store._cur() as cur:
            cur.execute(
                "SELECT chunk_id, page_numbers, doc_page_numbers FROM chunks WHERE document_id = %s",
                (doc.document_id,),
            )
            chunks = cur.fetchall()

        updates: list[tuple[list[str], str]] = []  # (new_doc_page_numbers, chunk_id)

        for chunk in chunks:
            chunk_pages: list[int] = chunk["page_numbers"] or []
            old_dpn: list[str] | None = chunk["doc_page_numbers"]

            # Build new doc_page_numbers from the page map
            new_dpn = []
            for pg in chunk_pages:
                dpn = page_map.get(pg)
                if dpn is not None:
                    new_dpn.append(dpn)

            if not new_dpn:
                continue  # No page numbers found for any of this chunk's pages

            # Skip if already correct
            if old_dpn == new_dpn:
                continue

            updates.append((new_dpn, chunk["chunk_id"]))

        if not updates:
            logger.info("%s: no updates needed (%d chunks, %d pages mapped)",
                        doc.document_name, len(chunks), len(page_map))
            continue

        if args.dry_run:
            logger.info("[DRY RUN] %s: would update %d/%d chunks (pages mapped: %d)",
                        doc.document_name, len(updates), len(chunks), len(page_map))
            # Show a few examples
            for new_dpn, chunk_id in updates[:3]:
                logger.info("  %s → %s", chunk_id, new_dpn)
            if len(updates) > 3:
                logger.info("  ... and %d more", len(updates) - 3)
            continue

        # Batch update
        with store._cur() as cur:
            for new_dpn, chunk_id in updates:
                cur.execute(
                    "UPDATE chunks SET doc_page_numbers = %s WHERE chunk_id = %s",
                    (new_dpn, chunk_id),
                )
        store._db.commit()

        logger.info("%s: updated %d/%d chunks", doc.document_name, len(updates), len(chunks))
        total_updated += len(updates)

    logger.info("Done: %d chunks updated, %d docs skipped, %d errors",
                total_updated, total_skipped, total_errors)


if __name__ == "__main__":
    main()
