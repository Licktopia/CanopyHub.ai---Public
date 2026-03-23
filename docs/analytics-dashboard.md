# Analytics Dashboard

The analytics dashboard is an internal React + TypeScript app at `dashboard/` (port 5176) for developers and document managers to monitor query costs, debug retrieval quality, analyze cache performance, inspect individual traces, and track ingestion processing. It is gated behind the `is_document_manager` flag — not exposed to end users.

For tracing internals, Langfuse configuration, and PostgreSQL analytics table schemas, see [observability.md](observability.md).

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Dashboard (port 5176)                     │
│                                                             │
│   React 19 + Vite + Tailwind CSS 4 + Recharts              │
│                                                             │
│   ┌─────────┬───────────┬───────┬──────────┬──────────┐    │
│   │Overview │ Retrieval │ Cache │ Query    │Ingestion │    │
│   │         │           │       │ Inspector│          │    │
│   └────┬────┴─────┬─────┴───┬───┴────┬─────┴─────┬────┘    │
│        │          │         │        │           │          │
│        └──────────┴────┬────┴────────┴───────────┘          │
│                        │                                    │
│                   Axios + Auth                              │
└────────────────────────┼────────────────────────────────────┘
                         │
          ┌──────────────┼──────────────┐
          │              │              │
          ▼              ▼              ▼
   ┌────────────┐ ┌────────────┐ ┌────────────┐
   │ Query API  │ │ Accounts   │ │ Langfuse   │
   │ :8000      │ │ API :8002  │ │ Cloud API  │
   │            │ │            │ │            │
   │ /api/      │ │ /api/me    │ │ (proxied   │
   │ analytics/*│ │            │ │  via query │
   │            │ │ Auth check │ │  service)  │
   └──────┬─────┘ └────────────┘ └────────────┘
          │
   ┌──────┴──────┐
   │ PostgreSQL  │
   │             │
   │ query_traces│
   │ retrieval_  │
   │   events    │
   │ ingestion_  │
   │   traces    │
   └─────────────┘
```

### Data Sources

The dashboard reads from two independent data stores:

1. **PostgreSQL analytics tables** (`query_traces`, `retrieval_events`, `ingestion_traces`) — populated by the query and ingestion services after every request. These power all aggregate views (Overview, Retrieval, Cache, Ingestion) and the trace list in Query Inspector. They work even when Langfuse is disabled.

2. **Langfuse Cloud API** (proxied through the query service) — provides the observation tree (nested spans, generations, tool I/O) shown in the Query Inspector detail view. Only available when `LANGFUSE_ENABLED=true`.

## Pages

### Overview

Aggregate query analytics filtered by time range and quality tier.

**Metrics:** Total queries, total cost, avg cost/query, avg turns, citation rate, forced synthesis count, chunks cited vs. retrieved.

**Charts:**
- Cost over time (line chart, daily granularity)
- Query volume (bar chart)
- Queries by tier (pie chart — Deep/Analytical/Focused/Quick)
- Cost by tier (horizontal bar chart)

### Retrieval

Hybrid search effectiveness and citation coverage analysis.

**Metrics:** Total chunks retrieved, citation rate, vector-only vs. FTS-only vs. both-source chunk counts.

**Charts:**
- Retrieved vs. cited by source (grouped bar chart)
- Avg reranker position — cited vs. uncited (comparison chart; larger gap = better reranker discrimination)
- Avg vector rank for cited chunks

### Cache

Prompt caching token analysis and cost savings estimation.

**Metrics:** Total prompt tokens, cache read tokens, cache write tokens, cache hit rate (%), estimated savings in USD.

**Charts:**
- Token distribution (pie chart — cache read / cache write / uncached)

**Educational panel:** Explains cache mechanics — system prompts cached at 1h TTL, tool results at 5min TTL, reads billed at 0.1x, writes at 1.25x–2x.

### Query Inspector

Per-query drill-down for debugging retrieval quality and LLM behavior.

```
┌──────────────────────────────────────────────────────────┐
│  Filters: [Trace ID] [User ID] [5m|15m|30m|1h|...24h]  │
│           [Start date] [End date]                        │
├──────────────────────────────────────────────────────────┤
│  Trace List (20 per page, "Load more")                  │
│  ┌──────┬────────────┬──────┬──────┬────────┬──────┐    │
│  │ Time │ Query      │ Tier │Turns │ Cites  │ Cost │    │
│  ├──────┼────────────┼──────┼──────┼────────┼──────┤    │
│  │ ...  │ ...        │ ...  │ ...  │ ...    │ ...  │    │
│  └──────┴────────────┴──────┴──────┴────────┴──────┘    │
├──────────────────────────────────────────────────────────┤
│  Selected Trace Detail                                  │
│  ┌────────────────────────────────────────────────────┐  │
│  │ Metadata: turns, cost, citation rate, cache tokens │  │
│  │ Badges: forced_synthesis, nudge, condensed         │  │
│  │ Question / Answer previews (collapsible)           │  │
│  ├────────────────────────────────────────────────────┤  │
│  │ Retrieval Pipeline                                 │  │
│  │  Per query_documents call (collapsed by default):  │  │
│  │  Sortable table: Vec|FTS|RRF|Rerank|Returned|Cited│  │
│  │  Chunk ID click → lazy-load chunk text             │  │
│  ├────────────────────────────────────────────────────┤  │
│  │ Observation Tree (Langfuse)                        │  │
│  │  Nested spans: SPAN / GENERATION / EVENT           │  │
│  │  Inline: tokens, cost, model, duration             │  │
│  │  Expandable: full I/O (lazy-loaded)                │  │
│  │  Depth 0–1 open by default, 2+ collapsed           │  │
│  └────────────────────────────────────────────────────┘  │
└──────────────────────────────────────────────────────────┘
```

**Retrieval Pipeline table columns:**
| Column | Description |
|--------|-------------|
| Vec Rank | Position in vector similarity search (null if chunk came from FTS only) |
| FTS Rank | Position in full-text search (null if chunk came from vector only) |
| RRF Rank | Position after reciprocal rank fusion |
| Rerank Pos | Position after cross-encoder reranking |
| Returned | Whether the chunk was included in the tool result sent to Claude |
| Cited | Whether Claude cited this chunk in the final answer |

**Observation Tree node types:**
| Type | Color | Description |
|------|-------|-------------|
| SPAN | Purple | Logical grouping (agent turn, retrieval pipeline, tool execution) |
| GENERATION | Blue | LLM call with token counts, cost, model name, cache metadata |
| EVENT | Yellow | Discrete events (tool results, scores) |

### Ingestion

Document processing cost and volume tracking.

**Metrics:** Total documents, total cost, cost/document, cost/page, total chunks, avg processing duration.

**Charts:**
- Cost by pipeline stage (horizontal bar chart — TOC, Figure, Table, Entity, Abbreviation, Summary, Excel Layout; tooltips show call counts)
- Ingestion cost over time (line chart)
- Documents by file type (pie chart — PDF / Excel)
- Document volume (bar chart)

**Recent ingestions table:** Filename, type, pages, chunks, cost, duration, status, Langfuse link.

## API Endpoints

All endpoints are served by the query service (port 8000) and require `is_document_manager` authorization. Results are filtered by the current `ENVIRONMENT` setting (dev/prod isolation).

| Endpoint | Params | Purpose |
|----------|--------|---------|
| `GET /api/analytics/overview` | `days`, `tier` | Aggregate query stats + per-tier breakdown |
| `GET /api/analytics/retrieval` | `days`, `tier` | Citation source analysis, reranker effectiveness |
| `GET /api/analytics/cost-trend` | `days`, `granularity`, `tier` | Time-series cost and volume |
| `GET /api/analytics/cache` | `days`, `tier` | Cache hit rate, token distribution, savings |
| `GET /api/analytics/traces/recent` | `limit`, `offset`, `tier`, `start_date`, `end_date`, `user_id` | Paginated trace list |
| `GET /api/analytics/trace/{id}` | — | Single trace detail + retrieval events + Langfuse URL |
| `GET /api/analytics/trace/{id}/observations` | — | Langfuse observation tree (fetched from Cloud API) |
| `GET /api/analytics/observation/{id}` | — | Full I/O for one Langfuse observation |
| `GET /api/analytics/chunk/{id}` | — | Chunk text, page numbers, section title |
| `GET /api/analytics/ingestion/overview` | `days` | Aggregate ingestion stats + per-stage costs |
| `GET /api/analytics/ingestion/cost-trend` | `days`, `granularity` | Ingestion cost/volume time-series |
| `GET /api/analytics/ingestion/traces/recent` | `limit` | Recent ingestion traces |

## Authentication

The dashboard shares the same AWS Cognito auth flow as the other frontends:

1. User authenticates via the landing page (`canopyhub.ai`)
2. OAuth callback redirects with tokens in the URL hash
3. `tokenBridge.ts` extracts and stores tokens in localStorage
4. `useAuth` hook fetches user profile from `GET /api/me` (accounts service)
5. If `is_document_manager` is false, the user is redirected to the query frontend

All API calls include `Authorization: Bearer {accessToken}` via an Axios interceptor. On 401, the interceptor attempts a token refresh; on failure, redirects to the landing page.

## Global Filters

The app header provides two global filters passed as props to all aggregate pages (Overview, Retrieval, Cache):

- **Days:** 1 / 7 / 14 / 30 / 90 (time range for aggregate queries)
- **Tier:** All / Deep / Analytical / Focused / Quick

These filters are hidden on the Query Inspector and Ingestion tabs, which have their own filtering controls.

## File Structure

```
dashboard/
├── src/
│   ├── api/
│   │   ├── client.ts              # Axios client, auth interceptor, token refresh
│   │   └── analytics.ts           # All endpoint functions + TypeScript interfaces
│   ├── auth/
│   │   ├── cognitoConfig.ts       # Amplify Cognito initialization
│   │   ├── getAccessToken.ts      # Token retrieval (bridge → Amplify fallback)
│   │   └── tokenBridge.ts         # OAuth callback token extraction
│   ├── components/
│   │   ├── StatCard.tsx           # Reusable metric card (label, value, subtitle)
│   │   └── ObservationTree.tsx    # Langfuse trace tree with nested spans
│   ├── hooks/
│   │   └── useAuth.ts            # Auth state, profile fetch, manager gate
│   ├── pages/
│   │   ├── OverviewPage.tsx      # Query cost & volume analytics
│   │   ├── RetrievalPage.tsx     # Hybrid search & citation analysis
│   │   ├── CachePage.tsx         # Prompt caching performance
│   │   ├── TracesPage.tsx        # Query inspector & trace detail
│   │   └── IngestionPage.tsx     # Document processing analytics
│   ├── App.tsx                   # Tab navigation + global filters
│   └── main.tsx                  # React root, Cognito setup, token bridge
├── vite.config.ts                # Dev proxy (/api→:8000, /api/me→:8002)
└── package.json                  # react, recharts, @aws-amplify/auth, axios, tailwindcss
```

## Langfuse Integration

The dashboard's Langfuse integration provides deep trace inspection beyond what PostgreSQL aggregates offer:

### What Langfuse provides that PostgreSQL doesn't

| Capability | PostgreSQL | Langfuse |
|------------|-----------|----------|
| Aggregate metrics (cost, volume, citation rate) | Yes | — |
| Time-series charts | Yes | — |
| Per-chunk retrieval ranks | Yes | — |
| Nested span timeline (agent turns, tool calls) | — | Yes |
| Full LLM input/output text | — | Yes |
| Token breakdown per generation (prompt, completion, cache) | — | Yes |
| Tool call arguments and results | — | Yes |
| Cost per individual LLM call | — | Yes |

### How traces flow to the dashboard

```
Agent query
    │
    ├──► Langfuse SDK (async batch writes)
    │       │
    │       └──► Langfuse Cloud
    │               │
    │               └──► GET /api/analytics/trace/{id}/observations
    │                       (query service proxies Langfuse REST API)
    │                           │
    │                           └──► ObservationTree component
    │
    └──► analytics_store.record_query_trace()
         analytics_store.record_retrieval_events()
            │
            └──► PostgreSQL (query_traces + retrieval_events)
                    │
                    └──► GET /api/analytics/overview, /retrieval, /cache, etc.
                            │
                            └──► Overview, Retrieval, Cache pages
```

### Graceful degradation

When `LANGFUSE_ENABLED=false`:
- All aggregate pages (Overview, Retrieval, Cache, Ingestion) work normally via PostgreSQL
- Query Inspector trace list and retrieval pipeline work normally
- The observation tree section shows "No observations" instead of the span timeline
- No Langfuse link appears in trace details

## Development

```bash
cd dashboard
npm install
npm run dev    # http://localhost:5176
```

Requires the query service (:8000) and accounts service (:8002) running. Vite proxies `/api/me` to accounts and all other `/api/*` routes to query.

**Environment variables** (`.env.local`):
```
VITE_COGNITO_USER_POOL_ID=us-east-1_XXXXXXXXX
VITE_COGNITO_APP_CLIENT_ID=your-app-client-id
VITE_LANDING_URL=http://localhost:5175
VITE_QUERY_URL=http://localhost:5173
```
