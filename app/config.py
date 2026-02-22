"""
Application configuration.

Pydantic Settings reads values from environment variables and the .env file.
All configuration lives here — nothing is hardcoded elsewhere in the app.

Usage:
    from app.config import settings
    print(settings.chroma_persist_dir)
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # Don't raise an error for extra env vars (e.g. system vars)
        extra="ignore",
    )

    # ── LLM ──────────────────────────────────────────────────────────────────
    anthropic_api_key: str = ""

    # LiteLLM model strings — format: "provider/model-id"
    # Haiku for lightweight tasks (~20x cheaper than Sonnet), Sonnet for
    # citation-critical answer generation where accuracy is non-negotiable.
    claude_model_heavy: str = "anthropic/claude-sonnet-4-6"
    claude_model_light: str = "anthropic/claude-haiku-4-5"

    # ── Embeddings ────────────────────────────────────────────────────────────
    # "local" = BAAI/bge-m3 on GPU (Phase 1-3, free)
    # "voyage" = voyage-law-2 API (Phase 4+, legal-specific)
    embedding_provider: str = "local"
    local_embedding_model: str = "BAAI/bge-m3"

    voyage_api_key: str = ""
    voyage_embedding_model: str = "voyage-law-2"
    voyage_rerank_model: str = "rerank-2.5"

    # ── Storage ───────────────────────────────────────────────────────────────
    chroma_persist_dir: str = "./data/chroma"
    upload_dir: str = "./data/documents"

    # ── Chunking ──────────────────────────────────────────────────────────────
    # Target tokens per chunk. Legal sections can run long — 600 tokens is a
    # reasonable default that keeps chunks coherent without losing context.
    chunk_size: int = 600
    # Overlap ensures that sentences at chunk boundaries appear in both
    # adjacent chunks, preventing context loss at splits.
    chunk_overlap: int = 100

    # ── Retrieval ─────────────────────────────────────────────────────────────
    # Phase 1-3: return this many chunks directly to Claude (no reranker yet)
    top_k_results: int = 10
    # Phase 4+: retrieve broadly first, then rerank down to a smaller set
    top_k_retrieval: int = 20  # broad initial retrieval
    top_k_rerank: int = 5      # after reranking


# Module-level singleton — import this everywhere instead of instantiating Settings directly.
# Pydantic reads the .env file once at import time.
settings = Settings()
