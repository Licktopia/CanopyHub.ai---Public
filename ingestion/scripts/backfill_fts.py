"""
FTS vector backfill script.

Populates `chunks.fts_vector` for rows that were ingested before the FTS
migration ran (revision d1e2f3a4b5c6). The migration added the column and
trigger, but left existing rows NULL to avoid a full table rewrite under
a transaction lock.

Run this script once after deploying the FTS migration to make all existing
chunks searchable via PostgreSQL full-text search.

Usage:
    # Dry run — show how many chunks need backfill
    uv run python ingestion/scripts/backfill_fts.py --dry-run

    # Backfill all NULL rows in batches of 500 (default)
    uv run python ingestion/scripts/backfill_fts.py

    # Use a larger batch size for faster throughput on prod
    uv run python ingestion/scripts/backfill_fts.py --batch-size 1000

Requires DATABASE_URL in .env (or already in your environment).
Safe to run while the application is live — batched UPDATEs hold short
row-level locks only. The trigger handles new ingestions automatically;
this script is only needed for pre-migration rows.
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

logger = logging.getLogger(__name__)


def _hr(char: str = "-", width: int = 72) -> str:
    return char * width


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Populate fts_vector for chunks ingested before the FTS migration.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=500,
        metavar="N",
        help="Number of rows to update per batch (default: 500).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show how many rows need backfill without updating anything.",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()

    import psycopg2
    import psycopg2.extras
    from shared.config import settings

    print(_hr())
    print("  FTS Vector Backfill Script")
    print(_hr())

    dsn = settings.database_url
    if not dsn:
        print("\nERROR: DATABASE_URL is not set. Check your .env file.\n")
        sys.exit(1)

    conn = psycopg2.connect(dsn)
    conn.autocommit = False

    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM chunks WHERE fts_vector IS NULL")
            null_count = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM chunks")
            total_count = cur.fetchone()[0]

        print(f"\n  Total chunks:       {total_count:,}")
        print(f"  Missing fts_vector: {null_count:,}")
        print(f"  Already populated:  {total_count - null_count:,}")

        if null_count == 0:
            print("\n  All chunks already have fts_vector populated. Nothing to do.\n")
            return

        if args.dry_run:
            print(f"\n  [DRY RUN] Would update {null_count:,} chunks in batches of {args.batch_size}.\n")
            return

        print(f"\n  Backfilling {null_count:,} chunks in batches of {args.batch_size}...")
        print()

        batch_num = 0
        total_updated = 0
        start = time.monotonic()

        while True:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE chunks
                    SET    fts_vector = to_tsvector('english', text)
                    WHERE  chunk_id IN (
                        SELECT chunk_id FROM chunks
                        WHERE  fts_vector IS NULL
                        LIMIT  %s
                    )
                    """,
                    (args.batch_size,),
                )
                updated = cur.rowcount
            conn.commit()

            if updated == 0:
                break

            batch_num += 1
            total_updated += updated
            elapsed = time.monotonic() - start
            rate = total_updated / elapsed if elapsed > 0 else 0
            remaining = null_count - total_updated
            eta = remaining / rate if rate > 0 else 0

            print(
                f"  Batch {batch_num:3d}: {updated} rows  |  "
                f"total {total_updated:,}/{null_count:,}  |  "
                f"{rate:.0f} rows/s  |  ETA {eta:.0f}s"
            )

        elapsed = time.monotonic() - start
        print()
        print(_hr())
        print(f"  Done. Backfilled {total_updated:,} chunks in {elapsed:.1f}s.")
        print(_hr())
        print()

    except Exception:
        conn.rollback()
        logger.exception("Backfill failed — rolled back last batch.")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
