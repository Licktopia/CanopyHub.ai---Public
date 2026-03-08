"""
Application configuration.

Pydantic Settings reads values from environment variables and the .env file.
All configuration lives here — nothing is hardcoded elsewhere in the app.

Usage:
    from shared.config import settings
    print(settings.database_url)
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
    # Named by tier (not provider) so swapping to OpenAI/Gemini is just a
    # config change: MODEL_HEAVY="openai/gpt-4o" MODEL_LIGHT="openai/gpt-4o-mini"
    model_heavy: str = "anthropic/claude-sonnet-4-6"
    model_light: str = "anthropic/claude-haiku-4-5"

    # ── Embeddings ────────────────────────────────────────────────────────────
    # "local" = BAAI/bge-m3 on GPU (Phase 1-3, free)
    # "voyage" = voyage-law-2 API (Phase 4+, legal-specific)
    embedding_provider: str = "local"
    local_embedding_model: str = "BAAI/bge-m3"
    # bge-m3 supports up to 8192 tokens, but very long chunks (large tables)
    # cause extreme padding overhead: one 6000-token table chunk in a batch of 32
    # forces ALL 32 chunks to run at 6000-token length, making the batch ~12x slower.
    # 4096 tokens ≈ 3000 words — captures the full content of all but the largest
    # appendix tables. Raise this in .env if truncation hurts retrieval quality.
    embedding_max_seq_length: int = 4096

    voyage_api_key: str = ""
    voyage_embedding_model: str = "voyage-law-2"
    voyage_rerank_model: str = "rerank-2.5"

    # ── Storage ───────────────────────────────────────────────────────────────
    # PostgreSQL + pgvector connection string.
    # Local dev:   postgresql://postgres:postgres@localhost:5432/sip_analyzer
    # Docker:      postgresql://postgres:postgres@db:5432/sip_analyzer
    # AWS RDS:     pulled from Secrets Manager and injected as DATABASE_URL
    database_url: str = "postgresql://postgres:postgres@localhost:5432/sip_analyzer"
    # Root data directory. Holds the BM25 index pickle, uploaded PDFs, and logs.
    # In Docker / ECS: set to the EFS mount point (e.g. /app/data).
    data_dir: str = "./data"
    upload_dir: str = "./data/documents"

    # ── Chunking ──────────────────────────────────────────────────────────────
    # Target tokens per chunk. Legal sections can run long — 600 tokens is a
    # reasonable default that keeps chunks coherent without losing context.
    chunk_size: int = 600
    # Overlap ensures that sentences at chunk boundaries appear in both
    # adjacent chunks, preventing context loss at splits.
    chunk_overlap: int = 100

    # ── Reranker ──────────────────────────────────────────────────────────────
    # Set RERANKER_ENABLED=false to bypass reranking and compare quality against RRF-only.
    reranker_enabled: bool = True
    # "local" = bge-reranker-v2-m3 on GPU (Phase 4)
    # "voyage" = rerank-2.5 API (Phase 4+)
    reranker_provider: str = "voyage"
    local_rerank_model: str = "BAAI/bge-reranker-v2-m3"

    # ── Retrieval ─────────────────────────────────────────────────────────────
    # Phase 1-3: return this many chunks directly to Claude (no reranker yet)
    top_k_results: int = 10
    # Phase 4+: retrieve broadly first, then rerank down to a smaller set.
    # top_k_retrieval: broad initial fetch (50 gives RRF plenty to work with).
    # top_k_rerank:    final chunks passed to Claude after cross-encoder reranking.
    top_k_retrieval: int = 50  # broad initial retrieval before reranking
    top_k_rerank: int = 15     # after reranking

    # BM25 tuning — see app/db/bm25_index.py
    # k1: term frequency saturation (1.2–2.0 typical). Higher = more weight on repeated terms.
    # b:  length normalization (0 = none, 1 = full). Lower values (0.5–0.6) help avoid
    #     penalizing long SIP chunks. BM25Okapi defaults: k1=1.5, b=0.75.
    bm25_k1: float = 1.5
    bm25_b: float = 0.75

    # RRF damping constant — 60 is the standard from Cormack et al. (2009).
    # Lower values amplify rank differences between vector and BM25 results.
    rrf_k: int = 60

    # ── Agent ─────────────────────────────────────────────────────────────────
    # Maximum tool-call iterations before the agent is forced to produce a final
    # answer. Raise this for complex multi-facility or multi-document queries.
    agent_max_turns: int = 20
    # Token budget for conversation history passed to the agent on follow-up
    # queries. The backend trims the oldest Q&A pairs first to stay within this
    # limit. Keeps recent context while protecting the document retrieval budget.
    conversation_history_token_budget: int = 15000

    # ── Document Summary Generation ──────────────────────────────────────────
    # Set SUMMARY_GENERATION_ENABLED=false to skip auto-summary during ingestion.
    summary_generation_enabled: bool = True

    # ── Entity Extraction ─────────────────────────────────────────────────────
    # Set ENTITY_EXTRACTION_ENABLED=false to skip entity extraction during
    # ingestion (useful when iterating on chunking or embeddings without
    # spending API credits on entity extraction every run).
    entity_extraction_enabled: bool = True
    # How many chunks to process per progress-bar update during entity
    # extraction. This is a UI reporting throttle — extraction always runs
    # on every chunk; this only controls how often the progress callback fires.
    entity_extraction_batch_size: int = 10

    # ── Job Queue ─────────────────────────────────────────────────────────────
    # Redis URL used by Celery as message broker and result backend.
    # Local dev (no Docker): redis://localhost:6379/0
    # Docker Compose:        redis://redis:6379/0
    redis_url: str = "redis://localhost:6379/0"

    # ── Logging & Monitoring ──────────────────────────────────────────────────
    # "text" — human-readable (local dev default)
    # "json" — structured JSON lines (set in production for CloudWatch Insights)
    log_format: str = "text"
    # Sentry DSN — leave empty to disable Sentry. In production, pulled from
    # Secrets Manager and injected as SENTRY_DSN into the ECS task definition.
    sentry_dsn: str = ""
    # CloudWatch log group for LLM cost records. When set, the cost tracker
    # writes each usage record to this log group in addition to the JSONL file.
    # Log stream name: "usage/{date}" (one stream per day).
    # Leave empty to disable CloudWatch cost logging (local dev default).
    cloudwatch_cost_log_group: str = ""

    # ── Tutorial ──────────────────────────────────────────────────────────────
    # Comma-separated bundle UUIDs protected from deletion — used to lock the
    # tutorial demo bundle (Hawaii Regional Haze SIP) so it can't be accidentally
    # removed. Set after first ingestion: PROTECTED_BUNDLE_IDS=<bundle-uuid>
    # Stored as a raw string so pydantic-settings doesn't try to JSON-decode it;
    # use the `protected_bundle_id_list` property to get a parsed list.
    protected_bundle_ids: str = ""

    @property
    def protected_bundle_id_list(self) -> list[str]:
        """Return protected_bundle_ids parsed as a list (comma-separated)."""
        return [item.strip() for item in self.protected_bundle_ids.split(",") if item.strip()]

    # ── Auth ─────────────────────────────────────────────────────────────────
    # Shared password that gates access to the app. Set a strong value in prod.
    app_password: str = ""
    # Secret key used to sign JWTs. Generate with:
    #   python -c "import secrets; print(secrets.token_hex(32))"
    secret_key: str = "dev-secret-key-change-in-production"
    # JWT lifetime in minutes (default 24 hours).
    access_token_expire_minutes: int = 1440

    # ── Cost tracking ─────────────────────────────────────────────────────────
    # SHOW_COST=true prints a one-line cost summary to the server log after
    # every LLM call (model, token breakdown, cache hit/write counts, USD cost).
    # Keep false in production to avoid log noise; enable during development
    # to monitor spending and verify that prompt caching is active.
    show_cost: bool = False
    # Path to the append-only JSONL usage log. One record per LLM call.
    # Use python -m app.cost.stats to view aggregated cost reports.
    cost_log_path: str = "./data/logs/usage.jsonl"
    # When true, cost_usd and token counts are included in every query response
    # and streamed as a "usage" SSE event so the UI can display a usage badge.
    # Keep false (default) in production to avoid leaking pricing data to users.
    show_cost_in_ui: bool = False

    # ── Retrieval rank eval ────────────────────────────────────────────────────
    # When true, every agent query logs one record per retrieved excerpt to
    # retrieval_rank_log_path, capturing the excerpt's retrieval rank within its
    # query_documents call and whether it was ultimately cited in the answer.
    # Accumulate 20-30 queries to get meaningful signal on which retrieval ranks
    # actually contribute to answers — use that to tune n_results per call.
    retrieval_rank_log_enabled: bool = True
    retrieval_rank_log_path: str = "./data/logs/retrieval_rank.jsonl"


# Module-level singleton — import this everywhere instead of instantiating Settings directly.
# Pydantic reads the .env file once at import time.
settings = Settings()
