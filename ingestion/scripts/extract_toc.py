"""
TOC extraction backfill script.

Extracts and stores the structured table of contents for documents that were
ingested before the `toc` column was added, or whose stored TOC needs refreshing.

For each eligible document the script runs the same extraction logic as the
ingestion pipeline:
  1. Open the PDF with PyMuPDF
  2. Try the embedded bookmark TOC (fitz_doc.get_toc()) — fast, no API calls
  3. If coverage is too low (< 10%), fall back to LLM extraction via Haiku
  4. Store the result as [{level, title, page}, ...] in documents.toc

Documents that already have a stored TOC are skipped unless --force is passed.
Excel files (.xlsx) are skipped automatically — they have no PDF TOC.
Documents whose PDF file is missing from disk are also skipped with a warning.

Usage:
    # Backfill all documents with toc IS NULL
    uv run python ingestion/scripts/extract_toc.py

    # Re-extract even if toc is already populated
    uv run python ingestion/scripts/extract_toc.py --force

    # Process a single document only
    uv run python ingestion/scripts/extract_toc.py --document-id <uuid>

    # Dry run — show what would be processed without any file I/O or API calls
    uv run python ingestion/scripts/extract_toc.py --dry-run

Requires ANTHROPIC_API_KEY in .env (or already in your environment) only when
LLM extraction is needed.  Many documents will be handled by the fast embedded
TOC path with no API calls.
"""

import argparse
import sys
import time
from pathlib import Path

# Allow running from the repo root without installing the package
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("litellm").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


def _hr(char: str = "-", width: int = 72) -> str:
    return char * width


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract and store structured TOC for all PDF documents.",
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
        help="Re-extract even if a TOC is already stored.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be processed without any I/O or API calls.",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()

    from shared.config import settings
    from shared.db.vector_store import PGVectorStore
    from ingestion.pdf_parser import PDFParser

    print(_hr())
    print("  TOC Extraction Backfill Script")
    print(_hr())

    upload_dir = Path(settings.upload_dir)
    vector_store = PGVectorStore()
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
    skipped_has_toc = []
    skipped_xlsx = []
    skipped_missing = []

    for doc in target_docs:
        # Excel files have no PDF TOC
        if doc.filename.endswith(".xlsx"):
            skipped_xlsx.append(doc)
            continue

        # File must exist on disk
        pdf_path = upload_dir / doc.filename
        if not pdf_path.exists():
            skipped_missing.append(doc)
            continue

        # Skip if already populated (unless --force)
        existing_toc = vector_store.get_document_toc(doc.document_id)
        if existing_toc is not None and not args.force:
            skipped_has_toc.append(doc)
            continue

        to_process.append((doc, pdf_path))

    print(f"\n  Total documents:   {len(all_docs)}")
    print(f"  Already have TOC:  {len(skipped_has_toc)}")
    print(f"  Excel (skipped):   {len(skipped_xlsx)}")
    print(f"  File missing:      {len(skipped_missing)}")
    print(f"  To process:        {len(to_process)}")
    if args.force and skipped_has_toc:
        print(f"  (--force: will re-extract {len(to_process)} document(s))")
    if args.dry_run:
        print("\n  [DRY RUN — no I/O or API calls will be made]\n")

    if skipped_missing:
        print("\n  WARNING — PDF files not found on disk:")
        for doc in skipped_missing:
            print(f"    • {doc.filename} ({doc.document_id})")

    if not to_process:
        print("\n  All eligible documents already have a stored TOC. Nothing to do.\n")
        print("  Use --force to re-extract all documents.\n")
        return

    if args.dry_run:
        print("\n  Documents that would be processed:")
        for doc, path in to_process:
            print(f"    • {doc.filename} ({doc.document_id})")
        print()
        return

    print()

    # Instantiate parser once — LLM client initialised lazily on first use
    parser_obj = PDFParser()

    succeeded = 0
    no_toc_found = 0
    errors = 0

    for doc_num, (doc, pdf_path) in enumerate(to_process, 1):
        print(_hr("."))
        print(f"  [{doc_num}/{len(to_process)}] {doc.filename}")
        print(f"         document_id: {doc.document_id}")
        print(f"         has_toc:     {doc.has_toc}")

        start_time = time.monotonic()
        try:
            import fitz  # PyMuPDF

            with fitz.open(str(pdf_path)) as fitz_doc:
                from ingestion.pdf_parser import MIN_TOC_COVERAGE

                section_map, structured_toc = parser_obj._build_section_map(fitz_doc)
                page_count = fitz_doc.page_count
                toc_coverage = len(section_map) / page_count if page_count > 0 else 0
                source = "embedded"

                if toc_coverage < MIN_TOC_COVERAGE:
                    if section_map:
                        print(
                            f"         embedded TOC too sparse "
                            f"({len(section_map)} entries / {page_count} pages = "
                            f"{toc_coverage:.1%}) — trying LLM"
                        )
                    section_map, structured_toc = parser_obj._extract_toc_with_llm(fitz_doc)
                    source = "llm"

            elapsed = time.monotonic() - start_time

            if structured_toc:
                vector_store.update_document_toc(doc.document_id, structured_toc)
                print(
                    f"         stored {len(structured_toc)} entries "
                    f"(source: {source}, {elapsed:.1f}s)"
                )
                succeeded += 1
            else:
                print(f"         no TOC found ({elapsed:.1f}s) — skipping")
                no_toc_found += 1

        except Exception as exc:
            elapsed = time.monotonic() - start_time
            print(f"         FAILED after {elapsed:.1f}s: {exc}")
            logger.exception("TOC extraction failed for document %s", doc.document_id)
            errors += 1

    print(_hr())
    print(f"  Done.")
    print(f"  TOC stored:      {succeeded}")
    print(f"  No TOC found:    {no_toc_found}")
    if errors:
        print(f"  Errors:          {errors} document(s) failed — check logs above.")
    print(_hr())
    print()


if __name__ == "__main__":
    main()
