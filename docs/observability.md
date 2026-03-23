# Observability & Tracing

The project uses **Langfuse** for LLM tracing, prompt inspection, and cost dashboards. Observability data is also persisted in PostgreSQL analytics tables (`query_traces`, `retrieval_events`) for fast dashboard aggregation without hitting the Langfuse API.

## Configuration

| Env Var | Default | Purpose |
|---------|---------|---------|
| `LANGFUSE_ENABLED` | `false` | Master toggle — zero overhead when disabled |
| `LANGFUSE_SECRET_KEY` | — | Langfuse API secret key |
| `LANGFUSE_PUBLIC_KEY` | — | Langfuse API public key |
| `LANGFUSE_BASE_URL` | `http://localhost:3000` | Langfuse Cloud URL (production uses `https://cloud.langfuse.com`) |
| `ENVIRONMENT` | `development` | Tags every trace (`development` / `production`) for filtering |

**Singleton:** `shared/observability.py` — lazy-init via `get_langfuse()`, returns `None` if disabled or init fails (graceful degradation). Shutdown via `shutdown_langfuse()` in FastAPI lifespan hooks.

## Data Flow

```mermaid
flowchart TB
    subgraph UserRequest["User Request"]
        A["POST /api/agent"]
    end

    subgraph AgentLoop["Agent Service (query/agent_service.py)"]
        B["_start_trace()"]
        C["Agentic Turn Loop (1–max_turns)"]
        D["Synthesis (final answer)"]
        E["_finalize_trace()"]
    end

    subgraph TurnDetail["Per-Turn Detail"]
        C1["LLM Chat (Haiku routing)"]
        C2["Tool Execution"]
    end

    subgraph ToolDetail["Tool: query_documents"]
        T1["HybridRetriever.retrieve()"]
    end

    subgraph RetrievalPipeline["Retrieval Pipeline (query/retriever.py)"]
        R1["Vector Search (pgvector cosine)"]
        R2["FTS Search (tsvector/ts_rank_cd)"]
        R3["RRF Fusion (k=60)"]
        R4["Rerank (Voyage rerank-2.5)"]
    end

    subgraph Sinks["Data Sinks"]
        LF["Langfuse\n(traces, spans, generations, scores)"]
        PG["PostgreSQL Analytics\n(query_traces + retrieval_events)"]
        JL["Cost Log\n(data/logs/usage.jsonl)"]
    end

    subgraph Dashboard["Dashboard (port 5176)"]
        DA["GET /api/analytics/overview"]
        DB["GET /api/analytics/retrieval"]
        DC["GET /api/analytics/cost-trend"]
        DD["GET /api/analytics/cache"]
        DE["GET /api/analytics/trace/{id}"]
    end

    A --> B
    B --> C
    C --> C1 & C2
    C2 --> T1
    T1 --> R1 & R2
    R1 & R2 --> R3
    R3 --> R4
    C --> D
    D --> E

    B -. "span: agent_query" .-> LF
    C1 -. "generation: llm_chat_agent_turn" .-> LF
    C1 -. "token usage" .-> JL
    T1 -. "spans: vector_search, fts_search,\nrrf_fusion, rerank" .-> LF
    C2 -. "retrieval_events rows" .-> PG
    D -. "generation: llm_chat_agent_synthesis" .-> LF
    D -. "token usage" .-> JL
    E -. "scores + query_trace row" .-> LF
    E -. "mark cited chunks" .-> PG

    PG --> DA & DB & DC & DD & DE
    LF -. "deep-link" .-> DE
```

```mermaid
flowchart TB
    subgraph IngestionRequest["Document Upload"]
        IA["POST /api/documents/upload"]
    end

    subgraph IngestionPipeline["Ingestion Service (ingestion/ingestion_service.py)"]
        IB["Parse (PDF/Excel)"]
        IC["Chunk"]
        ID["Extract Figures (PDF only)"]
        IE["Extract Tables (PDF only)"]
        IF["Extract Entities (optional)"]
        IG["Embed"]
        IH["Store"]
    end

    subgraph ISinks["Data Sinks"]
        ILF["Langfuse\n(trace: document_ingestion)"]
    end

    IA --> IB --> IC --> ID --> IE --> IF --> IG --> IH

    IB -. "span: parse" .-> ILF
    IC -. "span: chunk" .-> ILF
    ID -. "span: extract_figures" .-> ILF
    IE -. "span: extract_tables" .-> ILF
    IF -. "span: extract_entities" .-> ILF
    IG -. "span: embed" .-> ILF
    IH -. "span: store" .-> ILF
```

## Query Service Trace Hierarchy

Each agent query creates the following Langfuse observation tree:

```
agent_query (SPAN)
├── metadata: quality_tier, program, user_id, account_id, bundle_id, max_turns
│
├── agent_turn (SPAN × N turns)
│   ├── llm_chat_agent_turn (GENERATION — Haiku routing call)
│   │   └── usage: prompt_tokens, completion_tokens, cache_read/write
│   │
│   └── tool_{name} (SPAN × per tool call)
│       └── hybrid_retrieve (SPAN — for query_documents only)
│           ├── vector_search (SPAN) → output: count
│           ├── fts_search (SPAN) → output: count
│           ├── rrf_fusion (SPAN) → output: candidates, source_breakdown
│           └── rerank (SPAN) → output: input_count, output_count
│
├── synthesis (SPAN)
│   └── llm_chat_agent_synthesis (GENERATION — Sonnet/Haiku answer)
│       └── usage: prompt_tokens, completion_tokens, cache_read/write
│
└── scores: citations_retrieved, citations_cited, citation_rate
```

## Ingestion Service Trace Hierarchy

Each document ingestion creates:

```
document_ingestion (SPAN)
├── metadata: filename, document_id, file_type, program, bundle_id, entity_extraction
│
├── parse (SPAN) → output: blocks, pages
├── chunk (SPAN) → output: chunk_count
├── extract_figures (SPAN, PDF only) → output: figure_chunks, errors
├── extract_tables (SPAN, PDF only) → output: table_chunks, errors
├── extract_entities (SPAN, optional) → output: entity_count
├── embed (SPAN) → output: embedded_count
└── store (SPAN)
```

## PostgreSQL Analytics Tables

These tables provide fast aggregation for the dashboard, independent of Langfuse.

### `query_traces`

One row per agent query. Populated by `_finalize_trace()` in `agent_service.py`.

| Column | Type | Description |
|--------|------|-------------|
| `trace_id` | TEXT | Correlation key (also used in Langfuse) |
| `quality_tier` | TEXT | focused / analytical / deep / quick |
| `program` | TEXT | regional_haze / naaqs / null |
| `environment` | TEXT | development / production |
| `user_id`, `account_id` | TEXT | User context |
| `turns_used` / `max_turns` | SMALLINT | Actual vs. allowed turns |
| `forced_synthesis` | BOOLEAN | Was max-turns guard triggered? |
| `nudge_injected` | BOOLEAN | Was finish-research nudge sent? |
| `total_cost_usd` | FLOAT | Total query cost |
| `prompt_tokens` / `completion_tokens` | INTEGER | Token counts |
| `cache_read_tokens` / `cache_write_tokens` | INTEGER | Cache performance |
| `chunks_retrieved` / `chunks_cited` | SMALLINT | Citation metrics |
| `citation_rate` | FLOAT | chunks_cited / chunks_retrieved |
| `synthesis_condensed` | BOOLEAN | Was condensed synthesis used? |

### `retrieval_events`

One row per chunk per `query_documents` call. Populated after each tool call, then updated after synthesis.

| Column | Type | Description |
|--------|------|-------------|
| `trace_id` | TEXT | Links to `query_traces` |
| `quality_tier` | TEXT | Tier at query time |
| `chunk_id` | UUID | The retrieved chunk |
| `retrieval_source` | TEXT | `vector` / `fts` |
| `vector_rank` / `fts_rank` | SMALLINT | Position in each search (null if not from that source) |
| `rrf_rank` / `rrf_score` | SMALLINT / FLOAT | Post-fusion position |
| `rerank_position` / `rerank_score` | SMALLINT / FLOAT | Post-reranker position (null if no reranker) |
| `returned_to_agent` | BOOLEAN | Was chunk in the tool result? |
| `cited_in_answer` | BOOLEAN | Was chunk cited in the final answer? |

## Dashboard API

All endpoints in `query/api/analytics_api.py`, gated by `require_document_manager`.

| Endpoint | Returns |
|----------|---------|
| `GET /api/analytics/overview` | Aggregate query count, cost, avg cost — by tier |
| `GET /api/analytics/retrieval` | Citation rate, source breakdown, reranker effectiveness |
| `GET /api/analytics/cost-trend` | Time-series: period, query_count, total_cost, avg_cost |
| `GET /api/analytics/cache` | Cache hit rate, estimated token savings |
| `GET /api/analytics/traces/recent` | Paginated trace list (filterable by tier, date range, user) |
| `GET /api/analytics/trace/{trace_id}` | Single-trace detail + retrieval events + Langfuse deep-link |
| `GET /api/analytics/trace/{trace_id}/observations` | Langfuse observation tree (nested spans, generations) |
| `GET /api/analytics/observation/{id}` | Full input/output for one Langfuse observation |
| `GET /api/analytics/chunk/{chunk_id}` | Chunk text, page numbers, section title |
| `GET /api/analytics/ingestion/overview` | Aggregate ingestion stats + per-stage costs |
| `GET /api/analytics/ingestion/cost-trend` | Ingestion cost/volume time-series |
| `GET /api/analytics/ingestion/traces/recent` | Recent ingestion traces |

**Dashboard frontend:** `dashboard/` — Vite + React + Recharts app on port 5176. 5 pages: Overview, Retrieval, Cache, Query Inspector, Ingestion. See [analytics-dashboard.md](analytics-dashboard.md) for full details.

## Cache Metadata

Every LLM generation records cache performance (via `query/llm.py`):

| Field | Description |
|-------|-------------|
| `cache_read_tokens` | Tokens served from cache (0.1× cost) |
| `cache_write_tokens` | Tokens written to cache (1.25× for 5-min TTL, 2× for 1-hour) |
| `cache_hit_rate` | cache_read / prompt_tokens |
| `cache_hit` | True if any tokens were cached |

## Graceful Degradation

When `LANGFUSE_ENABLED=false`:
- No Langfuse SDK import (zero startup overhead)
- All `.start_observation()` calls return `None`; callers check `if langfuse_parent` before `.update()` / `.end()`
- PostgreSQL analytics tables (`query_traces`, `retrieval_events`) are **still populated** — the dashboard works without Langfuse
- Cost log (`data/logs/usage.jsonl`) is always written regardless of Langfuse state

## Key Files

| File | Role |
|------|------|
| `shared/observability.py` | Langfuse singleton (lazy init, graceful degradation) |
| `shared/db/analytics.py` | AnalyticsStore — `query_traces` + `retrieval_events` + `ingestion_traces` read/write |
| `query/agent_service.py` | Trace creation, turn/tool spans, finalization, scores |
| `query/llm.py` | LLM generation spans, cache metadata extraction |
| `query/retriever.py` | Retrieval pipeline spans (vector, FTS, RRF, rerank) |
| `query/api/analytics_api.py` | Dashboard API endpoints |
| `ingestion/ingestion_service.py` | Ingestion trace with per-step spans |
| `dashboard/` | Analytics dashboard frontend (Recharts) |
