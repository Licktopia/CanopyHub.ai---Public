"""
Backfill page_bboxes on vision-extracted chunks (figure_description, table_description).

Re-parses the original PDF files to extract bounding box coordinates for images
and tables, then updates chunks that are missing page_bboxes. Does NOT call
any vision/LLM APIs — only local PDF parsing via PyMuPDF and pdfplumber.

Usage:
    uv run python scripts/backfill_page_bboxes.py [--dry-run] [--document-id ID]

Options:
    --dry-run        Print what would be updated without writing.
    --document-id    Process a single document by ID.
"""

import argparse
import logging
import re
import sys
from pathlib import Path

# Add project root to path so shared/ingestion imports resolve.
sys.path.insert(0, str(Path(__file__).parent.parent))

import pdfplumber
import fitz

from shared.db.vector_store import PGVectorStore

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("backfill_page_bboxes")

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



def extract_image_bboxes(
    pdf_path: Path,
    target_pages: set[int] | None = None,
) -> dict[int, list[tuple[tuple[float, float, float, float], str]]]:
    """
    Extract image bounding boxes and nearby text from specific pages using PyMuPDF.

    Args:
        pdf_path: Path to the PDF file.
        target_pages: Set of 1-indexed page numbers to scan. None = all pages.

    Returns page_number (1-indexed) → list of (bbox, nearby_text) tuples where
    bbox is (x0, y0, x1, y1) in pre-rotation PDF points and nearby_text is text
    extracted from around the image (captions, labels) for content-based matching.
    """
    page_images: dict[int, list[tuple[tuple[float, float, float, float], str]]] = {}
    doc = fitz.open(str(pdf_path))
    try:
        for page_idx in range(len(doc)):
            page_num = page_idx + 1
            if target_pages and page_num not in target_pages:
                continue
            page = doc[page_idx]
            # Note: do NOT pass TEXT_PRESERVE_WHITESPACE — it suppresses image blocks.
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") == 1:  # image block
                    bbox = tuple(block["bbox"])
                    # Extract text near the image — captions, labels, axis text.
                    # Expand bbox slightly to catch captions above/below.
                    clip = fitz.Rect(
                        bbox[0] - 20, bbox[1] - 40,
                        bbox[2] + 20, bbox[3] + 20,
                    )
                    nearby_text = page.get_text("text", clip=clip).strip()
                    page_images.setdefault(page_num, []).append((bbox, nearby_text))
    finally:
        doc.close()
    return page_images


def extract_table_bboxes(
    pdf_path: Path,
    target_pages: set[int] | None = None,
) -> dict[int, list[tuple[tuple[float, float, float, float], str]]]:
    """
    Extract table bounding boxes and content from specific pages using pdfplumber.

    Args:
        pdf_path: Path to the PDF file.
        target_pages: Set of 1-indexed page numbers to scan. None = all pages.

    Returns page_number (1-indexed) → list of (bbox, text) tuples where bbox is
    (x0, y0, x1, y1) in pre-rotation PDF points and text is the flattened table
    content (used for content-based matching to vision chunks).
    Skips pages that pdfplumber cannot parse (corrupt fonts, malformed objects).
    """
    page_tables: dict[int, list[tuple[tuple[float, float, float, float], str]]] = {}
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page_idx, page in enumerate(pdf.pages):
            page_num = page_idx + 1
            if target_pages and page_num not in target_pages:
                continue
            try:
                tables = page.find_tables()
            except Exception:
                logger.warning("pdfplumber failed on page %d of %s — skipping", page_num, pdf_path.name)
                continue
            for table in tables:
                rows = table.extract()
                flat_text = " ".join(
                    cell for row in (rows or []) for cell in row if cell
                )
                page_tables.setdefault(page_num, []).append(
                    (tuple(table.bbox), flat_text)
                )
    return page_tables


def union_bbox(bboxes: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    """Compute the union bounding box from a list of bboxes."""
    return (
        min(b[0] for b in bboxes),
        min(b[1] for b in bboxes),
        max(b[2] for b in bboxes),
        max(b[3] for b in bboxes),
    )


def _word_set(text: str) -> set[str]:
    """Extract lowercase words from text for overlap scoring."""
    return set(re.findall(r'\w+', text.lower()))


def match_bbox_by_content(
    chunk_text: str,
    table_entries: list[tuple[tuple[float, float, float, float], str]],
) -> tuple[float, float, float, float]:
    """
    Match a chunk to the best-fitting table bbox using word overlap.

    Compares the chunk's text against each table's extracted content and
    returns the bbox of the best match. Falls back to union if no clear
    winner (best score < 0.1 or tie).
    """
    chunk_words = _word_set(chunk_text)
    if not chunk_words:
        return union_bbox([bbox for bbox, _ in table_entries])

    scores: list[tuple[float, int]] = []
    for i, (_, table_text) in enumerate(table_entries):
        table_words = _word_set(table_text)
        if not table_words:
            scores.append((0.0, i))
            continue
        overlap = len(chunk_words & table_words)
        # Normalize by the smaller set to handle size differences
        score = overlap / min(len(chunk_words), len(table_words))
        scores.append((score, i))

    scores.sort(reverse=True)
    best_score, best_idx = scores[0]

    # Require a meaningful match and clear separation from runner-up
    if best_score < 0.1:
        return union_bbox([bbox for bbox, _ in table_entries])
    if len(scores) > 1 and scores[1][0] > 0 and best_score / scores[1][0] < 1.3:
        # Too close to call — use union
        return union_bbox([bbox for bbox, _ in table_entries])

    return table_entries[best_idx][0]


def backfill(dry_run: bool = False, document_id: str | None = None, force: bool = False) -> None:
    """Main backfill logic."""
    store = PGVectorStore()

    # Find chunks to update — missing page_bboxes, or all if --force.
    null_filter = "" if force else "AND c.page_bboxes IS NULL"
    doc_filter = ""
    params: list = []
    if document_id:
        doc_filter = "AND c.document_id = %s"
        params.append(document_id)

    with store._cur() as cur:
        cur.execute(f"""
            SELECT c.chunk_id, c.document_id, c.chunk_type, c.page_numbers,
                   c.text, d.filename
            FROM chunks c
            JOIN documents d ON d.document_id = c.document_id
            WHERE c.chunk_type IN ('figure_description', 'table_description')
              {null_filter}
              {doc_filter}
            ORDER BY c.document_id, c.page_numbers
        """, params)
        rows = cur.fetchall()

    if not rows:
        logger.info("No chunks need backfilling.")
        return

    # Group by document to avoid re-parsing the same PDF multiple times.
    doc_chunks: dict[str, list] = {}
    doc_filenames: dict[str, str] = {}
    for row in rows:
        chunk_id = row["chunk_id"]
        doc_id = row["document_id"]
        chunk_type = row["chunk_type"]
        page_numbers = row["page_numbers"]
        chunk_text = row["text"]
        filename = row["filename"]
        doc_chunks.setdefault(doc_id, []).append((chunk_id, chunk_type, page_numbers, chunk_text))
        doc_filenames[doc_id] = filename

    logger.info(
        "Found %d chunks across %d documents to backfill.",
        len(rows), len(doc_chunks),
    )

    updated = 0
    skipped = 0

    for doc_id, chunks in doc_chunks.items():
        filename = doc_filenames[doc_id]
        pdf_path = find_pdf(filename)
        if not pdf_path:
            logger.warning("PDF not found for %s (%s) — skipping %d chunks", doc_id, filename, len(chunks))
            skipped += len(chunks)
            continue

        # Collect only the pages we actually need bboxes for.
        figure_pages: set[int] = set()
        table_pages: set[int] = set()
        for _, chunk_type, page_numbers, _ in chunks:
            pg = page_numbers[0] if page_numbers else None
            if pg is None:
                continue
            if chunk_type == "figure_description":
                figure_pages.add(pg)
            else:
                table_pages.add(pg)

        logger.info(
            "Parsing %s (%d chunks, %d figure pages, %d table pages)",
            filename, len(chunks), len(figure_pages), len(table_pages),
        )

        # Extract bboxes only for the pages we need.
        try:
            image_bboxes = extract_image_bboxes(pdf_path, figure_pages) if figure_pages else {}
            table_bboxes = extract_table_bboxes(pdf_path, table_pages) if table_pages else {}
        except Exception:
            logger.exception("Failed to parse %s — skipping %d chunks", filename, len(chunks))
            skipped += len(chunks)
            continue

        for chunk_id, chunk_type, page_numbers, chunk_text in chunks:
            # Use the first page number to look up bboxes.
            page_num = page_numbers[0] if page_numbers else None
            if page_num is None:
                skipped += 1
                continue

            if chunk_type == "figure_description":
                entries = image_bboxes.get(page_num, [])
            else:  # table_description
                entries = table_bboxes.get(page_num, [])

            if not entries:
                logger.debug("No %s bbox on page %d for %s", chunk_type, page_num, chunk_id)
                skipped += 1
                continue

            # Content-based matching: compare chunk text against extracted
            # text near each bbox (table cell content or figure captions).
            if len(entries) == 1:
                matched_bbox = entries[0][0]
            else:
                matched_bbox = match_bbox_by_content(chunk_text, entries)

            page_bbox_value = {str(page_num): list(matched_bbox)}

            if dry_run:
                logger.info(
                    "[DRY RUN] Would update %s: page_bboxes=%s",
                    chunk_id, page_bbox_value,
                )
            else:
                with store._cur() as cur:
                    cur.execute(
                        "UPDATE chunks SET page_bboxes = %s WHERE chunk_id = %s",
                        (
                            __import__("psycopg2").extras.Json(page_bbox_value),
                            chunk_id,
                        ),
                    )
                store._db.commit()

            updated += 1

    logger.info(
        "Backfill complete: %d updated, %d skipped%s",
        updated, skipped, " (dry run)" if dry_run else "",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backfill page_bboxes for vision-extracted chunks")
    parser.add_argument("--dry-run", action="store_true", help="Print changes without writing")
    parser.add_argument("--document-id", help="Process a single document")
    parser.add_argument("--force", action="store_true", help="Re-process all chunks, not just missing")
    args = parser.parse_args()

    backfill(dry_run=args.dry_run, document_id=args.document_id, force=args.force)
