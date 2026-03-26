# CLAUDE.md — SIP Document Analyzer

## Project Overview

RAG-powered document analysis tool for environmental lawyers working with State Implementation Plans (SIPs), particularly Regional Haze SIPs. Users upload SIP documents and related EPA documents (proposals, final rules, final actions, response to comments, Excel spreadsheets) and query them with natural language. Returns precise answers with exact citations (page numbers, quoted source text).

**The tool extracts information; the lawyer does the legal reasoning.**

**See `PROJECT_PLAN.md` for the domain reference and future work.**
**See `BUGS.md` for the bug log.**

## Tech Stack

- **Backend**: Python 3.11+, FastAPI (microservices: query + ingestion + worker + accounts)
- **Frontend**: Three React + TypeScript apps (query, ingestion, landing page) + analytics dashboard via Vite + Tailwind CSS 4
- **Document Processing**: PyMuPDF (fitz) + pdfplumber for PDFs; openpyxl for Excel; vision pipeline (Claude) for figures & complex tables; LLM-powered TOC and abbreviation extraction (Haiku)
- **Embeddings**: `voyage-law-2` via Voyage AI API — legal-specific, 16K context, asymmetric (`input_type="document"` for chunks, `"query"` for queries)
- **Reranker**: Voyage `rerank-2.5` — cross-encoder reranking for precision
- **Vector DB**: PostgreSQL + pgvector
- **LLM**: Claude via LiteLLM — Haiku for tool calls, Sonnet for synthesis
- **Search**: Hybrid — semantic (pgvector cosine) + keyword (PostgreSQL FTS via tsvector/ts_rank_cd), merged with RRF (k=60)
- **Task Queue**: Celery + Redis (background ingestion)
- **Auth**: AWS Cognito (RS256 JWT, auto-provisioned accounts in PostgreSQL)
- **Migrations**: Alembic
- **Observability**: Langfuse Cloud (optional) + PostgreSQL analytics tables — see `docs/observability.md`
- **Deployment**: Docker (4 containers) on AWS ECS

## Bug Tracking

Whenever a bug is found and fixed, add an entry to `BUGS.md` with: **BUG-NNN** (sequential), Status, Discovered, Symptom, Root cause, Fix. Add even minor bugs — the log is most useful when complete.

## Code Conventions

- Python type hints everywhere
- Pydantic models for all data structures and API schemas
- Async FastAPI endpoints
- Docstrings on all public functions (what AND why)
- Environment variables for all configuration (never hardcode API keys)
- `logging` module, not print statements

## Frontend — Mobile Compatibility

The query frontend (`query/frontend`) supports desktop and mobile. **Any change to the query frontend must keep mobile working.**

`App.tsx` branches on `useMediaQuery('(max-width: 768px)')`:
- `DesktopLayout` — three-pane resizable layout (sidebar | conversation | PDF viewer)
- `MobileLayout` — single-column with slide-out drawer, fixed-height query bar, full-screen PDF overlay

**Rules:**
- New components in desktop must also be wired into `MobileLayout`
- New state/props in `LayoutProps` must be passed to both layouts
- New `QueryBar` elements: check both `mobile` and desktop modes
- PDF viewer uses History API (`pushState`/`popstate`) on mobile — don't break back gestures
- Tutorial runs on both layouts; mobile auto-opens drawer for steps 2–3, expands query bar for step 4

## Database Migration Rules

**Never write a migration that rewrites every row.** These hold exclusive locks and will exceed ECS health check timeouts (BUG-013):
- ❌ `ADD COLUMN ... GENERATED ALWAYS AS (...) STORED`
- ❌ `ADD COLUMN ... NOT NULL` without server-side default
- ❌ `ALTER COLUMN ... TYPE ...`
- ❌ Backfill `UPDATE` inside a migration (BUG-016)

**`ADD COLUMN` takes `ACCESS EXCLUSIVE` even for nullable columns** — during rolling ECS deploys, idle-in-transaction connections from old tasks can block it indefinitely. **Run `alembic upgrade head` as a CI pre-deploy step** before updating ECS services.

**Safe pattern:** `ADD COLUMN nullable` → trigger for new writes → create index → backfill in batches outside the migration.

**Migration file naming:** `YYYYMMDDHHmmss_<rev>_<slug>.py` (configured in `alembic.ini`). Never rename existing files.

**Keep `shared/db/schema.sql` in sync.** After writing any migration, update `schema.sql` to reflect the final cumulative schema. This file is loaded at runtime by `PGVectorStore._ensure_schema()` and must match the result of running all migrations.

**Multiple heads:** CI check in `test.yml` fails if two migrations claim to be head. Resolve: `uv run alembic merge heads -m "merge <description>"`.

## Critical Design Decisions

### Chunking Strategy
- Section-aware, ~600 tokens per chunk, ~100 token overlap
- Tables and images kept as complete units (never split)
- Every chunk carries metadata: `page_number(s)`, `doc_page_numbers`, `section_title`, `document_id`, `chunk_id`, `entity_mentions`, `file_format`
- Excel chunks: `page_numbers` = sheet index, `doc_page_numbers` = sheet name, `file_format="excel"`

### Citation Requirements
- **Accuracy is non-negotiable** — this is for lawyers
- Every answer must reference specific page numbers with quoted source text
- `page_numbers` = PDF page numbers (for PDF.js); `doc_page_numbers` = printed page numbers (what the lawyer cites)
- If context is insufficient, say so rather than guessing

### Domain Awareness
Domain expertise is encoded in four layers (no fine-tuning):
1. **System Prompts** — per-tier, per-program (`query/domain/programs/{global,regional_haze,naaqs}/agent_system_prompt_*.txt`)
2. **Glossary** — term definitions injected into prompts (`query/domain/programs/*/glossary.yaml`, loaded by `query/domain_context.py`)
3. **Query Templates** — structured extraction patterns for common legal analyses (`query/templates.py`)
4. **Entity Taxonomy** — 12 entity types extracted at ingestion (`ingestion/domain/programs/*/entity_taxonomy.yaml`)

`ProgramType` enum (`regional_haze` | `naaqs`) on each bundle routes the correct domain vocabulary.

### Retrieval
- Hybrid: vector similarity (pgvector) + FTS keyword search
- Broad fetch (top 50 each) → RRF (k=60) → cross-encoder rerank → top N
- See `query/retriever.py`

### Document Bundles
A **bundle** groups related documents into a single logical filing. Key concepts:
- One **master document** per bundle holds the TOC and abbreviation glossary
- **Program** (`regional_haze` | `naaqs`) set at creation, routes domain vocabulary
- **Role** — free-text label (e.g., "main", "Appendix A")
- **Query scoping:** by `document_id`, `bundle_id`, or `document_ids=[...]`
- Bundle membership via `bundle_documents` join table — no `bundle_id` on chunks

### Agentic Query Loop
- `AgentService` with multi-turn tool-calling loop
- 8 tools: `query_documents`, `get_document_sections`, `list_entities`, `query_section`, `calculate`, `get_page`, `get_surrounding_context`, `finish_research`
- `finish_research` must be last in `definitions.py` (cache_control positioning)
- Conversation history trimmed to 15K token budget
- Global excerpt dedup by chunk_id; continuous numbering across tool calls

### Quality/Cost Tiers
Four tiers control thoroughness vs. cost. All route through `/api/agent`. Config: `query/tier_config.py`.

| Param | Deep | Analytical | Focused (default) | Quick |
|---|---|---|---|---|
| Synthesis model | Sonnet | Sonnet | Haiku | Haiku |
| Max turns | 15 | 8 | 4 | 1 |
| Conversation history | Yes | Yes (condensed after turn 3) | Yes | No |
| Synthesis condensing | No | Yes | Yes | No |

### Background Ingestion
- Upload returns `job_id` (202 Accepted); poll via `GET /api/documents/jobs/{job_id}`
- Celery + Redis; worker instantiates fresh dependencies per task (no shared state)
- Excel files skip vision pipeline steps

### Authentication
- AWS Cognito (signup, login, MFA, password reset) with RS256 JWT validation
- Auto-provisioning: first login creates `user` + `account` + `account_users` in PostgreSQL
- `is_document_manager` flag gates ingestion UI (`require_document_manager` dependency)
- `@aws-amplify/auth` (v6) in all frontends; landing page at canopyhub.ai handles auth UI

### Observability
See `docs/observability.md` for the full tracing architecture, data flow diagrams, and analytics table schemas.

Key points:
- `LANGFUSE_ENABLED` env var (default: false — zero overhead when disabled)
- `shared/observability.py`: lazy-init singleton with graceful degradation
- PostgreSQL analytics tables (`query_traces`, `retrieval_events`, `ingestion_traces`) work even without Langfuse
- Dashboard at port 5176 (`dashboard/`), gated behind `require_document_manager`

## Service Layer Architecture

Four services (query, ingestion, worker, accounts) sharing `shared/`. Strict layering:
- **Interface** (`*/api/`): thin route handlers only — no business logic
- **Service** (`query/*.py`, `ingestion/*.py`, `accounts/*.py`): orchestration, no raw DB calls
- **Repository** (`shared/db/`): all PostgreSQL/pgvector/FTS access encapsulated here
- **Models** (`shared/models/schemas.py`): Pydantic schemas only, no logic

## Environment Setup

```bash
# Copy and configure environment
cp .env.example .env
# Fill in: ANTHROPIC_API_KEY, VOYAGE_API_KEY, DATABASE_URL, REDIS_URL,
#          COGNITO_USER_POOL_ID, COGNITO_REGION, COGNITO_APP_CLIENT_IDS

# Start all services (PostgreSQL, Redis, query, ingestion, worker, accounts)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up

# Ports: Query API 8000, Ingestion API 8001, Accounts API 8002
# Frontends: Query 5173, Ingestion 5174, Landing 5175, Dashboard 5176

# Frontend env vars go in .env.local files in each frontend directory
# See README.md for manual (non-Docker) setup
```

## Testing

**Policy: write tests immediately after each module, before moving on.**

```bash
uv run pytest                    # all tests
uv run pytest -m "not slow"     # skip slow integration tests
```

Tests organized under `tests/{ingestion,query,shared}/`. Mock external APIs (Voyage, Anthropic, Deepgram). DB tests use real PostgreSQL, skipped if `TEST_DATABASE_URL` not set.

**Most important invariant: every chunk must have accurate `page_numbers` in its metadata** — the entire citation system depends on it.

## Git Conventions

**Never push directly to `main`** — branch protection enabled, all changes via PR.
**Never merge a PR without explicit user confirmation.**

### Branch Naming
`type/short-description` — types: `feat`, `fix`, `refactor`, `test`, `chore`, `docs`, `perf`

### Commit Messages
Conventional Commits: `type(scope): short imperative description`

Scopes: `ingestion`, `query`, `worker`, `api`, `mcp`, `config`, `db`, `accounts`, `auth`, `eval`, `cost`, `frontend`, `shared`, `infra`, `tests`

Rules: lowercase, imperative mood, no period, 72 char max subject line.

### Version Bumping
**Automatic** — `auto-version.yml` bumps `pyproject.toml` on merge to main based on the PR title:
- `feat` → minor (0.x.0)
- `fix`, `refactor`, `test`, `chore`, `docs`, `perf`, etc. → patch (0.0.x)
- `!` breaking change marker (e.g., `feat!:`) → major (x.0.0)

PR titles must follow Conventional Commits format — enforced by `pr-title-check.yml`. Do **not** manually bump the version.

### Pull Requests
Before opening: ensure tests pass (`uv run pytest -m "not slow"`). PR template in `.github/PULL_REQUEST_TEMPLATE.md`.
