"""
Pytest configuration and shared fixtures.

Fixtures defined here are available to all test modules automatically.

DB fixtures
-----------
db_url   — session-scoped; skips the whole session if DATABASE_TEST_URL is unset
store    — function-scoped PGVectorStore; truncates all tables after each test

Tests that need DB access accept the `store` fixture.  Tests that are pure
unit tests (no DB) ignore it and continue to work without DATABASE_TEST_URL.

Local setup (one-time):
  docker compose -f docker-compose.yml -f docker-compose.dev.yml up
  # postgres-test service starts on port 5433
  export DATABASE_TEST_URL="postgresql://postgres:test@localhost:5433/postgres"

CI: a pgvector/pgvector:pg16 service container is started automatically by
test.yml and DATABASE_TEST_URL is injected as an env var.
"""

import math
import os

import pytest
from dotenv import load_dotenv

# Load .env before any test module is imported so module-level os.environ.get()
# calls (e.g. _TEST_DB_URL = os.environ.get("DATABASE_TEST_URL", "")) see the
# correct values. pytest does not load .env automatically.
# override=True ensures .env always wins over stale shell env vars — critical for
# DATABASE_TEST_URL so a leftover shell value never silently redirects tests to
# the production database.
load_dotenv(override=True)

# Disable Langfuse after loading .env — tests should never send traces to
# the real Langfuse instance. Must be set before Settings() is constructed.
os.environ["LANGFUSE_ENABLED"] = "false"

from shared.config import settings
from shared.db.vector_store import PGVectorStore
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    EmbeddedChunk,
)

# ── Retrieval rank log redirect ────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _redirect_retrieval_rank_log(tmp_path, monkeypatch):
    """
    Redirect the retrieval rank log to a per-test temp file.

    Prevents test runs from polluting data/logs/retrieval_rank.jsonl with
    synthetic fixture data. Each test gets its own isolated log file that
    is discarded when the test completes.
    """
    monkeypatch.setattr(settings, "retrieval_rank_log_path", str(tmp_path / "retrieval_rank.jsonl"))


# ── Shared database fixtures ───────────────────────────────────────────────────

_EMBED_DIM = 1024  # must match vector(1024) column in schema.sql


def _unit_vec(*components: float) -> list[float]:
    """Return a unit-length 1024-dim vector with the given leading components."""
    padded = list(components) + [0.0] * (_EMBED_DIM - len(components))
    mag = math.sqrt(sum(c * c for c in padded))
    return [c / mag for c in padded]


@pytest.fixture(scope="session")
def db_url() -> str:
    """
    Return the test database URL, auto-starting the postgres-test Docker container
    if it is not already running.

    DATABASE_TEST_URL must be set (it is in .env by default). If the container is
    not running, this fixture starts it via docker compose and waits up to 30 s for
    it to become ready — so `uv run pytest` just works with no manual setup.

    Skips the entire session only if DATABASE_TEST_URL is not set at all.
    """
    import subprocess
    import time
    import psycopg2

    url = os.environ.get("DATABASE_TEST_URL", "")
    if not url:
        pytest.skip(
            "DATABASE_TEST_URL not set — skipping DB-backed tests. "
            "Add DATABASE_TEST_URL=postgresql://postgres:test@localhost:5433/postgres "
            "to your .env file."
        )

    def _reachable() -> bool:
        try:
            psycopg2.connect(url).close()
            return True
        except psycopg2.OperationalError:
            return False

    if not _reachable():
        # Start the isolated test container and wait for it to accept connections.
        subprocess.run(
            [
                "docker", "compose",
                "-f", "docker-compose.yml",
                "-f", "docker-compose.dev.yml",
                "up", "-d", "postgres-test",
            ],
            check=True,
        )
        deadline = time.time() + 30
        while not _reachable():
            if time.time() > deadline:
                pytest.fail(
                    "postgres-test container started but did not become reachable "
                    "within 30 s. Check: docker compose logs postgres-test"
                )
            time.sleep(1)

    return url


@pytest.fixture(scope="session", autouse=False)
def _apply_test_migrations(db_url: str) -> None:
    """
    Run 'alembic upgrade head' against the test database once per session.

    This ensures the test database has the complete, up-to-date schema
    (including all Alembic migrations) before any DB-backed tests run.
    schema.sql (used by _ensure_schema) is intentionally NOT used here
    because it only reflects the initial schema and lacks columns added
    by later migrations.
    """
    import subprocess
    result = subprocess.run(
        ["uv", "run", "alembic", "upgrade", "head"],
        env={**os.environ, "DATABASE_URL": db_url},
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"alembic upgrade head failed:\n{result.stdout}\n{result.stderr}"
        )


@pytest.fixture
def store(db_url: str, _apply_test_migrations: None) -> PGVectorStore:
    """
    PGVectorStore backed by the test database.

    Depends on _apply_test_migrations to ensure the schema is fully up to date
    before any test runs. Truncates all tables after each test so the next
    test starts with a clean slate.
    """
    s = PGVectorStore(dsn=db_url)
    yield s
    # Rollback any aborted transaction left by a failing test before cleanup.
    s._db.rollback()
    with s._db.cursor() as cur:
        # DELETE (not TRUNCATE ... CASCADE) so that ON DELETE SET NULL on
        # conversations.bundle_id fires correctly and conversations are NOT
        # wiped — TRUNCATE CASCADE ignores ON DELETE actions and truncates
        # every dependent table, including conversations and messages.
        cur.execute("DELETE FROM chunks")
        cur.execute("DELETE FROM documents")
        cur.execute("DELETE FROM bundles")
    s._db.commit()
    s.close()


def make_embedded_chunk(
    document_id: str,
    chunk_id: str,
    text: str = "Sample text.",
    page_numbers: list[int] | None = None,
    doc_page_numbers: list[str] | None = None,
    section_title: str | None = None,
    document_name: str = "Test Document",
    chunk_type: ChunkType = ChunkType.TEXT,
    vec_component: float = 1.0,
) -> EmbeddedChunk:
    """
    Build an EmbeddedChunk with a hand-crafted unit vector.

    Used to seed the test database without calling the Voyage embedder.
    The vec_component controls the direction of the embedding so tests can
    create vectors that are meaningfully close or far from each other.
    """
    meta = ChunkMetadata(
        document_id=document_id,
        document_name=document_name,
        chunk_id=chunk_id,
        page_numbers=page_numbers or [1],
        doc_page_numbers=doc_page_numbers,
        section_title=section_title,
        token_count=len(text.split()),
        chunk_type=chunk_type,
    )
    return EmbeddedChunk(
        chunk=DocumentChunk(text=text, metadata=meta),
        embedding=_unit_vec(vec_component),
    )
