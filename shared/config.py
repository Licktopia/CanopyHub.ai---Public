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

    # ── Environment ─────────────────────────────────────────────────────────
    # Global environment identifier. Used by Langfuse (release tag), Sentry,
    # structured logging, and any future service that needs to distinguish
    # between deployments. Keep data isolated by using separate Langfuse
    # projects (API keys) per environment.
    environment: str = "development"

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
    embedding_provider: str = "voyage"

    voyage_api_key: str = ""
    voyage_embedding_model: str = "voyage-law-2"
    voyage_rerank_model: str = "rerank-2.5"

    # ── Storage ───────────────────────────────────────────────────────────────
    # PostgreSQL + pgvector connection string.
    # Local dev:   postgresql://postgres:postgres@localhost:5432/sip_analyzer
    # Docker:      postgresql://postgres:postgres@db:5432/sip_analyzer
    # AWS RDS:     pulled from Secrets Manager and injected as DATABASE_URL
    database_url: str = "postgresql://postgres:postgres@localhost:5432/sip_analyzer"
    # Root data directory. Holds uploaded PDFs and logs.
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
    reranker_provider: str = "voyage"

    # ── Retrieval ─────────────────────────────────────────────────────────────
    # Broad initial fetch before RRF fusion and reranking.
    # Vector fetches top_k_retrieval*2, FTS fetches top_k_retrieval.
    # RRF then keeps top_k_retrieval unique candidates for the reranker.
    top_k_retrieval: int = 50

    # RRF damping constant — 60 is the standard from Cormack et al. (2009).
    # Lower values amplify rank differences between vector and FTS results.
    rrf_k: int = 60

    # Fallback rerank cap — used by retriever when no tier override is provided.
    top_k_rerank: int = 15

    # ── Per-tier retrieval tuning ──────────────────────────────────────────
    # These override the hardcoded defaults in tier_config.py.
    # top_k_rerank: chunks kept after cross-encoder reranking.
    # default_n_results: excerpts returned to the agent per query_documents call.
    # max_turns: maximum agentic loop iterations.
    tier_deep_top_k_rerank: int = 15
    tier_deep_default_n_results: int = 10
    tier_deep_max_turns: int = 15
    tier_analytical_top_k_rerank: int = 12
    tier_analytical_default_n_results: int = 8
    tier_analytical_max_turns: int = 8
    tier_focused_top_k_rerank: int = 10
    tier_focused_default_n_results: int = 8
    tier_focused_max_turns: int = 4
    tier_quick_top_k_rerank: int = 10
    tier_quick_default_n_results: int = 10
    tier_quick_max_turns: int = 1

    # ── Agent ─────────────────────────────────────────────────────────────────
    # Maximum tool-call iterations before the agent is forced to produce a final
    # answer. Raise this for complex multi-facility or multi-document queries.
    agent_max_turns: int = 20
    # Hard cap on cumulative turns across all continuation rounds. Prevents
    # runaway research loops when the user keeps clicking "Continue Researching."
    agent_max_continuation_turns: int = 35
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

    # ── Feedback ──────────────────────────────────────────────────────────────
    # When true, the query frontend renders thumbs-up/down + flag-answer UI and
    # the POST /api/feedback endpoint is active. Set false to hide all feedback
    # UI without a frontend rebuild — the endpoint returns 404 when disabled.
    enable_feedback: bool = False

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

    # ── Voice Input ───────────────────────────────────────────────────────────
    # Deepgram Nova-3 streaming for voice query input.
    # When enabled, GET /api/voice/token issues a short-lived Deepgram token so
    # the browser can open a WebSocket directly to Deepgram without the audio
    # passing through our backend.
    # Requires DEEPGRAM_API_KEY and DEEPGRAM_PROJECT_ID to be set.
    voice_input_enabled: bool = False
    deepgram_api_key: str = ""
    deepgram_project_id: str = ""

    # ── Auth ─────────────────────────────────────────────────────────────────
    # AWS Cognito settings. The backend validates RS256 Cognito JWTs and
    # auto-provisions user accounts in PostgreSQL on first login.
    cognito_user_pool_id: str = ""        # e.g. "us-east-1_XXXXXXXXX"
    cognito_region: str = "us-east-1"
    cognito_app_client_ids: str = ""      # comma-separated: "client1,client2,client3"

    @property
    def cognito_app_client_id_list(self) -> list[str]:
        """Return cognito_app_client_ids parsed as a list (comma-separated)."""
        return [item.strip() for item in self.cognito_app_client_ids.split(",") if item.strip()]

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
    # Sink for retrieval rank records.
    # "stdout" — emit each record as a JSON log line via the logging module;
    #            CloudWatch captures stdout and Logs Insights can query the
    #            records directly (filter event = "retrieval_rank"). Production default.
    # "file"   — append to retrieval_rank_log_path. Override in .env for local dev.
    retrieval_rank_log_sink: str = "stdout"

    # ── Observability (Langfuse) ────────────────────────────────────────────────
    # Self-hosted Langfuse for LLM tracing, prompt inspection, and cost dashboards.
    # Set LANGFUSE_ENABLED=true and supply keys to activate. When disabled, all
    # tracing calls are no-ops — zero overhead and no SDK import at module level.
    langfuse_enabled: bool = False
    langfuse_secret_key: str = ""
    langfuse_public_key: str = ""
    # Base URL for the Langfuse server. Default points to the Docker Compose service.
    # For cloud Langfuse: https://cloud.langfuse.com
    langfuse_base_url: str = "http://localhost:3000"

    # ── Bundle versioning ──────────────────────────────────────────────────────
    # Days to retain a superseded bundle before the nightly cleanup job deletes
    # it. Default: 6 months. Gives lawyers time to finish research on old bundles
    # before they disappear.
    bundle_retention_days: int = 180
    # Days before bundle deletion to show a warning banner on conversations that
    # reference the superseded bundle. Default: 30 days.
    bundle_warning_days: int = 30


# Module-level singleton — import this everywhere instead of instantiating Settings directly.
# Pydantic reads the .env file once at import time.
settings = Settings()
