"""
Backfill OCR transcription for scanned text pages missing from the chunk index.

Scans all documents (or a single document) for pages that have image blocks in
the PDF but no corresponding chunks in the database. These are typically scanned
letters, memos, and regulatory text embedded as raster images that PyMuPDF cannot
extract text from, and that the figure extraction prompt correctly ignores (they
aren't charts/graphs).

For each uncovered page, renders a high-resolution PNG and sends it to Claude
Vision with an OCR transcription prompt. The transcribed text is embedded via
Voyage and stored as regular text chunks.

Usage:
    uv run python scripts/backfill_ocr_pages.py                     # all documents
    uv run python scripts/backfill_ocr_pages.py --document-id ID    # single document
    uv run python scripts/backfill_ocr_pages.py --dry-run            # report gaps only

Options:
    --dry-run        Report uncovered pages without calling Vision or embedding.
    --document-id    Process a single document by ID.
"""

import argparse
import logging
import sys
from pathlib import Path

# Add project root to path so shared/ingestion imports resolve.
sys.path.insert(0, str(Path(__file__).parent.parent))

import fitz

from shared.config import settings
from shared.db.vector_store import PGVectorStore
from shared.embedder.embedder import VoyageEmbedder
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    EmbeddedChunk,
    ParsedDocument,
)
from ingestion.figure_extractor import FigureExtractor
from ingestion.pdf_parser import PDFParser

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("backfill_ocr_pages")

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
        for match in d.rglob(filename):
            return match
    return None


def get_covered_pages(store: PGVectorStore, document_id: str) -> set[int]:
    """Return the set of page numbers that have at least one chunk."""
    with store._cur() as cur:
        cur.execute(
            "SELECT DISTINCT unnest(page_numbers) FROM chunks WHERE document_id = %s",
            (document_id,),
        )
        return {row["unnest"] for row in cur.fetchall()}


def get_image_pages_from_pdf(pdf_path: Path) -> set[int]:
    """Return page numbers (1-based) that contain image blocks."""
    image_pages: set[int] = set()
    with fitz.open(str(pdf_path)) as doc:
        for page_idx in range(doc.page_count):
            page = doc[page_idx]
            blocks = page.get_text("dict")["blocks"]
            if any(b.get("type") == 1 for b in blocks):
                image_pages.add(page_idx + 1)
    return image_pages


def get_all_documents(store: PGVectorStore, document_id: str | None = None) -> list[dict]:
    """Fetch documents from the database. Returns list of {document_id, filename}."""
    with store._cur() as cur:
        if document_id:
            cur.execute(
                "SELECT document_id, filename FROM documents WHERE document_id = %s",
                (document_id,),
            )
        else:
            cur.execute("SELECT document_id, filename FROM documents ORDER BY filename")
        return [{"document_id": row["document_id"], "filename": row["filename"]} for row in cur.fetchall()]


def main():
    parser = argparse.ArgumentParser(description="Backfill OCR for scanned text pages")
    parser.add_argument("--dry-run", action="store_true", help="Report gaps only, no API calls")
    parser.add_argument("--document-id", help="Process a single document by ID")
    args = parser.parse_args()

    store = PGVectorStore()
    documents = get_all_documents(store, args.document_id)
    if not documents:
        logger.info("No documents found")
        return

    # Phase 1: Scan for gaps
    logger.info("Scanning %d documents for uncovered image pages...", len(documents))
    gap_report: list[tuple[dict, list[int]]] = []
    total_uncovered = 0

    for doc in documents:
        pdf_path = find_pdf(doc["filename"])
        if not pdf_path:
            logger.warning("PDF not found for %s (%s), skipping", doc["filename"], doc["document_id"])
            continue

        covered = get_covered_pages(store, doc["document_id"])
        image_pages = get_image_pages_from_pdf(pdf_path)
        uncovered = sorted(image_pages - covered)

        if uncovered:
            gap_report.append((doc, uncovered))
            total_uncovered += len(uncovered)
            logger.info(
                "  %s: %d uncovered image pages (of %d image pages, %d covered)",
                doc["filename"], len(uncovered), len(image_pages), len(covered),
            )

    logger.info(
        "Summary: %d documents with gaps, %d total pages needing OCR",
        len(gap_report), total_uncovered,
    )

    if not gap_report:
        logger.info("No uncovered image pages found. Nothing to do.")
        return

    # Cost estimate
    estimated_vision_cost = total_uncovered * 0.002  # ~$0.002/page for Haiku Vision
    estimated_embed_cost = total_uncovered * 0.0001  # ~$0.0001/chunk for Voyage
    logger.info(
        "Estimated cost: ~$%.2f Vision + ~$%.2f embedding = ~$%.2f total",
        estimated_vision_cost, estimated_embed_cost, estimated_vision_cost + estimated_embed_cost,
    )

    if args.dry_run:
        logger.info("Dry run — exiting without processing")
        for doc, pages in gap_report:
            logger.info("  %s: pages %s", doc["filename"], pages[:20])
            if len(pages) > 20:
                logger.info("    ... and %d more", len(pages) - 20)
        return

    # Phase 2: OCR + embed + store
    extractor = FigureExtractor()
    embedder = VoyageEmbedder()
    pdf_parser = PDFParser()

    for doc, uncovered_pages in gap_report:
        pdf_path = find_pdf(doc["filename"])
        if not pdf_path:
            continue

        logger.info("Processing %s: %d pages to OCR", doc["filename"], len(uncovered_pages))

        # Parse the PDF to get page metadata (section titles, doc page numbers)
        doc_name = doc["filename"].rsplit(".", 1)[0]  # strip extension
        parsed_doc = pdf_parser.parse(pdf_path, document_id=doc["document_id"], document_name=doc_name)

        # OCR the uncovered pages
        ocr_chunks, error_count = extractor.ocr_text_pages(
            pdf_path=pdf_path,
            page_numbers=uncovered_pages,
            parsed_doc=parsed_doc,
        )

        if not ocr_chunks:
            logger.warning("  No text transcribed for %s (%d errors)", doc["filename"], error_count)
            continue

        # Embed
        logger.info("  Embedding %d OCR chunks...", len(ocr_chunks))
        embedded = embedder.embed_chunks(ocr_chunks)

        # Store
        logger.info("  Storing %d embedded chunks...", len(embedded))
        store.add_chunks(embedded)

        logger.info(
            "  Done: %d chunks added for %s (%d errors)",
            len(embedded), doc["filename"], error_count,
        )

    logger.info("Backfill complete.")


if __name__ == "__main__":
    main()
