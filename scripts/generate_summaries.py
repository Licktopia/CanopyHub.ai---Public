"""
Backfill auto-generated summaries for documents that have no description.

Usage:
    uv run python scripts/generate_summaries.py [--dry-run] [--force]

Options:
    --dry-run   Print what would be done without making any changes.
    --force     Regenerate summaries even for documents that already have one.

Each document's first 3 text chunks are sent to Haiku to produce a 1-2 sentence
description of what the document covers. The description is stored in the documents
table and injected into the agent scope context during queries.
"""

import argparse
import logging
import sys
from pathlib import Path

# Add project root to path so shared/ingestion imports resolve.
sys.path.insert(0, str(Path(__file__).parent.parent))

import litellm

from shared.config import settings
from shared.db.vector_store import PGVectorStore
from shared.models.schemas import ChunkType, DocumentChunk

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("generate_summaries")

PROMPT_PATH = Path(__file__).parent.parent / "ingestion" / "domain" / "programs" / "global" / "document_summary.txt"


def generate_summary(chunks: list[DocumentChunk], document_name: str) -> str | None:
    if settings.anthropic_api_key:
        import os
        os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

    text_chunks = [c for c in chunks if c.metadata.chunk_type != ChunkType.FIGURE_DESCRIPTION][:3]
    if not text_chunks:
        text_chunks = [c for c in chunks if c.metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION][:3]
    if not text_chunks:
        return None

    sample_text = "\n\n".join(c.text for c in text_chunks)[:3000]
    prompt = PROMPT_PATH.read_text().format(document_name=document_name, sample_text=sample_text)
    try:
        response = litellm.completion(
            model=settings.model_light,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=150,
        )
        summary = (response.choices[0].message.content or "").strip()
        summary = "\n".join(
            line for line in summary.splitlines() if not line.startswith("#")
        ).strip()
        return summary or None
    except Exception:
        logger.exception("Summary generation failed for %r", document_name)
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print actions without saving")
    parser.add_argument("--force", action="store_true", help="Regenerate even existing summaries")
    args = parser.parse_args()

    vector_store = PGVectorStore(dsn=settings.database_url)

    documents = vector_store.list_documents()
    to_process = [d for d in documents if args.force or not d.description]

    logger.info(
        "Found %d documents total; %d need summaries", len(documents), len(to_process)
    )

    if not to_process:
        logger.info("Nothing to do.")
        return

    # Fetch bundle membership for all docs in one query so we can use the
    # human-readable role label ("Appendix A — Emissions Inventory") as the
    # document_name context in the summary prompt instead of the raw filename.
    doc_ids = [d.document_id for d in to_process]
    bundle_membership = vector_store.get_bundle_membership_for_documents(doc_ids)

    for i, doc in enumerate(to_process, 1):
        logger.info("[%d/%d] %s — %s", i, len(to_process), doc.document_id[:8], doc.filename)

        chunks = vector_store.get_chunks_for_document(doc.document_id, limit=3)
        if not chunks:
            logger.warning("  No chunks found — skipping")
            continue

        if args.dry_run:
            logger.info("  [dry-run] would generate summary from %d chunks", len(chunks))
            continue

        membership = bundle_membership.get(doc.document_id)
        document_name = (membership[2] if membership and membership[2] else None) or doc.filename
        summary = generate_summary(chunks, document_name)
        if summary:
            vector_store.update_document_metadata(doc.document_id, description=summary)
            logger.info("  Summary: %s", summary[:100])
        else:
            logger.warning("  Summary generation returned None — skipping")

    logger.info("Done.")


if __name__ == "__main__":
    main()
