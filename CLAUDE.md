# CLAUDE.md — SIP Document Analyzer

## Project Overview

This is a RAG-powered document analysis tool for environmental lawyers who work with State Implementation Plans (SIPs), particularly Regional Haze SIPs. It allows users to upload SIP documents and related EPA documents (proposals, final rules, final actions, response to comments) and query them with natural language. The tool returns precise answers with exact citations (page numbers, quoted source text).

**Primary use case: Document digestion and information extraction.** The lawyer needs to quickly understand what a 300-page SIP or EPA action says about specific facilities, analyses, and requirements. The tool helps the lawyer digest document content efficiently — surfacing relevant factual information with citations so the lawyer can then apply their own legal expertise to develop arguments. The lawyer does the legal reasoning; the tool does the reading.

**Document scope:** SIPs (particularly Regional Haze SIPs), EPA proposals to act on state SIPs, EPA final rules and final actions, EPA response to comments (RTC) documents, and Excel spreadsheets (.xlsx) that accompany SIP dockets (e.g., analytical workbooks, emissions inventories).

**See `PROJECT_PLAN.md` for the full detailed plan, architecture, and phased implementation guide.**

**See `BUGS.md` for a log of bugs found during development, their root causes, and the fixes applied.**

## Tech Stack

- **Backend**: Python 3.11+, FastAPI (microservices: query + ingestion + worker + accounts)
- **Frontend**: Three React + TypeScript apps (query frontend, ingestion frontend, landing page) via Vite + Tailwind CSS 4
- **Document Processing**: PyMuPDF (fitz) + pdfplumber for PDFs; openpyxl for Excel (.xlsx); vision pipeline (Claude) for figures & complex tables; LLM-powered TOC and abbreviation extraction (Haiku) with heuristic fallback
- **Embeddings**: `voyage-law-2` via Voyage AI API — legal-specific, 16K context, tops legal retrieval benchmarks
- **Reranker**: Voyage `rerank-2.5` — cross-encoder reranking for precision
- **Vector DB**: PostgreSQL + pgvector (migrated from ChromaDB)
- **LLM**: Claude via LiteLLM (provider-agnostic abstraction) — Haiku for lightweight tasks, Sonnet for main answer generation; swap to OpenAI/Gemini/etc. by changing a config string
- **Search**: Hybrid — semantic (vector similarity) + keyword (PostgreSQL FTS via tsvector/ts_rank_cd)
- **Task Queue**: Celery + Redis (background ingestion jobs)
- **Auth**: AWS Cognito (RS256 JWT validation, auto-provisioned user accounts in PostgreSQL)
- **Migrations**: Alembic (PostgreSQL schema)
- **Deployment**: Docker (4 containers) on AWS ECS

## Bug Tracking

Whenever a bug is found and fixed during development, add an entry to `BUGS.md` before closing out the task. Each entry must include:

- **BUG-NNN** — sequential ID (increment from the last entry in the file)
- **Status** — Fixed / Open / Investigating
- **Discovered** — when/where it was found
- **Symptom** — what the user or developer actually observed
- **Root cause** — the technical explanation of why it happened
- **Fix** — what was changed and in which files, including any trade-offs

Add the entry even for bugs that were minor or self-evident — the log is most useful when it's complete. If a bug is discovered but not yet fixed, add it with `Status: Open`.

## Code Conventions

- Use Python type hints everywhere
- Pydantic models for all data structures and API schemas
- Async FastAPI endpoints
- Docstrings on all public functions explaining what they do AND why
- Environment variables for all configuration (never hardcode API keys)
- Use `logging` module, not print statements

## Frontend — Mobile Compatibility

The query frontend (`query/frontend`) supports both desktop and mobile. **When making any change to the query frontend, you must keep the mobile layout working.**

**How it works:** `App.tsx` branches on `useMediaQuery('(max-width: 768px)')`:
- `DesktopLayout` — the three-pane resizable layout (sidebar | conversation | PDF viewer)
- `MobileLayout` — single-column layout with slide-out drawer sidebar, fixed-height query bar, full-screen PDF overlay

**Rules:**
- Any new component added to the desktop layout that needs to appear on mobile must also be wired into `MobileLayout`
- Any state or props added to `LayoutProps` must be passed to both layouts
- The `QueryBar` `mobile` prop adjusts internal layout (stacked scope badge + tier selector, no keyboard hints) — if you add new elements to `QueryBar`, check how they look in both modes
- The PDF viewer uses the History API (`pushState`/`popstate`) on mobile so back gestures close it rather than exiting the app — don't break this
- The tutorial runs on both desktop and mobile. On mobile, `MobileLayout` auto-opens the sidebar drawer for steps 2–3 (sidebar spotlight) and expands the query bar to `h-[55vh]` for step 4 so the typed query is visible. `TutorialOverlay` z-indices are raised above the drawer (z-50) so the dark overlay works correctly.

## Database Migration Rules

**Never write an Alembic migration that rewrites every row in a large table.** These operations hold an exclusive table lock for minutes and will exceed ECS health check timeouts, causing the task to be killed and the transaction rolled back (see BUG-013):

- ❌ `ADD COLUMN ... GENERATED ALWAYS AS (...) STORED` — full table rewrite
- ❌ `ADD COLUMN ... NOT NULL` with no server-side default — full table rewrite
- ❌ `ALTER COLUMN ... TYPE ...` — full table rewrite
- ❌ `ADD CONSTRAINT ... NOT NULL` on existing rows without a prior backfill

**Never include a backfill `UPDATE` inside a migration, even on a small table.** (see BUG-016):

- ❌ `UPDATE table SET col = value WHERE col IS NULL` inside `upgrade()` — keeps the `ACCESS EXCLUSIVE` lock held longer than necessary
- ✅ Do the backfill manually after deployment (see pattern below)

**`ADD COLUMN` always requires `ACCESS EXCLUSIVE` — be aware of ECS rolling deploy lock contention.** Even an O(1) `ADD COLUMN nullable` takes `ACCESS EXCLUSIVE`, which conflicts with all existing transactions including idle connections in psycopg2 connection pools (psycopg2 issues an implicit `BEGIN` on first use and holds it until committed). During a rolling ECS deploy:
- Old tasks stay alive while new tasks start
- New tasks run `alembic upgrade head` at startup
- If old tasks have idle-in-transaction connections on the target table, `ADD COLUMN` waits indefinitely
- Once waiting, PostgreSQL queues all subsequent lock requests behind it — including the old task's own health checks
- The new task's startup never completes → health check times out → ECS kills it → retry loop

**For any migration that includes DDL on a busy table: run `alembic upgrade head` as a CI pre-deploy step before updating ECS services**, while old tasks are still healthy and serving traffic. By the time new tasks start, the migration is a no-op. Add a pre-deploy job to the relevant `deploy-*.yml` workflow (see BUG-016).

**Safe pattern for adding a column with computed data:**
1. `ADD COLUMN col TYPE` — nullable, no default, no expression. O(1).
2. Add a `BEFORE INSERT OR UPDATE` trigger to populate the column for new writes.
3. Create the index on the (initially null) column — fast.
4. Backfill existing rows in batches *outside* the migration, after deployment:
   ```sql
   UPDATE table SET col = expr
   WHERE id IN (SELECT id FROM table WHERE col IS NULL LIMIT 500);
   -- repeat until 0 rows updated
   ```

**Safe DDL (no row rewrites):**
- `ADD COLUMN col TYPE` (nullable, no default) — catalog update only
- `ADD COLUMN col TYPE DEFAULT <literal>` in PostgreSQL 11+ — catalog update only for non-volatile defaults
- `CREATE INDEX` / `CREATE INDEX CONCURRENTLY`
- `ADD CONSTRAINT ... CHECK` (without `NOT VALID` validation on existing rows)
- `CREATE TABLE`, `DROP TABLE`, `DROP COLUMN`

**Migration file naming:** Files are named `YYYYMMDDHHmmss_<rev>_<slug>.py` (configured in `alembic.ini` via `file_template`). Never rename existing migration files — Alembic uses the `revision` variable inside each file, not the filename, to build the chain.

**Migration heads CI check:** A GitHub Actions job in `test.yml` runs on every push and PR. It uses the Alembic Python API to inspect the `alembic/versions/` directory without connecting to a database. If two migration branches exist simultaneously (i.e., two files both claim to be the head), the build fails. Resolve by running:
```bash
uv run alembic merge heads -m "merge <description>"
```
Then commit the generated merge migration before opening the PR.

## Project Structure

```
accounts/                    # Accounts service (FastAPI, port 8002)
├── main.py                  # App entry + lifespan initialization
├── api/
│   └── user_api.py          # GET/PATCH /api/me (user profile)
├── user_service.py          # User lookup, profile updates
└── frontend/                # Landing page React app (Vite, port 5175)

shared/                      # Shared code used by both services
├── config.py                # Pydantic Settings singleton (all env vars)
├── auth.py                  # Cognito JWT validation, auto-provisioning, require_auth/require_document_manager
├── logging_config.py        # Structured logging setup
├── models/
│   └── schemas.py           # All Pydantic models (480+ lines)
├── db/
│   ├── vector_store.py      # PGVectorStore (PostgreSQL + pgvector + FTS)
│   └── schema.sql           # PostgreSQL DDL
├── embedder/
│   └── embedder.py          # Swappable embedder (Voyage / Local BGE-m3)
└── cost/
    ├── tracker.py           # LLM token usage & cost logging
    └── stats.py             # Cost aggregation & reporting

query/                       # Query service (FastAPI, port 8000)
├── main.py                  # App entry + lifespan initialization
├── llm.py                   # LiteLLM wrapper (BaseLLM, LiteLLMClient, chat())
├── retriever.py             # HybridRetriever: vector + FTS + RRF + rerank
├── reranker.py              # Cross-encoder reranker (Voyage / Local BGE)
├── query_service.py         # Query orchestration (retrieve → prompt → LLM)
├── agent_service.py         # Agentic query loop (tool-calling, multi-turn)
├── guardrail.py             # Off-topic guardrail (rejects non-document queries)
├── domain_context.py        # Per-program glossary & abbreviations for prompt injection
├── templates.py             # Pre-built extraction templates
├── prompts.py               # Prompt building & chunk formatting functions
├── api/
│   ├── queries_api.py       # POST /api/query (+ ?stream=true SSE)
│   ├── agent_api.py         # POST /api/agent (+ ?stream=true SSE)
│   ├── voice_api.py         # POST /api/voice/transcribe (Deepgram Nova-3)
│   └── auth_api.py          # POST /api/token
├── tools/
│   ├── definitions.py       # Claude tool schema definitions
│   └── implementations.py   # Tool implementation functions
├── domain/
│   ├── templates.yaml       # Query template definitions
│   └── programs/
│       ├── global/          # Shared base prompts (all programs inherit)
│       │   ├── agent_system_prompt_{deep,analytical,focused,quick}.txt
│       │   ├── glossary.yaml
│       │   └── prompt_sections.yaml
│       ├── regional_haze/   # Regional Haze program overrides
│       │   ├── agent_system_prompt_{deep,analytical,focused,quick}.txt
│       │   ├── glossary.yaml
│       │   ├── keyterms.yaml
│       │   └── prompt_context.txt
│       └── naaqs/           # NAAQS program overrides
│           ├── agent_system_prompt_{deep,analytical,focused,quick}.txt
│           ├── glossary.yaml
│           ├── keyterms.yaml
│           └── prompt_context.txt
├── runtime_prompts/         # Non-program-specific runtime prompt fragments
│   ├── nudge.txt                           # Finish-research nudge (Analytical/Focused tiers)
│   ├── forced_synthesis.txt                # Forced synthesis when max_turns exhausted
│   ├── synthesis_condensed_instruction.txt # Instruction for condensed synthesis
│   └── guardrail_system_prompt.txt         # Off-topic guardrail system prompt
├── tier_config.py           # Quality/cost tier definitions (Deep/Analytical/Focused/Quick)
├── eval/
│   ├── evaluator.py         # Evaluation harness
│   └── retrieval_rank_log.py # Rank logging for retrieval eval
├── scripts/                 # Developer CLI utilities
└── frontend/                # Query React app (Vite, port 5173)

ingestion/                   # Ingestion service (FastAPI, port 8001)
├── main.py                  # App entry + lifespan initialization
├── celery_app.py            # Celery configuration (Redis broker)
├── tasks.py                 # Celery task: ingest_document_task
├── pdf_parser.py            # PDF parsing (PyMuPDF + pdfplumber + LLM TOC/abbreviation extraction)
├── excel_parser.py          # Excel parsing (openpyxl, two-tier heuristic + Claude layout detection)
├── chunker.py               # Section-aware chunking
├── figure_extractor.py      # Vision pipeline (Claude) for figures/complex tables; program-aware prompts
├── entity_extractor.py      # Named entity extraction & indexing; program-aware taxonomy
├── ingestion_service.py     # Orchestration: parse→chunk→extract→embed→store (PDF + Excel)
├── api/
│   ├── documents_api.py     # POST/GET/DELETE /api/documents, job polling
│   ├── bundles_api.py       # POST/GET/PATCH /api/bundles
│   └── auth_api.py          # POST /api/token
├── domain/
│   └── programs/
│       ├── global/          # Shared base prompts/taxonomy (all programs)
│       │   ├── entity_taxonomy.yaml
│       │   ├── figure_extraction.txt
│       │   ├── table_extraction.txt
│       │   ├── document_summary.txt
│       │   └── sip_structure.yaml
│       ├── regional_haze/   # Regional Haze program overrides
│       │   ├── entity_taxonomy.yaml
│       │   ├── figure_extraction.txt
│       │   ├── figure_context.txt
│       │   └── table_extraction.txt
│       └── naaqs/           # NAAQS program overrides
│           ├── entity_taxonomy.yaml
│           ├── figure_extraction.txt
│           ├── figure_context.txt
│           └── table_extraction.txt
├── scripts/
│   └── extract_entities.py  # Backfill entity extraction for existing docs
└── frontend/                # Ingestion React app (Vite, port 5174)

alembic/                     # PostgreSQL schema migrations
├── env.py
└── versions/
    └── 20260308_*.py        # Initial schema (chunks, documents, bundles)

plans/                       # Feature planning documents (excel-ingestion.md, etc.)

data/
├── documents/               # Uploaded documents (PDFs + Excel files)
├── eval/
│   └── test_cases.yaml      # Evaluation test cases (lawyer-maintainable)
└── logs/
    ├── usage.jsonl          # LLM cost tracking log
    └── retrieval_rank.jsonl  # Retrieval ranking evaluation log

tests/                       # pytest test suite (870+ tests)
Dockerfile.query             # Query service container
Dockerfile.ingestion         # Ingestion service container
Dockerfile.worker            # Celery worker container
docker-compose.yml           # Production compose
docker-compose.dev.yml       # Local development compose
docker-compose.gpu.yml       # GPU-enabled compose (RTX 4090)
```

## Critical Design Decisions

### Chunking Strategy
- Section-aware chunking that respects document structure (don't split mid-section)
- Target: ~600 tokens per chunk with ~100 token overlap
- Tables and images are kept as complete units (never split)
- Every chunk carries metadata: page_number(s), doc_page_numbers, section_title, document_id, chunk_id, entity_mentions, file_format
- Complex tables (merged cells) are flagged for vision extraction rather than text extraction
- Excel chunks use sheet index as `page_number` and sheet name as `doc_page_numbers`; `file_format="excel"` tells the frontend to render the spreadsheet viewer instead of the PDF viewer

### Citation Requirements
- This is for lawyers — accuracy is non-negotiable
- Every answer must reference specific page numbers
- Source text must be quoted so the lawyer can verify
- `page_numbers` = PDF page numbers (for PDF.js navigation); `doc_page_numbers` = printed page numbers (what the lawyer cites). For Excel: `page_numbers` = sheet index, `doc_page_numbers` = sheet name
- If the retrieved context is insufficient, say so rather than guessing

### Domain Awareness (Regulatory Knowledge)
- **We do NOT fine-tune or train models** for environmental law knowledge
- Instead, domain expertise is encoded across five layers:
  1. **System Prompt** (`query/domain/programs/global/agent_system_prompt_*.txt` + per-program overrides in `regional_haze/` and `naaqs/`) — Claude's research strategy, per-program regulatory context, and citation behavior
  2. **Domain Glossary** (`query/domain_context.py`, data in `query/domain/programs/{global,regional_haze,naaqs}/glossary.yaml`) — definitions of BART, Four-Factor Analysis, RPG, FLM, Class I areas, etc., injected into prompts; per-program vocabulary loaded based on `bundle.program`
  3. **Query Templates** (`query/templates.py`) — pre-built structured extraction patterns (Four-Factor Analysis, BART Determination, EPA Proposal, Response to Comments, etc.) that guide Claude's output format for common legal analysis tasks
  4. **Entity Taxonomy** (`ingestion/domain/programs/global/entity_taxonomy.yaml` + per-program overrides) — 12 named entity types (facilities, Class I areas, pollutants, agencies, etc.) extracted at ingestion time and indexed for exhaustive enumeration queries via the agent's `list_entities` tool; this is what handles "list all facilities in this SIP" queries
  5. **Chunking hints** (`ingestion/domain/programs/global/sip_structure.yaml`) — patterns for recognizing SIP document structure during parsing
- **Regulatory program** (`ProgramType` enum: `regional_haze`, `naaqs`) is set on each bundle at creation and routes the correct domain vocabulary and prompt context for all queries against that bundle
- Claude already has substantial environmental law knowledge from training — the prompt layer activates and focuses it
- **Key principle: the tool extracts information, the lawyer does the legal reasoning**

### Retrieval
- Hybrid search: combine vector similarity (pgvector cosine) with PostgreSQL FTS keyword search
- Legal documents use specific terms of art — keyword search catches these when semantic search might miss
- Reciprocal Rank Fusion (k=60) to merge results from both methods
- Reranker: retrieve broadly (top 50 from each source) → RRF → cross-encoder rerank → top 15 → return top N

### Embedding Model Strategy
- `VoyageEmbedder` using `voyage-law-2` API — legal-specific, 16K context, superior for legal docs
- Asymmetric embedding: `input_type="document"` for chunks, `input_type="query"` for queries
- Controlled by `VOYAGE_EMBEDDING_MODEL` env var

### Document Bundle Model
A **bundle** is a named group of related PDFs that together constitute a single logical filing.

**Key concepts:**
- **Bundle** — a named container (`bundle_id`, `title`, `program`, `created_at`), stored in PostgreSQL `bundles` table
- **Program** — `ProgramType` enum (`regional_haze` | `naaqs`) set at bundle creation; routes per-program domain vocabulary, entity taxonomy, and agent system prompts for all queries against this bundle
- **Master document** — one document per bundle is designated master; holds the single TOC and glossary of abbreviations that applies to the whole filing
- **Role** — free-text label describing a document's place in the filing (e.g., `"main"`, `"Appendix A — Emissions Inventory"`). Not an enum — lawyers choose their own descriptive labels
- **Standalone documents** — a document with no bundle assignment (`bundle_id=NULL`) remains fully queryable on its own

**Query scoping (three levels):**
| Scope | How |
|-------|-----|
| Single document | `document_id=X` |
| Entire bundle | `bundle_id=Y` |
| Explicit subset of documents | `document_ids=[X, Y, Z]` |

**Storage:**
- `bundles` table in PostgreSQL — bundle metadata, master_document_id
- `bundle_id` stored in every chunk row — bundle-scoped vector search filters at DB level (no two-step lookup)
- Abbreviations for a bundle query come exclusively from the master document's glossary

**Design rules:**
- Every bundle must have exactly one master document
- A document belongs to at most one bundle at a time
- The master document's abbreviations apply to all documents in the bundle

### Agentic Query Loop
- `AgentService` with multi-turn tool-calling loop
- 8 tools: `query_documents`, `list_entities`, `get_document_sections`, `get_document_abbreviations`, `list_documents`, `get_page`, `get_surrounding_context`, `finish_research`
- `finish_research` must be the last tool (required for cache_control positioning)
- Conversation history trimmed to 15K token budget (oldest Q&A pairs removed first)
- Global excerpt deduplication by chunk_id; continuous numbering across tool calls
- `get_page` and `get_surrounding_context` results appended to `_all_sources` as `SourceChunk` objects for citation at synthesis
- Max turns guard: forced synthesis + warning SSE event if limit hit (suppressed for Quick tier)

### Quality/Cost Tiers
Four user-selectable tiers control how thorough (and expensive) each query is. All tiers route through `/api/agent` — the tier controls parameters, not the endpoint.

| | **Deep** | **Analytical** | **Focused** (default) | **Quick** |
|---|---|---|---|---|
| System prompt | `agent_system_prompt_deep.txt` | `agent_system_prompt_analytical.txt` | `agent_system_prompt_focused.txt` | `agent_system_prompt_quick.txt` |
| Synthesis model | Sonnet | Sonnet | Haiku | Haiku |
| Max turns | 15 | 8 | 3 | 1 |
| Default excerpts per tool call | 10 | 5 | 8 | 10 |
| top_k_rerank | 15 | 12 | 10 | 10 |
| History condensing | No | After turn 3 | No | N/A |
| Synthesis condensing | No | Yes | Yes | No |
| Finish nudge | No | At turn 4 | At turn 2 | N/A |
| Conversation history | Yes | Yes | Yes | No |
| Est. cost/query | ~$0.20–0.35 | ~$0.08–0.15 | ~$0.03–0.06 | ~$0.01–0.03 |

- **Synthesis condensing** (Analytical, Focused): rebuilds synthesis as clean `[system, user]` from `_all_sources` instead of full multi-turn conversation (~35% fewer input tokens)
- **History condensing** (Analytical): replaces older tool results with compact summaries during Haiku routing loop
- **Tier config**: `query/tier_config.py` — `TierConfig` frozen dataclass with all per-tier parameters, resolved via `resolve_tier(QualityTier)`
- **Frontend**: `TierSelector` component in query bar with localStorage persistence

### Background Ingestion
- Upload endpoint returns `job_id` immediately (202 Accepted); accepts `.pdf` and `.xlsx` files
- Celery + Redis queue processes ingestion in background worker
- Job status polled via `GET /api/documents/jobs/{job_id}` (Celery AsyncResult)
- Worker instantiates fresh service dependencies per task (no shared state)
- Progress callback updates Celery PROGRESS state (7 steps with entity extraction, 6 without)
- Excel files skip vision pipeline steps (figures/complex tables) — no images in spreadsheets

### Cost Control
- **Quality tiers**: Deep/Analytical/Focused/Quick — user trades thoroughness for speed and cost (see Quality/Cost Tiers above)
- Prompt caching: 5-min TTL for entity extraction; 1-hour for query/agent system prompts
- Two model tiers: `model_light` (Haiku, ~20x cheaper) for tool calls; `model_heavy` (Sonnet) for answers
- Per-call token usage logging to `data/logs/usage.jsonl` and optionally CloudWatch
- `SHOW_COST_IN_UI=true` displays cost in the frontend after each response
- Retrieval rank log (`data/logs/retrieval_rank.jsonl`) records `quality_tier` per excerpt for per-tier tuning

### Authentication
- AWS Cognito User Pool for all authentication (signup, login, MFA, password reset)
- RS256 JWT validation against Cognito JWKS endpoint (keys cached in `shared/auth.py`)
- Auto-provisioning: on first login, creates `user` + `account` + `account_users` rows in PostgreSQL
- Role-based access: `is_document_manager` flag gates ingestion UI access (`require_document_manager` dependency)
- `X-Account-Id` header for multi-account support (validated against `account_users` table)
- Three Cognito app clients: landing page, sipsquirrel (query), ingester (ingestion)
- Landing page at canopyhub.ai handles all auth UI (login, signup, verify email, forgot password)
- Query and ingestion frontends redirect to landing page if unauthenticated
- `@aws-amplify/auth` (v6) in all three frontends for session management and token refresh
- `shared/auth.py` contains all backend auth logic: JWKS cache, token validation, auto-provisioning, `require_auth`, `require_document_manager`

## Environment Setup

### Local Development with Docker Compose

```bash
# Copy and configure environment
cp .env.example .env
# Fill in: ANTHROPIC_API_KEY, VOYAGE_API_KEY, DATABASE_URL, REDIS_URL,
#          COGNITO_USER_POOL_ID, COGNITO_REGION, COGNITO_APP_CLIENT_IDS

# Start all services (PostgreSQL, Redis, query, ingestion, worker, accounts)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up

# Landing page frontend: http://localhost:5175
# Query frontend: http://localhost:5173
# Ingestion frontend: http://localhost:5174
# Query API: http://localhost:8000
# Ingestion API: http://localhost:8001
# Accounts API: http://localhost:8002

# Frontend env vars go in .env.local files in each frontend directory:
# - query/frontend/.env.local: VITE_COGNITO_USER_POOL_ID, VITE_COGNITO_APP_CLIENT_ID, VITE_LANDING_URL
# - ingestion/frontend/.env.local: VITE_COGNITO_USER_POOL_ID, VITE_COGNITO_APP_CLIENT_ID, VITE_LANDING_URL
# - accounts/frontend/.env.local: VITE_COGNITO_USER_POOL_ID, VITE_COGNITO_APP_CLIENT_ID, VITE_SIPSQUIRREL_URL
```

### Manual Setup (without Docker)

```bash
# Install dependencies (uv manages the .venv automatically)
uv sync

# Apply database migrations
uv run alembic upgrade head

# Start query service
uv run uvicorn query.main:app --reload --port 8000

# Start ingestion service
uv run uvicorn ingestion.main:app --reload --port 8001

# Start accounts service
uv run uvicorn accounts.main:app --reload --port 8002

# Start Celery worker
uv run celery -A ingestion.celery_app worker --loglevel=info

# Run tests
uv run pytest
uv run pytest -m "not slow"  # skip slow integration tests
```

## Current Phase

**Phase 5 COMPLETE — Production deployment on AWS ECS.** Multi-tenancy with AWS Cognito auth is complete. Remaining open items are in the backlog below.

### Completed Phases
- [x] Phase 1: Document Ingestion Pipeline
- [x] Phase 2: Query Engine & Claude Integration
- [x] Phase 3: React Frontend
- [x] Phase 4: Refinement & Evaluation
  - [x] Reranking layer (`query/reranker.py`)
  - [x] Agentic Query Brain (`query/agent_service.py`) — 6 tools, multi-turn, max 20 turns
  - [x] Entity Extraction and Indexing (`ingestion/entity_extractor.py`) — 12 entity types
  - [x] Vision pipeline for figures & complex tables (`ingestion/figure_extractor.py`)
  - [x] voyage-law-2 embeddings (`VoyageEmbedder`)
  - [x] Cost tracking (`shared/cost/tracker.py`, CloudWatch integration)
  - [x] JWT authentication (`shared/auth.py`)
  - [x] Tutorial overlay for first-time users
- [x] Phase 5: Cloud Deployment
  - [x] Microservices refactor: query service + ingestion service + Celery worker
  - [x] PostgreSQL + pgvector (migrated from ChromaDB)
  - [x] PostgreSQL FTS (replaced BM25/rank_bm25; `tsvector` generated column + GIN index)
  - [x] Alembic migrations
  - [x] Celery + Redis background jobs
  - [x] Docker (3 Dockerfiles + 3 docker-compose files)
  - [x] AWS ECS deployment (3 services)
  - [x] GitHub Actions CI/CD (test + deploy-query + deploy-ingestion + version-check)
  - [x] Dual frontends (query app @ 5173, ingestion app @ 5174)
- [x] Ingestion UI Overhaul
  - [x] Multi-file upload queue with per-file progress bars
  - [x] Persistent job state (close and return later)
  - [x] Filter/search by state, document type, date, free-text name
  - [x] Drag-drop bundle assignment + working group picker
  - [x] Ingestion quality signals (8 signals, inline dismissal panel, `quality_notes` jsonb)
  - [x] `PATCH /api/documents/{id}/quality` endpoint for per-signal dismissals
- [x] Lawyer Feedback Loop
  - [x] Thumbs up/down + flag-answer UI in query frontend
  - [x] `POST /api/feedback` endpoint (query service)
  - [x] `feedback` PostgreSQL table
  - [x] `ENABLE_FEEDBACK` env var feature flag
- [x] Excel Ingestion
  - [x] `ExcelParser` with two-tier heuristic + Claude layout detection (`ingestion/excel_parser.py`)
  - [x] `file_format` column on `chunks` table (Alembic migration) — propagated through vector store, retriever, and `SourceChunk` to frontend
  - [x] Ingestion service routes `.xlsx` → `ExcelParser`, skips vision pipeline
  - [x] API + both frontends accept `.xlsx` uploads; query frontend renders Excel-specific source cards
- [x] LLM-Powered PDF Parsing Improvements
  - [x] LLM-based TOC extraction with coverage threshold (fixes documents with useless embedded TOCs)
  - [x] LLM-based abbreviation extraction via Haiku with heuristic fallback
  - [x] Enhanced doc page number extraction for "Page N" and "- N -" footer formats
- [x] Version display in query frontend sidebar (reads from `pyproject.toml` at build time via Vite `define`)
- [x] Quality/Cost Tiers
  - [x] `QualityTier` enum (deep/analytical/focused/quick) and `TierConfig` dataclass (`query/tier_config.py`)
  - [x] Per-tier agent system prompts with tailored research strategy (`query/domain/programs/global/agent_system_prompt_{deep,analytical,focused,quick}.txt` + per-program overrides)
  - [x] Synthesis condensing (Analytical, Focused): clean `[system, user]` rebuild from `_all_sources`
  - [x] History condensing (Analytical): compact summaries replace older tool results after turn 3
  - [x] Finish-research nudge at turn 3 (Analytical) / turn 2 (Focused)
  - [x] `get_page`/`get_surrounding_context` → `_all_sources` for citation at synthesis
  - [x] Frontend `TierSelector` component with localStorage persistence
  - [x] Quick tier: no conversation history, no max-turns warning, Haiku synthesis
  - [x] Focused tier: 3 turns, Haiku synthesis, conversation history, affordable follow-ups
  - [x] Retrieval rank log records `quality_tier` for per-tier analysis
- [x] TOC Viewer
  - [x] Hierarchical TOC display in both query and ingestion frontends
  - [x] `has_toc` flag on document metadata for labeling
  - [x] Excel sheet-name TOC support
- [x] Multi-Tenancy & Cognito Auth
  - [x] AWS Cognito User Pool replacing shared-password JWT auth
  - [x] Auto-provisioning of users, accounts, and account_users in PostgreSQL
  - [x] Role-based access (`is_document_manager` flag for ingestion UI)
  - [x] `X-Account-Id` header for multi-account support
  - [x] Accounts service (`accounts/`) with user profile API
  - [x] Landing page frontend (`accounts/frontend/`) at canopyhub.ai
  - [x] `@aws-amplify/auth` (v6) integration in all three frontends
- [x] Regulatory Programs
  - [x] `ProgramType` enum (`regional_haze`, `naaqs`) on bundles; `program` column in PostgreSQL `bundles` table
  - [x] Per-program domain directory structure: `query/domain/programs/{global,regional_haze,naaqs}/`, `ingestion/domain/programs/{global,regional_haze,naaqs}/`
  - [x] Per-program agent system prompts, glossaries, keyterms, and prompt context loaded based on `bundle.program`
  - [x] Per-program entity taxonomy and figure/table extraction prompts for ingestion
  - [x] Ingestion UI shows program selector when creating/editing bundles
  - [x] Off-topic guardrail (`query/guardrail.py`) rejects non-document queries
- [x] Voice Input (Deepgram Nova-3)
  - [x] `POST /api/voice/transcribe` endpoint (`query/api/voice_api.py`)
  - [x] `VoiceMicButton` component in query bar — tap to record, auto-transcribe on stop
  - [x] `DEEPGRAM_API_KEY` env var; `ENABLE_VOICE` feature flag
- [x] PDF Footnote Capture
  - [x] Split `_is_marginal_text` into `_is_running_header_footer` + `_is_footnote_block`; footnotes buffered and appended to body text instead of discarded
- [x] Citation & PDF Highlighting Fixes
  - [x] Anchor-first citation preprocessing (robust `[Source N]` → anchor link normalization)
  - [x] PDF.js text highlight fixes: compound-word hyphens, multi-page chunk scroll correction, `customTextRenderer` memoization
- [x] Mobile Tutorial
  - [x] Tutorial overlay enabled on mobile (removed `!isMobile` gate)
  - [x] Mobile drawer auto-opens for sidebar spotlight steps; query bar expands during step 4
- [x] Real PostgreSQL Integration Tests
  - [x] DB-backed tests reorganized into `tests/ingestion/`, `tests/query/`, `tests/shared/` subdirs
  - [x] Tests connect to real PostgreSQL (skipped gracefully if DB unavailable); only Voyage/Anthropic/Deepgram are mocked

### Backlog
- [ ] Phase 4: Evaluation harness — complete scoring pipeline (`query/eval/evaluator.py` exists; need more test cases + automated scoring)
- [ ] Phase 4: Retrieval rank evaluation — analyze `data/logs/retrieval_rank.jsonl` to tune n_results
- [ ] Phase 6: MCP Server Integration — expose tools for Claude Desktop / Claude Code

## Key Files to Understand

When starting work on this project:
1. `PROJECT_PLAN.md` — Full architecture and implementation details
2. `shared/config.py` — All configuration settings and env vars
3. `ingestion/pdf_parser.py` — How PDFs are processed (includes LLM-powered TOC and abbreviation extraction)
4. `ingestion/excel_parser.py` — How Excel files are processed (two-tier heuristic + Claude layout detection)
5. `ingestion/chunker.py` — How text is split into retrievable chunks
6. `query/domain/programs/global/agent_system_prompt_focused.txt` — Base agent system prompt (see also per-program overrides)
7. `query/domain_context.py` — Per-program glossary & abbreviations for prompt injection
8. `query/templates.py` — Specialized analysis templates (BART, four-factor, etc.)
9. `query/retriever.py` — The hybrid search pipeline
10. `query/domain/programs/global/glossary.yaml` — Base environmental law term definitions
11. `ingestion/domain/programs/global/entity_taxonomy.yaml` — Base entity types with extraction prompts
12. `ingestion/entity_extractor.py` — Ingestion-time entity extraction (program-aware)
13. `query/agent_service.py` — Agentic query loop with tool-calling
14. `query/tier_config.py` — Quality/cost tier definitions and resolution
15. `shared/db/vector_store.py` — PGVectorStore (PostgreSQL + pgvector)
16. `accounts/api/user_api.py` — User profile endpoints (GET/PATCH /api/me)
17. `accounts/user_service.py` — User lookup and profile update logic

## Testing

**Policy: write tests immediately after each module, before moving on.**
Tests are not an afterthought — they are the verification step that closes out each build task.

### Test file locations
Tests are organized into service subdirectories under `tests/`:

**`tests/ingestion/`** — ingestion service tests
- `test_pdf_parser.py`, `test_chunker.py`, `test_entity_extractor.py`, `test_figure_extractor.py`
- `test_ingestion_service.py`, `test_documents_api.py`

**`tests/query/`** — query service tests
- `test_llm.py`, `test_retriever.py`, `test_reranker.py`, `test_prompts.py`
- `test_agent_service.py`, `test_agent_api.py`, `test_domain_context.py`
- `test_templates.py`, `test_tool_definitions.py`, `test_tool_implementations.py`
- `test_tier_config.py`, `test_evaluator.py`, `test_guardrail.py`, `test_voice_api.py`

**`tests/shared/`** — shared module tests
- `test_auth.py`, `test_bundle_service.py`, `test_vector_store.py`
- `test_embedder.py`, `test_cost_tracker.py`, `test_stats.py`

### Running tests
```bash
# Run all tests
uv run pytest

# Skip slow integration tests (embedding, LLM calls)
uv run pytest -m "not slow"

# Run a specific file
uv run pytest tests/ingestion/test_pdf_parser.py -v
uv run pytest tests/query/test_agent_service.py -v
```

### What makes a good test here
- Use real SIP document PDFs (place samples in `data/documents/`) — synthetic data won't catch real parsing failures
- Assert on specifics: exact page numbers, section titles, chunk counts — not just "it didn't crash"
- Mock external APIs (Voyage, Anthropic, Deepgram) — tests must run without API keys
- DB-backed tests (`test_vector_store.py`, `test_bundle_service.py`, etc.) connect to real PostgreSQL; they are skipped gracefully if `TEST_DATABASE_URL` is not set
- **The most important invariant: every chunk must have accurate `page_numbers` in its metadata**, because the entire citation system depends on it

## Common Tasks

- **Upload a document** (API): `POST /api/documents/upload` (ingestion service, port 8001)
- **Poll ingestion job**: `GET /api/documents/jobs/{job_id}` (ingestion service)
- **Query a document** (API): `POST /api/query` with `{ "document_id": "...", "query": "..." }` (query service, port 8000)
- **Agentic query** (API): `POST /api/agent` (query service)
- **Backfill entities**: `uv run python ingestion/scripts/extract_entities.py`
- **Run evaluation**: `uv run python query/eval/evaluator.py`
- **Start accounts service**: `uv run uvicorn accounts.main:app --reload --port 8002`
- **Landing page frontend**: `cd accounts/frontend && npm run dev` (port 5175)
- **Apply DB migrations**: `uv run alembic upgrade head`

## Service Layer Architecture

The project is split into three services sharing common code in `shared/`. Within each service, strict layering is enforced.

```
┌──────────────────────────────────────────────────────────────┐
│  Interface Layer   query/api/  ingestion/api/  accounts/api/ │
│  Thin route handlers only — no business logic here           │
├──────────────────────────────────────────────────────────────┤
│  Service Layer     query/*.py  ingestion/*.py  accounts/*.py │
│  All business logic and orchestration lives here             │
├──────────────────────────────────────────────────────────────┤
│  Repository Layer  shared/db/                                │
│  All PostgreSQL / pgvector / FTS access encapsulated here    │
├──────────────────────────────────────────────────────────────┤
│  Shared Models     shared/models/schemas.py                  │
│  Pydantic schemas only — no logic                            │
└──────────────────────────────────────────────────────────────┘
```

**Rules to enforce:**
- **Interface layer** (`*/api/`): Route handlers call service functions and return responses. No business logic — if a handler has more than ~10 lines, it belongs in the service layer.
- **Service layer** (`query/*.py`, `ingestion/*.py`, `accounts/*.py`): Orchestrates between repositories, external APIs, and other services. No raw DB calls — always go through `shared/db/`.
- **Repository layer** (`shared/db/`): All PostgreSQL, pgvector, and FTS interactions encapsulated here. Services never touch psycopg2 or pgvector directly.
- **Models** (`shared/models/schemas.py`): Pydantic schemas only. No methods that perform business logic.

## Future Productization Notes

Multi-tenant user accounts are now implemented. The `users`, `accounts`, and `account_users` tables exist in PostgreSQL, with AWS Cognito handling authentication. Keep the following in mind for further scaling:

- **`DATABASE_URL` is the right isolation boundary** — preserve the `PGVectorStore(dsn)` pattern rather than hardcoding connection strings; per-account data isolation uses column filters on `account_id`
- **No hardcoded collection names or paths** — bundle_id and document_id are UUIDs; account-scoped queries filter by `account_id`
- **Celery workers are already stateless** — tasks instantiate fresh dependencies per execution; scales horizontally without changes
- **Cognito auth is in place** — RS256 JWT validation with auto-provisioning; role-based access via `is_document_manager` flag on `account_users`

## Architecture Notes

The three services share code via `shared/` but deploy independently. This means:
- `query/` — retrieval + LLM generation; serves the lawyer's query UI
- `ingestion/` — PDF + Excel processing + job queue; serves the document management UI
- `accounts/` — user profile management; serves the landing page (auth UI)
- `shared/` — config, models, DB layer, embedder, cost tracking, auth; compiled into all containers
- All three services have their own React frontend in `*/frontend/`
- New services (e.g., an MCP server) can import from `shared/` and the service modules without duplicating logic

## Git Conventions

**Never push directly to `main`.** main has branch protection enabled — all changes must go through a pull request. Always create a branch, commit there, and open a PR.

### Branch Naming

Format: `type/short-description` (lowercase, hyphen-separated)

| Type | When to use |
|------|-------------|
| `feat` | New feature or capability |
| `fix` | Bug fix |
| `refactor` | Code restructuring with no behavior change |
| `test` | Adding or updating tests |
| `chore` | Maintenance, config, dependencies |
| `docs` | Documentation only |
| `perf` | Performance improvement |

Examples:
```
feat/prompt-caching-cost-control
fix/vision-api-rate-limit
refactor/hybrid-retriever-fts
test/figure-extractor-coverage
chore/update-litellm-dependency
```

### Commit Messages

Format: **Conventional Commits** — `type(scope): short imperative description`

**Valid scopes** for this project:
- `ingestion` — PDF parsing, chunking, embedding, figure/table extraction
- `query` — retrieval, LLM calls, agent, prompts, tools
- `worker` — Celery tasks and worker configuration
- `api` — FastAPI route handlers (either service)
- `mcp` — MCP server (Phase 6)
- `config` — app configuration and environment variables
- `db` — PostgreSQL, pgvector, FTS layer
- `accounts` — accounts service, user profiles
- `auth` — Cognito authentication
- `eval` — evaluation harness
- `cost` — cost tracking
- `frontend` — React apps (either service)
- `shared` — shared models, config, utilities
- `infra` — Docker, ECS, GitHub Actions, Alembic migrations
- `tests` — test infrastructure (use specific scope when possible)

Examples:
```
feat(query): add prompt caching with TTL-based cost control
fix(ingestion): reduce vision API rate limit errors during figure extraction
refactor(db): simplify hybrid rank fusion logic
test(query): add token usage assertions to LLM service tests
chore(infra): update ECS task definition CPU limits
feat(worker): add celery task retry on transient DB errors
```

Rules:
- Description is lowercase, imperative mood ("add", not "adds" or "added")
- No period at the end
- 72 characters max for the subject line
- Body is optional — use for non-obvious "why", not "what"

### Version Bumping

**Every PR must bump the version in `pyproject.toml`.** A GitHub Actions check (`version-check.yml`) blocks merging if the version is unchanged.

Use [semver](https://semver.org/) conventions:
- `patch` (0.x.y) — bug fixes, docs, chores, minor tweaks
- `minor` (0.x.0) — new features, non-breaking enhancements
- `major` (x.0.0) — breaking changes, major architectural shifts

Edit the `version` field in `pyproject.toml` as part of the branch before opening the PR.

### Pull Requests

**Before opening a PR, verify:**
1. Version bumped in `pyproject.toml` (the `version-check.yml` CI job will block the merge if not)
2. All tests pass (`uv run pytest -m "not slow"`)

When pushing a branch and opening a PR, use this template (already in `.github/PULL_REQUEST_TEMPLATE.md`):

```markdown
## Summary
- Bullet point summary of what changed and why

## Changes
- List key files/modules modified

## Testing
- How the change was verified (tests run, manual testing, etc.)
```
